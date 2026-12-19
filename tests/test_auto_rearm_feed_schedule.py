from pathlib import Path

import pytest
import yaml

from scripts.auto_rearm_feed_schedule import MAX_WAITS, WAIT_SECONDS, rearm, rearm_when_idle
from src import history_tracker
from src.feed_schedule import FeedScheduleError
from src.publication_state import StateConflictError
from tests.test_continuous_feed_schedule import continuous_runtime
from tests.test_feed_schedule import NOW, auth, manager, reserve

SHA = "a" * 40
OLD = "b" * 40
NEW = "c" * 40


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


# ---------------------------------------------------------------- beside a real attempt (audit O3)
class Attempt:
    """One scheduled attempt on the real schedule and history; each ``step()`` is its next write."""

    def __init__(self, monkeypatch):
        self.store, _, _ = continuous_runtime(monkeypatch)
        self.schedule = manager(self.store)
        self.steps = iter([self.admit, self.reserve, self.publish, self.confirm, self.close])
        self.seen = []

    def step(self, _=None):
        self.seen.append(self.schedule.status(expected_sha=NEW, now=NOW)["status"])
        next(self.steps)()

    def admit(self):
        self.schedule.admit(auth(), now=NOW)

    def reserve(self):
        self.publication_id = reserve()
        self.works = [r["id"] for r in self.store.load_safety()[0].active_publication_state.posted_artworks
                      if r["publication_id"] == self.publication_id]

    def publish(self):
        history_tracker.start_publication_attempt(self.works, "container", (), authorization=auth(),
                                                  expected_publication_id=self.publication_id)

    def confirm(self):
        history_tracker.record_publish_response(self.works, "media", expected_publication_id=self.publication_id)
        history_tracker.confirm_carousel_publication(self.works[0], self.works[1:], "media",
                                                     publication_id=self.publication_id)

    def close(self):
        self.schedule.record_outcome(auth(), now=NOW)


@pytest.mark.parametrize("done", [1, 2, 3, 4])
def test_the_approval_moves_after_an_attempt_met_in_any_phase(monkeypatch, done):
    attempt = Attempt(monkeypatch)
    for _ in range(done):
        attempt.step()
    result = rearm_when_idle(attempt.schedule, FakeGitHub(NEW), tested_sha=NEW, run_ref="r", sleep=attempt.step)
    assert result["action"] == "rearmed", (result, attempt.seen)
    control = attempt.store.load_safety()[0].feed_schedule_control
    assert control.continuous_approvals[-1].approved_sha == NEW
    assert control.permits[-1].status == "SUCCESS"  # the attempt itself was not disturbed
    assert done > 2 or "BLOCKED" in attempt.seen


def test_an_attempt_that_never_closes_fails_loudly(monkeypatch):
    attempt, waits = Attempt(monkeypatch), []
    attempt.step()
    attempt.step()
    result = rearm_when_idle(attempt.schedule, FakeGitHub(NEW), tested_sha=NEW, run_ref="r", sleep=waits.append)
    assert result == {"action": "failed", "reason": "STATUS_BLOCKED"}
    assert len(waits) == MAX_WAITS and MAX_WAITS * WAIT_SECONDS > 45 * 60  # outlasts a publishing job


def test_passing_errors_are_tried_again_and_a_newer_merge_ends_the_wait():
    class Flaky(FakeManager):
        errors = [StateConflictError("changed"), FeedScheduleError("unresolved"), OSError("network")]

        def status(self, *, expected_sha):
            if self.errors:
                raise self.errors.pop(0)
            return super().status(expected_sha=expected_sha)

    manager_, waits = Flaky(), []
    assert rearm_when_idle(manager_, FakeGitHub(), tested_sha=SHA, run_ref="r", sleep=waits.append)["action"] == "rearmed"
    assert waits == [WAIT_SECONDS] * 3
    github = FakeGitHub()

    def merge_lands(_):
        github.sha = OLD
    moved = rearm_when_idle(FakeManager(status="BLOCKED"), github, tested_sha=SHA, run_ref="r", sleep=merge_lands)
    assert moved == {"action": "skipped", "reason": "MAIN_MOVED_ON"}


def test_workflow_runs_after_green_ci_on_main_and_nothing_cancels_it():
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "auto_rearm_feed_schedule.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    trigger = workflow[True]["workflow_run"] if True in workflow else workflow["on"]["workflow_run"]
    assert trigger == {"workflows": ["CI"], "types": ["completed"], "branches": ["main"]}
    job = workflow["jobs"]["rearm"]
    # In a group, a newer tick or an older commit's late CI cancelled this job for good (audit O3).
    assert "concurrency" not in workflow and "concurrency" not in job
    assert job["timeout-minutes"] * 60 > MAX_WAITS * WAIT_SECONDS
    assert "conclusion == 'success'" in job["if"] and "event == 'push'" in job["if"]
    text = path.read_text(encoding="utf-8")
    assert "INSTAGRAM" not in text
