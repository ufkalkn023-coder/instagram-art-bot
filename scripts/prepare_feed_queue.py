#!/usr/bin/env python3
"""Read-only check of the prepared Feed stock and the schedule gate; writes no queue entry."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.feed_queue import PreparedFeedQueue  # noqa: E402
from src.feed_schedule import FeedScheduleManager  # noqa: E402
from src.publication_state import PublicationStateStore  # noqa: E402
from src.r2_feed_queue import R2PreparedFeedQueue  # noqa: E402
from src.feed_content_policy import resolve_content_mode  # noqa: E402


def _refill_decision(remote: R2PreparedFeedQueue, expected_sha: str, *, early: bool = False) -> dict:
    decision = remote.stock_status() if early else remote.refill_status()
    if not decision['refill_needed']:
        return decision
    store = PublicationStateStore(config=remote.config, client=remote.client)
    schedule = FeedScheduleManager(store).status(expected_sha=expected_sha)
    status = schedule.get('status')
    if (status not in {'READY', 'WAITING_COOLDOWN', 'WAITING_FAILURE_BACKOFF', 'WAITING_WINDOW'}
            or schedule.get('approved_sha') != expected_sha):
        return {'refill_needed': False, 'reason': f'SCHEDULE_{status or "UNKNOWN"}'}
    if schedule.get('next_format') not in {'single', 'carousel'}:
        raise RuntimeError('Refill has no verified next Feed format')
    if early and decision.get('first_retained_format') not in {None, schedule['next_format']}:
        return {'refill_needed': False, 'reason': 'SCHEDULE_RETAINED_FORMAT_MISMATCH'}
    return {**decision, 'next_format': decision.get('next_format') or schedule['next_format']}


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--status", action="store_true", help="Read the manifest only")
    modes.add_argument("--check-refill", action="store_true", help="Read-only R2 queue and exact-SHA schedule gate")
    parser.add_argument("--early", action="store_true", help="Also report a refill when at most two fresh READY entries remain")
    parser.add_argument("--expected-sha", default=os.environ.get('GITHUB_SHA'))
    parser.add_argument("--github-output", action="store_true", help="Emit the read-only refill gate to GITHUB_OUTPUT")
    parser.add_argument("--r2", action="store_true", help="Read the private R2 queue instead of the local one")
    parser.add_argument("--skip-keychain", action="store_true", help="Required by --check-refill: credentials come from the environment")
    args = parser.parse_args(argv)
    if args.early and not args.check_refill:
        parser.error("--early requires --check-refill")
    if args.check_refill and (not args.r2 or not args.skip_keychain
                              or not re.fullmatch(r'[0-9a-f]{40}', args.expected_sha or '')):
        parser.error('--check-refill requires --r2 --skip-keychain and an exact --expected-sha')
    if args.github_output and not args.check_refill:
        parser.error('--github-output requires --check-refill')
    try:
        content_mode = resolve_content_mode()
        remote = R2PreparedFeedQueue(args.directory / '.remote-read') if args.r2 else None
        if args.status:
            queue = remote if remote is not None else PreparedFeedQueue(args.directory)
            print(json.dumps(queue.status(), indent=2))
            return 0
        decision = _refill_decision(remote, args.expected_sha, early=args.early)
        if (content_mode == 'automatic'
                and decision['reason'] in {'EMPTY', 'EXHAUSTED', 'EXPIRED', 'READY_PRESENT', 'LOW_STOCK'}):
            packages = remote._read_manifest()[0]['packages']
            eligible = [item for item in packages if item['state'] == 'READY'
                        and item['content'].get('content_kind', 'legacy') in {'legacy', 'carousel_info_slides'}
                        and item['content'].get('publication_format') == 'carousel']
            decision = {**decision, 'refill_needed': False,
                        'reason': 'CAROUSEL_STOCK_PRESENT' if eligible else 'ON_DEMAND_GENERATION_AVAILABLE',
                        'ready_carousel_count': len(eligible),
                        'on_demand_generation': True}
        if args.github_output:
            output = os.environ.get('GITHUB_OUTPUT')
            if not output:
                raise ValueError('GITHUB_OUTPUT is missing')
            with Path(output).open('a', encoding='utf-8') as handle:
                handle.write(f"refill_needed={str(decision['refill_needed']).lower()}\n")
        print(json.dumps(decision, indent=2))
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Feed queue check failed ({type(error).__name__}); nothing was written\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
