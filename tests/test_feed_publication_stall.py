"""A green scheduler run must not hide a Feed that has stopped publishing."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from scripts import manage_feed_schedule
from src.feed_schedule import publication_stall

NOW = datetime(2026, 12, 6, 21, 17, tzinfo=timezone.utc)


def snapshot(last_success: object, *, status="WAITING_WINDOW", reason="OUTSIDE_CADENCE_WINDOW"):
    return {
        "ready": status == "READY",
        "status": status,
        "reason": reason,
        "last_successful_feed_at": last_success,
    }


def test_recent_publication_is_not_stalled():
    recent = (NOW - timedelta(hours=7)).isoformat().replace("+00:00", "Z")
    assert publication_stall(snapshot(recent), now=NOW, max_quiet=timedelta(hours=24)) is None


def test_exact_threshold_is_not_stalled():
    edge = (NOW - timedelta(hours=24)).isoformat().replace("+00:00", "Z")
    assert publication_stall(snapshot(edge), now=NOW, max_quiet=timedelta(hours=24)) is None


def test_sha_mismatch_for_a_month_is_stalled_with_context():
    alert = publication_stall(
        snapshot("2026-11-04T22:03:08Z", status="SHA_MISMATCH", reason="APPROVED_SHA_MISMATCH"),
        now=NOW,
        max_quiet=timedelta(hours=24),
    )
    assert alert is not None
    assert alert.startswith("FEED_PUBLICATION_STALLED")
    assert "767h" in alert
    assert "status=SHA_MISMATCH" in alert
    assert "reason=APPROVED_SHA_MISMATCH" in alert


@pytest.mark.parametrize("value", [None, "", "not-a-time", 123])
def test_missing_or_malformed_last_success_fails_closed(value):
    alert = publication_stall(snapshot(value), now=NOW, max_quiet=timedelta(hours=24))
    assert alert is not None
    assert "last_successful_feed_at" in alert


class FakeManager:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def status(self, *, expected_sha=None, now=None):
        self.calls.append((expected_sha, now))
        return dict(self.value)


def test_cli_status_returns_nonzero_and_annotates_when_stalled(capsys, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    fake = FakeManager(snapshot("2026-11-04T22:03:08Z", status="SHA_MISMATCH", reason="APPROVED_SHA_MISMATCH"))
    code = manage_feed_schedule.main(
        ["status", "--fail-if-quiet-hours", "24"], manager=fake, github=object(), now=NOW
    )
    out, err = capsys.readouterr()
    payload, annotation = out.rsplit("\n::error", 1)
    assert code == 1
    assert json.loads(payload)["status"] == "SHA_MISMATCH"
    assert "FEED_PUBLICATION_STALLED" in err
    assert annotation.startswith(" title=Feed publication stalled::FEED_PUBLICATION_STALLED")


def test_cli_status_passes_when_recent(capsys):
    recent = (NOW - timedelta(hours=3)).isoformat().replace("+00:00", "Z")
    fake = FakeManager(snapshot(recent))
    code = manage_feed_schedule.main(
        ["status", "--fail-if-quiet-hours", "24"], manager=fake, github=object(), now=NOW
    )
    assert code == 0
    assert "STALLED" not in capsys.readouterr().err


def test_cli_status_without_flag_never_checks_stall(capsys):
    fake = FakeManager(snapshot("2026-11-04T22:03:08Z", status="SHA_MISMATCH", reason="APPROVED_SHA_MISMATCH"))
    assert manage_feed_schedule.main(["status"], manager=fake, github=object(), now=NOW) == 0


@pytest.mark.parametrize("hours", ["0", "-5", "abc"])
def test_cli_rejects_invalid_quiet_hours(hours):
    with pytest.raises(SystemExit):
        manage_feed_schedule.main(
            ["status", "--fail-if-quiet-hours", hours], manager=FakeManager(snapshot(None)), now=NOW
        )


@pytest.mark.parametrize("ahead", [timedelta(minutes=6), timedelta(days=365)])
def test_future_last_success_fails_closed(ahead):
    future = (NOW + ahead).isoformat().replace("+00:00", "Z")
    alert = publication_stall(snapshot(future), now=NOW, max_quiet=timedelta(hours=24))
    assert alert is not None
    assert "in the future" in alert


def test_small_clock_skew_is_tolerated():
    skewed = (NOW + timedelta(minutes=4)).isoformat().replace("+00:00", "Z")
    assert publication_stall(snapshot(skewed), now=NOW, max_quiet=timedelta(hours=24)) is None


def test_alert_never_echoes_control_sequences_from_state():
    alert = publication_stall(
        snapshot(
            "2026-11-04T22:03:08+00:00",
            status="SHA_MISMATCH\n::error::forged",
            reason="X\r\n::add-mask::secret",
        ),
        now=NOW,
        max_quiet=timedelta(hours=24),
    )
    assert alert is not None
    assert "\n" not in alert and "\r" not in alert
    assert "::" not in alert
    assert "since 2026-11-04T22:03:08Z" in alert
