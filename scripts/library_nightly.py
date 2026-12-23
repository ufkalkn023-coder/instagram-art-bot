#!/usr/bin/env python3
"""Nightly library job (launchd, production Mac): grow publish_ready, re-measure topic coverage, report.

1. ``collect_artwork_library.py nightly``: backup, collect (only while the verify backlog is
   small), verify, promote research_only rows with the existing publish rules, re-measure
   size-only exclusions. Total runtime is capped (default 4 h) so the backlog drains over
   several nights without tiring the laptop.
2. ``refresh_library_coverage.py --all --overlay``: re-measure every pool topic against the
   grown library; a needs_research topic that now reaches its min_works becomes
   verified_ready. Results go to a git-ignored overlay, never to the tracked pool file.
   The overlay is rewritten whole, so the scope must stay ``--all``: a narrower run would
   drop every topic it did not measure out of the rotation (owner decision 2026-12-14,
   measure the whole pool; ``--coverage-series-only`` restores the old series scope).
3. The summary goes to R2 (``feed-queue/v1/autopilot/library.json``) for the daily report,
   and to ``data/autopilot/state/library_nightly.json`` locally.

Free sources only; no model, no paid API. A failing step is recorded in the summary
(``errors``) and the exit code is non-zero, so the daily report and the launchd log show it.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STATE_DIR = ROOT / "data" / "autopilot" / "state"
SUMMARY_PATH = STATE_DIR / "library_nightly.json"
OVERLAY_PATH = STATE_DIR / "library_coverage.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def report_document(nightly: dict[str, Any], coverage: dict[str, Any] | None, errors: list[str],
                    started_at: str, finished_at: str) -> dict[str, Any]:
    """The bounded summary the daily report reads (counts only, no row data)."""
    promote = nightly.get("promote") or {}
    return {
        "schema_version": 1,
        "started_at": started_at,
        "finished_at": finished_at,
        "promote": {k: promote.get(k) for k in ("status", "checked", "promoted", "promoted_by_museum",
                                                "reject_reasons", "elapsed_s")},
        "collect": {k: (nightly.get("collect") or {}).get(k) for k in ("status", "accepted", "scanned", "waiting")},
        "verify": {k: (nightly.get("verify") or {}).get(k) for k in ("status", "verified", "verify:publish_ready",
                                                                     "elapsed_s")},
        "night": nightly.get("night") or {},
        "remeasure": nightly.get("remeasure") or {},
        "ndl_full_size": nightly.get("ndl_full_size") or {},
        "library": nightly.get("library") or {},
        "coverage": {k: (coverage or {}).get(k) for k in ("measured", "verified_ready", "needs_research")},
        "topics_now_ready": list((coverage or {}).get("promoted_to_verified_ready") or []),
        "errors": errors,
    }


def _run_json(main: Callable[[list[str]], int], argv: list[str]) -> dict[str, Any]:
    """Run a CLI ``main`` in-process and parse the JSON object it prints last.

    Anything printed before that object (progress notes) is passed on to stderr for the log.
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(argv)
    if code:
        raise RuntimeError(f"exit code {code}")
    text = buffer.getvalue()
    start = text.rfind("\n{\n") + 1 if not text.startswith("{\n") else 0
    if start:
        sys.stderr.write(text[:start])
    return json.loads(text[start:])


def run(args: argparse.Namespace, *, write_r2: Callable[[dict[str, Any]], None] | None) -> tuple[dict[str, Any], int]:
    from scripts import collect_artwork_library as library_cli
    from scripts import refresh_library_coverage as coverage_cli

    started_at = _now()
    errors: list[str] = []
    nightly: dict[str, Any] = {}
    coverage: dict[str, Any] | None = None
    nightly_out = args.summary.with_name("library_nightly_raw.json")
    nightly_argv = ["--control-dir", str(args.control_dir), "nightly", "--total-runtime", str(args.total_runtime),
                    "--summary-out", str(nightly_out)]
    if args.db:
        nightly_argv += ["--db", str(args.db)]
    nightly_out.parent.mkdir(parents=True, exist_ok=True)
    try:
        nightly_out.unlink(missing_ok=True)
        with contextlib.redirect_stdout(sys.stderr):  # its JSON is read from --summary-out
            code = library_cli.main(nightly_argv)
        if code:
            raise RuntimeError(f"exit code {code}")
        nightly = json.loads(nightly_out.read_text(encoding="utf-8"))
    except BaseException as error:  # SystemExit when another library job holds the lock
        if isinstance(error, KeyboardInterrupt):
            raise
        errors.append(f"nightly: {type(error).__name__}: {error}")
        traceback.print_exc()
    if not args.skip_coverage:
        coverage_argv = ["--overlay", str(args.overlay), "--apply"]
        if not getattr(args, "coverage_series_only", False):
            coverage_argv.append("--all")
        if args.db:
            coverage_argv += ["--library-db", str(args.db)]
        try:
            coverage = _run_json(coverage_cli.main, coverage_argv)
        except BaseException as error:
            if isinstance(error, KeyboardInterrupt):
                raise
            errors.append(f"coverage: {type(error).__name__}: {error}")
            traceback.print_exc()
    document = report_document(nightly, coverage, errors, started_at, _now())
    if write_r2 is not None:
        try:
            write_r2(document)
        except Exception as error:  # the local summary and the log still carry the result
            document["errors"].append(f"r2: {type(error).__name__}: {error}")
            traceback.print_exc()
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return document, 1 if document["errors"] else 0


def _r2_writer() -> Callable[[dict[str, Any]], None]:
    from scripts.autopilot import _r2_queue
    from src.autopilot import LIBRARY_KEY, R2StateStore

    def write(document: dict[str, Any]) -> None:
        store = R2StateStore(_r2_queue())
        _, etag = store.read(LIBRARY_KEY)
        store.write(LIBRARY_KEY, document, etag)

    return write


LOCK_WAIT_SECONDS = 2 * 3600


def main(argv: list[str] | None = None) -> int:
    from scripts.collect_artwork_library import CONTROL_DIR

    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--db", type=Path, help="Library DB (default: the production library).")
    parser.add_argument("--control-dir", type=Path, default=CONTROL_DIR)
    parser.add_argument("--total-runtime", type=float, default=4 * 3600.0,
                        help="Seconds for the library step (default 4 h).")
    parser.add_argument("--overlay", type=Path, default=OVERLAY_PATH)
    parser.add_argument("--summary", type=Path, default=SUMMARY_PATH)
    parser.add_argument("--skip-coverage", action="store_true")
    parser.add_argument("--coverage-series-only", action="store_true",
                        help="Measure only series and library-cluster topics (the pre-2026-12-14 scope).")
    parser.add_argument("--no-r2", action="store_true", help="Do not publish the summary for the daily report.")
    args = parser.parse_args(argv)
    from src.heavy_job_lock import HeavyJobBusy, heavy_job

    try:  # heavy jobs take turns (src/heavy_job_lock.py)
        with heavy_job("library-nightly", wait_seconds=LOCK_WAIT_SECONDS,
                       log=lambda line: print(line, file=sys.stderr)):
            document, code = run(args, write_r2=None if args.no_r2 else _r2_writer())
    except HeavyJobBusy as busy:
        print(json.dumps({"action": "busy", "detail": str(busy)}, indent=1))
        return 0
    print(json.dumps(document, indent=1, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
