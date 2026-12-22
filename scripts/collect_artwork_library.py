#!/usr/bin/env python3
"""Grow the artwork library incrementally from official museum sources.

Line 1 (collect) adds research records; line 2 (verify) checks images, enriches from
official records and Wikidata, and decides publish readiness. Existing rows are never
modified. See docs/LIBRARY_COLLECTION.md for the operating guide.

    .venv/bin/python scripts/collect_artwork_library.py status
    .venv/bin/python scripts/collect_artwork_library.py copy --to data/knowledge_engine_v1_4_1/staging/pilot.sqlite3
    .venv/bin/python scripts/collect_artwork_library.py collect --db <staging> --target 1000
    .venv/bin/python scripts/collect_artwork_library.py verify --db <staging> --limit 150
    .venv/bin/python scripts/collect_artwork_library.py integrity --baseline <prod> --db <staging>
    .venv/bin/python scripts/collect_artwork_library.py merge --staging <staging> --backup
    .venv/bin/python scripts/collect_artwork_library.py stop        # graceful stop of a running job
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_artwork_library import DEFAULT_DB_PATH  # noqa: E402
from src import library_collection as lc  # noqa: E402

CONTROL_DIR = DEFAULT_DB_PATH.parent
BACKUP_DIR = CONTROL_DIR / "backups"


class Job:
    """Lock file + stop file + SIGINT/SIGTERM: a running job stops between pages."""

    def __init__(self, control_dir: Path):
        self.stop_file = control_dir / lc.STOP_FILENAME
        self.lock_file = control_dir / lc.LOCK_FILENAME
        self.signalled = False

    def __enter__(self) -> "Job":
        if self.lock_file.exists():
            pid = self.lock_file.read_text().strip()
            if pid.isdigit() and _alive(int(pid)):
                raise SystemExit(f"another collection job is running (pid {pid}); use `stop` or wait")
        if self.stop_file.exists():
            raise SystemExit(f"stop requested ({self.stop_file}); run `resume` to clear it first")
        self.lock_file.write_text(str(os.getpid()))
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, self._on_signal)
        return self

    def _on_signal(self, *_: object) -> None:
        self.signalled = True
        print("stop signal received; finishing the current page", flush=True)

    def should_stop(self) -> bool:
        return self.signalled or self.stop_file.exists()

    def __exit__(self, *exc: object) -> None:
        self.lock_file.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _print(obj: object) -> None:
    print(json.dumps(obj, indent=1, ensure_ascii=False, default=str))


def cmd_collect(args: argparse.Namespace) -> int:
    budgets = dict(lc.DEFAULT_BUDGETS)
    if args.budgets:
        for name, b in json.loads(Path(args.budgets).read_text()).items():
            budgets[name] = lc.SourceBudget(int(b["max_requests"]), int(b["max_accepted"]))
    config = lc.CollectConfig(target=args.target, budgets=budgets, max_source_share=args.max_source_share,
                              max_type_share=args.max_type_share,
                              sources=tuple(args.sources) if args.sources else None,
                              max_runtime_s=args.max_runtime)
    size0 = args.db.stat().st_size
    with Job(args.control_dir) as job:
        conn = lc.open_library(args.db)
        try:
            stats = lc.collect(conn, config, should_stop=job.should_stop)
        finally:
            conn.close()
    stats["db_bytes_delta"] = args.db.stat().st_size - size0
    _print(stats)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from scripts import enrich_artwork_library as enr

    def official(conn: sqlite3.Connection, rows: list[dict], stats: Counter) -> None:
        enr.run_official(conn, rows, refresh=False, stats=stats)
        conn.commit()

    def wikidata(conn: sqlite3.Connection, rows: list[dict], stats: Counter) -> None:
        enr.run_wikidata(conn, rows, refresh=False, stats=stats)
        enr.run_iconclass_labels(conn, stats)
        conn.commit()

    size0 = args.db.stat().st_size
    with Job(args.control_dir) as job:
        conn = lc.open_library(args.db)
        try:
            stats = lc.verify(conn, limit=args.limit, with_wikidata=not args.no_wikidata, should_stop=job.should_stop,
                              enrich_official=official, enrich_wikidata=wikidata)
        finally:
            conn.close()
    stats["enrichment_http_requests"] = enr.PACER.requests
    stats["enrichment_http_bytes"] = enr.PACER.bytes
    stats["db_bytes_delta"] = args.db.stat().st_size - size0
    _print(stats)
    return 0


def cmd_renormalize(args: argparse.Namespace) -> int:
    with Job(args.control_dir):
        conn = lc.open_library(args.db)
        try:
            stats = lc.renormalize(conn)
        finally:
            conn.close()
    _print(stats)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    conn = lc.open_readonly(args.db)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_items'").fetchone():
            _print({"library_total": conn.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0],
                    "collection": "not started"})
            return 0
        report = lc.status_report(conn)
    finally:
        conn.close()
    report["stop_requested"] = (args.control_dir / lc.STOP_FILENAME).exists()
    lock = args.control_dir / lc.LOCK_FILENAME
    report["running_pid"] = lock.read_text().strip() if lock.exists() else None
    _print(report)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    (args.control_dir / lc.STOP_FILENAME).write_text(time.strftime("%Y-%m-%dT%H:%M:%S"))
    print("stop requested; a running job finishes its current page and exits")
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    (args.control_dir / lc.STOP_FILENAME).unlink(missing_ok=True)
    print("stop flag cleared")
    return 0


def cmd_copy(args: argparse.Namespace) -> int:
    if args.to.exists() and not args.overwrite:
        raise SystemExit(f"{args.to} exists; pass --overwrite to replace this staging copy")
    lc.backup_database(args.db, args.to)
    print(f"staging copy: {args.to}")
    return 0


def cmd_integrity(args: argparse.Namespace) -> int:
    report = lc.check_integrity(args.baseline, args.db)
    _print(report)
    return 0 if report["ok"] else 2


def cmd_migrate_aic_cursor(args: argparse.Namespace) -> int:
    if not args.db.is_file():
        raise SystemExit(f"database not found: {args.db}")
    if args.apply:
        conn = sqlite3.connect(args.db)
        conn.execute("PRAGMA busy_timeout = 30000")
    else:
        conn = lc.open_readonly(args.db)
    try:
        result = lc.migrate_aic_cursor(
            conn,
            offset=args.offset,
            limit=args.limit,
            stream=args.stream,
            apply=args.apply,
            diff_csv=args.diff_csv,
        )
    finally:
        conn.close()
    _print(result)
    return 0


def cmd_add_object(args: argparse.Namespace) -> int:
    backup = None
    if args.backup:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        backup = BACKUP_DIR / f"{args.db.stem}.before-add-{args.source}-{args.object_id}.sqlite3"
        source = sqlite3.connect(args.db)
        try:
            with sqlite3.connect(backup) as target:
                source.backup(target)
        finally:
            source.close()
    with Job(args.control_dir):
        conn = lc.open_library(args.db)
        try:
            result = lc.add_object(conn, args.source, args.object_id)
        finally:
            conn.close()
    _print({**result, "backup": str(backup) if backup else None})
    return 0 if result["status"] in {"added", "already_present"} else 1


def cmd_merge(args: argparse.Namespace) -> int:
    if args.backup:
        target = BACKUP_DIR / f"{args.db.stem}.{time.strftime('%Y%m%dT%H%M%S')}.pre-collection-merge.sqlite3"
        print(f"backup: {lc.backup_database(args.db, target)}", flush=True)
    check = argparse.Namespace(baseline=args.db, db=args.staging)
    if cmd_integrity(check) != 0:
        raise SystemExit("staging copy failed the integrity check; nothing merged")
    with Job(args.control_dir):
        conn = lc.open_library(args.db)
        try:
            counts = lc.merge_into(conn, args.staging)
        finally:
            conn.close()
    _print({"merged": counts})
    return 0


def _promotion_backup(db: Path) -> Path:
    stamp = time.strftime("%Y%m%dT%H%M%S")
    return lc.backup_database(db, BACKUP_DIR / f"{db.stem}.before_promotion_{stamp}.sqlite3")


def cmd_promote(args: argparse.Namespace) -> int:
    from src import library_promotion as lp

    phases = tuple(x.strip() for x in args.phases.split(",") if x.strip())
    if set(phases) - set(lp.PHASES):
        raise SystemExit(f"unknown phases {sorted(set(phases) - set(lp.PHASES))}; choose from {lp.PHASES}")
    with Job(args.control_dir) as job:
        backup = _promotion_backup(args.db) if args.backup else None
        conn = lc.open_library(args.db)
        try:
            requeued = lp.requeue_landscape_commons_rejects(conn) if args.requeue_landscape else None
            stats = lp.promote(conn, phases=phases, limit=args.limit, should_stop=job.should_stop,
                               max_runtime_s=args.max_runtime, concurrency=args.concurrency)
        finally:
            conn.close()
    stats["backup"] = str(backup) if backup else None
    if requeued is not None:
        stats["requeued_landscape"] = requeued
    _print(stats)
    return 0


def cmd_jpsearch_licence(args: argparse.Namespace) -> int:
    """Re-read Japan Search rows from the item API and record their stated licence."""
    from src import jpsearch_licence as jl

    with Job(args.control_dir) as job:
        backup = _promotion_backup(args.db) if args.backup else None
        conn = lc.open_library(args.db)
        try:
            stats = jl.reverify(conn, limit=args.limit, should_stop=job.should_stop, max_runtime_s=args.max_runtime)
            stats["summary"] = jl.summary(conn)
        finally:
            conn.close()
    stats["backup"] = str(backup) if backup else None
    _print(stats)
    return 0


def cmd_ndl_full_size(args: argparse.Namespace) -> int:
    """NDL rows: full-size IIIF image instead of the 256 px thumbnail (200 and >= 1080 px only)."""
    from src import jpsearch_licence as jl

    with Job(args.control_dir) as job:
        backup = _promotion_backup(args.db) if args.backup else None
        conn = lc.open_library(args.db)
        try:
            stats = jl.upgrade_ndl_images(conn, limit=args.limit, should_stop=job.should_stop)
        finally:
            conn.close()
    stats["backup"] = str(backup) if backup else None
    _print(stats)
    return 0


def cmd_remeasure(args: argparse.Namespace) -> int:
    from src import library_promotion as lp

    with Job(args.control_dir):
        backup = _promotion_backup(args.db) if args.backup else None
        conn = lc.open_library(args.db)
        try:
            stats = lp.remeasure_excluded(conn, limit=args.limit)
        finally:
            conn.close()
    stats["backup"] = str(backup) if backup else None
    _print(stats)
    return 0


NIGHTLY_SOURCES = ("aic", "mia", "met", "nga", "walters")


NIGHTLY_PHASES = ("weak_topics", "museums", "wikidata")  # Wikidata only gets budget the museums leave


def nightly_promote_runtime(total_s: float, elapsed_s: float, reserve_s: float) -> float:
    """Seconds left for promotion: the night's total minus time spent and the tail reserve."""
    return max(0.0, total_s - elapsed_s - reserve_s)


def nightly_collect_target(target: int, verify_limit: int, waiting: int) -> int:
    """New works to collect tonight: never more than tonight's verify can still reach behind the ``waiting``
    ones. Nothing is collected while the backlog is larger than one night. If a museum refuses for good, its
    unread works can keep the backlog above that; the daily report then keeps saying that collection is paused."""
    return max(0, min(target, verify_limit - waiting))


def cmd_nightly(args: argparse.Namespace) -> int:
    """Backup, collect from local dumps when the backlog is small, verify, promote, re-measure.

    Free sources only: local dumps, image probes and open museum APIs; no paid or keyed API.
    Museums whose works the publisher refuses (``EMBARGOED_SOURCES``) take no place in any step and are not in
    the counts. The manual commands still serve them (a Story may use such a work).

    Sized for a laptop: one thread, bounded batches, one shared lock, and a total runtime
    (``--total-runtime``, default 4 h): collect and verify are capped first, promotion gets
    what is left minus ``--tail-reserve`` for the re-measure and the coverage refresh. All steps
    before that tail also end at one wall-clock time: the steps' own timers stand still while the
    Mac sleeps, and the night must be over before the 07:15 autopilot.
    The research_only backlog is meant to drain over several nights, not in one.
    """
    from src import library_promotion as lp
    from src.publication_state import EMBARGOED_SOURCES

    started = time.time()
    deadline = started + args.total_runtime - args.tail_reserve
    out: dict[str, object] = {"started_at": lc.utc_now()}
    with Job(args.control_dir) as job:
        def should_stop() -> bool:
            return job.should_stop() or time.time() >= deadline

        # Seven rotating slots (one per weekday): a week of rollback points, bounded disk use.
        slot = BACKUP_DIR / f"{args.db.stem}.nightly_{time.strftime('%a').lower()}.sqlite3"
        out["backup"] = str(lc.backup_database(args.db, slot))
        conn = lc.open_library(args.db)
        try:
            waiting = lc.waiting_for_verification(conn, exclude_sources=EMBARGOED_SOURCES)
            target = nightly_collect_target(args.collect_target, args.verify_limit, waiting)
            if target:
                # No museum/type shares on the way in (owner decision 2026-12-11): they bound publishing.
                config = lc.CollectConfig(target=target, max_runtime_s=args.step_runtime,
                                          sources=tuple(s for s in NIGHTLY_SOURCES if s not in EMBARGOED_SOURCES),
                                          max_source_share=1.0, max_type_share=1.0)
                out["collect"] = {k: v for k, v in lc.collect(conn, config, should_stop=should_stop).items()
                                  if k in ("status", "accepted", "scanned", "by_source", "elapsed_s")}
            else:
                out["collect"] = {"status": "skipped_backlog", "accepted": 0, "scanned": 0}
            out["collect"]["waiting"] = waiting
            if not should_stop():
                v = lc.verify(conn, limit=args.verify_limit, with_wikidata=False, should_stop=should_stop,
                              exclude_sources=EMBARGOED_SOURCES, max_runtime_s=args.verify_runtime)
                out["verify"] = {k: v[k] for k in v if k in ("status", "verified", "elapsed_s")
                                 or k.startswith(("verify:", "forbidden_works:", "host_refused:", "host_paused:"))}
            if not should_stop():  # new Japan Search rows get their licence read before promotion
                from src import jpsearch_licence as jl

                out["jpsearch_licence"] = jl.reverify(conn, limit=args.jpsearch_limit, should_stop=should_stop,
                                                      max_runtime_s=args.step_runtime)
                if not should_stop():  # NDL thumbnails -> full size (200, >= 1080 px), paced for NDL
                    out["ndl_full_size"] = {k: v for k, v in jl.upgrade_ndl_images(
                        conn, limit=args.ndl_limit, should_stop=should_stop).items() if k != "examples"}
            runtime = nightly_promote_runtime(args.total_runtime, time.time() - started, args.tail_reserve)
            if not should_stop() and runtime > 0:
                out["promote"] = lp.promote(conn, phases=NIGHTLY_PHASES, limit=args.promote_limit,
                                            should_stop=should_stop, max_runtime_s=runtime,
                                            exclude_sources=EMBARGOED_SOURCES)
            if not job.should_stop():
                out["remeasure"] = lp.remeasure_excluded(conn, limit=args.remeasure_limit)
            out["library"] = lp.library_status(conn, exclude_sources=EMBARGOED_SOURCES)
            out["night"] = lp.checked_since(conn, str(out["started_at"]), exclude_sources=EMBARGOED_SOURCES)
            out["report_line"] = lp.daily_library_line(conn, str(out["started_at"]), exclude_sources=EMBARGOED_SOURCES)
        finally:
            conn.close()
    out["finished_at"] = lc.utc_now()
    out["elapsed_s"] = round(time.time() - started, 1)
    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    _print(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--control-dir", type=Path, default=CONTROL_DIR, help="Where stop/lock files live.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def with_db(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
        return p

    p = with_db(sub.add_parser("collect", help="Line 1: discover and record new candidates"))
    p.add_argument("--target", type=int, default=5000, help="New candidate rows for this run (default 5000).")
    p.add_argument("--sources", nargs="+", help="Limit to these sources.")
    p.add_argument("--budgets", help="JSON file {source: {max_requests, max_accepted}} overriding defaults.")
    p.add_argument("--max-source-share", type=float, default=0.35)
    p.add_argument("--max-type-share", type=float, default=0.40)
    p.add_argument("--max-runtime", type=float, help="Seconds; stop after the current page once exceeded.")
    p.set_defaults(func=cmd_collect)
    p = with_db(sub.add_parser("verify", help="Line 2: image, rights, enrichment, publish decision"))
    p.add_argument("--limit", type=int, default=1000)
    p.add_argument("--no-wikidata", action="store_true")
    p.set_defaults(func=cmd_verify)
    with_db(sub.add_parser("status", help="Read-only progress report")).set_defaults(func=cmd_status)
    with_db(sub.add_parser("renormalize", help="Rebuild collected rows from their stored raw records "
                           "(no network; only collection-owned rows)")).set_defaults(func=cmd_renormalize)
    sub.add_parser("stop", help="Ask a running job to stop after its current page").set_defaults(func=cmd_stop)
    sub.add_parser("resume", help="Clear a stop request").set_defaults(func=cmd_resume)
    p = with_db(sub.add_parser("copy", help="Consistent copy of the library for an isolated run"))
    p.add_argument("--to", type=Path, required=True)
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_copy)
    p = with_db(sub.add_parser("integrity", help="Prove pre-existing rows are unchanged"))
    p.add_argument("--baseline", type=Path, required=True)
    p.set_defaults(func=cmd_integrity)
    p = sub.add_parser(
        "migrate-aic-cursor",
        help="Rewrite a legacy AIC page cursor to a verified absolute offset (dry-run by default)",
    )
    p.add_argument("--db", type=Path, required=True, help="Target SQLite database path (explicitly required).")
    p.add_argument("--offset", type=int, required=True, help="Verified first unscanned listing offset N.")
    p.add_argument("--limit", type=int, default=lc.AIC_API_PAGE_SIZE, help="Fixed AIC API limit (default 100).")
    p.add_argument("--stream", default="aic:all", help="AIC stream id (default aic:all).")
    p.add_argument("--diff-csv", type=Path, help="Optional path to write a per-row diff CSV.")
    p.add_argument("--apply", action="store_true", help="Apply the migration (default is read-only dry-run).")
    p.set_defaults(func=cmd_migrate_aic_cursor)
    p = with_db(sub.add_parser("add-object", help="Add one named object from an official API, then run verify"))
    p.add_argument("--source", required=True, choices=sorted(lc.SINGLE_OBJECT_SOURCES))
    p.add_argument("--object-id", required=True)
    p.add_argument("--backup", action="store_true", help="Consistent SQLite backup first")
    p.set_defaults(func=cmd_add_object)
    p = with_db(sub.add_parser("merge", help="Add verified staging rows to the library"))
    p.add_argument("--staging", type=Path, required=True)
    p.add_argument("--backup", action="store_true")
    p.set_defaults(func=cmd_merge)
    p = with_db(sub.add_parser("jpsearch-licence", help="Japan Search: read each row's licence from the item API"))
    p.add_argument("--limit", type=int, default=2000)
    p.add_argument("--max-runtime", type=float)
    p.add_argument("--backup", action="store_true")
    p.set_defaults(func=cmd_jpsearch_licence)
    p = with_db(sub.add_parser("ndl-full-size", help="Japan Search NDL rows: full-size IIIF image (200, >= 1080 px)"))
    p.add_argument("--limit", type=int, default=1000)
    p.add_argument("--backup", action="store_true")
    p.set_defaults(func=cmd_ndl_full_size)
    p = with_db(sub.add_parser("promote", help="research_only -> publish_ready with the existing publish rules"))
    p.add_argument("--limit", type=int, default=400, help="Rows to check.")
    p.add_argument("--phases", default="weak_topics,museums", help="Comma list of weak_topics, museums, wikidata.")
    p.add_argument("--max-runtime", type=float, default=3000.0)
    p.add_argument("--concurrency", type=int, default=4, help="Image hosts probed at once (each one request at a time).")
    p.add_argument("--requeue-landscape", action="store_true",
                   help="First forget wikidata rejects that failed only on size as landscape (re-checked at 2560).")
    p.add_argument("--backup", action="store_true", help="Consistent SQLite backup first")
    p.set_defaults(func=cmd_promote)
    p = with_db(sub.add_parser("remeasure", help="Re-probe low_quality_excluded rows that failed only on resolution"))
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--backup", action="store_true")
    p.set_defaults(func=cmd_remeasure)
    p = with_db(sub.add_parser("nightly", help="Backup + collect + verify + promote + remeasure (autopilot job)"))
    p.add_argument("--collect-target", type=int, default=1500,
                   help="New works a night at most; fewer or none while verify has a backlog.")
    p.add_argument("--verify-limit", type=int, default=4000,
                   help="Works to verify a night (about 70 minutes at the 0.9 to 1.1 s a work measured in bulk).")
    p.add_argument("--verify-runtime", type=float, default=7200.0,
                   help="Seconds for the verify step; ends a slow night early so promotion keeps its share.")
    p.add_argument("--promote-limit", type=int, default=20000,
                   help="Upper bound on rows checked; the runtime budget normally ends the step first.")
    p.add_argument("--remeasure-limit", type=int, default=300)
    p.add_argument("--step-runtime", type=float, default=1500.0, help="Seconds for the collect step.")
    p.add_argument("--total-runtime", type=float, default=4 * 3600.0, help="Seconds for the whole night.")
    p.add_argument("--tail-reserve", type=float, default=1800.0,
                   help="Seconds kept after promotion for re-measure and the coverage refresh.")
    p.add_argument("--summary-out", type=Path, help="Also write the JSON summary here.")
    p.add_argument("--jpsearch-limit", type=int, default=600, help="Japan Search licence checks (1 per second).")
    p.add_argument("--ndl-limit", type=int, default=200, help="NDL full-size image checks (one per 4 s).")
    p.set_defaults(func=cmd_nightly)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
