#!/usr/bin/env python3
"""Run autonomous Artfolio carousel production slots through the existing Studio pipeline.

Never approves, queues or publishes: every package lands in the Studio as a draft that
needs explicit user approval. Commands:

  slot      run one slot (default: the current UTC slot of today); re-running is a no-op
  day       catch-up: run every not-yet-completed slot of a day, sequentially
  simulate  isolated multi-day simulation in a scratch workspace (no real Studio data,
            Second Brain, editorial memory or publishing state is written)

Model-written copy uses the existing Gemini integration only with --use-model. Without it,
captions are deterministic templates and packages are marked ``awaiting_model``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autonomous_production import (  # noqa: E402
    DEFAULT_SLOTS_PER_DAY,
    MAX_SLOTS_PER_DAY,
    AutonomousProducer,
    ProductionConfig,
    slot_for_time,
)
from src.curatorial_topics import load_topic_pool  # noqa: E402

DEFAULT_PRODUCTION_DIR = ROOT / "data" / "production"


def _studio_args(
    studio_dir: Path,
    *,
    offline: bool,
    editorial_memory: Path,
    review_memory: bool,
    cache_dir: Path | None = None,
    pool_dir: Path | None = None,
) -> Any:
    from scripts.studio import parse_args

    argv = ["--studio-dir", str(studio_dir), "--editorial-memory", str(editorial_memory)]
    if cache_dir is not None:
        argv += ["--cache-dir", str(cache_dir)]
    if pool_dir is not None:
        argv += ["--pool-dir", str(pool_dir)]
    if offline:
        argv.append("--offline")
    if not review_memory:
        argv.append("--no-review-memory")
    return parse_args(argv)


def build_producer(
    *,
    production_dir: Path,
    studio_dir: Path,
    editorial_memory: Path,
    slots_per_day: int,
    use_model: bool,
    offline: bool,
    now_fn: Any = None,
    review_memory: bool = True,
    cache_dir: Path | None = None,
    pool_dir: Path | None = None,
    run_cost_cap_usd: float | None = None,
    max_model_calls: int | None = None,
) -> AutonomousProducer:
    from scripts.studio import DEFAULT_ARCHIVE_DB, build_studio_service

    args = _studio_args(
        studio_dir,
        offline=offline,
        editorial_memory=editorial_memory,
        review_memory=review_memory,
        cache_dir=cache_dir,
        pool_dir=pool_dir,
    )
    config = ProductionConfig(
        production_dir=production_dir,
        topic_pool=load_topic_pool(),
        library_db=DEFAULT_ARCHIVE_DB if DEFAULT_ARCHIVE_DB.is_file() else None,
        studio_packages_dir=Path(studio_dir).resolve() / "packages",
        editorial_memory_path=editorial_memory,
        slots_per_day=slots_per_day,
        use_model=use_model,
        run_model_cost_cap_usd=run_cost_cap_usd,
        max_model_calls_per_run=max_model_calls,
    )
    kwargs = {"now_fn": now_fn} if now_fn is not None else {}
    return AutonomousProducer(config, service_factory=lambda: build_studio_service(args), **kwargs)


# ------------------------------------------------------------------ isolation
def prepare_isolated_workspace(workspace: Path) -> dict[str, Path]:
    """Scratch Studio, production ledger, editorial memory and Cover Lab home.

    The Design Library database and Second Brain state are *copied* (Cover Lab writes
    usage history and feedback into them); the large read-only asset folder is linked.
    """
    from src.cover_lab.paths import resolve_cover_lab_paths

    real_home = resolve_cover_lab_paths().runtime_home
    workspace.mkdir(parents=True, exist_ok=True)
    home = workspace / "cover_lab_home"
    (home / "data" / "design_library").mkdir(parents=True, exist_ok=True)
    (home / "data" / "cover_lab").mkdir(parents=True, exist_ok=True)
    (home / "assets").mkdir(parents=True, exist_ok=True)
    src_db = real_home / "data" / "design_library" / "design_library.sqlite3"
    if src_db.is_file() and not (home / "data" / "design_library" / "design_library.sqlite3").exists():
        import sqlite3

        with sqlite3.connect(f"file:{src_db}?mode=ro", uri=True) as source, sqlite3.connect(
            home / "data" / "design_library" / "design_library.sqlite3"
        ) as target:
            source.backup(target)  # consistent copy even with a WAL file present
    brain = real_home / "data" / "cover_lab" / "second_brain_state.json"
    if brain.is_file() and not (home / "data" / "cover_lab" / "second_brain_state.json").exists():
        shutil.copy2(brain, home / "data" / "cover_lab" / "second_brain_state.json")
    assets_link = home / "assets" / "design_library"
    real_assets = real_home / "assets" / "design_library"
    if real_assets.is_dir() and not assets_link.exists():
        assets_link.symlink_to(real_assets, target_is_directory=True)
    memory = workspace / "editorial_memory.json"
    real_memory = ROOT / "data" / "editorial_memory.json"
    if real_memory.is_file() and not memory.exists():
        shutil.copy2(real_memory, memory)
    return {
        "home": home,
        "studio": workspace / "studio",
        "production": workspace / "production",
        "memory": memory,
    }


def process_snapshot() -> dict[str, Any]:
    """Current RSS of this process and of its live descendants (Playwright driver, Chromium)."""
    import subprocess

    me = os.getpid()
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,comm="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit():
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), parts[3]))
    children: dict[int, list[int]] = {}
    for pid, ppid, _, _ in rows:
        children.setdefault(ppid, []).append(pid)
    desc, stack = set(), [me]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in desc:
                desc.add(child)
                stack.append(child)
    by_pid = {pid: (rss, comm) for pid, _, rss, comm in rows}
    self_rss = by_pid.get(me, (0, ""))[0]
    child_rss = sum(by_pid[p][0] for p in desc if p in by_pid)
    return {
        "self_rss_mb": round(self_rss / 1024, 1),
        "descendant_rss_mb": round(child_rss / 1024, 1),
        "descendant_processes": len(desc),
        "browser_processes": sum(1 for p in desc if p in by_pid and "chrom" in by_pid[p][1].lower()),
    }


class SimulatedClock:
    def __init__(self) -> None:
        self.current = datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self.current


def _slot_time(day: date, slot: int, slots_per_day: int) -> datetime:
    minutes = int((slot + 0.5) * 24 * 60 / slots_per_day)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(minutes=minutes)


def simulate(args: argparse.Namespace) -> dict[str, Any]:
    workspace = Path(args.workspace).resolve()
    paths = prepare_isolated_workspace(workspace)
    os.environ["ARTFOLIO_COVER_LAB_HOME"] = str(paths["home"])
    clock = SimulatedClock()
    producer = build_producer(
        production_dir=paths["production"],
        studio_dir=paths["studio"],
        editorial_memory=paths["memory"],
        slots_per_day=args.per_day,
        use_model=args.use_model,
        offline=args.offline,
        now_fn=clock,
        cache_dir=Path(args.cache_dir).resolve() if args.cache_dir else None,
        pool_dir=Path(args.pool_dir).resolve() if args.pool_dir else None,
        run_cost_cap_usd=args.run_cost_cap_usd,
        max_model_calls=args.max_model_calls,
    )
    start = date.fromisoformat(args.start_date)
    results: list[dict[str, Any]] = []
    for offset in range(args.days):
        day = start + timedelta(days=offset)
        for slot in range(args.per_day):
            clock.current = _slot_time(day, slot, args.per_day)
            t0 = time.perf_counter()
            rec = producer.run_slot(day, slot)
            rec["wall_seconds"] = round(time.perf_counter() - t0, 3)
            rec["process_snapshot"] = process_snapshot()
            results.append(rec)
            print(
                f"{rec['run_key']}: {rec.get('state')} {rec.get('editorial_status') or rec.get('failure_reason')} "
                f"pkg={rec.get('package_id')} {rec['wall_seconds']}s",
                flush=True,
            )
    rerun = producer.run_slot(start, 0)
    summary = {
        "workspace": str(workspace),
        "days": args.days,
        "per_day": args.per_day,
        "use_model": args.use_model,
        "runs": len(results),
        "duplicate_rerun_skipped": bool(rerun.get("duplicate_run_skipped")),
        "results": results,
    }
    out = workspace / f"simulation_{args.label}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"summary: {out}")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def _common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--per-day", type=int, default=DEFAULT_SLOTS_PER_DAY, choices=range(1, MAX_SLOTS_PER_DAY + 1))
        p.add_argument("--use-model", action="store_true", help="Opt into the existing Gemini integration")
        p.add_argument("--offline", action="store_true", help="Use cached images only (no museum downloads)")
        p.add_argument("--run-cost-cap-usd", type=float, default=None,
                       help="Hard USD cap for this run: a model call is sent only if its worst case still fits")
        p.add_argument("--max-model-calls", type=int, default=None, help="Hard cap on model calls in this run")

    for name in ("slot", "day"):
        p = sub.add_parser(name)
        _common(p)
        p.add_argument("--date", default=None, help="UTC date (default: today)")
        p.add_argument("--studio-dir", type=Path, default=ROOT / "data" / "studio")
        p.add_argument("--production-dir", type=Path, default=DEFAULT_PRODUCTION_DIR)
        p.add_argument("--editorial-memory", type=Path,
                       default=Path(os.environ.get("ARTFOLIO_EDITORIAL_MEMORY") or ROOT / "data" / "editorial_memory.json"))
        if name == "slot":
            p.add_argument("--slot", type=int, default=None)
            p.add_argument("--retry-failed", action="store_true")
        else:
            p.add_argument("--cooldown-s", type=float, default=20.0, help="Pause between slots (thermal headroom)")
            p.add_argument("--all-slots", action="store_true", help="Also run slots later than the current hour")

    p = sub.add_parser("simulate")
    _common(p)
    p.add_argument("--workspace", required=True)
    p.add_argument("--days", type=int, default=4)
    p.add_argument("--start-date", default="2027-01-04")
    p.add_argument("--label", default="run")
    p.add_argument("--cache-dir", default=None, help="Image cache dir (benchmarks: empty dir = cold cache)")
    p.add_argument("--pool-dir", default=None, help="Pool dir with images/ (benchmarks: isolate the local pool)")

    args = parser.parse_args(argv)
    if args.command == "simulate":
        simulate(args)
        return 0

    now = datetime.now(timezone.utc)
    day = date.fromisoformat(args.date) if args.date else now.date()
    producer = build_producer(
        production_dir=args.production_dir,
        studio_dir=args.studio_dir,
        editorial_memory=args.editorial_memory,
        slots_per_day=args.per_day,
        use_model=args.use_model,
        offline=args.offline,
        run_cost_cap_usd=args.run_cost_cap_usd,
        max_model_calls=args.max_model_calls,
    )
    if args.command == "slot":
        slot = args.slot if args.slot is not None else slot_for_time(now, args.per_day)
        result = producer.run_slot(day, slot, retry_failed=args.retry_failed)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("state") == "completed" else 1
    up_to = None if args.all_slots or day < now.date() else slot_for_time(now, args.per_day)
    results = producer.run_day(day, up_to_slot=up_to, cooldown_s=args.cooldown_s)
    print(json.dumps([{k: r.get(k) for k in ("run_key", "state", "package_id", "editorial_status",
                                               "failure_reason", "duplicate_run_skipped")} for r in results], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
