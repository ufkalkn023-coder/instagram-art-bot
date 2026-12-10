"""One post a day in the 17:17 UTC window (daily_once_utc1717), without touching daily_utc1717."""
from datetime import datetime, timedelta, timezone

from src import feed_schedule
from src.feed_cadence import DAILY_ONCE
from tests.test_feed_schedule import LAST, NOW, SHA, fixture_store, initialize, manager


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
    assert control.next_eligible_at == feed_schedule.stamp(last + timedelta(hours=20))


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
    due = completed + timedelta(hours=20)
    slot, expiry = feed_schedule.cadence_window(datetime(2026, 12, 11, 17, 30, tzinfo=timezone.utc), DAILY_ONCE)
    assert slot == datetime(2026, 12, 11, 17, 17, tzinfo=timezone.utc)
    assert expiry - slot == timedelta(hours=1)
    assert feed_schedule.next_window_at_or_after(due, DAILY_ONCE) == slot


def test_status_reports_twenty_hour_interval():
    store, _ = fixture_store()
    initialize(store)
    _enable(store, DAILY_ONCE)
    value = manager(store).status(expected_sha=SHA, now=NOW)
    assert value["cadence"] == DAILY_ONCE
    assert value["post_interval_hours"] == 20
