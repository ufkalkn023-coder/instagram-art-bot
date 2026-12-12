#!/usr/bin/env python3
"""Hourly Feed tick from the production Mac (launchd ``com.artfolio.feed-tick``).

GitHub drops most scheduled runs of the Feed workflow (2026-12-11/12: two of about forty
hourly runs fired, none in the publication window), so this job sends a
``repository_dispatch`` "feed-tick" during the daily_once window. The workflow treats it
exactly like a schedule run: schedule flag, permit, cadence window and run identity are
checked there, so a tick outside the window or with nothing ready publishes nothing.

Uses the owner's ``gh`` login on this Mac; no token is read or stored here.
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

EVENT_TYPE = "feed-tick"
# daily_once window is 17:17-23:17 UTC; launchd fires at :25, so 17:25 ... 22:25 UTC.
TICK_HOURS_UTC = range(17, 23)
GH_FALLBACKS = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")


def in_window(now: datetime) -> bool:
    return now.astimezone(timezone.utc).hour in TICK_HOURS_UTC


def gh_path() -> str | None:
    return shutil.which("gh") or next((p for p in GH_FALLBACKS if Path(p).exists()), None)


def send_tick(run=subprocess.run, gh: str | None = None) -> dict:
    gh = gh or gh_path()
    if not gh:
        return {"sent": False, "error": "gh_not_found"}
    proc = run([gh, "api", "-X", "POST", f"repos/{FEED_REPOSITORY}/dispatches", "-f", f"event_type={EVENT_TYPE}"],
               capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        return {"sent": False, "error": (proc.stderr or proc.stdout or "").strip()[:300]}
    return {"sent": True}


def main(argv: list[str] | None = None, *, now: datetime | None = None, run=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Send even outside the window (verification).")
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    record = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "event_type": EVENT_TYPE}
    if not args.force and not in_window(now):
        record["sent"] = False
        record["skipped"] = "outside_window"
        print(json.dumps(record))
        return 0
    record.update(send_tick(run=run))
    print(json.dumps(record))
    return 0 if record.get("sent") else 1


if __name__ == "__main__":
    raise SystemExit(main())
