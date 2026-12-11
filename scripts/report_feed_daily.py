#!/usr/bin/env python3
"""Daily Feed report (GitHub Actions, after the publication window) and publication brake.

Reads the schedule, publication history, queue stock and the autopilot state from R2,
writes Markdown for the "Daily Feed report" issue comment, and applies the publication
half of the safety brake: two report days in a row without a publication engage the
autopilot brake and pause the Feed schedule (an operator pause: auto re-arm never lifts it).

Without --apply-brake the brake is only reported (used by --sample and local checks).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autopilot import BRAKE_KEY, LIBRARY_KEY, PRODUCTION_KEY, STATE_PREFIX, R2StateStore, engage_brake  # noqa: E402
from src.feed_daily_report import (  # noqa: E402
    build_daily_report,
    publication_brake_needed,
    publications_since,
    render_daily_markdown,
    update_publication_streak,
)

STREAK_KEY = f"{STATE_PREFIX}/publication_streak.json"
PUBLISHING_STATES = {"READY", "WAITING_WINDOW"}
BRAKE_PAUSE_REASON = "AUTOPILOT_BRAKE_NO_PUBLICATION_2_DAYS"


def sample_inputs(now: datetime) -> dict:
    return {
        "history": [{"id": "pub-sample", "posted_at": (now - timedelta(hours=5)).isoformat(),
                     "carousel_theme": "A song that left Rome",
                     "permalink": "https://www.instagram.com/p/EXAMPLE/"}],
        "stock": {"stock_days": 9, "ready_count": 9},
        "production": {"last_run_at": (now - timedelta(hours=17)).isoformat(), "runs": [{
            "started_at": (now - timedelta(hours=17)).isoformat(), "attempts": 5, "gate_failures": 1,
            "failure_reasons": {"text": 1}, "approved": [{"title": "Ultramarine: A Blue Dearer than Gold"}] * 4}]},
        "brake": {"engaged": False},
        "schedule": {"status": "WAITING_WINDOW"},
        "library": {"finished_at": (now - timedelta(hours=20)).isoformat(),
                    "promote": {"checked": 11800, "promoted": 2350},
                    "library": {"publish_ready": 7650, "remaining": 24900},
                    "topics_now_ready": ["goya-disasters-of-war"]},
    }


def r2_inputs(expected_sha: str | None, now: datetime) -> tuple[dict, object, object]:
    from src import publication_state
    from src.feed_schedule import FeedScheduleManager
    from src.r2_feed_queue import R2PreparedFeedQueue

    manager = FeedScheduleManager()
    schedule = manager.status(expected_sha=expected_sha, now=now)
    safety = manager.store.load_safety()[0]
    history = publication_state.history_view(safety).get("publications", [])
    queue = R2PreparedFeedQueue(Path(tempfile.mkdtemp(prefix="artfolio-daily-")))
    store = R2StateStore(queue)
    return {
        "history": history,
        "stock": queue.stock_status(now=now, min_stock_days=7),
        "production": store.read(PRODUCTION_KEY)[0],
        "brake": store.read(BRAKE_KEY)[0],
        "library": store.read(LIBRARY_KEY)[0],
        "schedule": schedule,
    }, store, manager


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--r2", action="store_true")
    parser.add_argument("--sample", action="store_true", help="Render a sample report from fixed inputs")
    parser.add_argument("--expected-sha")
    parser.add_argument("--apply-brake", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    errors: list[str] = []
    store = manager = None
    if args.sample:
        inputs = sample_inputs(now)
    elif args.r2:
        try:
            inputs, store, manager = r2_inputs(args.expected_sha, now)
        except Exception as error:  # the report must still arrive and name the failure
            inputs = {"history": [], "stock": {}, "production": None, "brake": None, "schedule": {"status": "UNKNOWN"},
                      "library": None}
            errors.append(f"Durum okunamadı ({type(error).__name__}); Actions kaydına bakın.")
    else:
        parser.error("choose --r2 or --sample")
    published = bool(publications_since(inputs["history"], now - timedelta(hours=24)))
    if store is not None and not errors:
        streak_doc, etag = store.read(STREAK_KEY)
        streak = update_publication_streak(streak_doc, published_today=published, today=now.date().isoformat())
        if streak != streak_doc:
            store.write(STREAK_KEY, streak, etag)
        if publication_brake_needed(streak) and not (inputs["brake"] or {}).get("engaged"):
            if args.apply_brake:
                inputs["brake"] = engage_brake(
                    store, reason="NO_PUBLICATION_2_DAYS",
                    detail=f"{streak['days_without_publication']} report days without a publication",
                    by="daily_report", now=now)
                schedule = inputs["schedule"]
                if schedule.get("status") in PUBLISHING_STATES and schedule.get("generation") is not None:
                    manager.pause(expected_generation=schedule["generation"], reason=BRAKE_PAUSE_REASON, now=now)
                    inputs["schedule"] = {**schedule, "status": "PAUSED"}
            else:
                errors.append("Fren koşulu oluştu (2 gün yayın yok) ama --apply-brake verilmedi.")
    report = build_daily_report(now=now, errors=errors, **inputs)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_daily_markdown(report), encoding="utf-8")
    args.output.with_suffix(".json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str),
                                                encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
