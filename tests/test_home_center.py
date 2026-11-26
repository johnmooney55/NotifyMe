"""Tests for the HomeCenter health checker.

Weighted towards dedup: the checker runs every five minutes, so anything that
re-mails a continuing outage would flood the inbox within the hour.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests

from notifyme.checkers.home_center import HomeCenterChecker
from notifyme.models import Monitor, MonitorType
from notifyme.notifier import EmailNotifier


def ago(minutes: float) -> str:
    """ISO-8601 'Z' timestamp, no fractional seconds, as Swift .iso8601 emits."""
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return t.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


SYNC_OK = ago(5)


def provider(authorized=True, last_sync=SYNC_OK, error=None):
    return {
        "provider": "google",
        "authorized": authorized,
        "lastSyncAt": last_sync,
        "lastEventAt": None,
        "lastError": error,
        "lastErrorAt": None,
        "deviceCount": 2,
    }


def health(*providers, status="ok"):
    return {
        "status": status,
        "schemaVersion": 5,
        "providers": list(providers) or [provider()],
    }


def device(
    id_="google:cam1",
    name="Garage Camera",
    kind="camera",
    online=True,
    battery=False,
    thumbnail_at=None,
    updated_at="2026-11-26T18:00:00Z",
):
    return {
        "id": id_,
        "homeID": "google:h1",
        "roomName": "Garage",
        "name": name,
        "kind": kind,
        "capabilities": ["liveStreamWebRTC"],
        "state": {"online": online, "thermostat": None},
        "updatedAt": updated_at,
        "thumbnailAt": thumbnail_at,
        "batteryPowered": battery,
    }


def fresh_cam(**kw):
    kw.setdefault("thumbnail_at", ago(10))
    return device(**kw)


def monitor(config=None, last_state=None):
    return Monitor(
        name="HomeCenter",
        type=MonitorType.HOME_CENTER,
        url="http://127.0.0.1:8083",
        config=config or {},
        last_state=last_state or {},
    )


@pytest.fixture
def checker():
    c = HomeCenterChecker()
    c.token = "test-token"
    return c


def respond(health_body, devices):
    """Patch requests.get to serve /health and /v1/devices."""

    def fake_get(url, headers=None, timeout=None):
        r = MagicMock()
        r.raise_for_status.return_value = None
        if url.endswith("/health"):
            r.json.return_value = health_body
        elif url.endswith("/v1/devices"):
            assert headers == {"Authorization": "Bearer test-token"}
            r.json.return_value = devices
        else:  # pragma: no cover
            raise AssertionError(url)
        return r

    return patch("notifyme.checkers.home_center.requests.get", side_effect=fake_get)


def run(checker, m, health_body, devices):
    """One scheduler cycle: check, decide, store. Returns (result, notified)."""
    with respond(health_body, devices):
        result = checker.check(m)
    notified = checker.should_notify(m, result)
    m.last_state = checker.get_state_for_storage(result, m)
    return result, notified


class TestProblems:
    def test_healthy_is_silent(self, checker):
        m = monitor()
        result, notified = run(checker, m, health(), [fresh_cam()])
        assert not result.condition_met
        assert not notified

    def test_auth_lost(self, checker):
        last = "2026-11-26T19:00:00Z"
        m = monitor()
        result, notified = run(checker, m, health(provider(authorized=False, last_sync=last)), [])
        assert notified and result.condition_met
        assert result.details["_fresh_ids"] == [f"auth:google:{last}"]
        assert "Google access lost" in result.explanation

    def test_auth_lost_does_not_also_report_sync_stalled(self, checker):
        old = ago(600)
        result, _ = run(checker, monitor(), health(provider(authorized=False, last_sync=old)), [])
        assert result.details["_fresh_ids"] == [f"auth:google:{old}"]

    def test_sync_stalled(self, checker):
        old = ago(90)
        result, notified = run(checker, monitor(), health(provider(last_sync=old, error="503")), [])
        assert notified
        assert result.details["_fresh_ids"] == [f"sync:google:{old}"]
        assert "sync stalled" in result.explanation
        assert "503" in result.explanation

    def test_sync_threshold_is_configurable(self, checker):
        m = monitor(config={"sync_stale_minutes": 120})
        _, notified = run(checker, m, health(provider(last_sync=ago(90))), [])
        assert not notified

    def test_wired_camera_still_stale(self, checker):
        thumb = ago(180)
        result, notified = run(checker, monitor(), health(), [device(thumbnail_at=thumb)])
        assert notified
        assert result.details["_fresh_ids"] == [f"still:google:cam1:{thumb}"]
        assert "Garage Camera: no new picture for 3 h — camera may be offline" in result.explanation
        assert "google:cam1" not in result.explanation

    def test_wired_camera_never_had_a_picture(self, checker):
        result, notified = run(checker, monitor(), health(), [device(kind="doorbell", thumbnail_at=None)])
        assert notified
        assert result.details["_fresh_ids"] == ["still:google:cam1:never"]

    def test_battery_and_unknown_power_cameras_ignored(self, checker):
        devices = [
            device(id_="google:b1", battery=True, thumbnail_at=ago(1000)),
            device(id_="google:b2", battery=None, thumbnail_at=None),
        ]
        result, notified = run(checker, monitor(), health(), devices)
        assert not notified
        assert not result.condition_met

    def test_device_offline(self, checker):
        t = device(id_="google:t1", name="Hallway Thermostat", kind="thermostat",
                   online=False, battery=None, updated_at="2026-11-26T17:00:00Z")
        result, notified = run(checker, monitor(), health(), [t])
        assert notified
        assert result.details["_fresh_ids"] == ["offline:google:t1:2026-11-26T17:00:00Z"]
        assert "Hallway Thermostat: offline" in result.explanation

    def test_online_none_is_not_offline(self, checker):
        t = device(id_="google:t1", kind="thermostat", online=None, battery=None)
        _, notified = run(checker, monitor(), health(), [t])
        assert not notified

    def test_offline_camera_reported_once_not_twice(self, checker):
        cam = device(online=False, thumbnail_at=ago(600))
        result, _ = run(checker, monitor(), health(), [cam])
        assert [i.split(":")[0] for i in result.details["_fresh_ids"]] == ["offline"]


class TestDedup:
    def test_continuing_outage_alerts_once(self, checker):
        thumb = ago(180)
        m = monitor()
        _, first = run(checker, m, health(), [device(thumbnail_at=thumb)])
        _, second = run(checker, m, health(), [device(thumbnail_at=thumb)])
        assert first and not second

    def test_new_outage_with_moved_anchor_re_alerts(self, checker):
        m = monitor()
        _, first = run(checker, m, health(), [device(thumbnail_at=ago(300))])
        # The camera came back, took pictures, then died again later.
        result, second = run(checker, m, health(), [device(thumbnail_at=ago(150))])
        assert first and second
        assert result.details["_new"] == 1

    def test_new_problem_alongside_ongoing_one(self, checker):
        thumb = ago(180)
        m = monitor()
        run(checker, m, health(), [device(thumbnail_at=thumb)])
        t = device(id_="google:t1", name="Hallway Thermostat", kind="thermostat",
                   online=False, battery=None)
        result, notified = run(checker, m, health(), [device(thumbnail_at=thumb), t])
        assert notified
        assert result.details["_new"] == 1
        assert "Still ongoing" in result.explanation
        assert "Garage Camera" in result.explanation

    def test_seen_ids_bounded(self, checker):
        m = monitor(last_state={"seen_ids": [f"x:{i}" for i in range(600)]})
        run(checker, m, health(), [device(thumbnail_at=None)])
        assert len(m.last_state["seen_ids"]) == 500
        assert m.last_state["seen_ids"][0] == "still:google:cam1:never"


class TestAllClear:
    def test_all_clear_fires_once_then_silence(self, checker):
        m = monitor()
        _, alerted = run(checker, m, health(), [device(thumbnail_at=None)])
        assert alerted

        result, cleared = run(checker, m, health(), [fresh_cam()])
        assert cleared
        assert not result.condition_met
        assert result.details["status"] == "all clear"
        assert "All clear" in result.explanation

        _, again = run(checker, m, health(), [fresh_cam()])
        assert not again

    def test_partial_recovery_is_not_all_clear(self, checker):
        m = monitor()
        t = device(id_="google:t1", kind="thermostat", online=False, battery=None)
        run(checker, m, health(), [device(thumbnail_at=None), t])
        _, notified = run(checker, m, health(), [fresh_cam(), t])
        assert not notified

    def test_all_clear_email_renders(self, checker):
        m = monitor()
        run(checker, m, health(), [device(thumbnail_at=None)])
        with respond(health(), [fresh_cam()]):
            result = checker.check(m)
        body = EmailNotifier(smtp_user="u", notify_email="e")._format_text_body(m, result)
        assert "All clear" in body
        assert "_problem_ids" not in body and "_fresh_ids" not in body
        assert "status: all clear" in body


class TestFailures:
    def test_missing_token_raises(self):
        c = HomeCenterChecker()
        c.token = None
        with patch("notifyme.checkers.home_center.requests.get") as get:
            with pytest.raises(RuntimeError, match="HOME_CENTER_TOKEN"):
                c.check(monitor())
            get.assert_not_called()

    def test_token_read_from_env(self, monkeypatch):
        monkeypatch.setenv("HOME_CENTER_TOKEN", "abc")
        assert HomeCenterChecker().token == "abc"

    def test_hub_unreachable_raises(self, checker):
        with patch(
            "notifyme.checkers.home_center.requests.get",
            side_effect=requests.ConnectionError("refused"),
        ):
            with pytest.raises(requests.ConnectionError):
                checker.check(monitor())

    def test_hub_non_2xx_raises(self, checker):
        r = MagicMock()
        r.raise_for_status.side_effect = requests.HTTPError("502 Bad Gateway")
        with patch("notifyme.checkers.home_center.requests.get", return_value=r):
            with pytest.raises(requests.HTTPError):
                checker.check(monitor())

    def test_monitor_url_overrides_default(self, checker):
        m = monitor()
        m.url = "http://10.0.0.5:9000/"
        with respond(health(), []) as get:
            checker.check(m)
        assert get.call_args_list[0].args[0] == "http://10.0.0.5:9000/health"


def test_registered():
    from notifyme.scheduler import CHECKER_MAP
    assert CHECKER_MAP[MonitorType.HOME_CENTER] is HomeCenterChecker
    assert MonitorType("home_center") is MonitorType.HOME_CENTER
