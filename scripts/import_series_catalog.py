#!/usr/bin/env python3
"""Add the YouTube-archive series episodes to data/curatorial_topic_pool.json.

Reads ~/Developer/youtube-archive/series_catalog.md (read only). Dry run by default;
--apply writes the pool. Re-running updates the same topics.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.series_catalog import (  # noqa: E402
    DEFAULT_ARCHIVE,
    DEFAULT_METADATA,
    DEFAULT_POOL,
    load_metadata,
    merge_catalog,
    parse_catalog,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument("--metadata", type=Path, default=DEFAULT_METADATA)
    parser.add_argument("--pool", type=Path, default=DEFAULT_POOL)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    catalog = args.archive / "series_catalog.md"
    if not catalog.is_file():
        print(f"Series catalog not found: {catalog}", file=sys.stderr)
        return 2
    episodes = parse_catalog(catalog.read_text(encoding="utf-8"))
    pool = json.loads(args.pool.read_text(encoding="utf-8"))
    document, report = merge_catalog(pool, episodes, load_metadata(args.metadata))
    summary = {key: len(value) for key, value in report.items()}
    print(json.dumps({"episodes": len(episodes), **summary, "topic_count": document["topic_count"],
                      "missing_metadata": report["missing_metadata"], "excluded": report["excluded"],
                      "merged": report["merged"]}, indent=2, ensure_ascii=False))
    if report["missing_metadata"]:
        print("Every imported episode needs English metadata in data/series_catalog_en.json", file=sys.stderr)
        return 1
    if args.apply:
        args.pool.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.pool}")
    else:
        print("Dry run; pass --apply to write the pool.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
