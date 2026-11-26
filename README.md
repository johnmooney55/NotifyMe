# NotifyMe

An agentic monitoring and notification system that watches for changes and alerts you via email. Uses Claude AI to evaluate complex conditions like "is this product available for purchase?" or "did my team win?"

## Features

- **Agentic Monitors** - Use Claude to evaluate natural language conditions against web pages
- **News Monitors** - Track Google News/RSS feeds with optional AI filtering
- **Hybrid Monitors** - Combine news feeds with agentic filtering to reduce false positives
- **Finance Center Monitors** - Alert on expiring credits and card benefits from the Finance Center server
- **HomeCenter Monitor** - Alert when the HomeCenter hub loses Google access, stops syncing, or a camera/device goes offline
- **Smart Notifications** - Only notifies on state changes, not repeated checks
- **Background Scheduling** - Runs automatically via macOS launchd

## Installation

```bash
# Clone the repo
git clone https://github.com/johnmooney55/NotifyMe.git
cd NotifyMe

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -e .

# Optional: Install Playwright for JS-rendered pages
pip install playwright && playwright install chromium

# Optional: Install Browser-Use for AI-controlled browser (anti-bot evasion)
pip install 'notifyme[browser-agent]'

# Copy and configure environment
cp .env.example .env
# Edit .env with your API keys
```

### Environment Variables

```bash
# Required for agentic monitors
ANTHROPIC_API_KEY=sk-ant-...

# Required for email notifications
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your-email@gmail.com
SMTP_PASSWORD=your-gmail-app-password  # Create at https://myaccount.google.com/apppasswords
NOTIFY_EMAIL=your-email@gmail.com

# Required for credits monitor (Anthropic balance checking)
ANTHROPIC_CONSOLE_EMAIL=your-console-email@example.com
IMAP_HOST=imap.gmail.com
IMAP_USER=your-email@gmail.com
IMAP_PASSWORD=your-gmail-app-password  # Same as SMTP or separate app password

# Required for the finance_center monitor (expiring credits/benefits)
FINANCE_CENTER_TOKEN=  # FC_API_TOKEN from ~/finance-center/server/.env on the mini

# Required for the home_center monitor (HomeCenter hub health)
HOME_CENTER_TOKEN=  # the hub's API bearer token
```

## Quick Start

```bash
# Activate the environment
source .venv/bin/activate

# Add a news monitor (free, no API cost)
notifyme add \
  --name "Scale AI News" \
  --type news \
  --url "https://news.google.com/rss/search?q=%22Scale+AI%22"

# Add an agentic monitor (uses Claude API)
notifyme add \
  --name "Oregon Ducks WBB Win" \
  --type agentic \
  --url "https://www.espn.com/womens-college-basketball/team/schedule/_/id/2483" \
  --condition "Oregon won their most recent completed game" \
  --notify-on-each

# Check all monitors
notifyme check

# List monitors
notifyme list
```

## Monitor Types

### News Monitor (Free)
Tracks RSS/Google News feeds. Alerts on new articles.

```bash
notifyme add \
  --name "Company News" \
  --type news \
  --url "https://news.google.com/rss/search?q=%22Company+Name%22"
```

### News + Agentic Filter (Hybrid)
Finds articles via RSS, then uses Claude to filter for relevance. Best for reducing false positives.

```bash
notifyme add \
  --name "MacBook Air Announcement" \
  --type news \
  --url "https://news.google.com/rss/search?q=MacBook+Air+announced" \
  --filter "Apple has OFFICIALLY announced a NEW MacBook Air. Not rumors or speculation." \
  --first-match \  # Stop after first match (saves API costs)
  --max-age 7      # Only consider articles from last 7 days
```

### Agentic Monitor (Direct)
Fetches a webpage and uses Claude to evaluate a condition. Best for checking specific pages.

```bash
notifyme add \
  --name "Product Available" \
  --type agentic \
  --url "https://example.com/product" \
  --condition "Product is available for purchase with a buy button"
```

### Credits Monitor (Anthropic Balance)
Monitors your Anthropic Console credit balance and alerts when it falls below a threshold.

```bash
notifyme add \
  --name "Anthropic Credits" \
  --type credits \
  --threshold 5.00 \
  --interval 1440  # Check daily
```

**Requirements:**
- Set `ANTHROPIC_CONSOLE_EMAIL` in `.env` (your Anthropic console email)
- Set `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` in `.env` for email access
- Uses magic link authentication (retrieves login link from email automatically)
- Automatically archives magic link emails after use

### Finance Center Monitor (expiring credits & benefits)
Alerts when an airline credit, gift card, store credit or Amex benefit is about
to expire. Finance Center runs on the Mac mini and answers the question; this
sends the email.

```bash
notifyme add \
  --name "Finance Center credits" \
  --type finance_center \
  --interval 720  # twice a day
```

**Requirements:**
- Set `FINANCE_CENTER_TOKEN` in `.env` (it is `FC_API_TOKEN` from
  `~/finance-center/server/.env`)
- Finance Center's server must be running; the monitor defaults to
  `http://127.0.0.1:8081`, i.e. loopback on the mini

**Config options** (via the monitor's `config`):
- `critical_only` — only alert on items already critical
- `categories` — restrict to e.g. `["airline", "gift_card"]`

**Notification behaviour:** state is keyed on `{item id}:{status}`, so a credit
expiring in three weeks does not generate a daily email as the countdown ticks
down — but an item escalating from warning to critical does alert again.

### HomeCenter Monitor (hub health)
Health-only watch on the HomeCenter hub on the Mac mini: is Google still
linked, is it syncing, are the wired cameras still producing pictures, and is
anything reporting itself offline. No event/motion alerts.

```bash
notifyme add --type home_center --name "HomeCenter" --interval 5
```

**Requirements:**
- Set `HOME_CENTER_TOKEN` in `.env` (the hub's API bearer token)
- The hub must be running; the monitor defaults to `http://127.0.0.1:8083`
  (override with `--url`). It reads `GET /health` (no auth) and
  `GET /v1/devices` (Bearer token).

**Config options** (via the monitor's `config`):
- `sync_stale_minutes` — provider sync considered stalled (default 60)
- `still_stale_minutes` — wired camera picture considered stale (default 120)

**What it alerts on:**
- Google access lost (`authorized == false`)
- Sync stalled (`lastSyncAt` older than `sync_stale_minutes`; not raised while
  access is lost, which already explains it)
- Wired camera/doorbell (`batteryPowered == false`) with no new picture in
  `still_stale_minutes` — battery and unknown-power cameras are skipped, since
  they only take pictures on events
- Any device reporting `online == false`

**Notification behaviour:** each problem's id is anchored on a timestamp that
stops moving during the outage (`lastSyncAt`, `thumbnailAt`, `updatedAt`), so
an outage mails once however long it lasts, and a later outage mails again.
When every problem has cleared, one "all clear" mail is sent, then silence.
If the hub itself is unreachable, the standard check-failure and recovery
mails cover it.

### Options

| Flag | Description |
|------|-------------|
| `--interval N` | Check every N minutes (default: 1440 = daily) |
| `--threshold N` | For credits/price monitors: alert threshold |
| `--notify-on-each` | Notify on each new match, not just first time |
| `--filter "..."` | Agentic filter for news monitors |
| `--first-match` | Stop checking after first matching article |
| `--max-age N` | Ignore articles older than N days (prevents old articles on first run) |
| `--playwright` | Use headless browser for JS-rendered pages |
| `--browser-agent` | Use AI-controlled browser for anti-bot evasion (headed by default) |
| `--browser-task "..."` | Task for browser agent (e.g., "scroll to find the price") |
| `--headless` | Run browser-agent in headless mode |

## CLI Commands

```bash
notifyme add [options]      # Add a new monitor
notifyme list               # List all monitors
notifyme check              # Check all due monitors
notifyme check "Name"       # Check specific monitor
notifyme check --all        # Check all monitors (ignore schedule)
notifyme history            # View notification history
notifyme pause <id|name>    # Pause a monitor
notifyme resume <id|name>   # Resume a monitor
notifyme remove <id|name>   # Delete a monitor
notifyme test-email         # Test email configuration
notifyme install-scheduler  # Set up background checking
```

## Background Scheduling

Set up automatic checking with macOS launchd:

```bash
# Generate and install the scheduler (checks every 5 minutes)
notifyme install-scheduler --interval 5

# Enable it
launchctl load ~/Library/LaunchAgents/com.notifyme.checker.plist

# Disable it
launchctl unload ~/Library/LaunchAgents/com.notifyme.checker.plist

# View logs
tail -f ~/.notifyme/scheduler.log
```

## Cost Estimates

| Monitor Type | Cost per Check |
|--------------|----------------|
| News (no filter) | Free |
| News + filter (Haiku) | ~$0.0002 per article |
| Agentic (Sonnet) | ~$0.003 per check |
| Credits (balance check) | Free (no API calls) |

Example: 5 monitors checking daily ≈ $1-2/month

## Examples

### Sports Win Alerts
```bash
notifyme add \
  --name "Oregon Ducks WBB Win" \
  --type agentic \
  --url "https://www.espn.com/womens-college-basketball/team/schedule/_/id/2483" \
  --condition "Oregon won their most recent completed game" \
  --notify-on-each \
  --interval 30  # Check every 30 minutes on game days
```

### Product Availability
```bash
notifyme add \
  --name "PS5 Pro In Stock" \
  --type news \
  --url "https://news.google.com/rss/search?q=PS5+Pro+in+stock+OR+available" \
  --filter "PS5 Pro is actually IN STOCK and available to purchase NOW" \
  --first-match
```

### Company News (Filtered)
```bash
notifyme add \
  --name "Anthropic News" \
  --type news \
  --url "https://news.google.com/rss/search?q=Anthropic" \
  --filter "Article is specifically about Anthropic the AI company, not generic AI news"
```

### Anti-Bot Sites (Browser Agent)
For sites that block automated requests, use the AI-controlled browser:
```bash
notifyme add \
  --name "Product In Stock" \
  --type agentic \
  --url "https://example.com/product" \
  --condition "Product is available and can be added to cart" \
  --browser-agent \
  --browser-task "Scroll down to see the full product details"
```

### Anthropic Credits Balance
Monitor your Anthropic API credit balance:
```bash
notifyme add \
  --name "Anthropic Credits Low" \
  --type credits \
  --threshold 5.00 \
  --interval 1440  # Check daily
```

## Data Storage

- **Database**: `~/.notifyme/notifyme.db` (SQLite)
- **Logs**: `~/.notifyme/scheduler.log`
- **Config**: `.env` in project directory

## License

MIT
