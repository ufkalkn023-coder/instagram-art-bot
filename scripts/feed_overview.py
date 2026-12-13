#!/usr/bin/env python3
"""Write a read-only Feed overview JSON for the Studio desktop app.

Reads the R2 queue, durable publication history, schedule, autopilot state and
Instagram Insights snapshots (credentials from the Keychain collector profile)
plus the local Studio packages. Writes nothing to R2 and calls no Meta API.

    .venv/bin/python scripts/feed_overview.py            # writes data/autopilot/state/feed_overview.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUTPUT = ROOT / "data" / "autopilot" / "state" / "feed_overview.json"


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def collect(now: datetime) -> dict:
    from src import publication_state
    from src.autopilot import BRAKE_KEY, PRODUCTION_KEY, R2StateStore
    from src.feed_overview import build_overview, local_queue_covers, studio_index
    from src.feed_schedule import FeedScheduleManager
    from src.insights_storage import InsightsStorage
    from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials
    from src.r2_feed_queue import R2PreparedFeedQueue

    present = load_keychain_credentials(COLLECTOR_PROFILE)
    missing = sorted(name for name, ok in present.items() if not ok and name.startswith("CLOUDFLARE_"))
    if missing:
        raise RuntimeError("Keychain credentials missing: " + ", ".join(missing))
    manager = FeedScheduleManager()
    schedule = manager.status(now=now)
    history = publication_state.history_view(manager.store.load_safety()[0]).get("publications", [])
    queue = R2PreparedFeedQueue(Path(tempfile.mkdtemp(prefix="artfolio-overview-")))
    store = R2StateStore(queue)
    try:
        snapshots = InsightsStorage().load_all_snapshots()
        insights_error = None
    except Exception as error:  # Insights are optional: the overview still shows queue and history
        snapshots, insights_error = [], type(error).__name__
    overview = build_overview(
        now=now,
        queue_packages=queue._load()["packages"],
        history=history,
        stock=queue.stock_status(now=now, min_stock_days=7),
        schedule=schedule,
        brake=store.read(BRAKE_KEY)[0],
        production=store.read(PRODUCTION_KEY)[0],
        snapshots=snapshots,
        studio=studio_index(ROOT / "data" / "studio" / "packages"),
        local_cover=local_queue_covers(ROOT / "data" / "feed_queue"),
    )
    overview["insights_error"] = insights_error
    return overview


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        overview = collect(now)
    except Exception as error:  # report the failure to the app without secrets
        _atomic_write(args.output, {"schema_version": 1, "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                    "error": f"{type(error).__name__}: {str(error)[:200]}"})
        print(f"feed overview failed: {type(error).__name__}", file=sys.stderr)
        return 1
    _atomic_write(args.output, overview)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
