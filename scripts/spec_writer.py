#!/usr/bin/env python3
"""Claude spec writer CLI (design: docs/superpowers/specs/2026-12-14-claude-spec-writer-design.md).

  prepare  pick the next N topics (autopilot rotation) and write one brief per topic
  check    run the code floor on draft specs; --promote moves passing drafts on

No model call and no network beyond reading the R2 queue and publication history (both
read-only, Keychain credentials in this process only).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autonomous_gate import GateContext  # noqa: E402
from src.spec_writer import build_brief, check_spec, pick_topics  # noqa: E402

REPEAT_DAYS = 90


def _paths(data_root: Path, args=None) -> dict[str, Path]:
    data = data_root / "data"
    return {
        "db": data / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3",
        "overlay": data / "autopilot" / "state" / "library_coverage.json",
        "state": data / "autopilot" / "state" / "rotation.json",
        "curated": data / "autopilot" / "curated",
        "briefs_root": data / "research_briefs",
        "pool": (getattr(args, "pool", None) or ROOT / "data" / "curatorial_topic_pool.json"),
        **({"overlay": args.overlay} if getattr(args, "overlay", None) else {}),
    }


def _pool(overlay: Path, pool_path: Path) -> list[dict]:
    """Rotation pool with the nightly coverage overlay; a missing overlay is an error here,
    because without it almost no topic is eligible and every draft would fail silently."""
    from scripts.refresh_library_coverage import load_overlay
    from src.curatorial_topics import load_topic_pool
    from src.library_coverage import apply_coverage_overlay

    overlay_topics = load_overlay(overlay)
    if not overlay_topics:
        raise SystemExit(f"coverage overlay unreadable or empty: {overlay}")
    return apply_coverage_overlay(load_topic_pool(pool_path), overlay_topics)


def _library(db: Path):
    import scripts.studio as studio
    from scripts.refresh_library_coverage import library_candidates_fn

    candidates, _ = library_candidates_fn(db)
    rows, error = studio._load_archive_candidates(db, cache_dirs=studio._resolve_cache_dirs(ROOT / "data" / "pool", None))
    if error:
        raise SystemExit(f"library unavailable: {error}")
    records = {str(r.get("canonical_id") or r.get("id")): r for r in rows if r.get("id")}
    return candidates, records


def _all_curated(curated_dir: Path) -> list[dict]:
    from src.autopilot import load_curated_specs

    specs = load_curated_specs(curated_dir)
    auto = curated_dir / "auto"
    return specs + (load_curated_specs(auto) if auto.is_dir() else [])


def _blocked_ids(offline: bool) -> tuple[set[str], set[str], str]:
    """(published within 90 days, queued) artwork IDs, read-only from R2."""
    if offline:
        return set(), set(), "offline: repetition not checked"
    from scripts.autopilot import _history, _r2_queue

    queue = _r2_queue()
    queued = set(queue.stock_status().get("excluded_artwork_ids") or [])
    horizon = datetime.now(timezone.utc) - timedelta(days=REPEAT_DAYS)
    recent: set[str] = set()
    for row in _history():
        try:
            posted = datetime.fromisoformat(str(row.get("posted_at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if posted >= horizon:
            recent.update(str(i) for i in row.get("artwork_ids") or [])
    return recent, queued, "r2"


def _facts_fn(db: Path):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    def facts(cid: str):
        return [dict(r) for r in con.execute(
            "SELECT field, value, source, source_ref FROM artwork_facts WHERE canonical_id = ? "
            "AND verification_status NOT IN ('rejected', 'disputed') ORDER BY field, source", (cid,))]
    return facts


def cmd_prepare(args) -> int:
    from src.research_briefs import load_brief
    from src.series_catalog import load_metadata

    paths = _paths(args.data_root, args)
    pool = _pool(paths["overlay"], paths["pool"])
    state = json.loads(paths["state"].read_text(encoding="utf-8")) if paths["state"].is_file() else {}
    metadata = load_metadata()
    topics = pick_topics(state, pool, count=args.count, curated=_all_curated(paths["curated"]),
                         rotation=tuple(metadata["rotation"]),
                         lane_topics={k: tuple(v) for k, v in (metadata.get("lane_topics") or {}).items()},
                         now=datetime.now(timezone.utc))
    candidates, _ = _library(paths["db"])
    recent, queued, repetition = _blocked_ids(args.offline)
    facts = _facts_fn(paths["db"])
    args.out.mkdir(parents=True, exist_ok=True)
    written = []
    for topic in topics:
        from src.curatorial_selector import _select_artworks_for_topic as select

        found = candidates(topic)
        result = select(dict(topic), candidates=list(found), min_works=1, target_works=40, download_images=False,
                        fetch_live=False, prefer_cached=False, validate_local_images=False)
        brief = build_brief(topic, result.selected, facts, research_brief=load_brief(topic, paths["briefs_root"]),
                            blocked_ids=recent | queued)
        if len(brief["candidates"]) < brief["works_to_pick"][0]:
            continue
        path = args.out / f"{topic['topic_id']}.json"
        path.write_text(json.dumps(brief, indent=1, ensure_ascii=False), encoding="utf-8")
        written.append({"topic_id": topic["topic_id"], "candidates": len(brief["candidates"])})
    print(json.dumps({"briefs": written, "repetition": repetition}, indent=1))
    return 0


def cmd_check(args) -> int:
    from src.research_briefs import brief_text_for_gate

    paths = _paths(args.data_root, args)
    pool_by_id = {str(t["topic_id"]): t for t in _pool(paths["overlay"], paths["pool"])}
    _, records = _library(paths["db"])
    recent, queued, repetition = _blocked_ids(args.offline)
    taken = {str(s.get("topic_id")) for s in _all_curated(paths["curated"])}
    results = []
    for path in sorted(args.drafts.glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:
            results.append({"file": path.name, "failures": [f"invalid_json:{error}"]})
            continue
        topic = pool_by_id.get(str(spec.get("topic_id"))) or {}
        ctx = GateContext(recent_published_ids=frozenset(recent), queued_ids=frozenset(queued),
                          research_brief_text=brief_text_for_gate(topic, paths["briefs_root"]) if topic else "")
        failures = check_spec(spec, records=records, pool_by_id=pool_by_id, ctx=ctx, taken_topics=taken)
        results.append({"file": path.name, "failures": failures})
        if args.promote_to and not failures:
            args.promote_to.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), args.promote_to / path.name)
            taken.add(str(spec.get("topic_id")))
    print(json.dumps({"repetition": repetition, "results": results,
                      "passed": sum(not r["failures"] for r in results), "failed": sum(bool(r["failures"]) for r in results)},
                     indent=1))
    return 0 if all(not r["failures"] for r in results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", type=Path, default=ROOT, help="Checkout whose data/ holds the library and state.")
    parser.add_argument("--offline", action="store_true", help="Skip the R2 repetition lookup (tests).")
    parser.add_argument("--pool", type=Path, help="Topic pool file (default: this checkout's).")
    parser.add_argument("--overlay", type=Path, help="Coverage overlay (default: under --data-root).")
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--count", type=int, default=6)
    prepare.add_argument("--out", type=Path, required=True)
    check = sub.add_parser("check")
    check.add_argument("--drafts", type=Path, required=True)
    check.add_argument("--promote-to", type=Path)
    args = parser.parse_args(argv)
    return {"prepare": cmd_prepare, "check": cmd_check}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
