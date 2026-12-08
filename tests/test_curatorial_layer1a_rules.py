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


# --- RC1: what the title promises about its subject is a structural requirement ---------------


def _tier(topic: dict, title: str, subjects: list[str] | None = None, **extra) -> tuple[str, dict]:
    result = assess_artwork_relevance(_museum_work("met_x", title, subjects=subjects or ["painting"], **extra), topic)
    return result.tier, (result.semantic or {})


def test_city_topic_needs_the_promised_setting_not_just_the_city_name():
    topic = {
        "topic_id": "geo_paris_seine",
        "category": "geography_city",
        "title_en": "Paris Along the Seine",
        "selection_criteria": {"search_queries": ["Paris painting", "Seine painting"]},
    }
    tier, sem = _tier(topic, "A Street in Paris")
    assert tier == SECONDARY
    assert any(d.startswith("promise_unmet") for d in sem["demotions"])
    assert _tier(topic, "The Seine at Paris")[0] == PRIMARY


def test_coordinated_subjects_are_alternatives_not_extra_promises():
    topic = {
        "topic_id": "motif_lemons_oranges",
        "category": "shared_motif",
        "title_en": "Lemons and Oranges",
        "selection_criteria": {"search_queries": ["lemons still life", "oranges still life"]},
    }
    # "Oranges" is a co-subject of "Lemons", not a promise about them.
    tier, sem = _tier(topic, "Lemons on a Plate")
    assert tier == PRIMARY
    assert sem["promise_required"] == []


def test_scene_promise_in_subtitle_is_required_for_primary():
    topic = {
        "topic_id": "religion_jerome_candle",
        "category": "religion_sacred",
        "title_en": "Saint Jerome: Study by Candlelight",
        "selection_criteria": {"search_queries": ["Saint Jerome", "Jerome in his study"]},
    }
    tier, sem = _tier(topic, "Saint Jerome in the Wilderness")
    assert tier == SECONDARY
    assert any(d.startswith("promise_unmet") for d in sem["demotions"])
    assert _tier(topic, "Saint Jerome Reading by Candlelight")[0] == PRIMARY


def test_a_promise_synonym_that_is_the_topic_word_itself_does_not_verify_the_promise():
    topic = {
        "topic_id": "philosophy_vanitas_hourglass",
        "category": "philosophy_ideas",
        "title_en": "Vanitas: Skulls and Hourglasses",
        "selection_criteria": {"search_queries": ["vanitas still life", "vanitas skull"]},
    }
    tier, sem = _tier(topic, "Vanitas Still Life", ["still life"])
    assert tier == SECONDARY
    assert sem["promise_hits"] == []
    assert _tier(topic, "Vanitas Still Life with a Skull", ["still life"])[0] == PRIMARY


def test_promise_entailed_by_the_verified_story_counts_as_met():
    topic = {
        "topic_id": "myth_narcissus_water",
        "category": "philosophy_ideas",
        "title_en": "Narcissus by the Water",
        "selection_criteria": {"search_queries": ["Narcissus painting"]},
    }
    # The myth sense is verified (Ovid, youth); its story includes the pool, so "water" is shown.
    tier, sem = _tier(topic, "Narcissus", ["mythology", "youth", "Ovid"])
    assert sem["sense"]["status"] == "satisfied"
    assert tier == PRIMARY


def test_artist_topic_title_motifs_are_required():
    topic = {
        "topic_id": "artist_focus_example_painter",
        "category": "artist_focus",
        "title_en": "Moonlight and Snow in Example Painter",
        "selection_criteria": {"search_queries": ["Example Painter"], "artist": "Example Painter"},
    }
    tier, sem = _tier(topic, "Portrait of a Man", artist_name="Example Painter")
    assert tier == SECONDARY
    assert any(d.startswith("promise_unmet") for d in sem["demotions"])
    assert _tier(topic, "Village under Snow", artist_name="Example Painter")[0] == PRIMARY


def test_work_type_words_in_the_title_are_constraints_not_promises():
    topic = {
        "topic_id": "geo_venice_prints",
        "category": "geography_city",
        "title_en": "Venice Bridges in Prints and Paintings",
        "selection_criteria": {"search_queries": ["Venice bridge", "Venice print"]},
    }
    assert _tier(topic, "A Bridge in Venice", medium="Oil on canvas")[0] == PRIMARY


# --- RC3: a period or movement label comes before the date range; missing period terms ---------

from src.curatorial_relevance import REJECTED  # noqa: E402

NEOCLASSICAL_TOPIC = {
    "topic_id": "philosophy_stoics_neoclassical",
    "category": "philosophy_ideas",
    "title_en": "Stoic Philosophers in Neoclassical Art",
    "selection_criteria": {"search_queries": ["Stoic philosopher painting", "Seneca painting"]},
}


def _period_check(result) -> dict:
    return next(c for c in result.semantic["checks"] if c["facet"] == "period")


def test_museum_label_naming_another_period_contradicts_even_when_the_date_fits():
    work = _museum_work("aic_p1", "Stoic Philosopher", subjects=["philosophers"], creation_date="1760",
                        style_or_period="Rococo")
    result = assess_artwork_relevance(work, NEOCLASSICAL_TOPIC)
    assert result.tier == REJECTED
    assert result.rejection_reason.startswith("semantic_mismatch:period")


def test_museum_label_naming_the_period_satisfies_before_the_date():
    work = _museum_work("aic_p2", "Stoic Philosopher", subjects=["philosophers", "Neoclassicism"],
                        creation_date="1745")
    result = assess_artwork_relevance(work, NEOCLASSICAL_TOPIC)
    assert _period_check(result)["status"] == "satisfied"
    assert "label" in _period_check(result)["observed"]


def test_secondary_source_label_does_not_decide_the_period():
    work = _museum_work("wikidata_Q9", "Stoic Philosopher", subjects=["Rococo"], creation_date="1790",
                        source="wikidata", museum_code="wikidata", movement_style="Rococo")
    result = assess_artwork_relevance(work, NEOCLASSICAL_TOPIC)
    check = _period_check(result)
    assert check["status"] == "satisfied"  # decided by the date, not by the Wikidata movement
    assert "label" not in str(check["observed"])


def test_gothic_is_a_period_term_and_a_qualifier_period_is_checked():
    topic = {
        "topic_id": "religion_saints_gothic",
        "category": "religion_sacred",
        "title_en": "Saints in Gothic Art",
        "selection_criteria": {"search_queries": ["saint panel", "saint altarpiece"]},
    }
    late = _museum_work("met_g1", "Saint Barbara Panel", subjects=["saints"], creation_date="1650")
    assert assess_artwork_relevance(late, topic).rejection_reason == "semantic_mismatch:period:1650-1650"
    early = _museum_work("met_g2", "Saint Barbara Panel", subjects=["saints"], creation_date="1420")
    assert _period_check(assess_artwork_relevance(early, topic))["status"] == "satisfied"


def test_style_word_describing_the_depicted_subject_is_checked_on_text_not_on_the_painting_date():
    topic = {
        "topic_id": "religion_gothic_chapels",
        "category": "religion_sacred",
        "title_en": "Gothic Chapels in Old Paintings",
        "selection_criteria": {"search_queries": ["chapel interior", "gothic chapel"]},
    }
    gothic = _museum_work("rijks_c1", "Interior of a Gothic Chapel", subjects=["chapel"], creation_date="1660")
    result = assess_artwork_relevance(gothic, topic)
    style = next(c for c in result.semantic["checks"] if c["facet"] == "depicted_style")
    assert style["status"] == "satisfied"
    romanesque = _museum_work("rijks_c2", "Chapel Interior", subjects=["chapel", "Romanesque architecture"],
                              creation_date="1660")
    assert assess_artwork_relevance(romanesque, topic).rejection_reason == "semantic_mismatch:depicted_style:named: romanesque"
    plain = _museum_work("rijks_c3", "Chapel Interior", subjects=["chapel"], creation_date="1660")
    plain_result = assess_artwork_relevance(plain, topic)
    assert plain_result.tier != REJECTED
    assert "depicted_style" in plain_result.semantic["unknowns"]
