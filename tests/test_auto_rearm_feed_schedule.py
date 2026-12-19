from pathlib import Path

import yaml

from scripts.auto_rearm_feed_schedule import MAX_WAITS, WAIT_SECONDS, rearm, rearm_when_idle
from src.publication_state import StateConflictError

SHA = "a" * 40
OLD = "b" * 40


class FakeGitHub:
    def __init__(self, sha=SHA):
        self.sha = sha

    def main_sha(self):
        return self.sha


class FakeManager:
    def __init__(self, status="SHA_MISMATCH", paused=False):
        self.state = status
        self.paused = paused
        self.enabled = []

    def status(self, *, expected_sha):
        return {"status": self.state, "cadence": "daily_once_utc1717",
                "next_attempt_at": "2026-12-11T17:17:00Z"}

    def inspect(self):
        return {"safety_generation": 7, "schedule_control": {"paused": self.paused}}

    def enable_continuous(self, **kwargs):
        self.enabled.append(kwargs)
        self.state = "WAITING_WINDOW"
        return "approval-1"


def test_rearms_only_the_tested_head_of_main_and_keeps_cadence():
    manager = FakeManager()
    result = rearm(manager, FakeGitHub(), tested_sha=SHA, run_ref="run 1")
    assert result["action"] == "rearmed" and result["status"] == "WAITING_WINDOW"
    call = manager.enabled[0]
    assert call["approved_sha"] == call["main_sha"] == SHA
    assert call["expected_generation"] == 7 and call["cadence"] == "daily_once_utc1717"


def test_skips_when_main_moved_on_after_the_tested_commit():
    manager = FakeManager()
    assert rearm(manager, FakeGitHub(OLD), tested_sha=SHA, run_ref="r")["reason"] == "MAIN_MOVED_ON"
    assert manager.enabled == []


def test_never_lifts_an_operator_pause():
    manager = FakeManager(paused=True)
    assert rearm(manager, FakeGitHub(), tested_sha=SHA, run_ref="r")["reason"] == "OPERATOR_PAUSED"
    assert manager.enabled == []


def test_does_nothing_unless_the_commit_pin_is_the_blocker():
    for state in ("ATTEMPT_ACTIVE", "WAITING_WINDOW", "BLOCKED"):
        manager = FakeManager(status=state)
        assert rearm(manager, FakeGitHub(), tested_sha=SHA, run_ref="r")["action"] == "skipped"
        assert manager.enabled == []


class BusyManager(FakeManager):
    """ATTEMPT_ACTIVE for ``busy`` looks, then blocked only by the commit pin."""

    def __init__(self, busy, conflicts=0):
        super().__init__()
        self.busy, self.conflicts = busy, conflicts

    def status(self, *, expected_sha):
        if self.busy:
            self.busy -= 1
            return {"status": "ATTEMPT_ACTIVE"}
        return super().status(expected_sha=expected_sha)

    def enable_continuous(self, **kwargs):
        if self.conflicts:
            self.conflicts -= 1
            raise StateConflictError("generation changed")
        return super().enable_continuous(**kwargs)


def test_waits_for_an_open_attempt_and_retries_a_conflict():
    manager, waits = BusyManager(busy=3, conflicts=1), []
    result = rearm_when_idle(manager, FakeGitHub(), tested_sha=SHA, run_ref="r", sleep=waits.append)
    assert result["action"] == "rearmed" and len(manager.enabled) == 1
    assert waits == [WAIT_SECONDS] * 4


def test_an_attempt_that_never_closes_fails_loudly_and_a_newer_merge_ends_the_wait():
    stuck = rearm_when_idle(BusyManager(busy=10**6), FakeGitHub(), tested_sha=SHA, run_ref="r", sleep=lambda _: None)
    assert stuck == {"action": "failed", "reason": "STATUS_ATTEMPT_ACTIVE"}
    assert MAX_WAITS * WAIT_SECONDS > 45 * 60  # outlasts a whole publishing job
    github = FakeGitHub()

    def merge_lands(_):
        github.sha = OLD
    moved = rearm_when_idle(BusyManager(busy=10**6), github, tested_sha=SHA, run_ref="r", sleep=merge_lands)
    assert moved == {"action": "skipped", "reason": "MAIN_MOVED_ON"}


def test_workflow_runs_after_green_ci_on_main_in_its_own_group():
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "auto_rearm_feed_schedule.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    trigger = workflow[True]["workflow_run"] if True in workflow else workflow["on"]["workflow_run"]
    assert trigger == {"workflows": ["CI"], "types": ["completed"], "branches": ["main"]}
    job = workflow["jobs"]["rearm"]
    # In the publishers' group a newer tick cancelled this job while it waited (audit O3).
    assert "concurrency" not in workflow
    assert job["concurrency"] == {"group": "feed-rearm", "cancel-in-progress": True}
    assert job["timeout-minutes"] * 60 > MAX_WAITS * WAIT_SECONDS
    assert "conclusion == 'success'" in job["if"] and "event == 'push'" in job["if"]
    text = path.read_text(encoding="utf-8")
    assert "INSTAGRAM" not in text
