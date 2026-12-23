#!/usr/bin/env python3
"""Hourly ticks from the production Mac (launchd ``com.artfolio.feed-tick``).

GitHub drops most scheduled runs (2026-12-11/12: two of about forty hourly Feed runs fired,
none in the publication window; the 05:00 UTC daily report ran 16 hours late or not at all),
so this job sends a ``repository_dispatch`` for each workflow whose hour has come:

- "feed-tick" every hour, whatever the approved cadence (one post a day since 2026-12-23).
  The Feed workflow treats it exactly like a schedule run: schedule flag, permit, cadence
  window, spacing and run identity are checked there, so a tick that is not due or has
  nothing ready publishes nothing. Hourly ticks also retry a window whose first run failed
  and catch a window whose spacing moved after a late post.
- "daily-report-tick" at 05:25 UTC. The report workflow skips the run when the day's report
  is already posted, and the brake counts one report per calendar day, so a cron run and a
  tick on the same day cannot double-count.

Uses the owner's ``gh`` login on this Mac; no token is read or stored here.

The Cloudflare Worker ``workers/feed-tick`` sends the same events at :35 when the Mac is off;
this Mac tick stays as a fallback (docs/AUTOPILOT.md, "Feed tick from Cloudflare").
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.feed_schedule import FEED_REPOSITORY  # noqa: E402

FEED_EVENT = "feed-tick"
REPORT_EVENT = "daily-report-tick"
# launchd fires at :25. Feed: every hour, since the six-hour windows cover the whole day.
# Report: its cron is 05:00 UTC; 05:25 lets a cron run that did fire post first.
TICK_HOURS_UTC = {FEED_EVENT: range(0, 24), REPORT_EVENT: range(5, 6)}
GH_FALLBACKS = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")


def due_events(now: datetime) -> list[str]:
    hour = now.astimezone(timezone.utc).hour
    return [event for event, hours in TICK_HOURS_UTC.items() if hour in hours]


def in_window(now: datetime) -> bool:
    return FEED_EVENT in due_events(now)


def gh_path() -> str | None:
    return shutil.which("gh") or next((p for p in GH_FALLBACKS if Path(p).exists()), None)


def send_tick(event_type: str = FEED_EVENT, run=subprocess.run, gh: str | None = None) -> dict:
    gh = gh or gh_path()
    if not gh:
        return {"sent": False, "error": "gh_not_found"}
    proc = run([gh, "api", "-X", "POST", f"repos/{FEED_REPOSITORY}/dispatches", "-f", f"event_type={event_type}"],
               capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        return {"sent": False, "error": (proc.stderr or proc.stdout or "").strip()[:300]}
    return {"sent": True}


def main(argv: list[str] | None = None, *, now: datetime | None = None, run=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Send even outside the hour (verification).")
    parser.add_argument("--event", choices=sorted(TICK_HOURS_UTC), default=FEED_EVENT,
                        help="Event to send with --force (default: feed-tick).")
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    events = [args.event] if args.force else due_events(now)
    if not events:
        print(json.dumps({"at": at, "sent": False, "skipped": "outside_window"}))
        return 0
    code = 0
    for event in events:
        record = {"at": at, "event_type": event, **send_tick(event, run=run)}
        print(json.dumps(record))
        code = code or (0 if record["sent"] else 1)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
