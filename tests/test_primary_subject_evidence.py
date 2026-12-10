"""Main subject vs. secondary motif: a depicted-content tag is not the subject of a work.

A museum tag or Wikidata P180 "depicts" statement can be true and still name only a
minor element ("fish" held by an allegory of Geometry). Such tag-only evidence may
make a work primary only when the title does not name a different subject.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src import artwork_enrichment as ae
from src.curatorial_relevance import PRIMARY, SECONDARY, assess_artwork_relevance, build_topic_profile
from tests.test_curatorial_semantics import FISH, NARCISSUS, _topic, _work

ROSES = _topic("Roses in Art: Love, Thorns, and Time", "shared_motif", ["rose painting", "roses still life"])


def _assess(topic: dict, work: dict):
    return assess_artwork_relevance(work, build_topic_profile(topic))


def test_tiepolo_geometry_allegory_with_fish_tag_is_not_a_primary_fish_work():
    # met_437797 after Phase 5 enrichment: Met tags and Wikidata P180 both say "fish".
    work = _work(
        "met_437797", "Allegorical Figure Representing Geometry", date="1760-70", culture="Italian",
        artist="Giovanni Battista Tiepolo",
        subjects=["Sculpture", "Female Nudes", "Fish", "nude", "Rococo"],
    )
    res = _assess(FISH, work)
    assert res.tier != PRIMARY
    if res.tier == SECONDARY:
        assert "secondary_motif" in res.reason_en


def test_generic_still_life_title_with_consistent_fish_tags_stays_primary():
    work = _work("p_sl", "Still Life", subjects=["fish", "oysters", "lemons", "still life"])
    assert _assess(FISH, work).tier == PRIMARY


def test_title_named_by_the_work_own_tags_keeps_tag_evidence_primary():
    # "Vase of Flowers": every title word is confirmed by the record's tags, so the
    # tags describe the main content rather than a side detail.
    work = _work("p_vase", "Vase of Flowers", subjects=["flowers", "vase", "roses", "tulips"])
    assert _assess(ROSES, work).tier == PRIMARY


def test_portrait_with_rose_tag_is_a_secondary_motif():
    work = _work("p_port", "Portrait of a Young Woman", subjects=["rose", "woman", "pearls"])
    res = _assess(ROSES, work)
    assert res.tier == SECONDARY
    assert "secondary_motif" in res.reason_en


def test_title_hit_is_unaffected_by_competing_words():
    work = _work("p_fish", "Still Life with a Fish on a Pewter Plate", subjects=["still life"])
    assert _assess(FISH, work).tier == PRIMARY


def test_wikidata_main_subject_p921_is_main_evidence():
    work = _work(
        "p_narc", "Landscape with a Youth at a Spring", culture="Italian",
        subjects=["landscape"], main_subject_terms=["Narcissus"],
    )
    assert _assess(NARCISSUS, work).tier == PRIMARY


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "lib.sqlite3"
    conn = sqlite3.connect(path)
    ae.ensure_schema(conn)
    conn.commit()
    return path


def test_enrichment_separates_main_subject_terms_from_depicted_tags(db: Path):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "w_1", "wikidata", [
        ae.Fact("depicts", "fish", "secondary_structured", "id_matched", "high", "Q152"),
        ae.Fact("subject", "Narcissus", "secondary_structured", "id_matched", "high", "Q2"),
        ae.Fact("genre", "mythological painting", "secondary_structured", "id_matched", "high", "Q3"),
    ], source_ref="w")
    enr = ae.load_enrichment(conn, ["w_1"])["w_1"]
    assert sorted(enr["main"]) == ["Narcissus", "mythological painting"]
    rec = ae.merge_into_record({"subjects": [], "description": ""}, enr)
    assert sorted(rec["main_subject_terms"]) == ["Narcissus", "mythological painting"]
    assert "fish" in rec["subjects"]


@pytest.mark.parametrize("source", ["museum:vam", "museum:mia"])
def test_prose_from_unverified_terms_sources_is_never_quotable(db: Path, source: str):
    conn = sqlite3.connect(db)
    ae.replace_facts(conn, "w_2", source, [ae.official("description", "A long curatorial text about the scene.")],
                     source_ref="m")
    enr = ae.load_enrichment(conn, ["w_2"])["w_2"]
    assert enr["prose"] == []
    rec = ae.merge_into_record({"subjects": ["Painting"], "description": "Painting"}, enr)
    assert rec["description"] == "Painting"
    assert "curatorial text" not in " ".join(rec["subjects"])
    assert rec["evidence_notes"] == ["A long curatorial text about the scene."]


def test_curation_term_filter_also_drives_the_fts_column(db: Path):
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE normalized_artworks (canonical_id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO normalized_artworks VALUES ('w_3')")
    ae.replace_facts(conn, "w_3", "museum:nga", [
        ae.official("keyword", "Time of Day"), ae.official("keyword", "Mill"),
    ], source_ref="n")
    ae.register_sql_functions(conn)
    row = conn.execute(f"SELECT {ae.ENRICHMENT_FTS_SQL} FROM normalized_artworks n").fetchone()[0]
    assert "Mill" in row
    assert "Time of Day" not in row


def test_church_dedication_in_title_is_the_building_not_a_competing_subject():
    cathedral = _topic("Cathedral Interiors and Falling Light", "architecture", ["cathedral interior"])
    work = _work("p_stm", "Interior of St. Mark's, Venice", subjects=["interiors", "Venice, Italy", "cathedrals"])
    assert _assess(cathedral, work).tier == PRIMARY
