"""Story metrics: read while Meta still has them, kept privately, never in the way of publishing."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from scripts import story_schedule as cli
from src import instagram_insights, story_insights, story_schedule
from src.instagram_insights import (
    InstagramInsightsNotEnoughViewersError,
    InstagramInsightsPermissionError,
    InstagramInsightsRequestError,
    InstagramMedia,
    MediaDiscoveryResponse,
)
from src.publication_state import StateConfiguration
from tests.test_story_highlights import FakeR2

T0 = datetime(2026, 12, 22, 14, tzinfo=timezone.utc)
GOOD = {"views": 12, "reach": 10, "follows": 1, "profile_visits": 2}


@pytest.fixture
def store():
    return story_schedule.StoryStore(StateConfiguration("account", "state", "key", "secret"), FakeR2())


def media(media_id, at=T0):
    return InstagramMedia(media_id, "IMAGE", "STORY", None, f"https://www.instagram.com/stories/artfolio.db/{media_id}",
                          at.strftime("%Y-%m-%dT%H:%M:%SZ"))


class Client:
    def __init__(self, live, answers=None):
        self.live, self.answers, self.asked = live, answers or {}, []

    def discover_live_stories(self):
        if isinstance(self.live, Exception):
            raise self.live
        return MediaDiscoveryResponse(tuple(self.live), 1)

    def fetch_story_insights(self, media_id):
        self.asked.append(media_id)
        answer = self.answers.get(media_id, GOOD)
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def saved(store):
    prefix = story_insights.INSIGHTS_PREFIX
    return {row["media_id"]: row for key, (body, _) in store.client.objects.items() if key.startswith(prefix)
            for row in [json.loads(body)]}


def record_published(store, media_id, at, work_id="work"):
    row = {"id": work_id, "at": at.isoformat(), "state": "published", "media_id": media_id, "recorded_at": at.isoformat()}
    key = f"{story_schedule.RESULT_PREFIX}/{at:%Y%m%dT%H%MZ}.json"
    store.write(key, json.dumps(row).encode())
    return key


def test_a_story_is_read_until_minutes_before_it_expires_and_the_last_reading_stays(store):
    for hours, reach in ((1, 5), (12, 9), (23.9, 14)):
        outcome = story_insights.collect(store, Client([media("1")], {"1": {"reach": reach, "views": reach + 3}}),
                                         T0 + timedelta(hours=hours))
        assert (outcome.stored, outcome.failed) == (1, 0)
    # Expired: the account no longer lists it, so Meta is not asked and nothing is overwritten.
    late = Client([])
    story_insights.collect(store, late, T0 + timedelta(hours=24.1))
    assert late.asked == []
    row = saved(store)["1"]
    assert (row["metrics"], row["age_hours"], row["state"]) == ({"reach": 14, "views": 17}, 23.9, "measured")


def test_a_refused_reading_near_expiry_keeps_the_numbers_already_stored(store):
    story_insights.collect(store, Client([media("1")]), T0 + timedelta(hours=22))
    for refusal in (InstagramInsightsRequestError("expired"), InstagramInsightsNotEnoughViewersError("few"), {}):
        story_insights.collect(store, Client([media("1")], {"1": refusal}), T0 + timedelta(hours=23.9))
        assert saved(store)["1"]["metrics"] == GOOD and saved(store)["1"]["age_hours"] == 22.0


def test_one_refused_story_does_not_cost_the_others(store):
    client = Client([media("1"), media("2")], {"1": InstagramInsightsPermissionError("denied")})
    outcome = story_insights.collect(store, client, T0 + timedelta(hours=2))
    assert (outcome.live, outcome.stored, outcome.failed) == (2, 1, 1)
    assert set(saved(store)) == {"2"}


@pytest.mark.parametrize("answer, state", [(InstagramInsightsNotEnoughViewersError("few"), "too_few_viewers"),
                                           ({}, "no_data")])
def test_a_story_without_numbers_is_recorded_as_such_not_as_zero(store, answer, state):
    outcome = story_insights.collect(store, Client([media("1")], {"1": answer}), T0 + timedelta(hours=2))
    assert outcome.failed == 0
    assert (saved(store)["1"]["state"], saved(store)["1"]["metrics"]) == (state, {})


def test_when_the_story_list_is_refused_the_scheduled_stories_are_still_read(store):
    record_published(store, "old", T0 - timedelta(hours=10))
    record_published(store, "live", T0)
    client = Client(InstagramInsightsPermissionError("no access to /stories"))
    outcome = story_insights.collect(store, client, T0 + timedelta(hours=20))
    assert client.asked == ["live"] and set(saved(store)) == {"live"}
    assert not outcome.listed


def test_a_record_without_a_media_id_is_neither_asked_for_nor_counted_twice(store):
    # scripts/story.py settles an unknown attempt without learning its media id.
    record_published(store, None, T0)
    client = Client(InstagramInsightsPermissionError("no access to /stories"))
    outcome = story_insights.collect(store, client, T0 + timedelta(hours=2))
    assert client.asked == [] and outcome.failed == 0

    before = datetime(2026, 12, 22, 14, tzinfo=timezone.utc)
    lines = story_insights.report_lines([measured("1", before, {"reach": 6})], [posted(None, before, "w")], {}, NOW)
    assert lines[0].startswith("- Story, önceki 24 saat (1 paylaşım, sonuç): erişim ort. 6;")


def test_publication_records_are_never_touched(store):
    key = record_published(store, "1", T0)
    before = store.client.objects[key]
    story_insights.collect(store, Client([media("1")]), T0 + timedelta(hours=2))
    assert store.client.objects[key] == before


@pytest.mark.parametrize("live, code", [([media("1"), media("2")], 0), (InstagramInsightsPermissionError("x"), 1)])
def test_the_command_prints_no_audience_number_and_reports_a_failure(store, monkeypatch, capsys, live, code):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(story_schedule, "StoryStore", lambda: store)
    few = {"2": InstagramInsightsNotEnoughViewersError("few")}
    monkeypatch.setattr(instagram_insights, "InstagramInsightsClient", lambda: Client(live, few))
    assert cli.main(["insights"]) == code
    printed = "".join(capsys.readouterr())
    assert "few" not in printed and "reach" not in printed and "12" not in printed


def test_broken_measuring_code_cannot_stop_a_story_from_being_published(store, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "1")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "token")
    monkeypatch.setattr(story_schedule, "StoryStore", lambda: store)
    for name in ("src.story_insights", "src.instagram_insights"):
        monkeypatch.setitem(sys.modules, name, None)  # importing it now raises ImportError
    monkeypatch.delattr("src.story_insights")
    monkeypatch.delattr("src.instagram_insights")
    assert cli.main(["run"]) == 0
    assert "no story due" in capsys.readouterr().out
    with pytest.raises(ImportError):
        cli.main(["insights"])


def test_the_workflow_measures_after_publishing_and_cannot_fail_the_job():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/instagram_stories.yml"
    steps = yaml.safe_load(path.read_text())["jobs"]["publish-due-story"]["steps"]
    runs = [step.get("run", "") for step in steps]
    publish, measure = runs.index("python scripts/story_schedule.py run"), runs.index("python scripts/story_schedule.py insights")
    assert publish < measure == len(steps) - 1
    assert steps[measure]["continue-on-error"] is True and steps[measure]["timeout-minutes"] <= 3
    assert steps[measure]["if"] == "${{ !cancelled() }}"  # a failed publish must not cost the metrics either
    assert steps[measure]["env"]["INSTAGRAM_ACCESS_TOKEN"] == "${{ secrets.INSTAGRAM_INSIGHTS_ACCESS_TOKEN }}"
    assert steps[publish]["env"]["INSTAGRAM_ACCESS_TOKEN"] == "${{ secrets.INSTAGRAM_PUBLICATION_ACCESS_TOKEN }}"


# --- report

NOW = datetime(2026, 12, 24, 5, 10, tzinfo=timezone.utc)


def measured(media_id, at, metrics, age=23.6, state="measured"):
    return {"media_id": media_id, "published_at": at.isoformat(), "permalink": f"https://ig/{media_id}",
            "metrics": metrics, "age_hours": age, "state": state}


def posted(media_id, at, work_id):
    return {"id": work_id, "media_id": media_id, "recorded_at": at.isoformat()}


def test_the_report_shows_the_last_day_so_far_and_the_day_before_as_final():
    yesterday, before = datetime(2026, 12, 23, 14, tzinfo=timezone.utc), datetime(2026, 12, 22, 14, tzinfo=timezone.utc)
    lines = story_insights.report_lines(
        [measured("1", yesterday, {"reach": 8, "views": 9, "profile_visits": 0, "follows": 0}, age=14.6),
         measured("2", before, {"reach": 20, "views": 25, "profile_visits": 2, "follows": 1}),
         measured("3", before + timedelta(hours=5), {"reach": 11, "views": 12, "profile_visits": 1, "follows": 0})],
        [posted("1", yesterday, "w1"), posted("2", before, "w2")], {"w1": "The Swan", "w2": "The *Milkmaid*"}, NOW)
    assert lines == [
        "- Story, son 24 saat (1 paylaşım, henüz yayında): erişim ort. 8, görüntülenme ort. 9, profil ziyareti 0, "
        "takip 0; en çok erişen: The Swan (8).",
        "- Story, önceki 24 saat (2 paylaşım, sonuç): erişim ort. 15.5, görüntülenme ort. 18.5, profil ziyareti 3, "
        "takip 1; en çok erişen: The Milkmaid (20).",
    ]


def test_the_report_names_stories_without_numbers_instead_of_guessing():
    before = datetime(2026, 12, 22, 14, tzinfo=timezone.utc)
    rows = [measured("1", before, {"reach": 6}, age=15.0),
            measured("2", before + timedelta(hours=5), {}, state="too_few_viewers")]
    lines = story_insights.report_lines(rows, [posted("3", before + timedelta(hours=11), "w3")], {}, NOW)
    assert lines == [
        "- Story, önceki 24 saat (3 paylaşım, sonuç): erişim ort. 6; en çok erişen: [Story](https://ig/1) (6); "
        "1 Story'yi 5'ten az kişi gördü, Meta sayı vermiyor; 1 Story'nin ölçümü yok; "
        "1 Story'nin son ölçümü 22. saatten önce."]
    only = story_insights.report_lines([], [posted("3", before, "w3")], {}, NOW)
    assert only == ["- Story, önceki 24 saat (1 paylaşım, sonuç): 1 Story'nin ölçümü yok."]
    assert story_insights.report_lines([], [], {}, NOW) == []


def test_the_report_reads_its_records_from_the_private_state(store):
    story_insights.collect(store, Client([media("1"), media("2", T0 - timedelta(days=5))]), T0 + timedelta(hours=2))
    assert [row["media_id"] for row in story_insights.stored(store, T0 - timedelta(days=1))] == ["1"]
