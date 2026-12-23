import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from scripts import report_feed_daily, story_highlights as cli
from src import story_highlights as highlights, story_schedule
from src.instagram_stories import Ledger, StoryError
from src.publication_state import StateConfiguration

CONFIG = highlights.load_config()
SNAPSHOTS = Path(__file__).parent / "snapshots"
SATURDAY = datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc)
SUNDAY = SATURDAY + timedelta(days=1)


# --- rules

@pytest.mark.parametrize("meta, target, confidence", [
    ({"region": "east_asia", "century": 19}, "East Asian", "high"),
    ({"culture": "Japan, Edo period (1615–1868)", "classification": "Print"}, "East Asian", "high"),
    # An East Asian work of the 17th century is not Baroque.
    ({"region": "east_asia", "creation_date": "1650"}, "East Asian", "high"),
    ({"culture": "Mexico, Nayarit, Chinesco style", "region": "latin_america_caribbean"}, "More", "high"),
    ({"region": "unknown", "artistic_technique_json": '["Hanging scroll; ink on paper"]'}, "More", "low"),
    ({"culture": "Christian; Byzantine; Armenian", "classification": "Painting"}, "Byzantine", "high"),
    ({"culture": "Byzantium, Russia, Byzantine period, 17th century", "region": "europe", "century": 17},
     "Byzantine", "high"),
    ({"style_or_period": "Post-Byzantine", "classification": "Painting & Drawing"}, "More", "low"),
    ({"culture": "Islamic; Persian", "classification": "Painting"}, "Miniature", "high"),
    ({"culture": "Mughal India, court of Akbar", "classification": "Painting"}, "Miniature", "high"),
    ({"culture": "Iran", "classification": "Photograph", "region": "middle_east_north_africa"}, "More", "high"),
    ({"classification": "Portrait Miniature", "region": "europe", "creation_date": "c. 1670"}, "Miniature", "high"),
    ({"classification": "jars; miniature", "region": "north_america"}, "More", "high"),
    ({"movement_style": "Italian Baroque painting", "region": "europe", "century": 16}, "Baroque", "high"),
    ({"region": "unknown", "creation_date": "ca. 1700 (Baroque)"}, "Baroque", "high"),
    ({"region": "europe", "creation_date": "1642", "classification": "Painting"}, "Baroque", "high"),
    ({"region": "europe", "creation_date": "c. 1655/1660", "century": 17}, "Baroque", "high"),
    ({"region": "europe", "creation_date": "1597-1906", "century": 17}, "More", "high"),
    ({"region": "unknown", "creation_date": "1642"}, "More", "low"),
    ({"region": "europe", "creation_date": "1612", "movement_style": "Mannerism"}, "More", "low"),
    ({"region": "europe", "creation_date": "1480", "style_or_period": "Gothic"}, "More", "high"),
    ({"region": "europe", "creation_date": "1890"}, "19th Century", "high"),
    # A period needs no region, but a hint of an earlier category keeps the Story for a check.
    ({"region": "unknown", "creation_date": "1881"}, "19th Century", "high"),
    ({"region": "north_america", "creation_date": "c. 1800"}, "19th Century", "high"),
    ({"region": "europe", "century": 19}, "19th Century", "high"),
    ({"region": "unknown", "creation_date": "1850", "artistic_technique_json": '["Hanging scroll"]'}, "More", "low"),
    ({"style_or_period": "Post-Byzantine", "creation_date": "1820"}, "More", "low"),
    ({"classification": "Portrait Miniature", "region": "europe", "creation_date": "1810"}, "Miniature", "high"),
    ({"region": "europe", "creation_date": "1899-1904"}, "More", "high"),
    ({"region": "middle_east_north_africa", "creation_date": "c. 1859\u20131814 BCE", "century": 19}, "More", "high"),
    ({"region": "europe", "creation_date": "1799"}, "More", "high"),
    ({}, "More", "low"),
])
def test_rules(meta, target, confidence):
    answer = highlights.classify(meta, CONFIG)
    assert (answer.highlight_target, answer.highlight_confidence) == (target, confidence)


def test_the_config_holds_the_owners_categories():
    assert {*(category["name"] for category in CONFIG["categories"]), CONFIG["default"]} == {
        "19th Century", "Baroque", "Byzantine", "East Asian", "Miniature", "More"}


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3"
    path.parent.mkdir(parents=True)
    fields = highlights._LIBRARY_FIELDS
    with sqlite3.connect(path) as db:
        db.execute(f"CREATE TABLE normalized_artworks (canonical_id, {', '.join(fields)})")

        def add(work_id, **values):
            db.execute(f"INSERT INTO normalized_artworks VALUES (?{', ?' * len(fields)})",
                       (work_id, *(values.get(field) for field in fields)))
        add("nga_1", title="The Mill", artist_name="Rembrandt", creation_date="1648", region="unknown")
        for number in range(2, 4):
            add(f"x_{number}", artist_name="Rembrandt", region="europe")
        add("nga_4", title="Untitled", artist_name="Unknown Artist", creation_date="1648", region="unknown")
        for number in range(5, 8):
            add(f"x_{number}", artist_name="Unknown Artist", region="europe")
    return path


def test_a_missing_region_comes_from_the_same_artists_other_works_only(library):
    answers = highlights.targets_for(library, {"nga_1": "The Mill", "nga_4": None, "gone_9": "Gone"}, CONFIG)
    assert [(row["highlight_target"], row["highlight_confidence"]) for row in answers.values()] == [
        ("Baroque", "high"), ("More", "low"), ("More", "low")]
    assert answers["nga_4"]["title"] == "Untitled"


# --- records

class FakeR2:
    def __init__(self):
        self.objects, self.version = {}, 0

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body, etag = self.objects[Key]
        return {"Body": io.BytesIO(body), "ETag": etag}

    def put_object(self, Bucket, Key, Body, ContentType, IfMatch=None, IfNoneMatch=None):
        current = self.objects.get(Key)
        if (IfNoneMatch and current) or (IfMatch and (not current or current[1] != IfMatch)):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.version += 1
        self.objects[Key] = (Body, f'"{self.version}"')

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(key for key in self.objects if key.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = {"Contents": [{"Key": key} for key in keys[start:start + 2]]}  # small pages: paging must work
        return {**page, "NextContinuationToken": str(start + 2)} if start + 2 < len(keys) else page


@pytest.fixture
def store():
    return story_schedule.StoryStore(StateConfiguration("account", "state", "key", "secret"), FakeR2())


WEEK = [  # day offset from 20 Dec, UTC hour, id, title, target, confidence, reason
    (1, 14, "a", "The Hunters in the Snow", "More", "high", ""),
    (2, 1, "b", "The Night Watch", "Baroque", "high", ""),
    (5, 14, "c", "The Nativity", "More", "high", ""),
    (5, 19, "d", "The Adoration of the Shepherds", "More", "low", "maybe Baroque: 1612, but metadata says mannerism"),
    (6, 1, "e", "Fireworks at Ryōgoku", "East Asian", "high", ""),
    (6, 14, "f", "The Milkmaid", "Baroque", "high", ""),
    (6, 19, "g", "Sappho and Alcaeus", "More", "low", "no region or style in the metadata"),
]


@pytest.fixture
def posted(store):
    targets = {}
    for day, hour, work_id, title, target, confidence, reason in WEEK:
        at = datetime(2026, 12, 20, hour, tzinfo=timezone.utc) + timedelta(days=day)
        store.write(f"{story_schedule.RESULT_PREFIX}/{at:%Y%m%dT%H%MZ}.json", json.dumps({
            "id": work_id, "at": at.isoformat(), "state": "published", "sha256": "0" * 64, "media_id": "1",
            "recorded_at": (at + timedelta(minutes=33)).isoformat()}).encode())
        targets[work_id] = {"title": title, "highlight_target": target, "highlight_confidence": confidence,
                            "highlight_reason": reason}
    store.write(f"{story_schedule.RESULT_PREFIX}/20261226T0000Z.json",
                json.dumps({"id": "z", "state": "failed", "recorded_at": "2026-12-26T00:01:00+00:00"}).encode())
    highlights.HighlightRecords(store).add_targets(targets)
    return store


def test_the_report_writes_the_fields_into_the_existing_record_and_keeps_the_rest(posted):
    key = f"{story_schedule.RESULT_PREFIX}/20261226T0100Z.json"
    before = json.loads(posted.read(key))
    highlights.daily_section(SATURDAY, posted)
    after = json.loads(posted.read(key))
    assert after == {**before, "title": "Fireworks at Ryōgoku", "highlight_target": "East Asian",
                     "highlight_confidence": "high", "highlight_reason": "", "highlighted": False}
    assert "highlight_target" not in json.loads(posted.read(f"{story_schedule.RESULT_PREFIX}/20261226T0000Z.json"))


def test_a_record_changed_by_someone_else_is_not_overwritten(posted):
    records = highlights.HighlightRecords(posted)
    row = records.published()[0]
    posted.write(row["_key"], b'{"state": "published"}')
    with pytest.raises(StoryError, match="could not be updated"):
        records.save(row)


def test_marking_survives_a_reclassification(posted):
    records = highlights.HighlightRecords(posted)
    rows = records.published()
    highlights.annotate(rows, records.targets(), "More")
    assert [row["id"] for row in highlights.mark_highlighted(rows, ["b"], SATURDAY)] == ["b"]
    assert highlights.mark_highlighted(rows, ["b"], SATURDAY) == []
    changed = highlights.annotate(rows, {"b": {"title": "B", "highlight_target": "Byzantine",
                                               "highlight_confidence": "high", "highlight_reason": ""}},
                                  "More", again=True)
    assert changed[0]["highlighted"] is True and changed[0]["highlight_target"] == "Byzantine"
    with pytest.raises(StoryError, match="nope"):
        highlights.mark_highlighted(rows, ["nope"], SATURDAY)


# --- report

def check_snapshot(name, text):
    assert text == (SNAPSHOTS / name).read_text(encoding="utf-8")


def test_daily_report_snapshot(posted):
    text = highlights.daily_section(SATURDAY, posted)
    check_snapshot("story_highlights_daily.md", text)
    assert len(text.strip().splitlines()) <= highlights.DAILY_LINES


def test_sunday_report_snapshot(posted):
    records = highlights.HighlightRecords(posted)
    highlights.daily_section(SATURDAY, posted)
    rows = records.published()
    for row in highlights.mark_highlighted(rows, ["a"], SATURDAY):
        records.save(row)
    check_snapshot("story_highlights_sunday.md", highlights.daily_section(SUNDAY, posted))


def test_a_late_report_covers_the_same_day(posted):
    assert highlights.daily_section(SATURDAY, posted) == highlights.daily_section(SATURDAY + timedelta(hours=16), posted)


def rows_at(*moments):
    return [{"id": str(n), "title": f"Work {n}", "recorded_at": at.isoformat(), "highlight_target": "More",
             "highlight_confidence": "high", "highlighted": False} for n, at in enumerate(moments)]


@pytest.mark.parametrize("count", [0, 3, 4, 5, 9])
def test_the_daily_block_never_exceeds_six_lines(count):
    old = SATURDAY - timedelta(days=3)
    rows = rows_at(old, *(SATURDAY - timedelta(hours=2 + n) for n in range(count)))
    assert len(highlights.report_lines(rows, old, SATURDAY, CONFIG)) <= 6


def test_the_archive_reminder_stops_after_seven_days_or_when_switched_off():
    rows = rows_at(SATURDAY - timedelta(hours=5))

    def reminded(first, config=CONFIG):
        return "Hatırlatma" in "\n".join(highlights.report_lines(rows, first, SATURDAY, config))
    assert reminded(SATURDAY - timedelta(days=6))
    assert not reminded(SATURDAY - timedelta(days=8))
    assert not reminded(SATURDAY, {**CONFIG, "archive_reminder": {"enabled": False}})


def test_no_story_at_all_adds_nothing(store):
    assert highlights.daily_section(SATURDAY, store) == ""


def test_an_unclassified_story_is_shown_but_waits_for_its_answer(posted):
    posted.write(highlights.TARGETS_KEY, b"{}")
    assert "→ More · kontrol et" in highlights.daily_section(SATURDAY, posted)
    assert "highlight_target" not in json.loads(posted.read(f"{story_schedule.RESULT_PREFIX}/20261226T0100Z.json"))


def test_a_failure_becomes_one_line(posted, monkeypatch):
    monkeypatch.setattr(posted.client, "list_objects_v2", lambda **_: (_ for _ in ()).throw(RuntimeError("boom")))
    assert highlights.daily_section(SATURDAY, posted).strip() == "- Story highlight bölümü okunamadı (RuntimeError)."


def test_the_daily_report_gets_the_block_at_its_end(tmp_path, monkeypatch):
    inputs = {**report_feed_daily.sample_inputs(datetime.now(timezone.utc))}
    monkeypatch.setattr(report_feed_daily, "r2_inputs", lambda sha, now: (inputs, None, None))
    monkeypatch.setattr(report_feed_daily, "worker_ticks_since", lambda since: 24)
    monkeypatch.setattr(highlights, "daily_section", lambda now: "\n### Story highlight\n")
    assert report_feed_daily.main(["--r2", "--output", str(tmp_path / "report.md")]) == 0
    assert (tmp_path / "report.md").read_text().endswith("- Bugün sorun yok.\n\n### Story highlight\n")


# --- command line

def test_sync_classifies_the_plan_and_adds_manual_stories_once(tmp_path, library, store, monkeypatch, capsys):
    ledger = Ledger(tmp_path / "data/stories/ledger.jsonl")
    ledger.path.parent.mkdir()
    ledger.append("nga_1", "publishing")
    ledger.append("nga_1", "published", media_id="9")
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([{"id": "nga_4", "title": "Planned"}]))
    monkeypatch.setattr(cli, "StoryStore", lambda: store)
    monkeypatch.setattr(cli, "load_keychain_credentials", lambda profile: {})
    command = ["--sync", str(plan), "--data-root", str(tmp_path)]
    assert cli.main(command) == 0 and cli.main(command) == 0
    assert "manual stories added: 1" in capsys.readouterr().out
    records = highlights.HighlightRecords(store)
    [row] = records.published()
    assert (row["id"], row["title"], row["highlight_target"]) == ("nga_1", "The Mill", "Baroque")
    assert records.targets()["nga_4"]["title"] == "Planned"

    assert cli.main(["--mark-highlighted", "all", "--data-root", str(tmp_path)]) == 0
    assert records.published()[0]["highlighted"] is True
