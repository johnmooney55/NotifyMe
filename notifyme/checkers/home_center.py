"""HomeCenter hub health — Google access, sync, cameras and offline devices.

HomeCenter runs on the Mac mini and talks to Google's Smart Device Management
API on the house's behalf. It knows when something has gone wrong; it does not
send mail. NotifyMe does, so this checker asks two questions and decides:

    GET {url}/health                                  (no auth)
    GET {url}/v1/devices   Authorization: Bearer $HOME_CENTER_TOKEN

It is health-only. There is no "motion at the front door" here — only "the
thing you rely on to tell you about the front door has stopped working".

**Problems.** Each run turns the hub's facts into a list of problems:

  * `auth:{provider}:{lastSyncAt}`  — provider no longer authorized
    (Google access revoked or the refresh token died)
  * `sync:{provider}:{lastSyncAt}`  — authorized, but no sync in
    `sync_stale_minutes` (default 60)
  * `still:{deviceID}:{thumbnailAt}` — a wired camera/doorbell whose latest
    picture is older than `still_stale_minutes` (default 120), or has none
  * `offline:{deviceID}:{updatedAt}` — a device reporting `online == false`

**Dedup.** The ids follow the connection checker's rule: each is anchored on a
timestamp that STOPS MOVING for as long as the problem lasts. A provider that
cannot sync keeps the same `lastSyncAt`; a camera that has gone dark keeps the
same `thumbnailAt`; an offline device's `updatedAt` stays put. So a continuing
outage produces the same id every five minutes and mails once, and a later,
separate outage carries a new anchor and is not swallowed as already-seen.

Only reported ids enter `seen_ids`, which is bounded (MAX_SEEN_IDS) because
anchors make every outage a new id forever.

**All clear.** When the previous run had problems and this one has none, the
checker mails once to say so. The stored `problem_ids` is then empty, so the
following runs are silent.

**Hub down** is not this checker's problem: a connection error or non-2xx is
raised, and the scheduler's own check-failure / recovery mails cover it.

Battery cameras are skipped for the still rule on purpose. They only produce a
picture on an event, so an old `thumbnailAt` means "nothing happened", not
"the camera is dead". `batteryPowered` must be explicitly False to count;
None (unknown) is treated like battery, because a false alarm every two hours
for a device we know nothing about is worse than silence.
"""

import logging
import os
from datetime import datetime, timezone
from typing import Any

import requests

from ..models import CheckResult, Monitor
from .base import BaseChecker

logger = logging.getLogger(__name__)

DEFAULT_URL = "http://127.0.0.1:8083"
DEFAULT_TIMEOUT = 15
DEFAULT_SYNC_STALE_MINUTES = 60
DEFAULT_STILL_STALE_MINUTES = 120

CAMERA_KINDS = {"camera", "doorbell"}

# Anchored ids are new per outage, so the list only grows; bound it. 500 is
# far more open problems than a house has, so an id still in force will not
# age out mid-outage and re-mail.
MAX_SEEN_IDS = 500


def _parse(timestamp: str | None) -> datetime | None:
    """An ISO-8601 'Z' timestamp from the hub, or None if absent/unreadable."""
    if not timestamp:
        return None
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        logger.warning("home_center: could not parse timestamp %r", timestamp)
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _age_minutes(timestamp: str | None) -> float | None:
    parsed = _parse(timestamp)
    if parsed is None:
        return None
    return (datetime.now(timezone.utc) - parsed).total_seconds() / 60


def _human_age(minutes: float | None) -> str:
    if minutes is None:
        return "ever"
    if minutes < 90:
        return f"{minutes:.0f} min"
    hours = minutes / 60
    if hours < 48:
        return f"{hours:.0f} h"
    return f"{hours / 24:.0f} days"


def _local(timestamp: str | None) -> str:
    """Local wall-clock time for the reader; never used in ids."""
    parsed = _parse(timestamp)
    if parsed is None:
        return "never"
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M %Z")


class HomeCenterChecker(BaseChecker):
    """Health of the HomeCenter hub and the devices it fronts.

    Config options:
        - sync_stale_minutes: provider sync considered stalled (default: 60)
        - still_stale_minutes: wired camera picture considered stale (default: 120)
        - timeout: request timeout in seconds (default: 15)

    Environment:
        - HOME_CENTER_TOKEN: bearer token for /v1/* on the hub
    """

    def __init__(self) -> None:
        self.token = os.getenv("HOME_CENTER_TOKEN")

    # ------------------------------------------------------------------ fetch

    def _fetch(self, monitor: Monitor) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not self.token:
            # Raised from check(), not __init__, so it goes through the
            # scheduler's check-failure mail rather than failing silently
            # before the try block.
            raise RuntimeError(
                "HOME_CENTER_TOKEN is not set — cannot query HomeCenter's /v1/devices."
            )
        base = (monitor.url or DEFAULT_URL).rstrip("/")
        timeout = int(monitor.config.get("timeout", DEFAULT_TIMEOUT))

        health = requests.get(f"{base}/health", timeout=timeout)
        health.raise_for_status()

        devices = requests.get(
            f"{base}/v1/devices",
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=timeout,
        )
        devices.raise_for_status()

        health_body = health.json() or {}
        device_list = devices.json() or []
        if not isinstance(device_list, list):
            raise RuntimeError(
                f"/v1/devices returned {type(device_list).__name__}, not a list"
            )
        return health_body, device_list

    # ------------------------------------------------------------- the rules

    def _problems(
        self, health: dict[str, Any], devices: list[dict[str, Any]], config: dict
    ) -> list[dict[str, str]]:
        sync_stale = float(config.get("sync_stale_minutes", DEFAULT_SYNC_STALE_MINUTES))
        still_stale = float(config.get("still_stale_minutes", DEFAULT_STILL_STALE_MINUTES))
        problems: list[dict[str, str]] = []

        for p in health.get("providers") or []:
            provider = p.get("provider") or "unknown"
            label = provider.capitalize()
            last_sync = p.get("lastSyncAt")
            anchor = last_sync or "never"
            error = p.get("lastError")
            error_note = f" Last error: {error}" if error else ""

            if p.get("authorized") is False:
                problems.append({
                    "id": f"auth:{provider}:{anchor}",
                    "line": (
                        f"{label} access lost — HomeCenter is no longer authorized."
                        f" Re-link the account. Last sync {_local(last_sync)}.{error_note}"
                    ),
                })
                # A deauthorized provider cannot sync; a second "stalled" mail
                # an hour later would be the same outage told twice.
                continue

            age = _age_minutes(last_sync)
            if age is None or age >= sync_stale:
                problems.append({
                    "id": f"sync:{provider}:{anchor}",
                    "line": (
                        f"{label} sync stalled — no sync for {_human_age(age)}"
                        f" (last {_local(last_sync)}).{error_note}"
                    ),
                })

        for d in devices:
            device_id = d.get("id") or "unknown"
            name = d.get("name") or d.get("roomName") or "Unnamed device"
            state = d.get("state") or {}

            if state.get("online") is False:
                updated = d.get("updatedAt")
                problems.append({
                    "id": f"offline:{device_id}:{updated or 'never'}",
                    "line": f"{name}: offline (since {_local(updated)}).",
                })
                # An offline camera has a stale picture by definition; say it once.
                continue

            if d.get("kind") in CAMERA_KINDS and d.get("batteryPowered") is False:
                thumb = d.get("thumbnailAt")
                age = _age_minutes(thumb)
                if age is None or age >= still_stale:
                    when = f"for {_human_age(age)}" if age is not None else "ever"
                    problems.append({
                        "id": f"still:{device_id}:{thumb or 'never'}",
                        "line": f"{name}: no new picture {when} — camera may be offline.",
                    })

        return problems

    # ------------------------------------------------------------------ check

    def check(self, monitor: Monitor) -> CheckResult:
        health, devices = self._fetch(monitor)
        problems = self._problems(health, devices, monitor.config)

        state = monitor.last_state or {}
        seen = set(state.get("seen_ids", []))
        fresh = [p for p in problems if p["id"] not in seen]
        was_problem = bool(state.get("problem_ids"))
        all_clear = was_problem and not problems

        if fresh:
            lines = [f"{len(fresh)} new HomeCenter problem(s):", ""]
            lines += [f"• {p['line']}" for p in fresh]
            ongoing = [p for p in problems if p["id"] in seen]
            if ongoing:
                lines += ["", f"Still ongoing, already reported ({len(ongoing)}):"]
                lines += [f"• {p['line']}" for p in ongoing]
            explanation = "\n".join(lines)
        elif all_clear:
            explanation = (
                "All clear — every HomeCenter problem reported earlier has resolved."
                f" Google is syncing and all {len(devices)} device(s) look healthy."
            )
        elif problems:
            explanation = f"Nothing new: {len(problems)} problem(s) already reported."
        else:
            explanation = f"Healthy: {len(devices)} device(s), hub status {health.get('status', '?')}."

        return CheckResult(
            condition_met=bool(problems),
            explanation=explanation,
            details={
                # Reader-facing: rendered in the email's Details list.
                "status": "problem" if problems else ("all clear" if all_clear else "ok"),
                "hub_status": health.get("status"),
                "open_problems": len(problems),
                # Bookkeeping (underscore keys are hidden from the email).
                "_new": len(fresh),
                "_all_clear": all_clear,
                "_fresh_ids": [p["id"] for p in fresh],
                "_problem_ids": [p["id"] for p in problems],
            },
        )

    def should_notify(self, monitor: Monitor, result: CheckResult) -> bool:
        return bool(result.details.get("_new")) or bool(result.details.get("_all_clear"))

    def get_state_for_storage(self, result: CheckResult, monitor: Monitor) -> dict[str, Any]:
        existing = (monitor.last_state or {}).get("seen_ids", [])
        new_ids = result.details.get("_fresh_ids", [])
        return {
            "condition_met": result.condition_met,
            "seen_ids": (new_ids + list(existing))[:MAX_SEEN_IDS],
            "problem_ids": result.details.get("_problem_ids", []),
        }
