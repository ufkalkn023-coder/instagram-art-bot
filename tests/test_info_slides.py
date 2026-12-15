"""Slides without an artwork (the #99 timeline) through content, queue, preflight and gate (2026-12-15)."""
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image

from src.carousel_preflight import run_carousel_preflight
from src.feed_content import PreparedFeedContent
from src.feed_queue import INFO_SLIDES_CONTENT_KIND, PreparedFeedQueue
from src.info_slides import (
    count_info_slides,
    entries_from_manifest,
    info_slide_name,
    is_info_slide_name,
)
from src.studio.timeline_slide import caption_points_at_last_slide, plan_timeline, timeline_alt_text

NOW = datetime(2026, 12, 15, 19, tzinfo=timezone.utc)
TIMELINE = {"index": 7, "kind": "artist_timeline", "alt_text": "A timeline of Rembrandt's life."}


def _art(n):
    return {"id": f"aic_{n}", "title": f"Work {n}", "artist": "Rembrandt van Rijn", "is_public_domain": True,
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN", "source": "aic"}


def _content(tmp_path, works=7, info=(TIMELINE,)):
    paths = []
    for n in range(works + len(info)):
        paths.append(str(tmp_path / f"slide-{n}.jpg"))
        Image.new("RGB", (1080, 1350), "navy").save(paths[-1])
    return PreparedFeedContent("carousel", tuple(_art(n) for n in range(works)), tuple(paths),
                               "Museum art credits", info_slides=tuple(info))


def test_names_mark_info_slides():
    assert info_slide_name(8, "artist_timeline") == "slide_08_info_timeline.jpg"
    assert is_info_slide_name("x/slide_08_info_timeline.jpg") and not is_info_slide_name("slide_08.jpg")
    assert count_info_slides([Path("slide_01_cover.jpg"), "slide_08_info_timeline.jpg"]) == 1


def test_timeline_keeps_the_distinct_cover_and_aligns_alt_texts(tmp_path):
    content = _content(tmp_path)
    assert content.is_composite_cover is False
    assert content.publication_ids == tuple(f"aic_{n}" for n in range(7))
    texts = content.slide_alt_texts()
    assert len(texts) == len(content.media_paths) == 8
    assert texts[7] == "A timeline of Rembrandt's life." and texts[0].startswith("'Work 0'")


@pytest.mark.parametrize("bad", [
    {**TIMELINE, "index": 0},                    # the cover stays first
    {**TIMELINE, "index": 8},                    # outside the carousel
    {**TIMELINE, "kind": "poll"},
    {**TIMELINE, "alt_text": ""},
])
def test_invalid_info_slides_are_refused(tmp_path, bad):
    with pytest.raises(ValueError):
        _content(tmp_path, info=(bad,))


def test_ten_items_at_most_and_ten_work_carousels_now_fit(tmp_path):
    assert len(_content(tmp_path, works=9).media_paths) == 10  # cover + 8 works + timeline
    with pytest.raises(ValueError):
        _content(tmp_path, works=10)  # 11 items
    assert _content(tmp_path, works=10, info=()).is_composite_cover is False  # cover + 9 works


def test_queue_keeps_info_slides_under_their_own_kind(tmp_path):
    queue = PreparedFeedQueue(tmp_path / "queue")
    package_id = queue.enqueue_package(_content(tmp_path), now=NOW)
    package = next(p for p in queue._load()["packages"] if p["id"] == package_id)
    assert package["content"]["content_kind"] == INFO_SLIDES_CONTENT_KIND
    assert package["content"]["info_slides"] == [TIMELINE]
    restored = queue._content(package)
    assert restored.info_slides == (TIMELINE,) and restored.is_composite_cover is False


def test_plain_packages_keep_their_content_shape(tmp_path):
    queue = PreparedFeedQueue(tmp_path / "queue")
    package_id = queue.enqueue_package(_content(tmp_path, info=()), now=NOW)
    content = next(p for p in queue._load()["packages"] if p["id"] == package_id)["content"]
    assert "content_kind" not in content and "info_slides" not in content


def test_kind_and_entries_must_come_together(tmp_path):
    queue = PreparedFeedQueue(tmp_path / "queue")
    package_id = queue.enqueue_package(_content(tmp_path), now=NOW)
    package = next(p for p in queue._load()["packages"] if p["id"] == package_id)
    package["content"].pop("info_slides")
    with pytest.raises(ValueError):
        queue._content(package)


def test_preflight_counts_info_slides_from_names_or_explicitly(tmp_path):
    names = ["slide_01_cover.jpg", *[f"slide_{n:02d}.jpg" for n in range(2, 5)], "slide_05_info_timeline.jpg"]
    paths = [tmp_path / n for n in names]
    for path in paths:
        Image.new("RGB", (1080, 1350), "navy").save(path)
    works = [_art(n) for n in range(3)]
    named = run_carousel_preflight(paths, "", works, set())
    assert not any(e.startswith("slide_count_mismatch") for e in named.errors), named.errors
    renamed = [tmp_path / f"media-{n}.jpg" for n in range(5)]
    for src, dst in zip(paths, renamed):
        dst.write_bytes(src.read_bytes())
    assert any(e.startswith("slide_count_mismatch") for e in run_carousel_preflight(renamed, "", works, set()).errors)
    explicit = run_carousel_preflight(renamed, "", works, set(), info_slide_count=1)
    assert not any(e.startswith("slide_count_mismatch") for e in explicit.errors)


def test_manifest_entries_map_slide_names_to_positions():
    manifest = {"slides": ["slide_01_cover.jpg", "slide_02.jpg", "slide_03_info_timeline.jpg"],
                "info_slides": [{"slide": "slide_03_info_timeline.jpg", "kind": "artist_timeline",
                                 "alt_text": "Timeline."}]}
    assert entries_from_manifest(manifest) == ({"index": 2, "kind": "artist_timeline", "alt_text": "Timeline."},)
    with pytest.raises(ValueError):
        entries_from_manifest({**manifest, "info_slides": []})  # an info file without its entry
    assert entries_from_manifest({"slides": ["slide_01_cover.jpg", "slide_02.jpg"]}) == ()


def test_timeline_plan_reasons(tmp_path):
    topic = {"selection_criteria": {"artist": "Rembrandt van Rijn"}}
    kwargs = dict(cover_artwork=_art(0), artworks=[_art(1)], slide_count=5, caption="Rembrandt late.",
                  db_path=tmp_path / "missing.sqlite3")
    assert plan_timeline(topic=topic, environ={"ARTFOLIO_TIMELINE_SLIDE": "false"}, **kwargs)[1] == "flag_off"
    assert plan_timeline(topic={"title_en": "Gold"}, environ={}, **kwargs)[1] == "not_single_artist_topic"
    assert plan_timeline(topic=topic, environ={}, **{**kwargs, "slide_count": 10})[1] == "carousel_full"
    assert plan_timeline(topic=topic, environ={}, **{**kwargs, "caption": "The last slide shows him."})[1] == \
        "caption_mentions_last_slide"
    assert plan_timeline(topic=topic, environ={}, **kwargs)[1] == "knowledge_db_missing"
    assert caption_points_at_last_slide("the FINAL slide") and not caption_points_at_last_slide("slides at last")


def test_alt_text_lists_the_years_and_stays_under_meta_limit():
    from src.artist_timeline import ArtistTimeline, LifeDates, TimelineEvent

    events = tuple(TimelineEvent(1600 + n, str(1600 + n), "Work " + "x" * 120) for n in range(9))
    text = timeline_alt_text(ArtistTimeline("Rembrandt", LifeDates(1599, 1669, ("Met",), 1), events))
    assert text.startswith("A timeline of Rembrandt's life, from birth in 1599 to death in 1669")
    assert len(text) <= 1000 and "—" not in text


def test_gate_refuses_a_caption_that_points_at_the_last_slide():
    from tests.test_autonomous_gate import _gate, passing_manifest

    manifest = passing_manifest()
    manifest["info_slides"] = [{"slide": "slide_06_info_timeline.jpg", "kind": "artist_timeline", "alt_text": "T."}]
    assert _gate(manifest).passed
    manifest["caption"] = manifest["caption"].replace("in Rome.", "in Rome. The last slide shows where he ended up.", 1)
    assert "caption_last_slide_is_info_slide" in _gate(manifest).failures


def _library(tmp_path):
    import json
    import sqlite3

    db = tmp_path / "library.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE normalized_artworks (canonical_id TEXT, artist_name TEXT)")
        conn.execute("CREATE TABLE artwork_source_records (canonical_id TEXT, source TEXT, payload_json TEXT)")
        conn.execute("INSERT INTO normalized_artworks VALUES ('met_1', 'Rembrandt (Rembrandt van Rijn)')")
        conn.execute("INSERT INTO artwork_source_records VALUES ('met_1', 'museum:met', ?)", (json.dumps(
            {"artistDisplayName": "Rembrandt (Rembrandt van Rijn)", "artistBeginDate": "1606",
             "artistEndDate": "1669"}),))
    return db


class _Renderer:
    def __init__(self, issues=()):
        self.issues = list(issues)

    def render_html(self, html, out):
        Image.new("RGB", (1080, 1350), "white").save(out)
        return {"qa_issues": self.issues}


def _works():
    return [{"title": f"Portrait {n}", "date": str(1650 + n), "artist": "Rembrandt van Rijn"} for n in range(4)]


def test_studio_appends_the_timeline_as_the_last_slide(tmp_path):
    from src.studio.timeline_slide import append_timeline_slide, manifest_info_slides

    names = ["slide_01_cover.jpg", "slide_02.jpg", "slide_03.jpg", "slide_04.jpg"]
    record = append_timeline_slide(
        names, tmp_path, topic={"selection_criteria": {"artist": "Rembrandt van Rijn"}},
        cover_artwork=_works()[0], artworks=_works()[1:], caption="Rembrandt in his fifties.",
        db_path=_library(tmp_path), renderer=_Renderer(), environ={},
    )
    assert record["added"] and names[-1] == "slide_05_info_timeline.jpg" == record["slide"]
    assert (tmp_path / "slide_05_info_timeline.jpg").is_file()
    assert record["life"] == {"birth": 1606, "death": 1669, "sources": ["The Metropolitan Museum of Art"]}
    entries = entries_from_manifest({"slides": names, "info_slides": manifest_info_slides(record)})
    assert entries[0]["index"] == 4 and entries[0]["kind"] == "artist_timeline"


def test_studio_leaves_out_a_timeline_that_fails_slide_qa(tmp_path):
    from src.studio.timeline_slide import append_timeline_slide

    names = ["slide_01_cover.jpg", "slide_02.jpg", "slide_03.jpg", "slide_04.jpg"]
    record = append_timeline_slide(
        names, tmp_path, topic={"selection_criteria": {"artist": "Rembrandt van Rijn"}},
        cover_artwork=_works()[0], artworks=_works()[1:], caption="",
        db_path=_library(tmp_path), renderer=_Renderer(["text_clipped"]), environ={},
    )
    assert record == {"added": False, "reason": "qa_failed", "qa_issues": ["text_clipped"]}
    assert len(names) == 4 and not (tmp_path / "slide_05_info_timeline.jpg").exists()
