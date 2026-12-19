"""An attempt whose outcome is not recorded locks the Feed (audit O5, 2026-12-19)."""

from __future__ import annotations

from datetime import timedelta

import pytest

import main
from src import feed_schedule
from src.ops_watchdog import schedule_alarms
from src.publication_state import StateWriteUncertainError
from tests.test_continuous_feed_schedule import continuous_runtime
from tests.test_feed_schedule import NOW, SHA, auth, manager


@pytest.fixture
def attempt(monkeypatch):
    """An admitted attempt and the real manager; ``attempt.writes`` scripts the state writes."""
    store, client, _ = continuous_runtime(monkeypatch)
    schedule = manager(store)
    schedule.admit(auth(), now=NOW)
    monkeypatch.setattr(feed_schedule, "FeedScheduleManager", lambda: schedule)
    waits = []
    monkeypatch.setattr(main.time, "sleep", waits.append)
    real, script = store.update_safety, []

    def update(payload, etag):
        step = script.pop(0) if script else "ok"
        if step in ("ok", "landed"):
            real(payload, etag)
        if step != "ok":
            raise StateWriteUncertainError("timeout")

    monkeypatch.setattr(store, "update_safety", update)
    return type("Attempt", (), {"store": store, "schedule": schedule, "waits": waits, "script": script})


def _outcome(attempt):
    return attempt.store.load_safety()[0].feed_schedule_control.permits[-1].outcome


@pytest.mark.parametrize("script", [["lost"], ["lost", "lost"], ["landed"]])
def test_a_passing_failure_does_not_keep_the_lock(attempt, script):
    attempt.script[:] = script
    assert main._record_schedule_outcome(auth(), interrupted=None)
    assert _outcome(attempt).classification == "DEFINITIVE_FAILURE"
    assert attempt.waits == list(main.OUTCOME_RETRY_SECONDS[:len(script)])


def test_a_lasting_failure_is_reported_and_the_watchdog_can_date_it(attempt):
    attempt.script[:] = ["lost"] * 3
    assert not main._record_schedule_outcome(auth(), interrupted=None)
    status = attempt.schedule.status(expected_sha=SHA, now=NOW)
    assert status["status"] == "ATTEMPT_ACTIVE"
    assert [a.code for a in schedule_alarms(now=NOW + timedelta(hours=2), schedule=status, head_committed_at=None)] \
        == ["SCHEDULE_ATTEMPT_STUCK"]


def test_a_refused_outcome_is_not_retried(attempt):
    assert not main._record_schedule_outcome(auth(999), interrupted=None)  # another run owns the attempt
    assert attempt.waits == [] and _outcome(attempt) is None
