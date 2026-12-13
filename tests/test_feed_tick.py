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


def test_tick_only_inside_the_daily_once_window(capsys):
    calls = []
    assert feed_tick.main([], now=datetime(2026, 12, 12, 16, 25, tzinfo=timezone.utc), run=_run(calls)) == 0
    assert calls == [] and json.loads(capsys.readouterr().out)["skipped"] == "outside_window"
    assert feed_tick.main([], now=datetime(2026, 12, 12, 23, 25, tzinfo=timezone.utc), run=_run(calls)) == 0
    assert calls == []
    for hour in (17, 22):
        assert feed_tick.main([], now=datetime(2026, 12, 12, hour, 25, tzinfo=timezone.utc), run=_run(calls)) == 0
    assert len(calls) == 2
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


def test_report_tick_only_at_0525_utc_and_never_with_the_feed_tick(capsys):
    calls = []
    for hour in (4, 6, 16):
        assert feed_tick.main([], now=datetime(2026, 12, 12, hour, 25, tzinfo=timezone.utc), run=_run(calls)) == 0
    assert calls == []
    assert feed_tick.main([], now=datetime(2026, 12, 12, 5, 25, tzinfo=timezone.utc), run=_run(calls)) == 0
    assert [c[-1] for c in calls] == ["event_type=daily-report-tick"]
    assert all(len(feed_tick.due_events(datetime(2026, 12, 12, h, 25, tzinfo=timezone.utc))) <= 1 for h in range(24))


def test_force_can_send_the_report_tick(capsys):
    calls = []
    now = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
    assert feed_tick.main(["--force", "--event", "daily-report-tick"], now=now, run=_run(calls)) == 0
    assert calls[0][-1] == "event_type=daily-report-tick"
    assert json.loads(capsys.readouterr().out) == {"at": "2026-12-12T09:00:00Z", "event_type": "daily-report-tick",
                                                   "sent": True}
