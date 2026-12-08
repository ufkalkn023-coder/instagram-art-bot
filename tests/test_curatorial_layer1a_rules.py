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


# --- RC2: an unverifiable required sense, genre or work type cannot stay primary ---------------

DIANA_TOPIC = {
    "topic_id": "myth_diana_huntress",
    "category": "philosophy_ideas",
    "title_en": "Diana the Huntress: Myth and the Chase",
    "description_en": "The goddess of the hunt with her nymphs and hounds.",
    "selection_criteria": {"search_queries": ["Diana painting", "Diana hunt"]},
}


def test_unverifiable_topic_sense_is_demoted_not_kept_primary():
    bare = _museum_work("met_d1", "Diana", subjects=["female figure"])
    result = assess_artwork_relevance(bare, DIANA_TOPIC)
    assert result.semantic["sense"]["status"] == "unknown"
    assert result.tier == SECONDARY
    assert "unverified_sense" in result.semantic["demotions"]


def test_verified_topic_sense_stays_primary():
    myth = _museum_work("met_d2", "Diana and Actaeon", subjects=["mythology", "hunt"])
    assert assess_artwork_relevance(myth, DIANA_TOPIC).tier == PRIMARY


LEMON_TOPIC = {
    "topic_id": "motif_lemons_still_life",
    "category": "shared_motif",
    "title_en": "Lemons in Still Life",
    "selection_criteria": {"search_queries": ["lemon still life", "lemons"]},
}


def test_unverifiable_required_genre_is_demoted():
    bare = _museum_work("met_l1", "A Lemon", subjects=["fruit"])
    result = assess_artwork_relevance(bare, LEMON_TOPIC)
    assert any(c["facet"] == "genre" and c["status"] == "unknown" for c in result.semantic["checks"])
    assert result.tier == SECONDARY
    assert "unverified_genre" in result.semantic["demotions"]
    genre = _museum_work("met_l2", "Still Life with Lemons", subjects=["fruit"])
    assert assess_artwork_relevance(genre, LEMON_TOPIC).tier == PRIMARY


def test_unverifiable_required_work_type_is_demoted():
    topic = {
        "topic_id": "motif_windmills_prints",
        "category": "shared_motif",
        "title_en": "Windmills in Prints",
        "selection_criteria": {"search_queries": ["windmill print", "windmill etching"]},
    }
    unknown = _museum_work("met_w1", "The Windmill", subjects=["windmill"], medium="", classification="")
    result = assess_artwork_relevance(unknown, topic)
    assert any(c["facet"] == "work_type" and c["status"] == "unknown" for c in result.semantic["checks"])
    assert result.tier == SECONDARY
    assert "unverified_work_type" in result.semantic["demotions"]
    etching = _museum_work("met_w2", "The Windmill", subjects=["windmill"], medium="Etching", classification="Print")
    assert assess_artwork_relevance(etching, topic).tier == PRIMARY
