import json
import plistlib
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from scripts import feed_tick
from src.feed_schedule import FEED_REPOSITORY

ROOT = Path(__file__).resolve().parents[1]


def _run(calls, code=0, err=""):
    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=code, stdout="", stderr=err)
    return run


def test_feed_tick_every_hour_and_report_tick_at_five(capsys):
    calls = []
    for hour in range(24):
        assert feed_tick.main([], now=datetime(2026, 12, 12, hour, 25, tzinfo=timezone.utc), run=_run(calls)) == 0
    events = [cmd[-1] for cmd in calls]
    assert events.count("event_type=feed-tick") == 24
    assert events.count("event_type=daily-report-tick") == 1
    assert calls[0][1:] == ["api", "-X", "POST", f"repos/{FEED_REPOSITORY}/dispatches", "-f", "event_type=feed-tick"]


def test_force_sends_outside_the_window_and_a_gh_failure_is_reported(capsys):
    calls = []
    now = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
    assert feed_tick.main(["--force"], now=now, run=_run(calls, code=1, err="HTTP 404")) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["sent"] is False and "404" in out["error"] and len(calls) == 1


def test_launchd_template_runs_hourly():
    plist = plistlib.loads((ROOT / "ops" / "launchd" / "com.artfolio.feed-tick.plist").read_bytes())
    assert plist["ProgramArguments"][1] == "__REPO__/scripts/feed_tick.py"
    assert plist["StartCalendarInterval"] == {"Minute": 25}
    assert "/opt/homebrew/bin" in plist["EnvironmentVariables"]["PATH"]


def test_report_tick_only_at_0525_utc(capsys):
    def events(hour):
        return feed_tick.due_events(datetime(2026, 12, 12, hour, 25, tzinfo=timezone.utc))
    assert [h for h in range(24) if feed_tick.REPORT_EVENT in events(h)] == [5]
    # The report and Feed workflows are separate; at 05:25 both ticks go out, Feed first.
    assert events(5) == [feed_tick.FEED_EVENT, feed_tick.REPORT_EVENT]


def test_force_can_send_the_report_tick(capsys):
    calls = []
    now = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
    assert feed_tick.main(["--force", "--event", "daily-report-tick"], now=now, run=_run(calls)) == 0
    assert calls[0][-1] == "event_type=daily-report-tick"
    assert json.loads(capsys.readouterr().out) == {"at": "2026-12-12T09:00:00Z", "event_type": "daily-report-tick",
                                                   "sent": True}
