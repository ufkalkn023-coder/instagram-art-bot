"""Editorial expectations for the deterministic semantic layer.

Negative cases: a title commits to a myth, genre, space, medium, period or lead
subject, and works that only share a word with it must be rejected or demoted.
Positive cases: correct and creative matches must not be over-blocked.
Gate cases: weak or unverified carousels need human review instead of a flat pass.
"""

from __future__ import annotations

import pytest

from src.carousel_copy import build_curatorial_caption_bundle
from src.curatorial_relevance import (
    PRIMARY,
    REJECTED,
    SECONDARY,
    assess_artwork_relevance,
    build_topic_profile,
)
from src.editorial_quality_gate import evaluate_editorial_quality


def _topic(title: str, category: str, queries: list[str], description: str = "", **criteria: object) -> dict:
    return {
        "topic_id": "t_" + title.lower().replace(" ", "_")[:30],
        "title_en": title,
        "title_tr": title,
        "category": category,
        "format_type": "C",
        "description_en": description or f"A curated look at {title}.",
        "selection_criteria": {"search_queries": queries, "min_works": 3, "target_works": 4, **criteria},
        "potential_sources": ["met", "rijksmuseum", "aic"],
        "cover_family": "minimal_gallery",
        "palette": "warm_ivory",
    }


def _work(cid: str, title: str, **extra: object) -> dict:
    base = {
        "canonical_id": cid,
        "title": title,
        "artist": extra.pop("artist", "Unknown Master"),
        "creation_date": extra.pop("date", "1650"),
        "medium": "Oil on canvas",
        "classification": "Painting",
        "culture": "Dutch",
        "museum": "Rijksmuseum",
        "source_url": f"https://example.org/{cid}",
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        "is_public_domain": True,
        "image_url": f"https://example.org/{cid}.jpg",
        "image_width": 1600,
        "image_height": 2000,
        "inclusion_reason_en": "Shows the subject named in the title. Public-domain museum record.",
        "inclusion_reason_tr": "Baslikta anilan konuyu gosterir. Kamu malı muze kaydi.",
    }
    base.update(extra)
    return base


def _assess(topic: dict, work: dict):
    return assess_artwork_relevance(work, build_topic_profile(topic))


NARCISSUS = _topic(
    "Narcissus at the Pool: Reflection and Self-Deception", "philosophy_ideas",
    ["Narcissus painting", "reflection water figure"],
)
ANNUNCIATION = _topic("The Annunciation: Doorways, Light, and Quiet Shock", "religion_sacred", ["Annunciation"])
FISH = _topic("Silvery Scales: Fish and Oysters in Still Life", "shared_motif", ["fish still life", "oysters"])
CATHEDRAL = _topic("Vertical Silence: Gothic Cathedral Interiors in Paint", "architecture", ["gothic cathedral interior"])
SOCRATES = _topic(
    "Socrates and Ancient Philosophers in Neoclassical Art", "philosophy_ideas",
    ["Socrates painting", "ancient philosopher"],
)
LONELINESS = _topic("Loneliness and Quiet Solitude in Painting", "emotion_mood", ["loneliness", "solitude"])
AMSTERDAM = _topic(
    "Amsterdam Along the Canals in Old Master Paintings", "geography_city", ["Amsterdam canal"]
)
ORPHEUS = _topic("Orpheus Looking Back: Art, Loss, and Memory", "philosophy_ideas", ["Orpheus", "Eurydice"])


# ------------------------------------------------------------------ negatives


def test_narcissus_myth_rejects_chinese_flower_scroll_homonym():
    work = _work(
        "m_1", "Narcissus and Rocks", culture="China, Ming dynasty", medium="Hanging scroll; ink and color on paper",
        classification="Paintings", date="1500", subjects=["flowers", "rocks"],
    )
    a = _assess(NARCISSUS, work)
    assert a.tier == REJECTED, a.to_dict()


def test_annunciation_rejects_or_demotes_annunciation_to_the_shepherds():
    work = _work("m_2", "Annunciation to the Shepherds", date="1620", subjects=["shepherds", "angel"])
    a = _assess(ANNUNCIATION, work)
    assert a.tier in (REJECTED, SECONDARY), a.to_dict()


def test_fish_still_life_rejects_fishing_for_shells():
    work = _work("m_3", "Fishing for Shells", date="1830")
    assert _assess(FISH, work).tier == REJECTED


def test_fish_still_life_rejects_fishing_scene_with_boats_and_men():
    work = _work("m_4", "Fish Market on the Shore", subjects=["fishing", "boats", "men"])
    assert _assess(FISH, work).tier == REJECTED


def test_gothic_cathedral_interiors_rejects_rouen_west_facade():
    work = _work("m_5", "Rouen Cathedral, West Facade", artist="Claude Monet", date="1894", culture="French")
    assert _assess(CATHEDRAL, work).tier == REJECTED


def test_gothic_cathedral_interiors_in_paint_rejects_drawing():
    work = _work(
        "m_6", "Interior of the Cathedral Nave", medium="Pen and brown ink", classification="Drawings", date="1700",
    )
    assert _assess(CATHEDRAL, work).tier == REJECTED


def test_socrates_neoclassical_rejects_1911_socrates_painting():
    work = _work("m_7", "Socrates", date="1911", artist="Modern Painter", culture="French")
    assert _assess(SOCRATES, work).tier == REJECTED


def test_socrates_topic_demotes_generic_philosopher_head():
    work = _work("m_8", "Head of a Philosopher", date="1790", subjects=["philosopher"])
    assert _assess(SOCRATES, work).tier in (SECONDARY, REJECTED)


def test_loneliness_in_painting_rejects_drawing_classification():
    work = _work(
        "m_9", "Solitude", classification="Drawings", medium="Graphite", date="1880", subjects=["loneliness"],
    )
    assert _assess(LONELINESS, work).tier == REJECTED


def test_city_topic_does_not_make_origin_only_amsterdam_primary():
    work = _work("m_10", "Still Life with Flowers", culture="Amsterdam", date="1660")
    assert _assess(AMSTERDAM, work).tier != PRIMARY


def test_fish_anchor_does_not_match_fishing_morphology():
    topic = _topic("Silvery Scales: Fish in Still Life", "shared_motif", ["fish still life"])
    work = _work("m_11", "Fishing Boats at Dusk", date="1840")
    assert _assess(topic, work).tier == REJECTED
    a = _assess(topic, _work("m_12", "Still Life with Fish", medium="Oil on panel"))
    assert a.tier == PRIMARY


# ------------------------------------------------------------------ positives


def test_narcissus_at_the_fountain_stays_primary():
    work = _work("p_1", "Narcissus at the Fountain", culture="French", date="1640", subjects=["mythology", "reflection"])
    assert _assess(NARCISSUS, work).tier == PRIMARY


def test_annunciation_with_gabriel_and_virgin_stays_primary():
    work = _work(
        "p_2", "The Annunciation", culture="Italian", date="1470", artist="Italian Painter",
        subjects=["Gabriel", "Virgin Mary", "lily"],
    )
    assert _assess(ANNUNCIATION, work).tier == PRIMARY


def test_still_life_with_a_fish_oil_on_panel_is_primary():
    work = _work("p_3", "Still Life with a Fish", medium="Oil on panel", date="1650", subjects=["still life"])
    assert _assess(FISH, work).tier == PRIMARY


def test_ribe_cathedral_interior_1836_painting_is_primary():
    work = _work(
        "p_4", "The Interior of Ribe Cathedral", date="1836", culture="Danish", artist="Danish Painter",
    )
    assert _assess(CATHEDRAL, work).tier == PRIMARY


def test_death_of_socrates_1787_is_primary():
    work = _work("p_5", "The Death of Socrates", date="1787", artist="Jacques-Louis David", culture="French")
    assert _assess(SOCRATES, work).tier == PRIMARY


def test_orpheus_and_eurydice_is_primary_for_orpheus_loss_topic():
    work = _work("p_6", "Orpheus and Eurydice", date="1600", subjects=["mythology"])
    assert _assess(ORPHEUS, work).tier == PRIMARY


def test_cathedral_without_space_cue_is_not_rejected_but_lists_unknown():
    work = _work("p_7", "Ely Cathedral", date="1810", culture="English")
    a = _assess(CATHEDRAL, work)
    assert a.tier != REJECTED, a.to_dict()
    assert "space" in (a.semantic or {}).get("unknowns", []), a.semantic


def test_socrates_teaching_alcibiades_neoclassical_is_primary():
    work = _work("p_8", "Socrates Teaching Alcibiades", date="1780", culture="French")
    assert _assess(SOCRATES, work).tier == PRIMARY


def test_plato_and_aristotle_without_socrates_is_at_most_secondary():
    work = _work("p_9", "Plato and Aristotle", date="1790", subjects=["philosopher"])
    assert _assess(SOCRATES, work).tier in (SECONDARY, REJECTED)


def test_japanese_narcissus_woodblock_is_rejected_as_flower_homonym():
    work = _work("p_10", "Narcissus", date="1800", culture="Japan, Edo period", medium="Woodblock print",
                 classification="Prints")
    assert _assess(NARCISSUS, work).tier == REJECTED


def test_bare_narcissus_title_with_no_sense_cues_is_not_rejected():
    work = _work("p_11", "Narcissus", date="1600", culture="Italian")
    a = _assess(NARCISSUS, work)
    assert a.tier != REJECTED, a.to_dict()


def test_annunciation_to_mary_is_the_same_subject_and_stays_primary():
    work = _work("p_12", "The Annunciation to Mary", date="1470", culture="Italian", subjects=["Gabriel", "Virgin"])
    assert _assess(ANNUNCIATION, work).tier == PRIMARY


def test_named_amsterdam_canal_work_is_not_rejected():
    work = _work("p_13", "The Herengracht, Amsterdam", date="1670", culture="Dutch")
    assert _assess(AMSTERDAM, work).tier != REJECTED


# ------------------------------------------------------------------ gate


def _gate(topic: dict, works: list[dict]):
    from src.curatorial_topics import DEFAULT_SCORE_WEIGHTS

    topic = {**topic, "score_breakdown": dict(DEFAULT_SCORE_WEIGHTS)}  # isolate the semantic dimensions
    caption = build_curatorial_caption_bundle(topic, works, allow_gemini=False).caption_en
    return evaluate_editorial_quality(
        topic, works, caption, cover_family="minimal_gallery", palette="warm_ivory",
        technical_preflight_passed=True,
    )


def _cathedral_set(titles: list[str], subjects: tuple[str, ...] = ("cathedral",)) -> list[dict]:
    return [
        _work(f"g_{i}", t, date="1830", culture="European", artist=f"Painter {i}", subjects=list(subjects))
        for i, t in enumerate(titles)
    ]


def test_gate_unknown_facets_need_human_review_and_block_auto_ready():
    works = _cathedral_set(["Ely Cathedral", "Salisbury Cathedral", "Lincoln Cathedral", "Wells Cathedral"])
    report = _gate(CATHEDRAL, works)
    assert report.passed is True, (report.blocking_reasons, report.checks)
    assert report.verdict == "needs_human_review"
    assert report.review_reasons
    assert report.ready_for_publish is False


def test_gate_strong_carousel_passes_with_high_but_not_perfect_score():
    # "Gothic Cathedral Interiors": since Layer 1a the Gothic style must be named in the
    # metadata (a 1830 painting can show a Gothic or a Romanesque church).
    works = _cathedral_set([
        "Interior of Reims Cathedral", "Nave of Amiens Cathedral", "Interior of Chartres Cathedral",
        "Choir of Cologne Cathedral",
    ], subjects=("cathedral", "Gothic architecture"))
    report = _gate(CATHEDRAL, works)
    assert report.passed is True, (report.blocking_reasons, report.checks)
    assert report.verdict == "pass", (report.review_reasons, report.dimension_scores)
    assert report.score >= 85
    assert report.ready_for_publish is True
    # The score is a graded index, not a constant: a package with unverified facets must score lower.
    weak = _gate(CATHEDRAL, _cathedral_set(["Ely Cathedral", "Wells Cathedral", "Lincoln Cathedral", "York Minster"]))
    assert weak.score < report.score
    assert set(report.dimension_scores) >= {"subject_fit", "attribute_fit", "title_representation"}


MAGDALENE = _topic(
    "Mary Magdalene: Contemplation by Candlelight", "religion_sacred", ["Mary Magdalene", "Magdalene candle"]
)


def _magdalene(titles: list[str]) -> list[dict]:
    return [
        _work(f"mg_{i}", t, artist=f"Painter {i}", culture="French", date="1640", subjects=["Mary Magdalene"])
        for i, t in enumerate(titles)
    ]


def test_gate_title_promise_unmet_without_candle_works():
    works = _magdalene([
        "Mary Magdalene Weeping", "Penitent Mary Magdalene", "Mary Magdalene in the Wilderness",
        "Mary Magdalene Reading",
    ])
    report = _gate(MAGDALENE, works)
    assert any(r.startswith("title_promise_unmet") for r in report.review_reasons), report.review_reasons
    assert report.verdict != "pass"


def test_gate_title_promise_met_when_most_works_show_candle():
    works = _magdalene([
        "Penitent Magdalene with a Candle", "Mary Magdalene by Candlelight", "Magdalene with a Flame",
        "Mary Magdalene Weeping",
    ])
    report = _gate(MAGDALENE, works)
    assert not any(r.startswith("title_promise_unmet") for r in report.review_reasons), report.review_reasons


COMPARE = _topic(
    "Still Life Compared: Dutch Precision vs French Softness", "cross_cultural_dialogue", ["still life"]
)


def test_gate_comparison_unbalanced_with_only_french_works():
    works = [
        _work(f"c_{i}", t, culture="French", date="1760", subjects=["still life"], artist=f"Painter {i}")
        for i, t in enumerate(["Still Life with Peaches", "Still Life with Pears", "Still Life with Jug",
                                "Still Life with Cherries"])
    ]
    report = _gate(COMPARE, works)
    assert any(r.startswith("comparison_unbalanced") for r in report.review_reasons), (
        report.review_reasons, report.blocking_reasons
    )
    assert report.verdict != "pass"


# ------------------------------------------------------------------ B2 review findings


FLOWERS = _topic("How Different Cultures Painted the Same Subject: Flowers", "cross_cultural_dialogue",
                 ["flower still life"])
DUTCH_FRENCH = _topic("Still Life Compared: Dutch Precision vs French Softness", "comparative_art",
                      ["Dutch still life", "French still life"])


def test_botanical_species_name_is_the_flower_not_the_myth():
    work = _work("b_1", "Narcissus calathinus", date="1810", culture="French", classification="Drawing")
    assert _assess(NARCISSUS, work).tier == REJECTED


def test_flower_on_a_kimono_pattern_is_a_secondary_motif():
    work = _work("b_2", "Standing courtesan wearing a kimono with wave and flower pattern", date="1715",
                 culture="Japan")
    a = _assess(FLOWERS, work)
    assert a.tier != PRIMARY
    assert any(d.startswith("secondary_motif") for d in a.semantic["demotions"])


def test_flower_still_life_stays_primary_in_cross_cultural_topic():
    work = _work("b_3", "Still Life with Flowers on a Marble Tabletop", date="1716", culture="Dutch")
    assert _assess(FLOWERS, work).tier == PRIMARY


def test_city_topic_rejects_another_citys_canal_as_primary():
    work = _work("b_4", "Entrance to the Grand Canal from the Molo, Venice", date="1743", culture="Italian")
    assert _assess(AMSTERDAM, work).tier != PRIMARY


def test_comparative_still_life_rejects_a_portrait_with_a_still_life_in_it():
    work = _work("b_5", "Woman in Front of a Still Life by Cezanne", date="1890", culture="France")
    assert _assess(DUTCH_FRENCH, work).tier == REJECTED


def test_genre_scene_selling_fish_is_not_a_still_life():
    work = _work("b_6", "Selling Fish", date="1792", culture="Dutch")
    assert _assess(FISH, work).tier == REJECTED


def test_gate_counts_only_on_topic_works_toward_comparison_sides():
    french = [_work(f"fr_{i}", f"Still Life with Apples {i}", date="1880", culture="France",
                    artist=f"French Painter {i}") for i in range(4)]
    dutch_offtopic = [_work("nl_gate", "A Town Gate in Leerdam", date="1868", culture="Dutch", artist="Dutch A"),
                      _work("nl_still", "Still Life with Cheeses", date="1615", culture="Dutch", artist="Dutch B")]
    report = _gate(DUTCH_FRENCH, [*french, *dutch_offtopic])
    assert any(r.startswith("comparison_unbalanced") for r in report.review_reasons) or not report.passed


def test_generic_motif_compound_does_not_replace_the_named_lead():
    # "reflection water figure" is a motif query, not a named sub-subject like "Paris Commune".
    work = _work("b_7", "Branch of the Seine near Giverny (Mist)", date="1897", culture="France",
                 subjects=["reflections", "water", "river", "landscapes"])
    assert _assess(NARCISSUS, work).tier != PRIMARY
