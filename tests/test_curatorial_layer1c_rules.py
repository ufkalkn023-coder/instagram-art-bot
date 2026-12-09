"""Layer 1c deterministic coverage rules: name folding, compound terms, parsing and medium.

Every topic and artwork here is invented for the test. None is an evaluation topic or a
real catalogue record, so the rules are tested as general behaviour, not as fixes for
named cases.
"""

from __future__ import annotations

from src.curatorial_relevance import PRIMARY, REJECTED, SECONDARY, assess_artwork_relevance
from src.curatorial_selector import matches_artist_criteria
from src.editorial_memory import normalize_text
from src.museum_pool import normalize_artist_name
from src.text_folding import fold_diacritics


def _work(cid: str, title: str, *, artist: str = "Unknown Master", subjects: tuple[str, ...] = (),
          description: str = "", medium: str = "Oil on canvas", classification: str = "Painting",
          date: str = "1850", **extra) -> dict:
    rec = {
        "canonical_id": cid,
        "source": cid.split("_", 1)[0],
        "title": title,
        "artist_name": artist,
        "creation_date": date,
        "medium": medium,
        "classification": classification,
        "subjects": list(subjects),
        "description": description,
    }
    rec.update(extra)
    return rec


# --- 1. Accent- and diacritic-insensitive names ---------------------------------------------


def test_fold_handles_letters_that_nfkd_does_not_decompose():
    assert fold_diacritics("Søren Ærøskøbing") == "Soren Aeroskobing"
    assert fold_diacritics("Œuvre Straße Łukasz Đorđe Þór") == "Oeuvre Strasse Lukasz Dorde Thor"
    assert fold_diacritics("Müller Çelik Şahin Éloïse Ångström") == "Muller Celik Sahin Eloise Angstrom"


def test_normalizers_fold_instead_of_splitting_words():
    assert normalize_text("Kjeld Brøndsted") == "kjeld brondsted"
    assert normalize_artist_name("Kjeld Brøndsted") == "kjeld brondsted"


def test_artist_match_ignores_diacritics_in_either_spelling():
    assert matches_artist_criteria("Kjeld Brøndsted", "Kjeld Brondsted")
    assert matches_artist_criteria("Brondsted, Kjeld", "Kjeld Brøndsted")
    assert matches_artist_criteria("Ilse Sćepanović", "Ilse Scepanovic")
    # Folding never merges two different surnames.
    assert not matches_artist_criteria("Kjeld Brandsted", "Kjeld Brondsted")


ARTIST_TOPIC = {
    "topic_id": "artist_focus_kjeld_brondsted",
    "category": "artist_focus",
    "title_en": "Pale Rooms of Kjeld Brondsted",
    "selection_criteria": {"search_queries": ["Kjeld Brondsted", "Brondsted interior"],
                           "artist": "Kjeld Brondsted"},
}


def test_artist_topic_written_without_diacritics_accepts_the_accented_record():
    work = _work("smk_x1", "Interior with an Open Door", artist="Kjeld Brøndsted")
    result = assess_artwork_relevance(work, ARTIST_TOPIC)
    assert result.rejection_reason != "artist_mismatch"
    assert result.tier in (PRIMARY, SECONDARY)


PLACE_TOPIC = {
    "topic_id": "geo_vaxholm_harbors",
    "category": "geography_city",
    "title_en": "Vaxholm Harbor Mornings",
    "selection_criteria": {"search_queries": ["Vaxholm harbor", "Vaxholm"]},
}


def test_place_term_matches_accented_metadata():
    work = _work("nm_x2", "Morning at Våxholm", subjects=("harbor",))
    assert assess_artwork_relevance(work, PLACE_TOPIC).tier == PRIMARY


# --- 2. Compound terms: classifier qualifiers and a place that is the whole title head --------

PERIOD_TOPIC = {
    "topic_id": "period_momoyama_castle_towns",
    "category": "date_range_period",
    "title_en": "Momoyama Period Castle Towns (1568-1600)",
    "selection_criteria": {"search_queries": ["Momoyama period painting", "castle town painting"],
                           "year_range": [1568, 1600]},
}


def test_period_qualifier_does_not_have_to_co_occur_with_its_name():
    work = _work("cma_m1", "Pleasures at Fushimi, from Famous Views of Momoyama", date="1590")
    assert assess_artwork_relevance(work, PERIOD_TOPIC).tier == PRIMARY


def test_period_qualifier_alone_is_not_evidence():
    work = _work("cma_m2", "Period Room with Folding Screens", date="1590")
    assert assess_artwork_relevance(work, PERIOD_TOPIC).tier != PRIMARY


SHOP_TOPIC = {
    "topic_id": "sociology_cobblers",
    "category": "sociology_society",
    "title_en": "Cobblers and Their Customers in Genre Painting",
    "selection_criteria": {"search_queries": ["cobbler shop painting", "shoemaker at work"]},
}


def test_shop_qualifier_lets_the_trade_word_stand_alone():
    work = _work("rm_c1", "The Village Cobbler")
    assert assess_artwork_relevance(work, SHOP_TOPIC).tier == PRIMARY


def test_shop_alone_does_not_make_any_shop_a_cobbler():
    work = _work("rm_c2", "The Greengrocer's Shop")
    assert assess_artwork_relevance(work, SHOP_TOPIC).tier != PRIMARY


BREWER_TOPIC = {
    "topic_id": "sociology_brewers",
    "category": "sociology_society",
    "title_en": "Brewers and the Mash Tun",
    "selection_criteria": {"search_queries": ["brewer workshop", "brewer at work"]},
}


def test_trade_word_alone_still_finds_the_trade():
    work = _work("rm_b1", "The Brewer Tasting His Ale")
    assert assess_artwork_relevance(work, BREWER_TOPIC).tier == PRIMARY


def test_place_or_product_derived_from_a_trade_word_is_not_the_trade():
    # "brewery" is where beer is made, not the brewer: a derivation, not an inflection.
    work = _work("rm_b2", "View of the Old Brewery by the River")
    assert assess_artwork_relevance(work, BREWER_TOPIC).tier == REJECTED


def test_maker_surname_is_not_subject_evidence_outside_artist_topics():
    work = _work("rm_b3", "A Ram", artist="Hendrick Brewer")
    assert assess_artwork_relevance(work, BREWER_TOPIC).tier == REJECTED


CITY_TOPIC = {
    "topic_id": "geo_valparaiso",
    "category": "geography_city",
    "title_en": "Valparaiso: Hills, Stairs, and Painted Walls",
    "selection_criteria": {"search_queries": ["Valparaiso street", "Valparaiso harbor"]},
}


def test_place_that_is_the_whole_title_head_is_not_narrowed_by_query_partners():
    work = _work("nga_v1", "Pavement, Valparaiso")
    assert assess_artwork_relevance(work, CITY_TOPIC).tier == PRIMARY


def test_place_head_still_owes_the_promise_its_subtitle_makes():
    # RC1 (layer 1a): "Harbor" in the subtitle is a promise, so the bare place is secondary.
    topic = {**CITY_TOPIC, "title_en": "Valparaiso: Hills, Stairs, and Harbor Light"}
    result = assess_artwork_relevance(_work("nga_v3", "Pavement, Valparaiso"), topic)
    assert result.tier == SECONDARY
    assert any(d.startswith("promise_unmet") for d in result.semantic["demotions"])


def test_query_partner_alone_still_does_not_qualify():
    work = _work("nga_v2", "Street in Lima")
    assert assess_artwork_relevance(work, CITY_TOPIC).tier == REJECTED


EVENT_TOPIC = {
    "topic_id": "event_lyon_commune",
    "category": "historical_event",
    "title_en": "Barricades of 1834: The Lyon Uprising in Prints",
    "selection_criteria": {"search_queries": ["Lyon uprising", "Lyon barricade"]},
}


def test_named_place_still_narrowed_when_it_is_not_the_title_head():
    work = _work("bnf_l1", "View of Lyon from the River", medium="Etching", classification="Print")
    assert assess_artwork_relevance(work, EVENT_TOPIC).tier != PRIMARY


DISTRICT_TOPIC = {
    "topic_id": "geo_moor_district",
    "category": "geography_city",
    "title_en": "Still Tarns of the Northern Moor District",
    "selection_criteria": {"search_queries": ["Moor District tarn", "Moor District"]},
}


def test_multi_word_place_name_keeps_its_compound():
    work = _work("vam_d1", "A Moor at Dusk")
    assert assess_artwork_relevance(work, DISTRICT_TOPIC).tier != PRIMARY


# --- 3. Parsing: required generic words, "in A and B", fillers, coordinated places --------

DOOR_TOPIC = {
    "topic_id": "motif_open_doors",
    "category": "shared_motif",
    "title_en": "Open Doors: Two Rooms at Once",
    "selection_criteria": {"search_queries": ["open door painting", "by the door"],
                           "required_keywords": ["door", "doorway", "threshold"]},
}


def test_generic_word_the_curator_requires_and_the_title_names_is_the_subject():
    result = assess_artwork_relevance(_work("rm_d1", "Woman at a Door"), DOOR_TOPIC)
    assert result.tier == PRIMARY


def test_modifier_of_the_subject_is_not_the_lead_and_not_evidence_alone():
    assert assess_artwork_relevance(_work("rm_d2", "Open Field at Noon"), DOOR_TOPIC).tier != PRIMARY


YEAR_TOPIC = {
    "topic_id": "year_1791_snapshot",
    "category": "specific_year",
    "title_en": "The Year 1791 in Landscapes and Portraits",
    "selection_criteria": {"search_queries": ["1791 painting", "1791 landscape", "1791 portrait"],
                           "exact_year": 1791},
}


def test_title_listing_two_genres_accepts_either():
    portrait = _work("nm_y1", "Portrait of a Magistrate", date="1791")
    landscape = _work("nm_y2", "River Landscape with Mill", date="1791")
    for work in (portrait, landscape):
        result = assess_artwork_relevance(work, YEAR_TOPIC)
        assert result.tier != REJECTED, result.rejection_reason


def test_title_listing_two_genres_still_rejects_a_third():
    still_life = _work("nm_y3", "Still Life with Lemons", date="1791")
    assert assess_artwork_relevance(still_life, YEAR_TOPIC).tier == REJECTED


SELF_TOPIC = {
    "topic_id": "compare_painters_saw_themselves",
    "category": "comparative_art",
    "title_en": "Why Painters Stared Back at Themselves",
    "selection_criteria": {"search_queries": ["self-portrait painting", "self portrait"],
                           "required_keywords": ["self-portrait", "self portrait"]},
}


def test_pronoun_is_never_a_title_promise():
    from src.curatorial_relevance import build_topic_profile

    sem = build_topic_profile(SELF_TOPIC).semantics
    assert not any(p.startswith("themsel") for p in sem.required_promises)


def test_reflexive_pronoun_reads_as_self_and_back_views_stay_out():
    assert assess_artwork_relevance(_work("mia_s1", "Self-Portrait with Palette"), SELF_TOPIC).tier == PRIMARY
    assert assess_artwork_relevance(_work("mia_s2", "Woman Seen from the Back"), SELF_TOPIC).tier != PRIMARY


TWIN_CITY_TOPIC = {
    "topic_id": "geo_lahore_multan",
    "category": "geography_city",
    "title_en": "Lahore and Multan in Company Painting",
    "selection_criteria": {"search_queries": ["Lahore fort", "Multan painting", "Lahore miniature"]},
}


def test_every_place_in_a_coordinated_title_head_is_a_lead_subject():
    work = _work("vam_t1", "View of the Fort, Multan", medium="Watercolour on paper")
    result = assess_artwork_relevance(work, TWIN_CITY_TOPIC)
    assert result.tier == PRIMARY, (result.semantic or {}).get("demotions")


# --- 4. Medium named by the title: lead technique, not the department's classification ----

COAST_TOPIC = {
    "topic_id": "period_belle_epoque_coasts",
    "category": "date_range_period",
    "title_en": "Belle Epoque Coasts in Watercolor and Oil (1890-1910)",
    "selection_criteria": {"search_queries": ["coast watercolor 1900", "French coast painting"],
                           "year_range": [1890, 1910]},
}


def test_watercolor_filed_as_drawing_satisfies_a_watercolor_title():
    work = _work("nga_w1", "Coast with Cliffs at Dawn", medium="Watercolor over graphite on wove paper",
                 classification="Drawing", date="1901")
    result = assess_artwork_relevance(work, COAST_TOPIC)
    assert result.tier != REJECTED, result.rejection_reason


def test_oil_still_satisfies_the_oil_half_of_the_title():
    work = _work("nga_w2", "Coast near Fecamp", date="1899")
    assert assess_artwork_relevance(work, COAST_TOPIC).tier != REJECTED


def test_drawing_with_a_touch_of_watercolor_is_not_a_watercolor():
    work = _work("nga_w3", "Study of the Coast", medium="Graphite with touches of watercolor",
                 classification="Drawing", date="1901")
    assert assess_artwork_relevance(work, COAST_TOPIC).rejection_reason == "semantic_mismatch:work_type:drawing"


def test_lead_technique_ends_at_the_first_comma():
    from src.curatorial_semantics import lead_medium

    assert lead_medium({"medium": "Pen and brown ink, watercolor"}) is None
    assert lead_medium({"medium": "Watercolor, with graphite, on ivory wove paper"}) == "watercolor"
    assert lead_medium({"artistic_technique_json": '["Watercolour and gouache on paper"]'}) == "watercolor"


HARBOR_TOPIC = {
    "topic_id": "motif_harbors_watercolor",
    "category": "shared_motif",
    "title_en": "Quiet Harbors in Watercolor",
    "selection_criteria": {"search_queries": ["harbor watercolor", "harbor"]},
}


def test_watercolor_only_title_rejects_an_oil_painting():
    oil = _work("cma_h1", "Harbor at Noon")
    watercolor = _work("cma_h2", "Harbor at Dusk", medium="Watercolor on paper", classification="watercolor")
    assert assess_artwork_relevance(oil, HARBOR_TOPIC).tier == REJECTED
    assert assess_artwork_relevance(watercolor, HARBOR_TOPIC).tier == PRIMARY
