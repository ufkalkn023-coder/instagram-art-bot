"""Move the continuous Feed approval to the new main commit after CI passes on main.

The owner chose fully autonomous publishing (2026-12-11): a merge to main whose CI is
green replaces the manual `manage_feed_schedule.py enable-continuous` step. The script
only acts when the sole blocker is the commit pin:

- the CI-tested commit must still be the head of main (a newer merge runs its own job);
- the schedule must report SHA_MISMATCH;
- an operator pause (`pause`/`revoke`) is never lifted.

The current cadence is kept. Prints a short JSON result; never prints credentials.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.manage_feed_schedule import GitHubEvidence  # noqa: E402
from src.feed_schedule import FeedScheduleManager  # noqa: E402


def rearm(manager: Any, github: Any, *, tested_sha: str, run_ref: str) -> dict[str, Any]:
    main_sha = github.main_sha()
    if tested_sha != main_sha:
        return {"action": "skipped", "reason": "MAIN_MOVED_ON"}
    status = manager.status(expected_sha=main_sha)
    if status.get("status") != "SHA_MISMATCH":
        return {"action": "skipped", "reason": f"STATUS_{status.get('status')}"}
    inspected = manager.inspect()
    control = inspected.get("schedule_control") or {}
    if control.get("paused"):
        return {"action": "skipped", "reason": "OPERATOR_PAUSED"}
    approval_id = manager.enable_continuous(
        expected_generation=inspected["safety_generation"],
        approved_sha=main_sha,
        main_sha=main_sha,
        review_ref=f"auto-rearm: green CI on main {main_sha[:7]} ({run_ref})",
        cadence=status["cadence"],
    )
    after = manager.status(expected_sha=main_sha)
    return {"action": "rearmed", "approval_id": approval_id, "approved_sha": main_sha,
            "status": after.get("status"), "next_attempt_at": after.get("next_attempt_at")}


def main() -> int:
    tested_sha = os.environ.get("TESTED_SHA", "").strip()
    if len(tested_sha) != 40:
        print(json.dumps({"action": "failed", "reason": "TESTED_SHA_REQUIRED"}))
        return 1
    try:
        result = rearm(FeedScheduleManager(), GitHubEvidence(), tested_sha=tested_sha,
                       run_ref=f"run {os.environ.get('CI_RUN_ID', 'unknown')}")
    except Exception as error:  # details can carry request data; report the type only
        print(json.dumps({"action": "failed", "reason": type(error).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
