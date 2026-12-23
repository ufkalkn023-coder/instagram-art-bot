"""Phase 7: research context reads sourced facts and feeds copy without inventing claims."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from src.artwork_enrichment import SCHEMA_SQL
from src.carousel_copy import build_curatorial_caption_bundle
from src.editorial_research_context import (
    attach_research_notes,
    build_research_context,
    research_lineage,
)


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "k.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "CREATE TABLE normalized_artworks (canonical_id TEXT PRIMARY KEY, creation_date TEXT, century INTEGER, "
        "movement_style TEXT, style_or_period TEXT, culture TEXT, museum_record_url TEXT)"
    )
    rows = [
        ("aic_1", "description", "A museum note. Second sentence. Third sentence.", None, "museum:aic",
         "https://api.artic.edu/1", "official_museum"),
        ("aic_1", "subject", "lilies", None, "museum:aic", "https://api.artic.edu/1", "official_museum"),
        ("vam_2", "description", "Restricted V&A prose.", None, "museum:vam", "https://vam/2", "official_museum"),
        ("vam_2", "depicts", "lilies", None, "museum:vam", "https://vam/2", "official_museum"),
        ("vam_2", "depicts", "Q123", None, "wikidata", "https://wd/2", "secondary_structured"),
    ]
    for cid, field, value, vid, source, ref, deriv in rows:
        conn.execute(
            "INSERT INTO artwork_facts VALUES (?,?,?,?,?,?,?,?,?,?)",
            (cid, field, value, vid, source, ref, "2026-12-07", deriv, "source_asserted", "high"),
        )
    conn.execute("INSERT INTO normalized_artworks VALUES ('aic_1','c. 1900',20,'Impressionism','', '', '')")
    conn.commit()
    conn.close()
    return path


ARTS = [
    {"canonical_id": "aic_1", "title": "Water Lilies", "artist": "Claude Monet", "year": "c. 1900",
     "museum": "Art Institute of Chicago", "source_url": "https://www.artic.edu/artworks/1"},
    {"canonical_id": "vam_2", "title": "Lily Study", "artist": "Unknown", "year": "1880",
     "museum": "V&A", "source_url": "https://collections.vam.ac.uk/2"},
]


def test_context_keeps_sources_and_licence_limits(tmp_path: Path) -> None:
    ctx = build_research_context({"title_en": "Lilies"}, ARTS, library_db=_db(tmp_path))
    assert ctx["knowledge_db"] == "read"
    aic, vam = ctx["works"]
    assert aic["curator_notes"][0]["source_ref"] == "https://api.artic.edu/1"
    assert aic["curator_notes"][0]["text"].count(".") <= 2
    assert vam["curator_notes"] == []  # V&A prose is not quotable
    assert "curator_note_not_quotable_license_unverified" in vam["uncertain"]
    assert "date_approximate" in aic["uncertain"]
    assert aic["movement_or_period"] == "Impressionism"
    assert ctx["shared_motifs"]["terms"] == ["lilies"]
    assert "topic_history_not_sourced" in ctx["uncertain"]
    assert research_lineage(ctx)["sufficient"] is True


def test_a_bce_work_gets_no_ce_century_or_year_span(tmp_path: Path) -> None:
    relief = {**ARTS[0], "title": "Relief", "year": "1900\u20131801 BCE"}  # the library row says century 20
    ctx = build_research_context({"title_en": "Egypt"}, [relief], library_db=_db(tmp_path))
    assert ctx["works"][0]["century"] is None and ctx["period"]["year_span"] is None
    ctx = build_research_context({"title_en": "Lilies"}, ARTS, library_db=tmp_path / "k.sqlite3")
    assert ctx["works"][0]["century"] == 20 and ctx["period"]["year_span"] == [1880, 1900]


def test_missing_db_is_reported_not_hidden(tmp_path: Path) -> None:
    ctx = build_research_context({"title_en": "X"}, ARTS, library_db=tmp_path / "missing.sqlite3")
    assert ctx["knowledge_db"] == "missing"
    assert ctx["narrative_potential"]["sufficient"] is False


def test_deterministic_caption_keeps_catalogue_tag_counts_internal(tmp_path: Path) -> None:
    """Phase 9: the sourced motif stays research evidence; tag counts never reach the caption."""
    arts = [dict(a) for a in ARTS]
    ctx = build_research_context({"title_en": "Lilies"}, arts, library_db=_db(tmp_path))
    attach_research_notes(arts, ctx)
    assert ctx["shared_motifs"]["terms"] == ["lilies"]
    result = build_curatorial_caption_bundle({"title_en": "Lilies", "category": "motif"}, arts)
    assert "catalogue record" not in result.caption_en.lower()
    assert "of these works with" not in result.caption_en
    assert "katalog kay" not in result.caption_tr.lower()
    assert "—" not in result.caption_en


def test_no_research_means_no_research_sentence() -> None:
    result = build_curatorial_caption_bundle({"title_en": "Lilies", "category": "motif"}, [dict(a) for a in ARTS])
    assert "catalogue record" not in result.bundle.narrative_paragraph.lower()


class _FakeModels:
    def __init__(self) -> None:
        self.prompt = ""

    def generate_content(self, *, model: str, contents: str, config=None):
        self.prompt = contents

        class _R:
            text = "{}"

        return _R()


class _FakeClient:
    def __init__(self) -> None:
        self.models = _FakeModels()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_model_prompt_receives_sourced_notes(tmp_path: Path) -> None:
    arts = [dict(a) for a in ARTS]
    attach_research_notes(arts, build_research_context({"title_en": "Lilies"}, arts, library_db=_db(tmp_path)))
    client = _FakeClient()
    build_curatorial_caption_bundle({"title_en": "Lilies"}, arts, allow_gemini=True, client=client)
    assert "research_notes" in client.models.prompt
    assert "https://api.artic.edu/1" in client.models.prompt
    assert "do not state it as fact" in client.models.prompt


def test_generic_and_raw_catalogue_terms_are_not_written_as_research() -> None:
    arts = [
        {"title": "A", "artist": "X", "research_notes": {"catalogue_terms": ["man", "hat", "glass, rummer"]}},
        {"title": "B", "artist": "Y", "research_notes": {"catalogue_terms": ["man", "hat", "glass, rummer"]}},
    ]
    result = build_curatorial_caption_bundle({"title_en": "Tables", "category": "motif"}, arts)
    assert "catalogue record" not in result.bundle.narrative_paragraph.lower()


def test_on_topic_motif_is_preferred() -> None:
    arts = [
        {"title": "A", "artist": "X", "research_notes": {"catalogue_terms": ["Annunciation", "Gabriel", "lily"]}},
        {"title": "B", "artist": "Y", "research_notes": {"catalogue_terms": ["Annunciation", "lily"]}},
    ]
    # The ranked motif stays internal evidence (Phase 9); the viewer caption omits it.
    from src.carousel_copy import _research_detail_sentences

    en, _ = _research_detail_sentences(arts, "The Annunciation")
    assert "tag 2 of these works with Annunciation and lily" in en
    result = build_curatorial_caption_bundle({"title_en": "The Annunciation", "category": "motif"}, arts)
    assert "of these works with" not in result.bundle.narrative_paragraph


def test_department_is_not_reported_as_movement() -> None:
    art = {"canonical_id": "x_1", "title": "T", "artist": "A", "style": "European Painting and Sculpture"}
    work = build_research_context({"title_en": "T"}, [art])["works"][0]
    assert work["movement_or_period"] == ""
    assert work["collection_department"] == "European Painting and Sculpture"


def test_wikidata_description_is_not_a_curator_note() -> None:
    art = {"canonical_id": "wikidata_Q1", "title": "T", "artist": "A", "description": "painting by A."}
    work = build_research_context({"title_en": "T"}, [art])["works"][0]
    assert work["curator_notes"] == []
    assert "description_from_wikidata_only" in work["uncertain"]
