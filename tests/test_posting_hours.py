"""Hold inside a six-hour window until the busiest follower hour (#262, 2026-12-15)."""
import json
from datetime import datetime, timedelta, timezone

from scripts import manage_feed_schedule
from src.posting_hours import HOLD_STATUS, MIN_DAYS, apply_posting_hours, preferred_hour

READY = {"ready": True, "status": "READY", "reason": "READY", "cadence": "six_hourly_utc17"}


def _days(peaks: dict[int, int], count: int = MIN_DAYS, base: int = 10):
    """``count`` archived days, every UTC hour at ``base`` except ``peaks``."""
    end = datetime(2026, 12, 15, 8, tzinfo=timezone.utc)
    return [{"end_time": (end - timedelta(days=i)).isoformat(),
             "hours_utc": {str(h): peaks.get(h, base) for h in range(24)}} for i in range(count)]


ON = {"ARTFOLIO_POSTING_HOURS": "true"}


def _apply(now, days, status=READY, environ=None):
    return apply_posting_hours(status, status.get("cadence", ""), now=now,
                               load_days=lambda: days, environ=ON if environ is None else environ)


def test_no_data_or_too_few_days_never_holds():
    now = datetime(2026, 12, 15, 18, 25, tzinfo=timezone.utc)
    assert _apply(now, [])["status"] == "READY"
    assert _apply(now, _days({20: 90}, count=MIN_DAYS - 1))["status"] == "READY"


def test_busier_hour_later_in_the_window_holds_until_it():
    days = _days({20: 90})
    held = _apply(datetime(2026, 12, 15, 18, 25, tzinfo=timezone.utc), days)
    assert held["ready"] is False and held["status"] == HOLD_STATUS
    assert held["preferred_hour_utc"] == 20 and held["next_check_at"] == "2026-12-15T20:17:00Z"
    assert _apply(datetime(2026, 12, 15, 20, 25, tzinfo=timezone.utc), days)["status"] == "READY"
    assert _apply(datetime(2026, 12, 15, 21, 35, tzinfo=timezone.utc), days)["status"] == "READY"


def test_preferred_hour_leaves_two_ticks_and_ties_go_first():
    profile = [{"hour": h, "average": a, "days": MIN_DAYS} for h, a in
               {18: 10, 19: 50, 20: 50, 21: 10, 22: 99, 23: 99}.items()]
    assert preferred_hour(profile, 18) == 19  # 22 and 23 are too late in the window
    flat = [{"hour": h, "average": 10, "days": MIN_DAYS} for h in range(18, 24)]
    assert preferred_hour(flat, 18) is None


def test_midnight_window_and_other_states_pass_through():
    days = _days({2: 90})
    assert _apply(datetime(2026, 12, 15, 0, 25, tzinfo=timezone.utc), days)["preferred_hour_utc"] == 2
    waiting = {"ready": False, "status": "WAITING_COOLDOWN", "cadence": "six_hourly_utc17"}
    assert _apply(datetime(2026, 12, 15, 0, 25, tzinfo=timezone.utc), days, waiting) == waiting
    daily = dict(READY, cadence="daily_once_utc1717")
    assert _apply(datetime(2026, 12, 15, 18, 25, tzinfo=timezone.utc), _days({20: 90}), daily) == daily


def test_switch_off_and_unreadable_profile_publish_now():
    now = datetime(2026, 12, 15, 18, 25, tzinfo=timezone.utc)
    assert _apply(now, _days({20: 90}), environ={})["status"] == "READY"  # off by default
    assert _apply(now, _days({20: 90}), environ={"ARTFOLIO_POSTING_HOURS": "false"})["status"] == "READY"

    def broken():
        raise RuntimeError("R2 down")
    assert apply_posting_hours(READY, "six_hourly_utc17", now=now, load_days=broken, environ=ON) == READY


def test_status_command_writes_the_hold_to_github_output(monkeypatch, tmp_path, capsys):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("ARTFOLIO_POSTING_HOURS", "true")

    class ReadyManager:
        def status(self, **kwargs):
            return dict(READY)

    class Storage:
        def load_follower_activity(self):
            return {"days": _days({20: 90})}, None

    monkeypatch.setattr("src.insights_storage.InsightsStorage", Storage)
    now = datetime(2026, 12, 15, 18, 25, tzinfo=timezone.utc)
    assert manage_feed_schedule.main(["status", "--github-output", "--posting-hours"],
                                     manager=ReadyManager(), now=now) == 0
    assert output.read_text() == f"ready=false\nstatus={HOLD_STATUS}\n"
    assert json.loads(capsys.readouterr().out)["preferred_hour_utc"] == 20
    output.write_text("")
    assert manage_feed_schedule.main(["status", "--github-output"], manager=ReadyManager(), now=now) == 0
    assert output.read_text() == "ready=true\nstatus=READY\n"
