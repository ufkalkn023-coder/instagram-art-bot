#!/usr/bin/env python3
"""Store an approved Story plan and publish its Stories on time (see docs/STORIES.md).

    .venv/bin/python scripts/story_schedule.py code output/stories/<plan>/plan.json
    .venv/bin/python scripts/story_schedule.py upload output/stories/<plan>/plan.json --confirm <code>
    .venv/bin/python scripts/story_schedule.py status
    .venv/bin/python scripts/story_schedule.py run --dry-run
    .venv/bin/python scripts/story_schedule.py insights

``run`` without ``--dry-run`` posts to the live account; ``.github/workflows/instagram_stories.yml``
calls it when ARTFOLIO_STORY_SCHEDULE_ENABLED is ``true``. ``insights`` only reads: it stores the
metrics of the live Stories before Meta drops them.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import story_schedule as schedule  # noqa: E402
from src.instagram_poster import InstagramAPIError  # noqa: E402
from src.instagram_stories import StoryError  # noqa: E402
from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials  # noqa: E402
from src.publication_state import StateValidationError  # noqa: E402


def _now(args: argparse.Namespace) -> datetime:
    return args.now or datetime.now(timezone.utc)


def _aware(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError("give the time with its UTC offset")
    return moment


def cmd_code(args: argparse.Namespace) -> None:
    raw = args.plan.read_bytes()
    stories = schedule.parse_plan(raw)
    print(f"{len(stories)} stories, {stories[0].at.isoformat()} to {stories[-1].at.isoformat()}\n"
          f"confirm: {schedule.plan_code(raw)}")


def cmd_upload(args: argparse.Namespace) -> None:
    print(f"stored: {schedule.upload_plan(args.plan, args.confirm, schedule.StoryStore())} stories")


def cmd_status(args: argparse.Namespace) -> None:
    rows = schedule.plan_status(schedule.StoryStore(), _now(args))
    print(", ".join(f"{state}: {count}" for state, count in sorted(Counter(s for _, s in rows).items())) or "no plan")
    for story, state in rows:
        if state not in ("waiting", "published"):
            print(f"{state} | {story.at.isoformat()} | {story.work_id} | {story.title}")
    waiting = next((story for story, state in rows if state == "waiting"), None)
    if waiting:
        print(f"next: {waiting.at.isoformat()} | {waiting.title}")


def cmd_run(args: argparse.Namespace) -> None:
    account_id = os.environ.get("INSTAGRAM_ACCOUNT_ID", "").strip()
    access_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()
    if not args.dry_run:
        if args.now:
            raise StoryError("--now is only for --dry-run and status.")
        if not account_id or not access_token:
            raise StoryError("INSTAGRAM_ACCOUNT_ID and INSTAGRAM_ACCESS_TOKEN must both be set.")
    outcome = schedule.publish_due(schedule.StoryStore(), _now(args), account_id=account_id,
                                   access_token=access_token, dry_run=args.dry_run)
    if outcome is None:
        print("no story due")
        return
    story, media_id = outcome
    print(f"{'would publish' if media_id is None else f'published {media_id}'}: {story.work_id} | {story.title}")


def cmd_insights(args: argparse.Namespace) -> None:
    # Imported here so that nothing in the measuring code can stop ``run`` from publishing.
    from src import instagram_insights, story_insights

    try:
        client = instagram_insights.InstagramInsightsClient()
        outcome = story_insights.collect(schedule.StoryStore(), client, datetime.now(timezone.utc))
    except instagram_insights.InstagramInsightsError as error:
        raise StoryError(f"Story insights could not start: {error}") from None
    # No metric and no hint of the audience's size: the workflow log is public.
    print(f"story insights: {outcome.live} live, {outcome.stored} read, {outcome.failed} failed")
    if outcome.failed or not outcome.listed:
        raise StoryError("Some Stories could not be measured; the next hourly run tries again.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    code = commands.add_parser("code", help="Check a local plan and print its approval code.")
    code.add_argument("plan", type=Path)
    code.set_defaults(run=cmd_code)
    upload = commands.add_parser("upload", help="Store a plan the owner approved; posts nothing.")
    upload.add_argument("plan", type=Path)
    upload.add_argument("--confirm", required=True)
    upload.set_defaults(run=cmd_upload)
    status = commands.add_parser("status", help="Show what was posted, missed or failed, and what is next.")
    status.add_argument("--now", type=_aware)
    status.set_defaults(run=cmd_status)
    run = commands.add_parser("run", help="Publish the Story that is due, if any.")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--now", type=_aware, help="Pretend it is this time (dry run only).")
    run.set_defaults(run=cmd_run)
    insights = commands.add_parser("insights", help="Store the metrics of the live Stories; posts nothing.")
    insights.set_defaults(run=cmd_insights)
    args = parser.parse_args(argv)
    try:
        if args.command != "code" and not os.environ.get("GITHUB_ACTIONS"):
            load_keychain_credentials(COLLECTOR_PROFILE)
        args.run(args)
    except (StoryError, InstagramAPIError, StateValidationError, OSError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    raise SystemExit(main())
