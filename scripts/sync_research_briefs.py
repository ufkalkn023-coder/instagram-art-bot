#!/usr/bin/env python3
"""Copy the series research briefs the topic pool needs into data/research_briefs/.

Source: ~/Developer/youtube-archive/briefs/<series>/<episode>.md (read only). Only the
Markdown briefs named by pool topics are copied; videos and other archive files never are.
The target folder is git-ignored because the briefs quote video transcripts and the
repository is public; the autopilot reads them on the production Mac.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.curatorial_topics import load_topic_pool  # noqa: E402
from src.research_briefs import DEFAULT_BRIEFS_DIR, brief_path  # noqa: E402
from src.series_catalog import DEFAULT_ARCHIVE  # noqa: E402

MAX_BRIEF_BYTES = 400_000


def sync(archive: Path, target: Path, topics: list[dict]) -> dict:
    report = {"copied": [], "unchanged": [], "missing": []}
    for topic in topics:
        destination = brief_path(topic, target)
        source = brief_path(topic, archive / "briefs")
        if destination is None or source is None:
            continue
        if not source.is_file() or source.suffix != ".md" or source.stat().st_size > MAX_BRIEF_BYTES:
            report["missing"].append(topic["research_brief"])
            continue
        data = source.read_bytes()
        if destination.is_file() and hashlib.sha256(destination.read_bytes()).digest() == hashlib.sha256(data).digest():
            report["unchanged"].append(topic["research_brief"])
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        report["copied"].append(topic["research_brief"])
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument("--target", type=Path, default=DEFAULT_BRIEFS_DIR)
    args = parser.parse_args(argv)
    topics = [t for t in load_topic_pool() if t.get("research_brief")]
    report = sync(args.archive, args.target, topics)
    print(json.dumps({k: len(v) for k, v in report.items()} | {"missing_briefs": report["missing"]}, indent=2))
    return 1 if report["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
