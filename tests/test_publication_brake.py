"""Two report days without a publication must really stop publishing (audit finding O7, 2026-12-19)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from scripts import report_feed_daily as rfd
from scripts.auto_rearm_feed_schedule import rearm
from src.autopilot import BRAKE_KEY, LocalStateStore, engage_brake
from src.feed_schedule import FeedScheduleError
from tests.test_continuous_feed_schedule import continuous_runtime
from tests.test_feed_schedule import NOW, SHA, auth, manager

NEW_SHA = "b" * 40


@pytest.fixture
def day(monkeypatch, tmp_path):
    """A real continuous schedule and brake store; ``day(at)`` runs the real report job."""
    schedule_store, _, _ = continuous_runtime(monkeypatch)
    schedule = manager(schedule_store)
    store = LocalStateStore(tmp_path / "state")
    store.write(rfd.STREAK_KEY, {"last_report_date": "2000-01-01", "days_without_publication": 1,
                                 "scheduler_missed_days": 0}, None)
    monkeypatch.setattr(rfd, "publish_step_ran_since", lambda since: True)
    monkeypatch.setattr(rfd, "worker_ticks_since", lambda since: 1)

    def report(at, *, sha=SHA, history=()):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return at

        def inputs(expected_sha, now):
            return ({"history": list(history), "stock": {"stock_days": 9, "ready_count": 9}, "production": None,
                     "brake": store.read(BRAKE_KEY)[0], "library": None, "spec_writer": None, "backup": None,
                     "schedule": schedule.status(expected_sha=expected_sha, now=now),
                     "audience": None, "cadence": None, "cover": None, "followers": None}, store, schedule)

        monkeypatch.setattr(rfd, "datetime", Clock)
        monkeypatch.setattr(rfd, "r2_inputs", inputs)
        output = tmp_path / "report.md"
        assert rfd.main(["--r2", "--apply-brake", "--expected-sha", sha, "--output", str(output)]) == 0
        return output.read_text(encoding="utf-8")

    report.schedule, report.store = schedule, store
    return report


def _failed_attempt(schedule):
    schedule.admit(auth(), now=NOW)
    schedule.record_outcome(auth(), now=NOW)


def _paused(schedule, at):
    return schedule.status(now=at)["status"] == "PAUSED"


def test_brake_pauses_a_schedule_that_waits_out_a_failed_attempt(day):
    """Once a day the backoff lasts 24 hours, so this is the state every morning report sees."""
    _failed_attempt(day.schedule)
    morning = NOW + timedelta(hours=12)
    assert day.schedule.status(expected_sha=SHA, now=morning)["status"] == "WAITING_FAILURE_BACKOFF"
    text = day(morning)
    assert day.store.read(BRAKE_KEY)[0]["reason"] == "NO_PUBLICATION_2_DAYS"
    assert _paused(day.schedule, morning) and "zamanlayıcı duraklatılmıştır" in text
    tomorrow = NOW + timedelta(days=1)
    with pytest.raises(FeedScheduleError, match="SCHEDULE_NOT_ARMED"):
        day.schedule.admit(auth(789, created_at=tomorrow), now=tomorrow)


def test_brake_pauses_behind_a_sha_mismatch_and_the_rearm_respects_it(day):
    at = NOW + timedelta(hours=12)
    assert day.schedule.status(expected_sha=NEW_SHA, now=at)["status"] == "SHA_MISMATCH"
    assert "zamanlayıcı duraklatılmıştır" in day(at, sha=NEW_SHA)
    github = type("GitHub", (), {"main_sha": lambda self: NEW_SHA})()
    assert rearm(day.schedule, github, tested_sha=NEW_SHA, run_ref="run 1") == {
        "action": "skipped", "reason": "OPERATOR_PAUSED"}


def test_a_brake_engaged_by_failed_packages_does_not_hide_the_pause(day):
    engage_brake(day.store, reason="GATE_FAILED_CONSECUTIVELY", detail="3 in a row", by="autopilot", now=NOW)
    day(NOW + timedelta(hours=12))
    assert _paused(day.schedule, NOW + timedelta(hours=12))
    assert day.store.read(BRAKE_KEY)[0]["reason"] == "GATE_FAILED_CONSECUTIVELY"


def test_a_failed_pause_is_reported_and_made_up_for_the_next_day(day, monkeypatch):
    at, real = NOW + timedelta(hours=12), day.schedule.pause

    def broken(**_):
        raise RuntimeError("R2 conflict")

    monkeypatch.setattr(day.schedule, "pause", broken)
    text = day(at)
    assert "Fren devrede ama yayın duraklatılamadı (RuntimeError)" in text
    assert "zamanlayıcı duraklatılmadı (durumu: " in text and "duraklatılmıştır" not in text
    monkeypatch.setattr(day.schedule, "pause", real)
    day(at + timedelta(days=1))
    assert _paused(day.schedule, at + timedelta(days=1))


def test_an_open_attempt_is_left_alone_and_the_report_says_so(day):
    day.schedule.admit(auth(), now=NOW)  # still running, or never closed
    text = day(NOW + timedelta(minutes=10))
    assert "zamanlayıcı duraklatılmadı (durumu: ATTEMPT_ACTIVE)" in text
    assert not day.schedule.inspect()["schedule_control"]["paused"]


def test_a_publication_keeps_the_schedule_running_even_with_the_brake_on(day):
    engage_brake(day.store, reason="GATE_FAILED_CONSECUTIVELY", detail="3 in a row", by="autopilot", now=NOW)
    at = NOW + timedelta(hours=12)
    text = day(at, history=[{"id": "p1", "posted_at": (at - timedelta(hours=2)).isoformat(), "caption": "X"}])
    assert not _paused(day.schedule, at) and "zamanlayıcı duraklatılmadı" in text
