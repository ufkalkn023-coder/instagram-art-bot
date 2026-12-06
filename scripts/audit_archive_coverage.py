#!/usr/bin/env python3
"""Audit how well Artfolio's local SQLite archive covers all 1,000 curatorial topics.

Reports overall coverage, per-category hit rates across all 17 categories,
museum/region/century distribution, and the weakest topics that need targeted
collection expansion.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.curatorial_selector import load_library_candidates_for_topic  # noqa: E402

DEFAULT_DB = REPO_ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"
DEFAULT_TOPICS = REPO_ROOT / "data" / "curatorial_topic_pool.json"


def audit_coverage(
    db_path: Path = DEFAULT_DB,
    topics_path: Path = DEFAULT_TOPICS,
    *,
    min_strong_hits: int = 8,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    topics_payload = json.loads(topics_path.read_text(encoding="utf-8"))
    topics = topics_payload.get("topics") or []

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    total_artworks = int(conn.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0])
    by_museum = dict(
        conn.execute(
            "SELECT museum_code, COUNT(*) FROM normalized_artworks GROUP BY museum_code ORDER BY COUNT(*) DESC"
        ).fetchall()
    )
    by_region = dict(
        conn.execute(
            "SELECT COALESCE(NULLIF(region, ''), 'Unclassified'), COUNT(*) "
            "FROM normalized_artworks GROUP BY COALESCE(NULLIF(region, ''), 'Unclassified') ORDER BY COUNT(*) DESC"
        ).fetchall()
    )
    by_century = dict(
        conn.execute(
            "SELECT COALESCE(CAST(century AS TEXT), 'Unknown'), COUNT(*) "
            "FROM normalized_artworks GROUP BY century ORDER BY century"
        ).fetchall()
    )
    has_fts = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artworks_fts'").fetchone()
    )
    conn.close()

    cat_stats: dict[str, Counter[str]] = defaultdict(Counter)
    zero_hit_topics: list[dict[str, Any]] = []
    low_hit_topics: list[dict[str, Any]] = []
    strong_count = 0
    nonzero_count = 0

    for topic in topics:
        cat = str(topic.get("category") or "uncategorized")
        hits = load_library_candidates_for_topic(
            topic,
            library_db=db_path,
            pool_index_path=REPO_ROOT / "data" / "pool" / "pool_index.json",
            limit=20,
        )
        n = len(hits)
        cat_stats[cat]["total"] += 1
        if n > 0:
            nonzero_count += 1
            cat_stats[cat]["covered"] += 1
        else:
            zero_hit_topics.append({"id": topic.get("id"), "category": cat, "title": topic.get("title_en")})
        if n >= min_strong_hits:
            strong_count += 1
            cat_stats[cat]["strong"] += 1
        elif n > 0:
            low_hit_topics.append({"id": topic.get("id"), "category": cat, "title": topic.get("title_en"), "hits": n})

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    category_summary = {
        cat: {
            "total": st["total"],
            "covered": st["covered"],
            "strong_8plus": st["strong"],
            "strong_pct": round(100.0 * st["strong"] / max(1, st["total"]), 1),
        }
        for cat, st in sorted(cat_stats.items(), key=lambda kv: kv[1]["strong"] / max(1, kv[1]["total"]))
    }

    return {
        "db_path": str(db_path),
        "fts5_enabled": has_fts,
        "total_artworks": total_artworks,
        "total_topics": len(topics),
        "covered_topics_1plus": nonzero_count,
        "strong_topics_8plus": strong_count,
        "covered_pct": round(100.0 * nonzero_count / max(1, len(topics)), 1),
        "strong_pct": round(100.0 * strong_count / max(1, len(topics)), 1),
        "zero_hit_count": len(zero_hit_topics),
        "low_hit_count": len(low_hit_topics),
        "audit_elapsed_ms": elapsed_ms,
        "by_museum": by_museum,
        "by_region": by_region,
        "by_century": by_century,
        "category_summary": category_summary,
        "sample_zero_hits": zero_hit_topics[:15],
        "sample_low_hits": low_hit_topics[:15],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit Artfolio archive coverage across 1,000 curatorial topics.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--topics", type=Path, default=DEFAULT_TOPICS)
    parser.add_argument("--min-strong", type=int, default=8)
    args = parser.parse_args()
    report = audit_coverage(args.db, args.topics, min_strong_hits=args.min_strong)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
