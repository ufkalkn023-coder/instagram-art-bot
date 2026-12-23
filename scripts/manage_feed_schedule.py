#!/usr/bin/env python3
"""Operator-only schedule control. Inspect by default; no publication or migration."""

from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.feed_schedule import (  # noqa: E402
    FEED_REPOSITORY,
    FeedScheduleError,
    FeedScheduleManager,
    publication_stall,
)
from src.models import FeedSchedulePermit, parse_receipt_occurrence  # noqa: E402
from src.production_authorization import SCHEDULE_EVENTS  # noqa: E402
from src.publication_state import StateConflictError  # noqa: E402


class GitHubEvidence:
    """Authenticated GETs only. Incomplete or truncated evidence rejects rearming."""

    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("GITHUB_TOKEN", "")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.token:
            raise FeedScheduleError("SCHEDULE_REVIEW_GITHUB_TOKEN_REQUIRED")
        response = requests.get(
            f"https://api.github.com/repos/{FEED_REPOSITORY}/{path}",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            params=params,
            timeout=10,
            allow_redirects=False,
        )
        response.raise_for_status()
        value = response.json()
        if response.status_code != 200 or not isinstance(value, dict):
            raise FeedScheduleError("SCHEDULE_GITHUB_EVIDENCE_INVALID")
        return value

    def main_sha(self) -> str:
        value = self._get("git/ref/heads/main")
        if (
            value.get("ref") != "refs/heads/main"
            or value.get("object", {}).get("type") != "commit"
        ):
            raise FeedScheduleError("SCHEDULE_MAIN_SHA_LOOKUP_INVALID")
        return value["object"]["sha"]

    def audit_runs(self, permit: FeedSchedulePermit) -> list[dict[str, Any]]:
        """Schedule-class runs in the permit window: cron runs and Mac feed-tick dispatches."""
        rows: list[dict[str, Any]] = []
        for event in sorted(SCHEDULE_EVENTS):
            rows.extend(self._audit_event_runs(permit, event))
        return sorted(rows, key=lambda r: (r["created_at"], r["id"]))

    def _audit_event_runs(self, permit: FeedSchedulePermit, event: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        total: int | None = None
        retrieved = 0
        # GitHub caps filtered run searches at 1000; reaching the cap is unsafe.
        for page in range(1, 11):
            value = self._get(
                "actions/workflows/instagram_bot.yml/runs",
                {
                    "event": event,
                    "created": f"{permit.slot_at}..{permit.expires_at}",
                    "per_page": 100,
                    "page": page,
                },
            )
            count = value.get("total_count")
            runs = value.get("workflow_runs")
            if (
                type(count) is not int
                or count < 0
                or count >= 1000
                or total is not None
                and total != count
                or not isinstance(runs, list)
                or any(not isinstance(r, dict) for r in runs)
            ):
                raise FeedScheduleError("SCHEDULE_RUN_AUDIT_INCOMPLETE")
            total = count
            retrieved += len(runs)
            # The REST range includes expiry; such a run cannot use this permit.
            rows.extend(
                r
                for r in runs
                if parse_receipt_occurrence(r["created_at"])
                < parse_receipt_occurrence(permit.expires_at)
            )
            if page * 100 >= count:
                # Check the unfiltered count as well, including the exclusive end.
                if retrieved != count:
                    raise FeedScheduleError("SCHEDULE_RUN_AUDIT_INCOMPLETE")
                return rows
        raise FeedScheduleError("SCHEDULE_RUN_AUDIT_INCOMPLETE")


def _positive_hours(value: str) -> int:
    try:
        hours = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None
    if hours < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return hours


def _with_posting_hours(value: dict, *, now: datetime) -> dict:
    """Readiness only: READY may become WAITING_PREFERRED_HOUR; any error keeps READY."""
    from src.insights_storage import InsightsStorage
    from src.posting_hours import apply_posting_hours

    def load_days():
        archive, _ = InsightsStorage().load_follower_activity()
        return archive.get("days") or []

    return apply_posting_hours(value, str(value.get("cadence") or ""), now=now, load_days=load_days)


def main(
    argv: list[str] | None = None,
    *,
    manager: FeedScheduleManager | None = None,
    github: GitHubEvidence | None = None,
    now: datetime | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("inspect")
    status = commands.add_parser("status")
    status.add_argument("--expected-sha")
    status.add_argument("--github-output", action="store_true")
    status.add_argument(
        "--posting-hours", action="store_true",
        help="Hold READY until the busiest follower hour inside the six-hour window (src/posting_hours.py).",
    )
    status.add_argument("--github-summary", action="store_true")
    status.add_argument(
        "--fail-if-quiet-hours",
        type=_positive_hours,
        help="Exit non-zero when no Feed publication succeeded within this many hours",
    )
    for command in ("arm", "enable-continuous", "pause", "revoke", "acknowledge"):
        sub = commands.add_parser(command)
        sub.add_argument("--apply", action="store_true", required=True)
        sub.add_argument("--expected-generation", type=int, required=True)
        if command in {"pause", "revoke"}:
            sub.add_argument("--reason", required=True)
        else:
            sub.add_argument("--evidence-ref", required=True)
        if command == "arm":
            sub.add_argument("--approved-sha", required=True)
            sub.add_argument("--slot", required=True)
            sub.add_argument("--expires-at", required=True)
        elif command == "enable-continuous":
            sub.add_argument("--approved-sha", required=True)
            sub.add_argument(
                "--cadence", choices=("daily_utc1717", "daily_once_utc1717", "hourly_utc17", "six_hourly_utc17"),
                default="daily_utc1717",
            )
    close = commands.add_parser(
        "close-unpublished",
        help="Release an AMBIGUOUS publication you checked is not on the profile (dry run without --apply)")
    close.add_argument("--apply", action="store_true")
    close.add_argument("--publication-id", required=True)
    close.add_argument("--expected-generation", type=int, required=True)
    close.add_argument("--evidence-ref", required=True, help="What you looked at, and when")
    args = parser.parse_args(argv)
    try:
        manager = manager or FeedScheduleManager()
        github = github or GitHubEvidence()
        if args.command in {None, "inspect"}:
            print(json.dumps(manager.inspect(now=now), sort_keys=True, indent=2))
        elif args.command == "status":
            value = manager.status(expected_sha=args.expected_sha, now=now)
            if args.posting_hours:
                value = _with_posting_hours(value, now=now or datetime.now(timezone.utc))
            ready, state = value.get("ready"), value.get("status")
            if (
                type(ready) is not bool or not isinstance(state, str)
                or not re.fullmatch(r"[A-Z][A-Z_]*", state)
                or ready != (state == "READY")
            ):
                raise FeedScheduleError("FEED_STATUS_RESULT_INVALID")
            if args.github_output:
                output_path = os.environ.get("GITHUB_OUTPUT")
                if not output_path:
                    raise FeedScheduleError("FEED_STATUS_GITHUB_OUTPUT_REQUIRED")
                with Path(output_path).open("a", encoding="utf-8") as output:
                    output.write(f"ready={str(ready).lower()}\nstatus={state}\n")
            if args.github_summary:
                summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
                run_id = os.environ.get("GITHUB_RUN_ID", "")
                if not summary_path or not re.fullmatch(r"[1-9][0-9]*", run_id):
                    raise FeedScheduleError("FEED_STATUS_GITHUB_SUMMARY_CONTEXT_REQUIRED")
                confirmed = value.get("last_successful_feed_run_id") == int(run_id)
                headline = (
                    "Instagram publication confirmed" if confirmed
                    else "No confirmed Instagram publication for this run"
                )
                with Path(summary_path).open("a", encoding="utf-8") as summary:
                    summary.write(f"### {headline}\n\n")
                    summary.write("Read-only receipt and schedule verification:\n\n```json\n")
                    summary.write(json.dumps(value, sort_keys=True, indent=2))
                    summary.write("\n```\n")
            print(json.dumps(value, sort_keys=True, indent=2))
            if args.fail_if_quiet_hours is not None:
                alert = publication_stall(
                    value,
                    now=now or datetime.now().astimezone(),
                    max_quiet=timedelta(hours=args.fail_if_quiet_hours),
                )
                if alert is not None:
                    if os.environ.get("GITHUB_ACTIONS") == "true":
                        print(f"::error title=Feed publication stalled::{alert}")
                    print(alert, file=sys.stderr)
                    return 1
        elif args.command == "close-unpublished":
            from src.publication_reconciliation import close_unpublished

            print(json.dumps(close_unpublished(
                publication_id=args.publication_id,
                expected_generation=args.expected_generation,
                evidence=args.evidence_ref,
                account_id=os.environ.get("INSTAGRAM_ACCOUNT_ID", ""),
                access_token=os.environ.get("INSTAGRAM_ACCESS_TOKEN", ""),
                apply=args.apply,
                now=now,
            ), sort_keys=True))
        elif args.command == "arm":
            permit_id = manager.arm(
                expected_generation=args.expected_generation,
                approved_sha=args.approved_sha,
                main_sha=github.main_sha(),
                slot=parse_receipt_occurrence(args.slot),
                expires_at=parse_receipt_occurrence(args.expires_at),
                review_ref=args.evidence_ref,
                now=now,
            )
            print(json.dumps({"armed_permit_id": permit_id}, sort_keys=True))
        elif args.command == "acknowledge":
            manager.acknowledge(
                expected_generation=args.expected_generation,
                evidence_ref=args.evidence_ref,
                audit_runs=github.audit_runs,
                now=now,
            )
        elif args.command == "enable-continuous":
            approval_id = manager.enable_continuous(
                expected_generation=args.expected_generation,
                approved_sha=args.approved_sha,
                main_sha=github.main_sha(),
                review_ref=args.evidence_ref,
                cadence=args.cadence,
                now=now,
            )
            print(json.dumps({"continuous_approval_id": approval_id}, sort_keys=True))
        else:
            operation = manager.pause if args.command == "pause" else manager.revoke
            operation(
                expected_generation=args.expected_generation,
                reason=args.reason,
                now=now,
            )
        return 0
    except Exception as error:
        # Do not include SDK/request exception details that could carry credentials.
        detail = (
            str(error)
            if isinstance(error, (FeedScheduleError, StateConflictError))
            else type(error).__name__
        )
        print(f"SCHEDULE_CONTROL_FAILED: {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
