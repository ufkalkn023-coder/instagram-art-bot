"""Series catalog import and research-brief attachment (YouTube archive, 2026-12-11)."""
import json
from pathlib import Path

from src.research_briefs import attach_topic_brief, brief_passages, brief_text_for_gate, load_brief
from src.series_catalog import merge_catalog, parse_catalog, series_topic_id, series_topics

CATALOG = """# Artfolio seri katalogu

## 1. Karanlıktan Doğan Işık <a id="1-barok"></a>

| # | Bölüm | Durum | Arşiv | CC0 | Öne çıkan CC0 adaylar | Brief |
|---|---|---|---|---|---|---|
| 01 | Caravaggio: sokaktan sahneye ışık | ✅ | 15 derin | 11 | met_435844 The Musicians ★<br>met_437986 The Denial | [brief](briefs/barok/01-caravaggio.md) |
| 02 | Gentileschi'ler | ⚠ | 4 derin | 9 | nga_46434 The Lute Player | [brief](briefs/barok/02-gentileschi.md) |

## 14. Himalaya <a id="14-himalaya"></a>

| # | Bölüm | Durum | Arşiv | CC0 | Öne çıkan CC0 adaylar | Brief |
|---|---|---|---|---|---|---|
| 01 | Padmasambhava | ✖ | 0 | 0 | — | [brief](briefs/himalaya/01-padmasambhava.md) |
"""

METADATA = {
    "series": {"barok": {"title_en": "Light Born from Darkness", "category": "art_movement"}},
    "episodes": {
        "barok/01": {"title_en": "Caravaggio's Musicians", "queries": ["Caravaggio"], "cover_terms": ["Caravaggio"]},
        "barok/02": {"title_en": "The Gentileschis", "queries": ["Gentileschi"], "artist": "Orazio Gentileschi",
                     "cover_terms": ["Gentileschi"], "merge_into": "artist_focus_gentileschi"},
    },
}

POOL = {"version": 3, "topic_count": 1, "topics": [
    {"topic_id": "artist_focus_gentileschi", "title_en": "Gentileschi in Light", "selection_criteria": {}}]}


def test_parse_catalog_reads_status_brief_and_candidates():
    episodes = parse_catalog(CATALOG)
    assert [e.key for e in episodes] == ["barok/01", "barok/02", "himalaya/01"]
    first = episodes[0]
    assert first.brief == "barok/01-caravaggio.md"
    assert first.candidates == ("met_435844", "met_437986")
    assert series_topic_id(first) == "series_barok_01"


def test_merge_adds_new_merges_similar_and_skips_excluded():
    document, report = merge_catalog(POOL, parse_catalog(CATALOG), METADATA)
    assert report["added"] == ["series_barok_01"]
    assert report["merged"] == ["barok/02->artist_focus_gentileschi"]
    assert report["excluded"] == ["himalaya/01"]
    assert document["topic_count"] == 2
    merged = next(t for t in document["topics"] if t["topic_id"] == "artist_focus_gentileschi")
    assert merged["title_en"] == "Gentileschi in Light"  # the pool topic keeps its own angle
    assert merged["series_id"] == "barok" and merged["episode"] == 2
    added = next(t for t in document["topics"] if t["topic_id"] == "series_barok_01")
    assert added["cover_terms"] == ["Caravaggio"]
    assert added["research_brief"] == "barok/01-caravaggio.md"
    assert [t["topic_id"] for t in series_topics(document["topics"])["barok"]] == [
        "series_barok_01", "artist_focus_gentileschi"]


def test_merge_is_idempotent():
    once, _ = merge_catalog(POOL, parse_catalog(CATALOG), METADATA)
    twice, report = merge_catalog(once, parse_catalog(CATALOG), METADATA)
    assert twice["topic_count"] == once["topic_count"]
    assert report["added"] == [] and report["updated"] == ["series_barok_01"]


def test_real_pool_has_series_topics_without_excluded_episodes():
    pool = json.loads(Path("data/curatorial_topic_pool.json").read_text())
    groups = series_topics(pool["topics"])
    assert len(groups) == 14
    assert sum(len(v) for v in groups.values()) == 63
    assert "series_himalaya_01" not in {t["topic_id"] for t in pool["topics"]}
    assert pool["topic_count"] == len(pool["topics"])


BRIEF = """# Research note

## 1. Video
- [00:05](https://www.youtube.com/watch?v=abc123&t=5s) **Caravaggio** arrived in Rome in 1592, young, broke and homeless, having already been in trouble in Milan. He painted ordinary people.
- [07:17](https://www.youtube.com/watch?v=abc123&t=437s) The lamp he holds is not strong enough to light the whole scene in this painting.
"""


def _write_brief(tmp_path):
    path = tmp_path / "barok" / "01-caravaggio.md"
    path.parent.mkdir(parents=True)
    path.write_text(BRIEF)
    return {"research_brief": "barok/01-caravaggio.md"}


def test_brief_facts_attach_with_source_and_rewrite_rule(tmp_path):
    topic = _write_brief(tmp_path)
    art = {"canonical_id": "met_435844", "artist": "Caravaggio", "title": "The Musicians"}
    context = {}
    lineage = attach_topic_brief(context, topic, [art], root=tmp_path)
    assert lineage["available"] and lineage["works_with_facts"] == 1
    facts = art["research_notes"]["video_research"]
    assert facts[0]["source"].startswith("https://www.youtube.com/watch?v=abc123")
    assert "**" not in facts[0]["text"]
    assert "own words" in art["research_notes"]["video_research_rule"]
    assert context["research_brief"]["origin"] == "research_brief"


def test_missing_brief_is_marked_uncertain(tmp_path):
    context = {}
    lineage = attach_topic_brief(context, {"research_brief": "barok/09-none.md"}, [], root=tmp_path)
    assert lineage["available"] is False
    assert "research_brief_missing" in context["uncertain"]


def test_gate_text_is_transcript_only_and_rejects_bad_paths(tmp_path):
    topic = _write_brief(tmp_path)
    assert "Research note" not in brief_text_for_gate(topic, root=tmp_path)
    assert len(brief_passages(load_brief(topic, root=tmp_path))) == 2
    assert load_brief({"research_brief": "../../etc/passwd"}, root=tmp_path) == ""
