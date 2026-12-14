#!/usr/bin/env python3
"""Propose topics from strong publish_ready library clusters (archive sources noted when present).

Dry run prints the review table; --apply adds the proposed topics to the pool as
``needs_research`` and notes the archive sources on existing non-series topics of the same
artist. Run scripts/refresh_library_coverage.py --apply afterwards: only a
measured coverage moves a topic into the autopilot rotation. No network, no model.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.library_clusters import (  # noqa: E402
    MIN_ARCHIVE_VIDEOS,
    MIN_CLUSTER_WORKS,
    archive_depth,
    artist_clusters,
    propose_topics,
)

DEFAULT_POOL = ROOT / "data" / "curatorial_topic_pool.json"
DEFAULT_ARCHIVE_INDEX = Path.home() / "Developer" / "youtube-archive" / "index.sqlite"


def publish_ready_rows(library_db: Path) -> list[dict]:
    conn = sqlite3.connect(f"file:{library_db}?mode=ro", uri=True)
    try:
        return [{"artist_name": name} for (name,) in conn.execute(
            "SELECT artist_name FROM normalized_artworks WHERE archive_tier = 'publish_ready'")]
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    import scripts.studio as studio

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=Path, default=DEFAULT_POOL)
    parser.add_argument("--library-db", type=Path, default=studio.DEFAULT_ARCHIVE_DB)
    parser.add_argument("--archive-index", type=Path, default=DEFAULT_ARCHIVE_INDEX)
    parser.add_argument("--min-works", type=int, default=MIN_CLUSTER_WORKS)
    parser.add_argument("--min-videos", type=int, default=MIN_ARCHIVE_VIDEOS)
    parser.add_argument("--limit", type=int, default=None, help="Cap on new topics (default: no cap).")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if not args.archive_index.is_file():
        raise SystemExit(f"archive index missing: {args.archive_index}")
    document = json.loads(args.pool.read_text(encoding="utf-8"))
    clusters = artist_clusters(publish_ready_rows(args.library_db), min_works=args.min_works)
    archive = sqlite3.connect(f"file:{args.archive_index}?mode=ro", uri=True)
    try:
        topics, notes, rows = propose_topics(clusters, lambda artist, key: archive_depth(archive, artist, key),
                                      document["topics"], min_videos=args.min_videos, limit=args.limit)
    finally:
        archive.close()
    print(json.dumps({"clusters": len(clusters), "proposed": [t["topic_id"] for t in topics],
                      "noted_existing": sorted(notes), "review": rows}, indent=1, ensure_ascii=False))
    if args.apply:
        # Notes are recomputed each run: a topic whose archive depth fell below the bar loses it.
        noted = []
        for topic in document["topics"]:
            if topic.get("topic_id") in notes:
                topic = {**topic, "library_cluster": notes[topic["topic_id"]]}
            elif topic.get("library_cluster") and topic.get("origin") != "library_cluster":
                topic = {k: v for k, v in topic.items() if k != "library_cluster"}
            noted.append(topic)
        document["topics"] = [*noted, *topics]
        document["topic_count"] = len(document["topics"])
        args.pool.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"added {len(topics)} topics, noted {len(notes)} existing in {args.pool}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
