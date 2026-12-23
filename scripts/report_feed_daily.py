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

from src.autopilot import (  # noqa: E402
    BACKUP_KEY,
    BRAKE_KEY,
    LIBRARY_KEY,
    PRODUCTION_KEY,
    SPEC_WRITER_KEY,
    STATE_PREFIX,
    R2StateStore,
    engage_brake,
)
from src.feed_daily_report import (  # noqa: E402
    build_daily_report,
    publication_brake_needed,
    publications_since,
    render_daily_markdown,
    update_publication_streak,
)

STREAK_KEY = f"{STATE_PREFIX}/publication_streak.json"
# Every state from which the schedule goes on to publish by itself, also after a failed attempt
# (WAITING_FAILURE_BACKOFF: an hour, or 24 hours in the one-hour windows).
PUBLISHING_STATES = frozenset({"READY", "WAITING_WINDOW", "WAITING_COOLDOWN", "WAITING_FAILURE_BACKOFF"})
BRAKE_PAUSE_REASON = "AUTOPILOT_BRAKE_NO_PUBLICATION_2_DAYS"
PUBLISH_WORKFLOW = "instagram_bot.yml"
PUBLISH_STEP = "Fetch artwork, process image, and post to Instagram"


WORKER_SOURCE = "cloudflare-worker"  # client_payload.source of workers/feed-tick ticks


def _actions_get(token: str | None, repository: str | None):
    """GET helper for the repository's Actions API, or None without a token or repository."""
    import os

    token = token if token is not None else os.environ.get("GITHUB_TOKEN", "")
    repository = repository or os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        return None
    import requests

    def get(path: str, params: dict | None = None) -> dict:
        resp = requests.get(f"https://api.github.com/repos/{repository}/{path}", params=params, timeout=15,
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                     "X-GitHub-Api-Version": "2022-11-28"}, allow_redirects=False)
        resp.raise_for_status()
        return resp.json()
    return get


def worker_ticks_since(since: datetime, *, get=None, token: str | None = None,
                       repository: str | None = None) -> int | None:
    """Feed runs started by the Cloudflare Worker tick since ``since`` (None: unreadable).

    The Worker names itself in client_payload.source, which instagram_bot.yml puts in the run
    title. Zero after a whole publication window means its ticks stopped reaching GitHub
    (expired or revoked token, Worker removed), while the Mac tick may still hide it.
    """
    default = _actions_get(token, repository)
    if default is None:  # no token or repository: no evidence
        return None
    get = get or default
    try:
        runs = get(f"actions/workflows/{PUBLISH_WORKFLOW}/runs",
                   {"event": "repository_dispatch", "created": f">={since.strftime('%Y-%m-%dT%H:%M:%SZ')}",
                    "per_page": 100})
        return sum(1 for run in runs.get("workflow_runs", [])
                   if run.get("display_title", "").endswith(f"via {WORKER_SOURCE}"))
    except Exception:
        return None


def publish_step_ran_since(since: datetime, *, get=None, token: str | None = None,
                           repository: str | None = None) -> bool | None:
    """Did the publish step of the Feed workflow run (not skipped) since ``since``?

    True/False from the Actions API; None when the evidence cannot be read (no token, API
    error, too many runs), so the caller keeps counting the day toward the brake.
    """
    default = _actions_get(token, repository)
    if default is None:  # no token or repository: no evidence
        return None
    get = get or default
    try:
        runs = get(f"actions/workflows/{PUBLISH_WORKFLOW}/runs",
                   {"created": f">={since.strftime('%Y-%m-%dT%H:%M:%SZ')}", "per_page": 100})
        if int(runs.get("total_count", 0)) > 100:
            return None
        for run in runs.get("workflow_runs", []):
            jobs = get(f"actions/runs/{run['id']}/jobs", {"per_page": 100})
            for job in jobs.get("jobs", []):
                for step in job.get("steps", []):
                    if step.get("name") == PUBLISH_STEP and step.get("conclusion") not in (None, "skipped"):
                        return True
        return False
    except Exception:  # evidence unreadable: count the day (brake stays effective)
        return None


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
        "spec_writer": {"runs": [{"finished_at": (now - timedelta(hours=21)).isoformat(), "state": "ok",
                                  "topics_planned": 8, "promoted": ["a-01", "b-01", "c-01", "d-01"],
                                  "review_rejected": [{"key": "e-01"}], "code_floor_rejected": []}]},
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
        "spec_writer": store.read(SPEC_WRITER_KEY)[0],
        "backup": store.read(BACKUP_KEY)[0],
        "schedule": schedule,
        "reach": _reach(now),
        **_audience(history, now, queue),
    }, store, manager


def pause_publishing(manager, *, now: datetime) -> str:
    """Pause the schedule if it would publish by itself; returns the status it is in afterwards.

    Reads the status without an expected SHA: SHA_MISMATCH hides the real state, and the auto
    re-arm would lift it at the next merge. An attempt that is still open (ATTEMPT_ACTIVE,
    BLOCKED) publishes nothing now, and the next report looks again.
    """
    schedule = manager.status(now=now)
    if schedule["status"] not in PUBLISHING_STATES:
        return schedule["status"]
    manager.pause(expected_generation=schedule["generation"], reason=BRAKE_PAUSE_REASON, now=now)
    return "PAUSED"


def _reach(now: datetime) -> dict:
    """Reels, Stories and the follower split (read-only); a failure is one line of the report."""
    try:
        from src.reach_report import reach_section

        return reach_section(now)
    except Exception as error:  # noqa: BLE001 - optional lines, never fail the report
        return {"lines": [f"- Reels ve Story ölçümleri okunamadı ({type(error).__name__})."], "problems": []}


def _audience(history: list, now: datetime, queue=None) -> dict:
    """Reach and saves of the last 7 days and the cadence experiment (read-only); unreadable
    Insights leave both lines out."""
    try:
        from src.audience_summary import (audience_summary, cadence_comparison, cover_arms_by_publication,
                                          cover_comparison)
        from src.insights_storage import InsightsStorage

        from src.follower_count import follower_summary

        storage = InsightsStorage()
        snapshots = storage.load_all_snapshots()
        followers = follower_summary(storage.load_follower_count()[0], now=now)
        packages = queue._read_manifest()[0].get("packages") or [] if queue is not None else []
        arms = cover_arms_by_publication(history, packages)
        return {"audience": audience_summary(history, snapshots, now=now),
                "cadence": cadence_comparison(history, snapshots, now=now),
                "cover": cover_comparison(history, snapshots, arms, now=now),
                "followers": followers}
    except Exception as error:  # noqa: BLE001 - optional lines, never fail the report
        print(f"Insights unavailable for the audience lines ({type(error).__name__})", file=sys.stderr)
        return {"audience": None, "cadence": None, "cover": None, "followers": None}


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
                      "library": None, "spec_writer": None, "backup": None, "audience": None,
                      "cadence": None, "cover": None, "followers": None, "reach": None}
            errors.append(f"Durum okunamadı ({type(error).__name__}); Actions kaydına bakın.")
    else:
        parser.error("choose --r2 or --sample")
    published = bool(publications_since(inputs["history"], now - timedelta(hours=24)))
    if store is not None and not errors:
        streak_doc, etag = store.read(STREAK_KEY)
        attempted = None if published else publish_step_ran_since(now - timedelta(hours=24))
        streak = update_publication_streak(streak_doc, published_today=published, today=now.date().isoformat(),
                                           attempted=attempted)
        if attempted is False:
            errors.append("Yayın adımı son 24 saatte hiç çalışmadı (GitHub zamanlanmış çalıştırmaları düşürdü); "
                          "bu gün frene sayılmadı.")
        if streak != streak_doc:
            store.write(STREAK_KEY, streak, etag)
        if publication_brake_needed(streak):
            if args.apply_brake:
                # Keeps an engaged brake as it is: after a gate failure it stops production only,
                # and a pause that failed or came too early yesterday is made up for here.
                inputs["brake"] = engage_brake(
                    store, reason="NO_PUBLICATION_2_DAYS",
                    detail=f"{streak['days_without_publication']} report days without a publication",
                    by="daily_report", now=now)
                try:
                    inputs["schedule"] = {**inputs["schedule"], "status": pause_publishing(manager, now=now)}
                except Exception as error:  # the report must still arrive and say it
                    errors.append(f"Fren devrede ama yayın duraklatılamadı ({type(error).__name__}); "
                                  "yarınki rapor yeniden dener.")
            elif not (inputs["brake"] or {}).get("engaged"):
                errors.append("Fren koşulu oluştu (2 gün yayın yok) ama --apply-brake verilmedi.")
    if args.r2:
        ticks = worker_ticks_since(now - timedelta(hours=24))
        if ticks == 0:
            errors.append("Cloudflare Worker'dan son 24 saatte hiç tick gelmedi; GitHub token'ının süresi dolmuş, "
                          "izni değişmiş ya da Worker durmuş olabilir (Cloudflare, Workers, artfolio-feed-tick, "
                          "Logs). Mac tick'i yedek olarak çalışıyor.")
        elif ticks is None:
            errors.append("Cloudflare Worker tick kaydı okunamadı (Actions API); Actions kaydına bakın.")
    report = build_daily_report(now=now, errors=errors, **inputs)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    text = render_daily_markdown(report)
    if args.r2:
        from src.story_highlights import daily_section

        text += daily_section(now)
    args.output.write_text(text, encoding="utf-8")
    args.output.with_suffix(".json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str),
                                                encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
