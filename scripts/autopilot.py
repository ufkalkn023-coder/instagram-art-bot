#!/usr/bin/env python3
"""Artfolio autopilot CLI (production Mac, launchd; owner decision 2026-12-11).

  run            keep approved stock: produce, gate, approve or reject (needs --apply)
  status         show stock, brake and the last runs
  simulate       7-day dry run with in-memory queue/Studio (no network, no R2, no model)
  release-brake  lift the safety brake after the cause is fixed (needs --apply)

``run`` uses the real Studio with R2 queue sync (``--r2``), so approved packages reach the
private queue through the Keychain credentials, as in manual Studio approval. Without
--apply it only reports what it would do. The model is used only when
ARTFOLIO_GEMINI_ENABLED=true (existing budget guard).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autopilot import (  # noqa: E402
    DEFAULT_CURATED_DIR,
    DEFAULT_STATE_DIR,
    PRODUCTION_KEY,
    Autopilot,
    AutopilotConfig,
    CoverageMissing,
    LocalStateStore,
    R2StateStore,
    brake_status,
    iso,
    load_curated_specs,
    model_enabled,
    record_production_run,
    release_brake,
    with_house_credits,
)
from src.contain_policy import CONTAIN_ONLY_ENV  # noqa: E402
from src.cover_experiment import enabled as cover_experiment_enabled  # noqa: E402
from src.curatorial_topics import load_topic_pool  # noqa: E402
from src.library_coverage import apply_coverage_overlay  # noqa: E402
from src.series_catalog import load_metadata  # noqa: E402
from src.work_first import embedded_topics  # noqa: E402


# Studio refusals that mean "the publish_ready library cannot fill this topic".
COVERAGE_STATUSES = frozenset({"insufficient_relevant_artworks", "library_insufficient"})


class StudioAdapter:
    """Maps the autopilot's StudioPort onto CarouselStudioService."""

    def __init__(self, service: Any):
        self.service = service

    def generate(self, topic, *, pinned_ids, use_model: bool) -> str:
        from src.studio.common import StudioError

        try:
            packages = self.service.generate_drafts(
                count=1, use_gemini=use_model, topic_id=str(topic["topic_id"]),
                pinned_ids=list(pinned_ids) if pinned_ids else None)
        except StudioError as error:
            if (error.payload or {}).get("status") in COVERAGE_STATUSES:
                raise CoverageMissing(error.message) from error
            raise
        return str(packages[0]["id"])

    def apply_curated_copy(self, package_id: str, spec) -> None:
        manifest = self.service.load_manifest(package_id)
        copy_spec = spec["copy"]
        caption = with_house_credits(copy_spec["caption"], manifest.get("cover_artwork") or {},
                                     manifest.get("artworks") or [])
        self.service.regenerate_package(package_id, {
            "mode": "edit_copy", "revision": manifest.get("revision", 1),
            "headline": copy_spec["headline"], "caption": caption})

    def cover_experiment(self, package_id: str, spec, *, recent_designs) -> dict:
        return self.service.apply_cover_experiment(package_id, dict(spec), recent_designs=list(recent_designs))

    def recheck(self, package_id: str) -> None:
        self.service.recheck_package(package_id)

    def manifest(self, package_id: str) -> dict:
        return self.service.load_manifest(package_id)

    def approve(self, package_id: str) -> None:
        self.service.approve_package(package_id, origin="autopilot")

    def reject(self, package_id: str, note: str) -> None:
        self.service.reject_package(package_id, note=note[:500], replace=False, origin="autopilot")

    def annotate(self, package_id: str, record) -> None:
        self.service.annotate_autopilot(package_id, dict(record))


COVERAGE_OVERLAY = ROOT / "data" / "autopilot" / "state" / "library_coverage.json"


def load_rotation_pool(overlay_path: Path = COVERAGE_OVERLAY) -> list[dict]:
    """The topic pool with the nightly library job's newer coverage measurements merged in."""
    from scripts.refresh_library_coverage import load_overlay

    return apply_coverage_overlay(load_topic_pool(), load_overlay(overlay_path))


def _r2_queue():
    """Private queue bucket, credentials from the Keychain collector profile (as Studio --r2)."""
    from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials
    from src.r2_feed_queue import R2PreparedFeedQueue

    present = load_keychain_credentials(COLLECTOR_PROFILE)
    missing = [name for name, ok in present.items() if not ok and name.startswith("CLOUDFLARE_")]
    if missing:
        raise SystemExit("Keychain credentials missing: " + ", ".join(missing))
    return R2PreparedFeedQueue(ROOT / "data" / "feed_queue" / ".r2-sync")


def _history(queue=None) -> list[dict]:
    """Published rows for the 90-day rule (durable publication state).

    A read failure propagates: an empty history would silently disable the repeat rule.
    """
    del queue
    from src import history_tracker

    history, _ = history_tracker.load_history_with_etag()
    return list(history.get("publications", []))


def _protected_ids():
    """Works the publisher refuses (ever published, or an embargoed source): its own block list."""
    from src import history_tracker

    return history_tracker.get_posted_ids()


def _diversity_profile():
    """Museum and art type of a work, from the library DB (publish-side diversity limits)."""
    from scripts.build_artwork_library import DEFAULT_DB_PATH
    from src.publish_diversity import library_profile

    return library_profile(DEFAULT_DB_PATH)


def _queue_sync(queue, service, queue_dir: Path):
    """Callback for the run start: bring the local queue in step with R2 (src/feed_queue_sync.py)."""
    from src.feed_queue import PreparedFeedQueue
    from src.feed_queue_sync import reconcile_local_queue, settle_open_outcomes
    from src.studio.common import StudioError

    def studio_status(package_id: str) -> str | None:
        try:
            return str(service.load_manifest(package_id).get("status"))
        except StudioError:  # the package no longer exists
            return None
        except ValueError:  # damaged manifest: never a reason to drop a queue entry
            return "unreadable"

    def sync() -> dict:
        settled = settle_open_outcomes(queue)  # first, so the mirror below already copies the result
        result = reconcile_local_queue(PreparedFeedQueue(queue_dir), queue, studio_status=studio_status)
        return {**settled, **result}  # a sync error outranks a settle error

    return sync


def _build_pilot(args, *, store, studio, stock, history, sync_queue=None, protected=None) -> Autopilot:
    from src.cover_lab.design_system import CoverDesignSystem
    from src.research_briefs import brief_text_for_gate

    metadata = load_metadata()
    config = AutopilotConfig(min_stock_days=args.min_stock_days, target_stock_days=args.target_stock_days,
                             max_packages_per_run=args.max_packages, rotation=tuple(metadata["rotation"]),
                             # No model: curated specs only (Claude spec writer), never a template caption.
                             curated_only=not model_enabled(),
                             cover_experiment=cover_experiment_enabled(),
                             lane_topics={lane: tuple(ids) for lane, ids in
                                          (metadata.get("lane_topics") or {}).items()})
    curated = load_curated_specs(args.curated_dir)
    # Work-first specs carry their own topic (backlog #298); the pool has none of them.
    pool = [*load_rotation_pool(), *embedded_topics(curated)]
    return Autopilot(config, studio=studio, stock=stock, history=history, pool=pool, store=store,
                     state_dir=args.state_dir, curated=curated,
                     safe_composition_ids=CoverDesignSystem.load().contain_safe_composition_ids(),
                     brief_text=brief_text_for_gate, use_model=model_enabled(),
                     profile=_diversity_profile(), learning=_learning_planner(pool, state_dir=args.state_dir),
                     sync_queue=sync_queue, protected=protected)


def _learning_planner(pool, environ=None, *, load_model=None, state_dir=None):
    """Learning selection planner, or None (flag off, the default, or the archive unreadable).

    Off: nothing is read and the autopilot keeps today's order. A failed archive read keeps
    today's order too and is reported on stderr; it never stops production.
    """
    from src.autopilot import utc_now
    from src.learning_selection import learning_selection_enabled, library_works, load_archive_model, spec_planner

    if not learning_selection_enabled(environ):
        return None
    model, status = (load_model or load_archive_model)(utc_now())
    if model is None:
        print(f"learning selection skipped: {status}", file=sys.stderr)
        return None
    from scripts.build_artwork_library import DEFAULT_DB_PATH

    from src.autopilot import DEFAULT_STATE_DIR
    from src.learning_selection import active_slots, load_log

    planner = spec_planner(model, topics_by_id={str(t.get("topic_id")): t for t in pool},
                           works=library_works(DEFAULT_DB_PATH), context="autopilot")
    # The autopilot logs to its state dir; continue the slot count so 25% holds across runs.
    planner.slot = active_slots(load_log(Path(state_dir or DEFAULT_STATE_DIR) / "learning_selection.jsonl"),
                                "autopilot")
    return planner


def enable_model_from_keychain(environ=None, *, reader=None) -> str:
    """Model key from the Keychain ``autopilot`` profile into this process only.

    Returns ``enabled``, ``disabled`` (ARTFOLIO_GEMINI_ENABLED is not true) or
    ``key_missing`` (enabled but no key: the run continues without the model and the
    report shows the resulting ``awaiting_model`` gate failures).
    """
    from src.local_credentials import AUTOPILOT_PROFILE, load_keychain_credentials

    environ = os.environ if environ is None else environ
    if not model_enabled(environ):
        return "disabled"
    kwargs = {"reader": reader} if reader is not None else {}
    present = load_keychain_credentials(AUTOPILOT_PROFILE, environ, **kwargs)
    if not present.get("GOOGLE_GEMINI_API_KEY"):
        environ["ARTFOLIO_GEMINI_ENABLED"] = "false"
        return "key_missing"
    return "enabled"


# Heavy jobs take turns (src/heavy_job_lock.py): the 07:15 run may wait for a long nightly job.
AUTOPILOT_LOCK_WAIT_SECONDS = 4 * 3600


def _record_unfinished_run(action: str, started: datetime, detail: str) -> None:
    """Leave a short record of a run that never reached its summary; the daily report names it."""
    try:
        record_production_run(R2StateStore(_r2_queue()),
                              {"started_at": iso(started), "action": action, "attempts": 0, "gate_failures": 0,
                               "approved": [], "notes": [detail]}, now=datetime.now(timezone.utc))
    except (Exception, SystemExit) as error:  # R2 or the Keychain is the cause: the log has the rest
        print(f"unfinished run not recorded: {type(error).__name__}", file=sys.stderr)


def cmd_run(args) -> int:
    if not args.apply:
        return _cmd_run(args)
    from src.heavy_job_lock import HeavyJobBusy, heavy_job

    started = datetime.now(timezone.utc)
    try:
        with heavy_job("autopilot", wait_seconds=AUTOPILOT_LOCK_WAIT_SECONDS,
                       log=lambda line: print(line, file=sys.stderr)):
            return _cmd_run(args)
    except HeavyJobBusy as busy:  # not a failure: the next scheduled run tries again
        _record_unfinished_run("busy", started, str(busy)[:200])
        print(json.dumps({"action": "busy", "detail": str(busy)}, indent=2))
        return 0
    except Exception as error:
        # The type only: the report goes to a GitHub issue and messages can carry request data.
        _record_unfinished_run("crashed", started, type(error).__name__)
        raise


def _cmd_run(args) -> int:
    os.environ[CONTAIN_ONLY_ENV] = "1"
    model_state = enable_model_from_keychain()
    if model_state == "key_missing":
        print("ARTFOLIO_GEMINI_ENABLED=true but the Keychain has no autopilot GOOGLE_GEMINI_API_KEY; "
              "running without the model", file=sys.stderr)
    queue = _r2_queue()
    store = R2StateStore(queue)
    stock = queue.stock_status(min_stock_days=args.min_stock_days)
    if not args.apply:
        print(json.dumps({"dry_run": True, "stock": {k: stock.get(k) for k in ("stock_days", "ready_count", "reason")},
                          "brake": brake_status(store), "model": model_state}, indent=2))
        return 0
    import scripts.studio as studio_cli

    # --library-only: works only from the publish_ready library, never the research tier.
    studio_args = studio_cli.parse_args(["--r2", "--no-review-memory", "--library-only",
                                         *(["--offline"] if args.offline else [])])
    service = studio_cli.build_studio_service(studio_args)
    pilot = _build_pilot(args, store=store, studio=StudioAdapter(service),
                         stock=lambda: queue.stock_status(min_stock_days=args.min_stock_days),
                         history=_history, sync_queue=_queue_sync(queue, service, studio_args.queue_dir),
                         protected=_protected_ids)
    summary = {**pilot.run(), "model": model_state}
    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)
    return 3 if summary["action"] == "braked" else 0


def cmd_status(args) -> int:
    store = LocalStateStore(args.state_dir / "r2") if args.local else R2StateStore(_r2_queue())
    production, _ = store.read(PRODUCTION_KEY)
    print(json.dumps({"brake": brake_status(store), "last_run_at": (production or {}).get("last_run_at"),
                      "last_runs": (production or {}).get("runs", [])[-3:]}, indent=2, ensure_ascii=False))
    return 0


def cmd_release(args) -> int:
    if not args.reason.strip():
        print("--reason is required", file=sys.stderr)
        return 2
    store = LocalStateStore(args.state_dir / "r2") if args.local else R2StateStore(_r2_queue())
    if not args.apply:
        print(json.dumps({"dry_run": True, "brake": brake_status(store)}, indent=2))
        return 0
    print(json.dumps(release_brake(store, reason=args.reason, now=datetime.now(timezone.utc)), indent=2))
    return 0


def cmd_simulate(args) -> int:
    from src.autopilot_simulation import initial_queue_from_snapshot, simulate

    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc) if args.start else datetime.now(timezone.utc)
    initial = [] if args.empty_queue else initial_queue_from_snapshot(args.queue_snapshot)
    with tempfile.TemporaryDirectory() as workdir:
        result = simulate(days=args.days, start=start, initial=initial, pool=load_rotation_pool(),
                          # Tracked specs only: the simulation's fault plan assumes them, and
                          # curated/auto is local data that differs per machine.
                          curated=load_curated_specs(args.curated_dir, include_auto=False),
                          rotation=load_metadata()["rotation"], workdir=Path(workdir))
    for day in result["timeline"]:
        print(f"{day['date']}  autopilot={day['autopilot']:<14} stock {day['stock_days_before']}->{day['stock_days_after']}"
              f"  approved={day['approved']}  gate_failures={day['gate_failures']} {day['failure_reasons']}"
              f"  published={day['published']!r}")
    print(f"\npublished on {result['published_days']}/{result['days']} days; approved {result['approved']}, "
          f"rejected {result['rejected']} (deliberate faults {result['faults']}); "
          f"rejected packages never queued: {result['rejected_ids_never_queued']}; "
          f"only fault packages rejected: {result['rejected_only_faults']}\n")
    print(result["timeline"][-1]["report"])
    passed = (result["published_days"] == result["days"] and result["rejected_ids_never_queued"]
              and result["rejected_only_faults"])
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    parser.add_argument("--curated-dir", type=Path, default=DEFAULT_CURATED_DIR)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--apply", action="store_true")
    run.add_argument("--offline", action="store_true")
    for command in (run, sub.add_parser("simulate")):
        command.add_argument("--min-stock-days", type=int, default=7)
        command.add_argument("--target-stock-days", type=int, default=10)
        command.add_argument("--max-packages", type=int, default=4)
    simulate_cmd = sub.choices["simulate"]
    simulate_cmd.add_argument("--days", type=int, default=7)
    simulate_cmd.add_argument("--start", default="")
    simulate_cmd.add_argument("--queue-snapshot", type=Path, default=ROOT / "data" / "feed_queue" / "queue.json")
    simulate_cmd.add_argument("--empty-queue", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("--local", action="store_true")
    release = sub.add_parser("release-brake")
    release.add_argument("--apply", action="store_true")
    release.add_argument("--reason", default="")
    release.add_argument("--local", action="store_true")
    args = parser.parse_args(argv)
    return {"run": cmd_run, "status": cmd_status, "simulate": cmd_simulate, "release-brake": cmd_release}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
