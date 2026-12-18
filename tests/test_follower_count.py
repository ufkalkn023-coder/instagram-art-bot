"""Daily follower and media counts (owner decision 2026-12-18)."""
from datetime import datetime, timedelta, timezone

import pytest

from src import follower_count as fc

NOW = datetime(2026, 12, 18, 13, tzinfo=timezone.utc)


class _Storage:
    def __init__(self):
        self.archive, self.etag, self.writes = fc.empty_archive(), None, 0

    def load_follower_count(self):
        return self.archive, self.etag

    def write_follower_count(self, data, etag):
        assert etag == self.etag
        self.archive, self.etag, self.writes = fc.validate_archive(data), "e2", self.writes + 1


class _Client:
    calls = 0

    def fetch_account_counts(self):
        self.calls += 1
        return {"followers_count": 149, "media_count": 11}


def test_collect_once_a_day_one_row_per_day():
    storage, client = _Storage(), _Client()
    assert fc.collect(storage, client, NOW)["status"] == "fetched"
    assert fc.collect(storage, client, NOW + timedelta(hours=5))["status"] == "not_due"
    fc.collect(storage, client, NOW + timedelta(hours=5), force=True)  # same day: replaced, not added
    assert client.calls == 2 and storage.archive["days"] == [{"date": "2026-12-18", "followers_count": 149, "media_count": 11}]


def test_summary_and_line_show_the_seven_day_change():
    archive = {"schema_version": 1, "days": [{"date": "2026-12-10", "followers_count": 140},
                                             {"date": "2026-12-11", "followers_count": 141},
                                             {"date": "2026-12-18", "followers_count": 149, "media_count": 11}]}
    summary = fc.follower_summary(archive, now=NOW)
    assert summary == {"date": "2026-12-18", "followers": 149, "media": 11, "change": 8, "since": "2026-12-11"}
    assert fc.follower_line(summary) == "- Takipçi: 149 (2026-12-11 gününden beri +8), Instagram'daki gönderi sayısı 11."
    assert fc.follower_summary(fc.empty_archive(), now=NOW) is None and fc.follower_line(None) is None


def test_malformed_archive_is_refused():
    with pytest.raises(ValueError):
        fc.validate_archive({"schema_version": 1, "days": [{"date": "x", "followers_count": "149"}]})


def test_daily_report_shows_followers_first():
    from src.feed_daily_report import build_daily_report, render_daily_markdown

    report = build_daily_report(now=NOW, history=[], stock={}, production=None, brake=None,
                                schedule={"status": "READY"}, followers={"date": "2026-12-18", "followers": 149,
                                                                         "media": 11, "change": 0, "since": "2026-12-18"})
    assert "- Takipçi: 149 (2026-12-18 gününden beri 0)" in render_daily_markdown(report)
