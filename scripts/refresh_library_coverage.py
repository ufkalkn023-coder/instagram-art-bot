#!/usr/bin/env python3
"""Measure each pool topic against the publish_ready library and set its status.

Default scope: the series topics from the YouTube archive (``series_id``) plus any topic
from library clusters (``library_cluster`` note); ``--all`` measures every
topic. Dry run unless --apply. No network, no model.

``--overlay PATH`` (the nightly library job) writes the measurements to a git-ignored
overlay instead of the pool; the autopilot merges it in (``apply_coverage_overlay``).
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

from src.library_coverage import (  # noqa: E402
    PACKAGE_WORKS,
    apply_coverage,
    apply_coverage_overlay,
    count_coverage,
    overlay_entry,
    rotation_eligible,
)

DEFAULT_POOL = ROOT / "data" / "curatorial_topic_pool.json"
DEFAULT_OVERLAY = ROOT / "data" / "autopilot" / "state" / "library_coverage.json"


def library_candidates_fn(library_db: Path):
    """Topic -> publish_ready candidates, via the Studio's own candidate search."""
    import scripts.studio as studio

    cache_dirs = studio._resolve_cache_dirs(ROOT / "data" / "pool", None)
    rows, error = studio._load_archive_candidates(library_db, cache_dirs=cache_dirs)
    if error:
        raise SystemExit(f"library unavailable: {error}")
    # A topic is not covered by works the publisher refuses (Met, Smithsonian).
    ready = studio._publishable(r for r in rows if r.get("id"))

    def candidates(topic):
        found = studio.topic_archive_candidates(topic, ready, library_db=library_db, cache_dirs=cache_dirs)
        ready_ids = {str(r.get("canonical_id") or r.get("id")) for r in ready}
        return [c for c in found if str(c.get("canonical_id") or c.get("id")) in ready_ids]

    return candidates, len(ready)


def load_overlay(path: Path) -> dict:
    """Overlay topics ({topic_id: fields}); a missing or unreadable file means no overlay."""
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")).get("topics") or {})
    except (OSError, ValueError, AttributeError):
        return {}


def in_scope(topic: dict, all_topics: bool) -> bool:
    return all_topics or bool(topic.get("series_id")) or bool(topic.get("library_cluster"))


def main(argv: list[str] | None = None) -> int:
    import scripts.studio as studio

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=Path, default=DEFAULT_POOL)
    parser.add_argument("--library-db", type=Path, default=studio.DEFAULT_ARCHIVE_DB)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--overlay", type=Path, help="Write measurements here (git-ignored), not to the pool.")
    args = parser.parse_args(argv)
    document = json.loads(args.pool.read_text(encoding="utf-8"))
    if args.overlay:  # measure on top of earlier nightly results so before/after statuses are honest
        document["topics"] = apply_coverage_overlay(document["topics"], load_overlay(args.overlay))
    candidates, library_size = library_candidates_fn(args.library_db)
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    topics = []
    for topic in document["topics"]:
        if not in_scope(topic, args.all):
            topics.append(topic)
            continue
        coverage, total = count_coverage(topic, candidates(topic))
        updated = apply_coverage(topic, coverage, checked_at, total=total)
        topics.append(updated)
        rows.append({"topic_id": topic["topic_id"], "series": topic.get("series_id"), "coverage": coverage,
                     "total": total,
                     "status": updated["verification_status"], "rotation": rotation_eligible(updated)})
    summary = {
        "library_publish_ready": library_size,
        "measured": len(rows),
        "verified_ready": sum(r["status"] == "verified_ready" for r in rows),
        "needs_research": sum(r["status"] == "needs_research" for r in rows),
        f"rotation_eligible(>={PACKAGE_WORKS})": sum(r["rotation"] for r in rows),
        "topics": sorted(rows, key=lambda r: (-r["coverage"], r["topic_id"])),
    }
    before = {t["topic_id"]: t.get("verification_status") for t in document["topics"]}
    summary["promoted_to_verified_ready"] = sorted(
        r["topic_id"] for r in rows if r["status"] == "verified_ready" and before.get(r["topic_id"]) != "verified_ready")
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    if args.overlay:
        if args.apply:
            measured = {r["topic_id"] for r in rows}
            entries = {str(t["topic_id"]): overlay_entry(t) for t in topics if t["topic_id"] in measured}
            args.overlay.parent.mkdir(parents=True, exist_ok=True)
            tmp = args.overlay.with_suffix(".tmp")
            tmp.write_text(json.dumps({"schema_version": 1, "checked_at": checked_at, "topics": entries},
                                      indent=1) + "\n", encoding="utf-8")
            tmp.replace(args.overlay)
            print(f"wrote {args.overlay}", file=sys.stderr)
        return 0
    if args.apply:
        document["topics"] = topics
        args.pool.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.pool}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
