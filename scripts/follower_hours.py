#!/usr/bin/env python3
"""Show when the account's followers are online, from the archived ``online_followers`` metric.

Reads the archive the hourly Insights collector keeps in R2. ``--fetch`` asks Meta now (one
read-only GET) instead of waiting for the collector's daily fetch. Nothing is posted.

    .venv/bin/python scripts/follower_hours.py            # Istanbul time
    .venv/bin/python scripts/follower_hours.py --fetch --tz UTC
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import follower_activity  # noqa: E402
from src.insights_storage import InsightsStorage, InsightsStorageError  # noqa: E402
from src.instagram_insights import InstagramInsightsClient, InstagramInsightsError  # noqa: E402
from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fetch", action="store_true", help="Ask Meta now (one read-only request).")
    parser.add_argument("--tz", default=follower_activity.DEFAULT_TIMEZONE)
    parser.add_argument("--days", type=int, default=30, help="Average over the last N archived days.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    load_keychain_credentials(COLLECTOR_PROFILE)
    try:
        storage = InsightsStorage()
        if args.fetch:
            result = follower_activity.collect(storage, InstagramInsightsClient(), datetime.now(timezone.utc), force=True)
            print(f"fetch: {result['status']}, {result['days']} days archived, {result.get('new_days', 0)} new",
                  file=sys.stderr)
        archive, _ = storage.load_follower_activity()
    except (InsightsStorageError, InstagramInsightsError) as exc:
        print(f"follower activity unavailable: {exc}", file=sys.stderr)
        return 1
    profile = follower_activity.hour_profile(archive["days"], args.tz, args.days)
    if args.json:
        print(json.dumps({"timezone": args.tz, "fetched_at": archive.get("fetched_at"), "profile": profile,
                          "best_3": follower_activity.best_slots(profile, 3),
                          "best_4": follower_activity.best_slots(profile, 4)}, indent=1))
    else:
        print(follower_activity.format_profile(profile, args.tz))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
