#!/usr/bin/env python3
"""Say which Instagram highlight each Story belongs to (docs/STORIES.md, "Highlights").

    .venv/bin/python scripts/story_highlights.py --dry-run <plan.json>      # local, stores nothing
    .venv/bin/python scripts/story_highlights.py --sync [<plan.json>]       # classify and store
    .venv/bin/python scripts/story_highlights.py --mark-highlighted <work id> [...]   # or: all

Runs on the production Mac, where the artwork library is. Nothing here posts to Instagram; the
owner adds the Stories to the highlights by hand.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import story_highlights as highlights  # noqa: E402
from src.instagram_stories import Ledger, StoryError  # noqa: E402
from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials  # noqa: E402
from src.publication_state import StateValidationError  # noqa: E402
from src.story_schedule import RESULT_PREFIX, StoryStore  # noqa: E402


def _library(root: Path) -> Path:
    return root / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"


def _plan_works(path: Path | None) -> dict[str, str | None]:
    return {row["id"]: row["title"] for row in json.loads(path.read_text(encoding="utf-8"))} if path else {}


def manual_records(ledger: Ledger) -> list[dict]:
    """Stories posted with scripts/story.py, as result records; their keys never match a plan time."""
    return [{"id": row["canonical_id"], "at": row["at"], "recorded_at": row["at"], "state": "published",
             "sha256": row.get("sha256"), "media_id": row.get("media_id"),
             "_key": f"{RESULT_PREFIX}/{datetime.fromisoformat(row['at']).astimezone(timezone.utc):%Y%m%dT%H%MZ}"
                     "-manual.json"}
            for row in ledger.rows() if row["state"] == "published"]


def dry_run(args: argparse.Namespace, config: dict) -> None:
    targets = highlights.targets_for(_library(args.data_root), _plan_works(args.plan), config)
    total = len(targets)
    print(f"{total} stories")
    for name, count in Counter(row["highlight_target"] for row in targets.values()).most_common():
        print(f"  {name}: {count} ({count / total:.0%})")
    low = sum(row["highlight_confidence"] == "low" for row in targets.values())
    print(f"  {config['default']}/low: {low} ({low / total:.0%})")
    for work_id, row in targets.items():
        print(f"{row['highlight_target']:<10} {row['highlight_confidence']:<4} {work_id} | {row['title']} "
              f"| {row['highlight_reason']}")


def sync(args: argparse.Namespace, config: dict) -> None:
    records = highlights.HighlightRecords(StoryStore())
    rows = records.published()
    known = {row["_key"] for row in rows}
    manual = [row for row in manual_records(Ledger(args.data_root / "data" / "stories" / "ledger.jsonl"))
              if row["_key"] not in known]
    rows += manual
    works = {row["id"]: row.get("title") for row in rows
             if args.reclassify or "highlight_target" not in row} | _plan_works(args.plan)
    targets = highlights.targets_for(_library(args.data_root), works, config)
    if targets:
        records.add_targets(targets)
    changed = highlights.annotate(rows, targets, config["default"], again=args.reclassify)
    for row in changed:
        records.save(row)
    print(f"classified: {len(targets)}, records updated: {len(changed)}, manual stories added: {len(manual)}")


def mark(args: argparse.Namespace, now: datetime) -> None:
    records = highlights.HighlightRecords(StoryStore())
    everything = "all" in args.mark_highlighted
    rows = records.published(now - timedelta(days=7) if everything else None)
    changed = highlights.mark_highlighted(rows, args.mark_highlighted, now)
    for row in changed:
        records.save(row)
        print(f"marked: {row['id']} | {row.get('title') or ''} | {row.get('highlight_target') or 'not classified'}")
    if not changed:
        print("nothing to mark")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--dry-run", action="store_true", help="Classify a local plan and print it.")
    action.add_argument("--sync", action="store_true", help="Classify new Stories and fill their records.")
    action.add_argument("--mark-highlighted", nargs="+", metavar="WORK_ID",
                        help="Record that the owner added these; 'all' means every Story of the last 7 days.")
    parser.add_argument("plan", type=Path, nargs="?")
    parser.add_argument("--reclassify", action="store_true", help="With --sync: apply changed rules to old records.")
    parser.add_argument("--data-root", type=Path, default=ROOT, help="Checkout that holds data/.")
    args = parser.parse_args(argv)
    if args.dry_run and not args.plan:
        parser.error("--dry-run needs a plan.json")
    try:
        config = highlights.load_config()
        if args.dry_run:
            dry_run(args, config)
            return 0
        load_keychain_credentials(COLLECTOR_PROFILE)
        if args.sync:
            sync(args, config)
        else:
            mark(args, datetime.now(timezone.utc))
    except (StoryError, StateValidationError, OSError, ValueError, KeyError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
