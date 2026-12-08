"""Tests for provenance-tracked artwork enrichment (src/artwork_enrichment.py)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.build_artwork_library import UPSERT_SQL, init_db, normalize_and_rebuild_fts
from src import artwork_enrichment as ae
from src.curatorial_selector import load_archive_publish_ready_artworks, load_library_candidates_for_topic


def _row(cid: str, title: str, **extra) -> dict:
    museum, oid = cid.split("_", 1)
    base = {
        "canonical_id": cid, "museum_code": museum, "source_object_id": oid, "museum_name": museum.upper(),
        "museum_record_url": f"https://example.org/{oid}", "title": title, "artist_name": "Jan Steen",
        "creation_date": "1660", "artistic_technique_json": '["oil on canvas"]', "subjects_json": '["Painting"]',
        "culture": None, "movement_style": None, "style_or_period": None, "classification": "Painting",
        "cultural_origin": None, "origin_place": None, "image_url": "https://example.org/i.jpg",
        "image_width": 2000, "image_height": 1500, "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain", "image_license": "CC0-1.0",
    }
    base.update(extra)
    return base


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "lib.sqlite3"
    conn = init_db(path)
    with conn:
        conn.executemany(UPSERT_SQL, [_row("met_1", "Young Man by a Pool"), _row("met_2", "Kitchen Scene")])
        conn.execute("UPDATE normalized_artworks SET archive_tier='publish_ready'")
    ae.ensure_schema(conn)
    conn.commit()
    conn.close()
    return path


def test_replace_facts_only_touches_its_own_source(db: Path):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "met_1", "museum:met", [ae.official("subject", "Narcissus")], source_ref="m")
    ae.replace_facts(conn, "met_1", "wikidata",
                     [ae.Fact("depicts", "Echo", "secondary_structured", "id_matched", "high", "Q1")], source_ref="w")
    # Re-running the museum source replaces its facts but leaves Wikidata's in place.
    ae.replace_facts(conn, "met_1", "museum:met", [ae.official("subject", "reflection")], source_ref="m")
    rows = sorted(conn.execute("SELECT source, value FROM artwork_facts WHERE canonical_id='met_1'"))
    assert rows == [("museum:met", "reflection"), ("wikidata", "Echo")]


def test_fact_rejects_unknown_field_and_derivation():
    with pytest.raises(ValueError):
        ae.Fact("mood", "x", "official_museum", "source_asserted", "high")
    with pytest.raises(ValueError):
        ae.Fact("depicts", "x", "guess", "source_asserted", "high")


def test_load_enrichment_uses_only_trusted_facts(db: Path):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "met_1", "museum:met", [ae.official("subject", "Narcissus")], source_ref="m")
    ae.replace_facts(conn, "met_1", "wikidata", [
        ae.Fact("depicts", "spring", "secondary_structured", "needs_review", "medium", "Q2"),
        ae.Fact("depicts", "AI guess", "inferred", "needs_review", "low"),
    ], source_ref="w")
    enr = ae.load_enrichment(conn, ["met_1", "met_2"])
    assert enr["met_1"]["terms"] == ["Narcissus"]
    assert "met_2" not in enr


def test_iconclass_notation_resolves_to_short_label(db: Path):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "met_1", "museum:met", [ae.official("iconclass", "73A52", "73A52")], source_ref="m")
    assert ae.load_enrichment(conn, ["met_1"]) == {}  # unlabelled notation is not matchable text
    conn.execute("INSERT INTO vocabulary_terms VALUES ('iconclass','73A52',"
                 "'the Annunciation: Mary, usually reading, is visited by the angel','2026-12-07',NULL)")
    assert ae.load_enrichment(conn, ["met_1"])["met_1"]["terms"] == ["the Annunciation"]


@pytest.mark.parametrize(
    ("artist", "span", "creators", "years", "verdict"),
    [
        ("Rembrandt van Rijn", (1650, 1650), ["Rembrandt"], [1650], "ok"),
        ("Canaletto", (1754, 1754), ["Giovanni Antonio Canal"], [1754], "ok"),
        ("Workshop of Velázquez", (1632, 1632), ["http://www.wikidata.org/.well-known/genid/x"], [1632], "ok"),
        ("Admiraliteit van Amsterdam", (1662, 1668), ["Reinier Nooms"], [1665], "review"),
        ("Jan Steen", (1660, 1660), ["Claude Monet"], [1890], "conflict"),
        ("Unknown", None, ["Anyone"], [], "ok"),
    ],
)
def test_wikidata_sanity(artist, span, creators, years, verdict):
    assert ae.wikidata_sanity(artist_name=artist, year_span=span, wd_creators=creators, wd_years=years)[0] == verdict


def test_wikidata_facts_status_follows_verdict():
    props = {"P180": [("Q1", "Narcissus"), ("Q9", "Q9")], "P136": [("Q2", "mythological painting")]}
    ok = ae.wikidata_facts(props, verdict="ok")
    assert {(f.field, f.value, f.verification_status) for f in ok} == {
        ("depicts", "Narcissus", "id_matched"), ("genre", "mythological painting", "id_matched")}
    assert all(f.verification_status == "conflict" for f in ae.wikidata_facts(props, verdict="conflict"))


def test_official_extractors_keep_sources_apart():
    facts, ids = ae.extract_met({"accessionNumber": "1986.138", "objectWikidata_URL": "https://www.wikidata.org/wiki/Q4",
                                 "tags": [{"term": "Cupid", "Wikidata_URL": "https://www.wikidata.org/wiki/Q5"}]})
    assert [(f.field, f.value, f.value_id) for f in facts] == [("subject", "Cupid", "Q5")]
    assert ("wikidata_qid", "Q4", "museum_declared") in ids
    facts, _ = ae.extract_aic({"style_titles": ["19th century", "Pointillism"], "description": "<p>A <em>park</em>.</p>"})
    assert [(f.field, f.value) for f in facts if f] == [("style", "Pointillism"), ("description", "A park .")]
    facts, _ = ae.extract_nga({"terms": [{"termtype": "Keyword", "term": "Keywords"}, {"termtype": "Theme", "term": "Life of Christ"}]})
    assert [(f.field, f.value) for f in facts if f] == [("theme", "Life of Christ")]


def test_selector_loaders_merge_trusted_enrichment_and_fts_finds_it(db: Path):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "met_1", "wikidata",
                     [ae.Fact("depicts", "Narcissus", "secondary_structured", "id_matched", "high", "Q1")], source_ref="w")
    conn.commit()
    normalize_and_rebuild_fts(conn)
    conn.close()

    rows = {r["canonical_id"]: r for r in load_archive_publish_ready_artworks(db)}
    assert "Narcissus" in rows["met_1"]["subjects"]
    assert rows["met_1"]["subjects"][0] == "Painting"  # raw museum subjects stay first
    assert rows["met_1"]["enrichment"]["sources"] == ["wikidata"]
    assert "enrichment" not in rows["met_2"]

    topic = {"title_en": "Narcissus", "selection_criteria": {"search_queries": ["narcissus"]}}
    found = load_library_candidates_for_topic(topic, library_db=db, include_pool_index=False, publish_ready_only=True)
    assert [r["canonical_id"] for r in found] == ["met_1"]
    assert "Narcissus" in found[0]["depicted_terms"]


def test_loaders_work_without_enrichment_tables(tmp_path: Path):
    path = tmp_path / "plain.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE normalized_artworks (canonical_id TEXT PRIMARY KEY, museum_code TEXT, source_object_id TEXT,"
        " title TEXT, artist_name TEXT, rights_state TEXT, work_copyright_status TEXT, image_license TEXT,"
        " subjects_json TEXT, artistic_technique_json TEXT, archive_tier TEXT);"
        "INSERT INTO normalized_artworks VALUES ('met_9','met','9','A','B','verified_open_usable','public_domain',"
        "'CC0-1.0','[]','[]','publish_ready');"
    )
    conn.commit()
    conn.close()
    rows = load_archive_publish_ready_artworks(path)
    assert [r["canonical_id"] for r in rows] == ["met_9"]
    assert json.dumps(rows[0], default=str)


@pytest.mark.parametrize(
    ("term", "usable"),
    [("Narcissus", True), ("green (color)", False), ("study", False), ("Time of Day", False),
     ("Victoria and Albert Museum", False), ("龍", False), ("Life of Christ", True)],
)
def test_curation_term_filter(term, usable):
    assert ae.is_curation_term(term) is usable


def test_wikidata_terms_never_enter_quotable_description(db: Path):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "met_1", "wikidata", [
        ae.Fact("depicts", "Narcissus", "secondary_structured", "id_matched", "high", "Q1"),
        ae.Fact("description", "Community-written text", "secondary_structured", "id_matched", "high"),
    ], source_ref="w")
    ae.replace_facts(conn, "met_1", "museum:met",
                     [ae.official("description", "The youth gazes at his reflection.")], source_ref="m")
    enr = ae.load_enrichment(conn, ["met_1"])["met_1"]
    assert enr["prose"] == ["The youth gazes at his reflection."]
    rec = ae.merge_into_record({"subjects": ["Painting"], "description": "Painting"}, enr)
    assert "Narcissus" in rec["subjects"]
    assert "Narcissus" not in rec["description"]
    assert "Community-written" not in rec["description"]
    assert rec["description"] == "Painting The youth gazes at his reflection."


def test_load_enrichment_marks_terms_backed_only_by_secondary_sources(db: Path):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "met_1", "museum:met", [ae.official("subject", "pool")], source_ref="m")
    ae.replace_facts(conn, "met_1", "wikidata", [
        ae.Fact("depicts", "lute", "secondary_structured", "id_matched", "high", "Q1"),
        ae.Fact("depicts", "pool", "secondary_structured", "id_matched", "high", "Q2"),
        ae.Fact("subject", "music", "secondary_structured", "id_matched", "high", "Q3"),
    ], source_ref="w")
    enr = ae.load_enrichment(conn, ["met_1"])["met_1"]
    # "pool" is also asserted by the museum, so only "lute" and "music" are secondary-only.
    assert enr["derived_terms"] == ["lute", "music"]
    assert enr["derived_main"] == ["music"]
    rec = ae.merge_into_record({"subjects": ["Painting"], "description": "Painting"}, enr)
    assert rec["derived_subject_terms"] == ["lute", "music"]
    assert rec["derived_main_subject_terms"] == ["music"]
