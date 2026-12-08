"""Layer 1a deterministic curatorial rules (source trust, unverifiable promises, topic promises, period labels).

Topics here are deliberately not the 30-topic evaluation set, so the rules are tested as
general behaviour rather than as fixes for named cases.
"""

from __future__ import annotations

from src.artwork_enrichment import merge_into_record
from src.curatorial_relevance import PRIMARY, SECONDARY, assess_artwork_relevance

LUTE_TOPIC = {
    "topic_id": "motif_lute_players",
    "category": "shared_motif",
    "title_en": "Lute Players and Music Making",
    "selection_criteria": {"search_queries": ["lute player", "lute painting"]},
}


def _museum_work(cid: str, title: str, *, subjects: list[str], description: str = "", **extra) -> dict:
    rec = {
        "canonical_id": cid,
        "source": cid.split("_", 1)[0],
        "title": title,
        "artist_name": "Unknown Master",
        "creation_date": "1650",
        "medium": "Oil on canvas",
        "classification": "Painting",
        "subjects": list(subjects),
        "description": description or " ".join(subjects),
    }
    rec.update(extra)
    return rec


def _wikidata_enrichment(*terms: str, main: tuple[str, ...] = ()) -> dict:
    return {
        "terms": [*terms, *main], "main": list(main), "prose": [], "restricted_prose": [],
        "sources": ["wikidata"], "derived_terms": [*terms, *main], "derived_main": list(main),
    }


# --- RC4: a topic match backed only by Wikidata or other derived facts cannot be primary --------


def test_wikidata_only_anchor_is_demoted_to_secondary():
    rec = merge_into_record(
        _museum_work("rijksmuseum_1", "A Merry Company", subjects=["merry company"]),
        _wikidata_enrichment("lute"),
    )
    result = assess_artwork_relevance(rec, LUTE_TOPIC)
    assert result.tier == SECONDARY
    assert "derived_source_only" in result.semantic["demotions"]


def test_wikidata_anchor_confirmed_by_museum_tags_stays_primary():
    rec = merge_into_record(
        _museum_work("rijksmuseum_2", "A Merry Company", subjects=["merry company", "lutes"]),
        _wikidata_enrichment("lute"),
    )
    assert assess_artwork_relevance(rec, LUTE_TOPIC).tier == PRIMARY


def test_wikidata_anchor_confirmed_by_curator_text_stays_primary():
    rec = merge_into_record(
        _museum_work(
            "rijksmuseum_3", "A Merry Company", subjects=["merry company"],
            description="merry company. A young man tunes his lute while the company sings.",
        ),
        _wikidata_enrichment("lute"),
    )
    assert assess_artwork_relevance(rec, LUTE_TOPIC).tier == PRIMARY


def test_title_match_stays_primary_whatever_the_enrichment_source():
    rec = merge_into_record(
        _museum_work("rijksmuseum_4", "The Lute Player", subjects=["genre"]),
        _wikidata_enrichment("lute"),
    )
    assert assess_artwork_relevance(rec, LUTE_TOPIC).tier == PRIMARY


def test_record_imported_from_wikidata_cannot_be_primary_on_its_own_tags_or_movement():
    movement_topic = {
        "topic_id": "movement_nazarene",
        "category": "art_movement",
        "title_en": "Devotion and Line in the Nazarene Movement",
        "selection_criteria": {"search_queries": ["Nazarene movement", "Nazarene painting"]},
    }
    rec = _museum_work(
        "wikidata_Q1", "Portrait of a Lady", subjects=["Nazarene movement"],
        source="wikidata", museum_code="wikidata", style_or_period="Nazarene movement",
    )
    result = assess_artwork_relevance(rec, movement_topic)
    assert result.tier == SECONDARY
    assert "derived_source_only" in result.semantic["demotions"]
    titled = _museum_work(
        "wikidata_Q2", "Nazarene Study of the Virgin", subjects=["Nazarene movement"],
        source="wikidata", museum_code="wikidata",
    )
    assert assess_artwork_relevance(titled, movement_topic).tier == PRIMARY
