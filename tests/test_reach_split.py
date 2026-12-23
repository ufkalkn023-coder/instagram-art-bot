"""Follower / non-follower split of the account's reach: what Meta returns, never an estimate."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from src import reach_split
from src.instagram_insights import InstagramInsightsRequestError
from src.publication_state import StateConfiguration
from src.story_schedule import StoryStore
from tests.test_story_highlights import FakeR2

NOW = datetime(2026, 12, 24, 3, tzinfo=timezone.utc)  # 19:00 on 23 Dec in Meta's Pacific day


class Storage(StoryStore):
    def __init__(self):
        super().__init__(StateConfiguration("account", "state", "key", "secret"), FakeR2())

    @property
    def archive(self):
        return reach_split.load(self)


class Client:
    def __init__(self, split, surfaces=None):
        self.split, self.surfaces, self.asked = split, surfaces or {}, []

    def fetch_reach_by(self, breakdowns, since, until):
        self.asked.append((breakdowns, since, until))
        answer = self.split if breakdowns == ("follow_type",) else self.surfaces
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


SPLIT = {("FOLLOWER",): 3, ("NON_FOLLOWER",): 9}
SURFACES = {("REELS", "NON_FOLLOWER"): 8, ("REELS", "FOLLOWER"): 1, ("POST", "FOLLOWER"): 2}


def test_the_last_three_whole_pacific_days_are_read_and_corrected_later():
    storage, client = Storage(), Client(SPLIT, SURFACES)
    assert reach_split.collect(storage, client, NOW) == "ok"
    assert [row["date"] for row in storage.archive["days"]] == ["2026-12-20", "2026-12-21", "2026-12-22"]
    assert storage.archive["days"][-1] == {
        "date": "2026-12-22", "by_follow_type": {"FOLLOWER": 3, "NON_FOLLOWER": 9},
        "by_surface": {"REEL": {"NON_FOLLOWER": 8, "FOLLOWER": 1}, "POST": {"FOLLOWER": 2}}}
    _, since, until = client.asked[-1]
    assert datetime.fromtimestamp(since, timezone.utc) == datetime(2026, 12, 22, 8, tzinfo=timezone.utc)
    assert until - since == 24 * 3600 - 1

    assert reach_split.collect(storage, client, NOW + timedelta(hours=5)) == "not_due"
    more = {("FOLLOWER",): 4, ("NON_FOLLOWER",): 11}  # Meta may correct a day for 48 hours
    assert reach_split.collect(storage, Client(more), NOW + timedelta(hours=7)) == "ok"
    assert storage.archive["days"][-1]["by_follow_type"] == {"FOLLOWER": 4, "NON_FOLLOWER": 11}


def test_a_refused_surface_split_keeps_the_account_split():
    storage = Storage()
    reach_split.collect(storage, Client(SPLIT, InstagramInsightsRequestError("no")), NOW)
    assert storage.archive["days"][-1]["by_follow_type"] == {"FOLLOWER": 3, "NON_FOLLOWER": 9}
    assert storage.archive["days"][-1]["by_surface"] == {}


@pytest.mark.parametrize("answer, status, line", [
    ({}, "no_split", "- Erişim ayrımı: Meta bu hesap için takipçi / takipçi olmayan ayrımını döndürmedi."),
    (InstagramInsightsRequestError("no"), "failed", "- Erişim ayrımı: Meta'dan okunamadı (neden: Insights Actions kaydı)."),
])
def test_when_meta_gives_no_split_the_report_says_so(answer, status, line):
    storage = Storage()
    assert reach_split.collect(storage, Client(answer), NOW) == status
    assert storage.archive["days"] == []
    assert reach_split.split_line(storage.archive, NOW) == line


def test_a_later_refusal_keeps_the_days_already_stored():
    storage = Storage()
    reach_split.collect(storage, Client(SPLIT), NOW)
    reach_split.collect(storage, Client(InstagramInsightsRequestError("no")), NOW + timedelta(hours=7))
    assert len(storage.archive["days"]) == 3
    assert reach_split.split_line(storage.archive, NOW + timedelta(hours=7)).startswith("- Erişim ayrımı (22 Ara): ")
    assert "okunamadı" in reach_split.split_line(storage.archive, NOW + timedelta(days=6))  # too old to show as news


def test_the_line_shows_only_what_was_returned():
    def line(follow, surface=None):
        return reach_split.split_line({"schema_version": 1, "status": "ok", "days": [
            {"date": "2026-12-22", "by_follow_type": follow, "by_surface": surface or {}}]}, NOW)

    assert line({"FOLLOWER": 3, "NON_FOLLOWER": 9}, {"REEL": {"NON_FOLLOWER": 8}}) == (
        "- Erişim ayrımı (22 Ara): takipçi 3, takipçi olmayan 9 (%75); Reels'te takipçi olmayan 8.")
    assert line({"FOLLOWER": 3}) == "- Erişim ayrımı (22 Ara): takipçi 3, takipçi olmayan için değer yok."
    assert line({"FOLLOWER": 0, "NON_FOLLOWER": 0, "UNKNOWN": 2}) == (
        "- Erişim ayrımı (22 Ara): takipçi 0, takipçi olmayan 0, bilinmeyen 2.")
    assert reach_split.split_line(reach_split.empty_archive(), NOW) == "- Erişim ayrımı: henüz okunmadı."


def test_the_numbers_go_to_the_private_state_bucket_and_a_malformed_archive_is_refused():
    # The media bucket has a public address; audience numbers must not be added there.
    storage, buckets = Storage(), set()
    put = storage.client.put_object
    storage.client.put_object = lambda **call: (buckets.add(call["Bucket"]), put(**call))
    reach_split.collect(storage, Client(SPLIT), NOW)
    assert buckets == {"state"}

    storage.write(reach_split.OBJECT_KEY, json.dumps(
        {"schema_version": 1, "days": [{"date": "2026-12-22", "by_follow_type": {"FOLLOWER": "3"}}]}).encode())
    with pytest.raises(ValueError):
        reach_split.load(storage)
