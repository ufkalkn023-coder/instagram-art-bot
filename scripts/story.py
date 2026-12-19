#!/usr/bin/env python3
"""Make an Instagram Story from a library work, show it, and publish it once the owner approves.

    .venv/bin/python scripts/story.py find hammershoi evening
    .venv/bin/python scripts/story.py render smk_KMS1808 --title "Evening in the Drawing Room"
    .venv/bin/python scripts/story.py publish smk_KMS1808 --confirm 1a2b3c4d
    .venv/bin/python scripts/story.py status

Only ``publish`` posts. Its ``--confirm`` code is printed by ``render`` and belongs to that exact
image, so run it only after the owner has seen the draft and said yes. See docs/STORIES.md.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import instagram_poster, instagram_stories as stories  # noqa: E402
from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials  # noqa: E402


def _library(root: Path) -> Path:
    return root / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"


def _drafts(root: Path) -> Path:
    return root / "output" / "stories"


def _ledger(root: Path) -> stories.Ledger:
    return stories.Ledger(root / "data" / "stories" / "ledger.jsonl")


def _local_image(root: Path, work: stories.Work) -> Path:
    """The cached museum image, downloaded under the museum's own rules when it is missing."""
    from src.curatorial_selector import _ensure_cached_image_with_reason

    pool, cache = root / "data" / "pool" / "images", root / "output" / "image_cache"
    item = {"canonical_id": work.canonical_id, "image_url": work.image_url}
    ok, reason = _ensure_cached_image_with_reason(
        item, cache_dir=pool, allow_download=True, cache_dirs=(pool, cache))
    path = item.get("image_path") or item.get("local_path")
    if not ok or not path:
        raise stories.StoryError(f"No usable image for {work.canonical_id} ({reason or 'unknown reason'}).")
    return Path(path)


def _credentials() -> tuple[str, str]:
    load_keychain_credentials(COLLECTOR_PROFILE)
    account_id = os.environ.get("INSTAGRAM_ACCOUNT_ID", "").strip()
    access_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()
    if not account_id or not access_token:
        raise stories.StoryError("The Instagram account or token is not in the Keychain.")
    return account_id, access_token


def cmd_find(args: argparse.Namespace) -> None:
    works = stories.search_works(_library(args.data_root), " ".join(args.words), args.limit)
    for work in works:
        print(f"{work.canonical_id} | {work.title} | {work.artist}, {work.date} | {work.museum}")
    if not works:
        print("No publish-ready work matches.")


def cmd_render(args: argparse.Namespace) -> None:
    work = stories.load_work(_library(args.data_root), args.work_id)
    image = _local_image(args.data_root, work)
    shown = replace(work, **{key: value for key in ("title", "artist", "museum") if (value := getattr(args, key))})
    path, code = stories.save_draft(stories.render_story(image, shown), shown, _drafts(args.data_root))
    print(f"draft: {path}\nconfirm: {code}")
    last = _ledger(args.data_root).last().get(work.canonical_id)
    if last:
        print(f"earlier attempt: {last['state']} at {last['at']}")


def cmd_publish(args: argparse.Namespace) -> None:
    account_id, access_token = _credentials()
    media_id = stories.publish_story(
        _drafts(args.data_root) / f"{args.work_id}.jpg", args.confirm, _ledger(args.data_root),
        account_id=account_id, access_token=access_token, again=args.again)
    print(f"published: {media_id}")
    try:
        print(f"link: {instagram_poster.get_instagram_permalink(media_id, access_token) or 'not available'}")
    except instagram_poster.InstagramAPIError:
        print("link: not available")


def cmd_status(args: argparse.Namespace) -> None:
    account_id, access_token = _credentials()
    for row in stories.resolve_unknown(_ledger(args.data_root), access_token):
        print(f"still unknown: {row['canonical_id']} since {row['at']} (container {row['container_status']})")
    live = instagram_poster.get_live_stories(account_id, access_token)
    print(f"live stories: {len(live)}")
    for story in live:
        print(f"{story.get('timestamp')} | {story.get('media_type')} | {story.get('permalink')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-root", type=Path, default=ROOT, help="Checkout that holds data/ and output/.")
    commands = parser.add_subparsers(dest="command", required=True)

    find = commands.add_parser("find", help="Search the publish-ready library by title and artist.")
    find.add_argument("words", nargs="+")
    find.add_argument("--limit", type=int, default=10)
    find.set_defaults(run=cmd_find)

    render = commands.add_parser("render", help="Write a local draft; nothing leaves this Mac.")
    render.add_argument("work_id")
    render.add_argument("--title", help="Shorter title for the label.")
    render.add_argument("--artist", help="Artist line, for example without a role prefix.")
    render.add_argument("--museum", help="Museum line for the label, for example with the city.")
    render.set_defaults(run=cmd_render)

    publish = commands.add_parser("publish", help="Post an approved draft to the live account.")
    publish.add_argument("work_id")
    publish.add_argument("--confirm", required=True, help="The code render printed for the approved image.")
    publish.add_argument("--again", action="store_true", help="Allow a work that was already a Story.")
    publish.set_defaults(run=cmd_publish)

    status = commands.add_parser("status", help="Settle unknown attempts and list the live Stories.")
    status.set_defaults(run=cmd_status)

    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (stories.StoryError, instagram_poster.InstagramAPIError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    raise SystemExit(main())
