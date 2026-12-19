from datetime import datetime, timedelta, timezone

from scripts import feed_watchdog
from src import ops_watchdog as wd

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
ALL_ACTIVE = {name: "active" for name in wd.REQUIRED_WORKFLOWS}
GOOD_TOKEN = {"is_valid": True, "type": "PAGE", "scopes": sorted(wd.REQUIRED_SCOPES), "expires_at": 0,
              "data_access_expires_at": 0}


def codes(alarms):
    return [a.code for a in alarms]


def test_publication_within_26_hours_is_quiet():
    history = [{"posted_at": (NOW - timedelta(hours=25)).isoformat()}, {"posted_at": "bad"}]
    assert wd.publication_alarms(now=NOW, history=history) == []


def test_publication_older_than_26_hours_alarms():
    history = [{"posted_at": (NOW - timedelta(hours=30)).isoformat()},
               {"posted_at": (NOW - timedelta(hours=50)).isoformat()}]
    alarms = wd.publication_alarms(now=NOW, history=history)
    assert codes(alarms) == ["NO_PUBLICATION"]
    assert "30 saat" in alarms[0].message


def test_empty_history_alarms():
    assert codes(wd.publication_alarms(now=NOW, history=[])) == ["NO_PUBLICATION"]


def test_disabled_or_unreadable_workflow_alarms():
    states = {**ALL_ACTIVE, "instagram_bot.yml": "disabled_inactivity", "instagram_insights.yml": None}
    assert codes(wd.workflow_alarms(states)) == ["WORKFLOW_OFF:instagram_bot.yml",
                                                 "WORKFLOW_UNKNOWN:instagram_insights.yml"]
    assert wd.workflow_alarms(ALL_ACTIVE) == []


def test_sha_mismatch_waits_for_rearm_grace():
    fresh = NOW - timedelta(minutes=30)
    stale = NOW - timedelta(hours=3)
    schedule = {"status": "SHA_MISMATCH"}
    assert wd.schedule_alarms(now=NOW, schedule=schedule, head_committed_at=fresh) == []
    assert codes(wd.schedule_alarms(now=NOW, schedule=schedule, head_committed_at=stale)) == ["SCHEDULE_SHA_MISMATCH"]
    assert codes(wd.schedule_alarms(now=NOW, schedule=schedule, head_committed_at=None)) == ["SCHEDULE_SHA_MISMATCH"]


def test_publishing_states_are_quiet_and_stops_alarm():
    for status in ("READY", "WAITING_WINDOW", "WAITING_COOLDOWN", "ATTEMPT_ACTIVE"):
        assert wd.schedule_alarms(now=NOW, schedule={"status": status}, head_committed_at=None) == []
    for status in ("BLOCKED", "PAUSED", "UNINITIALIZED", "UNKNOWN"):
        assert codes(wd.schedule_alarms(now=NOW, schedule={"status": status}, head_committed_at=None)) == \
            [f"SCHEDULE_{status}"]
    assert codes(wd.schedule_alarms(now=NOW, schedule={}, head_committed_at=None)) == ["SCHEDULE_UNKNOWN"]


def test_an_attempt_that_never_closed_alarms_after_an_hour():
    def alarms(minutes):
        since = (NOW - timedelta(minutes=minutes)).isoformat()
        return codes(wd.schedule_alarms(now=NOW, schedule={"status": "ATTEMPT_ACTIVE", "attempt_since": since},
                                        head_committed_at=None))
    assert alarms(44) == [] and alarms(61) == ["SCHEDULE_ATTEMPT_STUCK"]


def test_paused_by_brake_names_the_brake():
    alarms = wd.schedule_alarms(now=NOW, schedule={"status": "PAUSED"}, head_committed_at=None, brake_engaged=True)
    assert codes(alarms) == ["SCHEDULE_PAUSED"]
    assert "fren" in alarms[0].message


def test_healthy_page_token_is_quiet():
    assert wd.token_alarms(GOOD_TOKEN, now=NOW) == []


def test_token_problems():
    assert codes(wd.token_alarms(None, now=NOW)) == ["TOKEN_UNREADABLE"]
    assert codes(wd.token_alarms({**GOOD_TOKEN, "is_valid": False}, now=NOW)) == ["TOKEN_INVALID"]
    soon = int((NOW + timedelta(days=10)).timestamp())
    later = int((NOW + timedelta(days=40)).timestamp())
    debug = {**GOOD_TOKEN, "type": "USER", "scopes": ["instagram_basic"], "expires_at": soon,
             "data_access_expires_at": later}
    assert codes(wd.token_alarms(debug, now=NOW)) == ["TOKEN_NOT_PAGE", "TOKEN_SCOPES", "TOKEN_EXPIRES_AT"]


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_read_debug_token_never_raises_and_inspects_itself():
    seen = {}

    def get(url, params, timeout):
        seen.update(url=url, params=params)
        return _Response({"data": {"is_valid": True}})

    assert wd.read_debug_token("EAAtoken", graph_base="https://graph/v1", get=get) == {"is_valid": True}
    assert seen["url"] == "https://graph/v1/debug_token"
    assert seen["params"] == {"input_token": "EAAtoken", "access_token": "EAAtoken"}
    assert wd.read_debug_token("", graph_base="g", get=get) is None
    assert wd.read_debug_token("t", graph_base="g", get=lambda *a, **k: _Response({"error": {}})) is None

    def boom(*args, **kwargs):
        raise OSError("network")

    assert wd.read_debug_token("t", graph_base="g", get=boom) is None


def test_fingerprint_depends_on_alarm_set_only():
    a = [wd.Alarm("B", "one"), wd.Alarm("A", "two")]
    b = [wd.Alarm("A", "changed text"), wd.Alarm("B", "x")]
    assert wd.fingerprint(a) == wd.fingerprint(b)
    assert wd.fingerprint(a) != wd.fingerprint([wd.Alarm("A", "")])
    rendered = wd.render_markdown(a, now=NOW)
    assert rendered.startswith("## Artfolio bekçi alarmı · 2026-12-15 15:00 UTC")
    assert f"<!-- watchdog:{wd.fingerprint(a)} -->" in rendered
    assert "—" not in rendered


def test_workflow_states_reads_each_required_workflow():
    calls = []

    def get(path):
        calls.append(path)
        if path.endswith("instagram_insights.yml"):
            raise RuntimeError("api")
        return {"state": "active"}

    states = feed_watchdog.workflow_states(get)
    assert calls == [f"actions/workflows/{name}" for name in wd.REQUIRED_WORKFLOWS]
    assert states["instagram_insights.yml"] is None
    assert states["instagram_bot.yml"] == "active"


def test_script_writes_output_only_with_alarms(tmp_path, monkeypatch):
    out = tmp_path / "alarm.md"
    assert feed_watchdog.main(["--sample", "--output", str(out)]) == 0
    assert out.exists() and out.with_suffix(".fp").read_text()
    monkeypatch.setattr(feed_watchdog, "sample_alarms", lambda now: [])
    quiet = tmp_path / "quiet.md"
    assert feed_watchdog.main(["--sample", "--output", str(quiet)]) == 0
    assert not quiet.exists()
