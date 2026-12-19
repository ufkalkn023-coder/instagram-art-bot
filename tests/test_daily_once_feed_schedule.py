"""One post a day in the 17:17 UTC window (daily_once_utc1717), without touching daily_utc1717."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from src import feed_schedule, history_tracker
from src.feed_cadence import DAILY_ONCE
from tests.test_continuous_feed_schedule import continuous_runtime
from tests.test_feed_queue import NOW as QUEUE_NOW
from tests.test_feed_schedule import LAST, NOW, SHA, auth, fixture_store, initialize, manager


def _enable(store, cadence, *, now=NOW):
    state = store.load_safety()[0]
    return manager(store).enable_continuous(
        expected_generation=state.generation, approved_sha=SHA, main_sha=SHA,
        cadence=cadence, review_ref="operator:daily-once", now=now)


def test_daily_once_spacing_is_twenty_hours_and_keeps_schema_v1():
    store, _ = fixture_store()
    initialize(store)
    _enable(store, DAILY_ONCE)
    control = store.load_safety()[0].feed_schedule_control
    assert control.schema_version == 1
    assert control.continuous_approvals[-1].cadence == DAILY_ONCE
    last = datetime.fromisoformat(LAST.replace("Z", "+00:00"))
    assert control.next_eligible_at == feed_schedule.stamp(last + timedelta(hours=12))


def test_switching_from_daily_to_daily_once_recomputes_eligibility():
    store, _ = fixture_store()
    initialize(store)
    _enable(store, "daily_utc1717")
    first = store.load_safety()[0].feed_schedule_control.next_eligible_at
    _enable(store, DAILY_ONCE)
    control = store.load_safety()[0].feed_schedule_control
    assert control.next_eligible_at < first
    assert [a.cadence for a in control.continuous_approvals] == ["daily_utc1717", DAILY_ONCE]


def test_existing_daily_cadence_keeps_forty_eight_hours():
    store, _ = fixture_store()
    initialize(store)
    _enable(store, "daily_utc1717")
    control = store.load_safety()[0].feed_schedule_control
    last = datetime.fromisoformat(LAST.replace("Z", "+00:00"))
    assert control.next_eligible_at == feed_schedule.stamp(last + timedelta(hours=48))


def test_a_post_finishing_after_the_slot_is_eligible_in_the_next_days_window():
    completed = datetime(2026, 12, 10, 17, 24, tzinfo=timezone.utc)
    due = completed + timedelta(hours=12)
    slot, expiry = feed_schedule.cadence_window(datetime(2026, 12, 11, 17, 30, tzinfo=timezone.utc), DAILY_ONCE)
    assert slot == datetime(2026, 12, 11, 17, 17, tzinfo=timezone.utc)
    assert expiry - slot == timedelta(hours=6)
    assert feed_schedule.next_window_at_or_after(due, DAILY_ONCE) == slot


def test_status_reports_twelve_hour_interval():
    store, _ = fixture_store()
    initialize(store)
    _enable(store, DAILY_ONCE)
    value = manager(store).status(expected_sha=SHA, now=NOW)
    assert value["cadence"] == DAILY_ONCE
    assert value["post_interval_hours"] == 12


def test_late_night_manual_post_keeps_the_next_evening_slot():
    manual = datetime(2026, 12, 10, 22, 42, tzinfo=timezone.utc)
    slot = datetime(2026, 12, 11, 17, 17, tzinfo=timezone.utc)
    assert feed_schedule.next_window_at_or_after(manual + timedelta(hours=12), DAILY_ONCE) == slot


def test_no_second_post_in_the_same_window():
    posted = datetime(2026, 12, 11, 17, 20, tzinfo=timezone.utc)
    nxt = feed_schedule.next_window_at_or_after(posted + timedelta(hours=12), DAILY_ONCE)
    assert nxt == datetime(2026, 12, 12, 17, 17, tzinfo=timezone.utc)


def test_state_written_with_legacy_twenty_hour_deadline_still_loads():
    from src.models import FeedScheduleControl
    import pytest
    store, _ = fixture_store()
    initialize(store)
    _enable(store, DAILY_ONCE)
    raw = store.load_safety()[0].feed_schedule_control.model_dump(mode="json")
    last = datetime.fromisoformat(LAST.replace("Z", "+00:00"))
    raw["next_eligible_at"] = feed_schedule.stamp(last + timedelta(hours=20))
    FeedScheduleControl.model_validate(raw)
    raw["next_eligible_at"] = feed_schedule.stamp(last + timedelta(hours=13))
    with pytest.raises(ValueError):
        FeedScheduleControl.model_validate(raw)


def test_daily_once_window_is_six_hours_and_admits_one_post():
    slot, expiry = feed_schedule.cadence_window(datetime(2026, 12, 11, 22, 50, tzinfo=timezone.utc), DAILY_ONCE)
    assert (slot, expiry) == (datetime(2026, 12, 11, 17, 17, tzinfo=timezone.utc),
                              datetime(2026, 12, 11, 23, 17, tzinfo=timezone.utc))
    late = datetime(2026, 12, 11, 22, 50, tzinfo=timezone.utc)
    assert feed_schedule.next_window_at_or_after(late, DAILY_ONCE) == late
    # A post at the start of the window cannot be followed by another in the same window.
    posted = datetime(2026, 12, 11, 17, 20, tzinfo=timezone.utc)
    assert feed_schedule.next_window_at_or_after(posted + timedelta(hours=12), DAILY_ONCE) == \
        datetime(2026, 12, 12, 17, 17, tzinfo=timezone.utc)


# ---------------------------------------------------------------- one retry per window (audit O6, 2026-12-19)
class Window:
    """Scheduled attempts on the real schedule and history, starting at NOW (17:17 UTC)."""

    def __init__(self, monkeypatch, cadence=DAILY_ONCE):
        self.store, _, self.clock = continuous_runtime(monkeypatch)
        _enable(self.store, cadence, now=NOW - timedelta(minutes=30))
        self.schedule, self.run_id = manager(self.store), 500

    def status(self, **after):
        return self.schedule.status(expected_sha=SHA, now=NOW + timedelta(**after))

    def admit(self, **after):
        self.run_id += 1
        self.clock[0] = NOW + timedelta(**after)
        self.auth = auth(self.run_id, created_at=self.clock[0])
        return self.schedule.admit(self.auth, now=self.clock[0])

    def close(self, *, interrupted=None):
        self.schedule.record_outcome(self.auth, interrupted=interrupted, now=self.clock[0])
        return self.store.load_safety()[0].feed_schedule_control.permits[-1].status


def test_a_failed_window_gets_one_more_attempt_an_hour_later_and_never_a_third(monkeypatch):
    day = Window(monkeypatch)
    assert day.admit() and day.close() == "DEFINITIVE_FAILURE"
    waiting = day.status(minutes=30)
    assert (waiting["status"], waiting["next_attempt_at"]) == ("WAITING_FAILURE_BACKOFF", "2026-10-04T18:17:00Z")
    assert day.admit(minutes=59) is None
    assert day.status(hours=1)["ready"]
    assert day.admit(hours=1) and day.close() == "DEFINITIVE_FAILURE"
    assert day.status(hours=1, minutes=10)["next_attempt_at"] == "2026-10-05T17:17:00Z"  # not an hour from now
    over = day.status(hours=3)
    assert (over["ready"], over["reason"], over["next_attempt_at"]) == (
        False, "SLOT_ALREADY_CONSUMED", "2026-10-05T17:17:00Z")
    with pytest.raises(feed_schedule.FeedScheduleError, match="CONTINUOUS_PREVIOUS_ATTEMPT_UNRESOLVED"):
        day.admit(hours=3)
    assert day.status(days=1)["ready"] and day.admit(days=1)  # the next day starts on time, with its own retry
    assert day.close() == "DEFINITIVE_FAILURE" and day.status(days=1, hours=1)["ready"]


def test_a_retry_that_publishes_ends_the_day(monkeypatch):
    day = Window(monkeypatch)
    day.admit()
    day.close()
    day.admit(hours=1)
    works = [f"cleveland_99000{n}" for n in range(4)]
    art = [{"id": w, "title": "X", "artist": "Y", "museum": "Museum"} for w in works]
    publication = history_tracker.reserve_carousel(art[0], art[1:], authorization=day.auth)
    history_tracker.start_publication_attempt(works, "container", (), authorization=day.auth,
                                              expected_publication_id=publication)
    history_tracker.record_publish_response(works, "media", expected_publication_id=publication)
    history_tracker.confirm_carousel_publication(works[0], works[1:], "media", publication_id=publication)
    assert day.close() == "SUCCESS"
    assert not any(day.status(hours=h)["ready"] for h in (2, 3, 5)) and day.status(days=1)["ready"]


def _closed_failure(monkeypatch):
    day = Window(monkeypatch)
    day.admit()
    day.close()
    return day, day.store.load_safety()[0].feed_schedule_control


def _with(permit, **changes):
    outcome = {k: changes.pop(k) for k in ("cleanup_pending", "reconciliation_pending") if k in changes}
    return permit.model_copy(update={**changes, "outcome": permit.outcome.model_copy(update=outcome)})


@pytest.mark.parametrize("changes", [
    *({"status": status} for status in ("SUCCESS", "AMBIGUOUS", "CANCELLED", "INCOMPLETE", "PUBLISHING")),
    *({"cadence": cadence} for cadence in ("daily_utc1717", "hourly_utc17", "six_hourly_utc17")),
    {"cleanup_pending": True}, {"reconciliation_pending": True},
])
def test_only_a_safely_closed_once_a_day_failure_may_be_retried(monkeypatch, changes):
    _, control = _closed_failure(monkeypatch)
    first = control.permits[-1]
    assert control.window_retry_allowed(first)
    changed = _with(first, **changes)
    assert not control.model_copy(update={"permits": [changed]}).window_retry_allowed(changed)


@pytest.mark.parametrize("interrupted", ["CANCELLED", "INCOMPLETE"])
def test_an_unclear_attempt_stops_the_schedule_instead(monkeypatch, interrupted):
    day = Window(monkeypatch)
    day.admit()
    assert day.close(interrupted=interrupted) == interrupted
    assert not day.status(hours=2)["ready"]
    with pytest.raises(feed_schedule.FeedScheduleError):
        day.admit(hours=2)


def test_six_hourly_windows_get_no_retry(monkeypatch):
    day = Window(monkeypatch, "six_hourly_utc17")
    assert day.admit(hours=1) and day.close() == "DEFINITIVE_FAILURE"  # 18:17 opens the next window
    assert not any(day.status(hours=h)["ready"] for h in (2, 3, 5)) and day.status(hours=7)["ready"]


@pytest.mark.parametrize("cadence,window", [("six_hourly_utc17", "2026-10-05T00:17:00Z"),
                                            ("hourly_utc17", "2026-10-04T23:17:00Z")])
def test_a_cadence_switch_inside_a_failed_window_waits_for_the_next_one(monkeypatch, cadence, window):
    """Planned for 2026-12-25 18:00 UTC: READY there made every run fail on a state it could not write."""
    day, _ = _closed_failure(monkeypatch)
    _enable(day.store, cadence, now=NOW + timedelta(minutes=43))
    for hours in (1.2, 3, 5.9):
        status = day.status(hours=hours)
        assert not status["ready"] and status["next_attempt_at"] == window, (hours, status)
        with pytest.raises(feed_schedule.FeedScheduleError, match="CONTINUOUS_PREVIOUS_ATTEMPT_UNRESOLVED"):
            day.admit(hours=hours)
    opens = feed_schedule.parse_receipt_occurrence(window) - NOW
    assert day.schedule.status(expected_sha=SHA, now=NOW + opens)["ready"]
    assert day.admit(seconds=opens.total_seconds())


def test_switching_retries_off_keeps_a_stored_one_readable(monkeypatch):
    day, _ = _closed_failure(monkeypatch)
    day.admit(hours=1)
    day.close()
    monkeypatch.setattr(feed_schedule, "WINDOW_RETRY_ENABLED", False)
    assert day.status(days=1)["ready"] and day.admit(days=1) and day.close() == "DEFINITIVE_FAILURE"
    later = day.status(days=1, hours=2)
    assert (later["ready"], later["next_attempt_at"]) == (False, "2026-10-06T17:17:00Z")


def test_a_failure_after_the_reservation_is_retried_with_the_next_package(monkeypatch, tmp_path):
    from tests.test_feed_queue_sync import MemoryS3, _queues, _remote

    local, _, ids = _queues(tmp_path, "first", "second")
    remote = _remote(tmp_path / "r2", MemoryS3())
    for queue_id in ids.values():
        remote.enqueue_package(local, queue_id, now=QUEUE_NOW)
    day, claimed = Window(monkeypatch), []
    for hours in (0, 1):
        assert day.admit(hours=hours)
        claim = remote.claim_approved_or_fallback(protected_ids=set(), owner=day.auth.key, now=QUEUE_NOW)
        claimed.append(claim.package_id)
        works = list(claim.content.publication_ids)
        art = [{"id": w, "title": "X", "artist": "Y", "museum": "Museum"} for w in works]
        publication = history_tracker.reserve_carousel(art[0], art[1:], authorization=day.auth)
        history_tracker.mark_publication_not_published(works, "slide refused", authoritative=True,
                                                       expected_publication_id=publication)
        history_tracker.acknowledge_staging_media_cleanup(publication)
        remote.finish(claim.package_id, owner=day.auth.key, successful=False, reason="not_published")
        assert day.close() == "DEFINITIVE_FAILURE"
    assert claimed == [ids["first"], ids["second"]]


def _permits(day):
    return day.store.load_safety()[0].feed_schedule_control.model_dump(mode="json")


def test_the_durable_state_accepts_exactly_one_retry(monkeypatch):
    """The state model enforces the rule too, so no writer can slip in a third attempt."""
    from src.models import FeedScheduleControl

    day = Window(monkeypatch)
    for hours in (0, 1):
        day.admit(hours=hours)
        day.close()
    raw = _permits(day)
    FeedScheduleControl.model_validate(raw)
    third = {**raw["permits"][-1], "permit_id": str(uuid4()), "owner_run_id": 900, "authorization_key": "schedule:900",
             "created_at": "2026-10-04T20:17:00Z", "admitted_at": "2026-10-04T20:17:00Z", "status": "ADMITTED",
             "outcome": None}
    with pytest.raises(ValueError, match="slot already consumed"):
        FeedScheduleControl.model_validate({**raw, "permits": [*raw["permits"], third]})
    def refused(first=None, second=None, match="slot already consumed|safe closed previous slot"):
        permits = [{**raw["permits"][0], **(first or {})}, {**raw["permits"][1], **(second or {})}]
        with pytest.raises(ValueError, match=match):
            FeedScheduleControl.model_validate({**raw, "permits": permits})

    outcome = raw["permits"][0]["outcome"]
    refused(first={"status": "CANCELLED", "outcome": {**outcome, "classification": "CANCELLED"}})
    refused(first={"outcome": {**outcome, "cleanup_pending": True}})
    refused(second={"created_at": "2026-10-04T17:17:00Z", "admitted_at": "2026-10-04T17:17:00Z"},
            first={"outcome": {**outcome, "recorded_at": "2026-10-04T17:40:00Z"}})  # before the failure was known
