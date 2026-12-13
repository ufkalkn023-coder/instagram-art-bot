"""Curatorial relevance: Phase 2 off-topic carousels must never pass again.

The fixture holds the exact metadata of four Phase 2 packages that the old
pipeline accepted with an editorial score of 100/100 (Socrates with skaters,
cows and a sugar factory; Mary Magdalene with a Goya portrait cover; Loneliness
with a seated monkey; the Annunciation with genre scenes).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.curatorial_relevance import (
    PRIMARY,
    REJECTED,
    SECONDARY,
    assess_artwork_relevance,
    build_topic_profile,
    cover_suitability,
    required_primary_count,
)
from src.curatorial_selector import select_artworks_for_topic
from src.editorial_quality_gate import FAILED_SCORE_CAP, evaluate_editorial_quality

FIXTURE = Path(__file__).parent / "fixtures" / "phase2_offtopic_carousels.json"
PHASE2 = json.loads(FIXTURE.read_text(encoding="utf-8"))


def _work(cid: str, title: str, **extra: object) -> dict:
    base = {
        "canonical_id": cid,
        "title": title,
        "artist": extra.pop("artist", "Unknown Master"),
        "creation_date": extra.pop("date", "1650"),
        "medium": "Oil on canvas",
        "museum": "Rijksmuseum",
        "source_url": f"https://example.org/{cid}",
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        "is_public_domain": True,
        "image_url": f"https://example.org/{cid}.jpg",
        "image_width": 1600,
        "image_height": 2000,
    }
    base.update(extra)
    return base


@pytest.mark.parametrize("label", sorted(PHASE2))
def test_phase2_offtopic_artworks_are_rejected(label: str) -> None:
    case = PHASE2[label]
    profile = build_topic_profile(case["topic"])
    assert profile.derivable
    for art in [case["cover_artwork"], *case["artworks"]]:
        assessment = assess_artwork_relevance(art, profile)
        assert assessment.tier == REJECTED, (label, art["title"], assessment.to_dict())


@pytest.mark.parametrize("label", sorted(PHASE2))
def test_phase2_offtopic_packages_fail_the_editorial_gate(label: str) -> None:
    case = PHASE2[label]
    assert case["phase2_editorial_quality"] == {"passed": True, "score": 100}  # the old false pass
    report = evaluate_editorial_quality(
        case["topic"],
        case["artworks"],
        case["caption"],
        cover_family=case["cover_template"],
        palette=case["palette"],
        cover_headline=case["cover_headline"],
        cover_artwork=case["cover_artwork"],
    )
    assert report.passed is False
    assert report.ready_for_publish is False
    assert report.score <= FAILED_SCORE_CAP
    assert report.checks["cover_topic_relevance"] is False
    assert report.checks["artwork_topic_relevance"] is False
    assert report.checks["narrative_coherence"] is False
    assert any(r.startswith("cover_topic_relevance") for r in report.blocking_reasons)
    assert all(row["tier"] == "rejected" for row in report.artwork_relevance)


def test_socrates_selection_never_fills_with_unrelated_works() -> None:
    case = PHASE2["socrates"]
    unrelated = [case["cover_artwork"], *case["artworks"]]
    on_topic = [
        _work("met_death_of_socrates", "The Death of Socrates", artist="Jacques Louis David", date="1787",
              subjects=["Socrates", "Philosophers"]),
        _work("rijks_socrates_xanthippe", "Socrates, his Two Wives, and Alcibiades", date="1660"),
    ]
    result = select_artworks_for_topic(
        case["topic"], candidates=[*unrelated, *on_topic], min_works=6, target_works=6
    )
    assert result.sufficient is False
    # The 1660 Socrates names the subject but not the period the title promises
    # ("in Neoclassical Art"), so it is rejected rather than counted as on topic.
    assert {item["canonical_id"] for item in result.selected} == {"met_death_of_socrates"}
    assert result.shortfall is not None
    assert result.shortfall["missing_works"] == 5
    assert result.shortfall["manual_candidates"]
    assert any("No filler added" in note for note in result.notes)
    rejected_titles = {row["title"] for row in result.rejected_candidates}
    assert "Cows in a meadow near a farm" in rejected_titles
    assert "A Seated Monkey" not in rejected_titles  # different topic, sanity check on fixture isolation


def test_magdalene_cover_must_be_primary_and_unrelated_portrait_is_refused() -> None:
    topic = PHASE2["mary_magdalene"]["topic"]
    goya = PHASE2["mary_magdalene"]["cover_artwork"]
    # The title promises candlelight: since Layer 1a that promise is required for primary
    # works, so half of the set must show it for the carousel to stay on topic.
    works = [
        _work("a_1", "The Penitent Magdalene with the Smoking Flame", artist="Georges de La Tour", date="1640"),
        _work("a_2", "Mary Magdalene in Meditation by Candlelight", artist="Artist B", date="1630"),
        _work("a_3", "Saint Mary Magdalene", artist="Artist C", date="1520"),
        _work("a_4", "The Repentant Magdalen", artist="Artist D", date="1610"),
        _work("a_5", "Magdalene with a Candle", artist="Artist E", date="1625"),
        _work("a_6", "Noli me tangere: Christ Appearing to Mary Magdalene", artist="Artist F", date="1550"),
    ]
    result = select_artworks_for_topic(topic, candidates=[goya, *works], min_works=6, target_works=6)
    assert result.sufficient is True
    assert goya["canonical_id"] not in {item["canonical_id"] for item in result.selected}
    cover = result.selected[0]
    assert cover["curatorial_tier"] == PRIMARY
    assert "cover_selection_reason_en" in cover
    assert assess_artwork_relevance(goya, topic).tier == REJECTED
    assert cover_suitability(goya, assess_artwork_relevance(goya, topic)) < 0


def test_loneliness_rejects_generic_seated_and_interior_cues() -> None:
    topic = PHASE2["loneliness"]["topic"]
    profile = build_topic_profile(topic)
    assert "solitude" in profile.anchor_terms
    assert {"seated", "interior"} <= set(profile.generic_terms)
    monkey = next(a for a in PHASE2["loneliness"]["artworks"] if "Monkey" in a["title"])
    assessment = assess_artwork_relevance(monkey, profile)
    assert assessment.tier == REJECTED
    assert assessment.rejection_reason == "generic_cue_only:seated"
    solitary = _work("x_1", "Solitude", artist="Frederic Leighton", date="1890")
    assert assess_artwork_relevance(solitary, profile).tier == PRIMARY
    waiting = _work("x_2", "Woman Waiting", date="1880")
    assert assess_artwork_relevance(waiting, profile).tier == SECONDARY


def test_profiles_separate_anchor_related_and_modifier_terms() -> None:
    socrates = build_topic_profile(PHASE2["socrates"]["topic"])
    assert set(socrates.anchor_terms) == {"socrate", "philosopher"}
    assert "diogene" in socrates.related_terms
    magdalene = build_topic_profile(PHASE2["mary_magdalene"]["topic"])
    assert magdalene.anchor_terms == ("magdalene",)
    assert "penitent" in magdalene.modifier_terms  # "Penitent St Jerome" must not qualify
    jerome = _work("j", "The Penitent Saint Jerome")
    assert assess_artwork_relevance(jerome, magdalene).tier == REJECTED


def test_topic_without_verifiable_terms_fails_closed() -> None:
    topic = {"topic_id": "vague", "title_en": "The Quiet Light of Old Rooms", "selection_criteria": {"search_queries": ["quiet light"]}}
    profile = build_topic_profile(topic)
    art = _work("v", "Interior with a Woman Sewing")
    assert assess_artwork_relevance(art, profile).tier != PRIMARY


def test_structural_topics_keep_artist_and_year_as_subject() -> None:
    artist_topic = {
        "topic_id": "artist_vermeer",
        "title_en": "Johannes Vermeer Interiors",
        "category": "artist_focus",
        "selection_criteria": {"artist": "Johannes Vermeer"},
    }
    assert assess_artwork_relevance(_work("v1", "The Milkmaid", artist="Johannes Vermeer"), artist_topic).tier == PRIMARY
    assert assess_artwork_relevance(_work("v2", "The Milkmaid", artist="Pieter de Hooch"), artist_topic).tier == REJECTED
    year_topic = {"topic_id": "y", "title_en": "What Artists Painted in 1889", "selection_criteria": {"exact_year": 1889}}
    assert assess_artwork_relevance(_work("y1", "Wheat Field", date="1889"), year_topic).tier == PRIMARY


def test_required_primary_share() -> None:
    assert required_primary_count(6) == 3
    assert required_primary_count(4) == 2
    assert required_primary_count(2) == 2


def test_offtopic_score_is_capped_even_when_other_checks_pass(tmp_path: Path) -> None:
    case = PHASE2["annunciation"]
    report = evaluate_editorial_quality(
        case["topic"],
        case["artworks"],
        case["caption"],
        cover_family=case["cover_template"],
        palette=case["palette"],
        cover_headline=case["cover_headline"],
        cover_artwork=case["cover_artwork"],
    )
    payload = report.to_dict()
    assert payload["score"] <= FAILED_SCORE_CAP
    assert payload["editorial_score"] <= FAILED_SCORE_CAP
    assert set(payload["check_groups"]) == {"editorial", "technical"}
    # "Doorways Light and Quiet Shock" never names the Annunciation.
    assert payload["checks"]["title_content_alignment"] is False


def test_cover_repeated_inside_carousel_is_blocked() -> None:
    topic = PHASE2["mary_magdalene"]["topic"]
    works = [
        _work("m_1", "The Penitent Magdalene", inclusion_reason_en="Title names Mary Magdalene."),
        _work("m_2", "Mary Magdalene in Meditation", inclusion_reason_en="Title names Mary Magdalene."),
        _work("m_3", "Saint Mary Magdalene", inclusion_reason_en="Title names Mary Magdalene."),
    ]
    report = evaluate_editorial_quality(
        topic,
        works,
        "Mary Magdalene in museum painting.",
        cover_family="editorial_split",
        palette="warm_ivory",
        cover_headline="Mary Magdalene by Candlelight",
        cover_artwork=works[0],
    )
    assert report.checks["no_duplicate_artworks"] is False


def test_random_fallback_marker_blocks_publication() -> None:
    topic = PHASE2["mary_magdalene"]["topic"]
    works = [
        _work(f"m_{i}", t, inclusion_reason_en="Title names Mary Magdalene.")
        for i, t in enumerate(["The Penitent Magdalene", "Mary Magdalene in Meditation", "Saint Mary Magdalene"])
    ]
    report = evaluate_editorial_quality(
        topic,
        works[1:],
        "Mary Magdalene in museum painting.",
        cover_family="editorial_split",
        palette="warm_ivory",
        cover_headline="Mary Magdalene by Candlelight",
        cover_artwork=works[0],
        selection_audit={"source": "sqlite_archive", "curatorial": {"random_fallback_used": True}},
    )
    assert report.checks["no_random_fallback"] is False
    assert report.passed is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Jan Both (mentioned on object)", "Jan Both"),
        ("Johannes Verspronck (signed by artist)", "Johannes Verspronck"),
        ("Rembrandt van Rijn (værksted)", "Workshop of Rembrandt van Rijn"),
        ("Willem van de Velde (II)", "Willem van de Velde (II)"),
        ("El Greco (Domenikos Theotokopoulos)", "El Greco (Domenikos Theotokopoulos)"),
    ],
)
def test_display_artist_name_drops_catalogue_notes_only(raw: str, expected: str) -> None:
    from src.artwork_metadata import display_artist_name

    assert display_artist_name(raw) == expected


def test_display_medium_translates_common_dutch_media() -> None:
    from src.artwork_metadata import display_medium

    assert display_medium("olieverf op doek") == "Oil on canvas"
    assert display_medium("olieverf op karton, opgespannen op spieraam") == "Oil on cardboard"
    assert display_medium("Oil on canvas") == "Oil on canvas"


def test_compound_anchor_requires_all_members() -> None:
    topic = {
        "topic_id": "religion_prodigal_son_return",
        "title_en": "The Prodigal Son: Forgiveness in Gesture",
        "category": "religion_sacred",
        "selection_criteria": {"search_queries": ["Prodigal Son painting", "Prodigal Son etching"]},
    }
    profile = build_topic_profile(topic)
    assert profile.anchor_groups == (("prodigal", "son"),)
    assert assess_artwork_relevance(_work("p1", "The Return of the Prodigal Son"), profile).tier == PRIMARY
    # Phase 3 production run picked these through the bare word "son".
    assert assess_artwork_relevance(_work("p2", "The Artist's Son, Paul"), profile).tier == REJECTED
    assert assess_artwork_relevance(_work("p3", "Christopher Columbus and His Son at La Rabida"), profile).tier == REJECTED


def test_anchor_narrowed_by_query_partner_is_not_a_generic_place_match() -> None:
    topic = {
        "topic_id": "event_siege_of_paris_1871",
        "title_en": "Winter of 1870-1871: The Siege of Paris in Prints",
        "category": "historical_event",
        "selection_criteria": {"search_queries": ["Siege of Paris 1871", "Paris Commune print"]},
    }
    profile = build_topic_profile(topic)
    # Phase 3 production run picked plain Paris views through the bare word "Paris".
    assert assess_artwork_relevance(_work("s1", "Pont Neuf, Paris"), profile).tier == REJECTED
    assert assess_artwork_relevance(_work("s2", "The Siege of Paris", medium="Lithograph"), profile).tier == PRIMARY
    assert assess_artwork_relevance(
        _work("s3", "Barricade of the Paris Commune", medium="Lithograph"), profile
    ).tier == PRIMARY
    # The title says "in Prints": an oil painting of the siege is the right event in the wrong medium.
    oil = assess_artwork_relevance(_work("s4", "The Siege of Paris"), profile)
    assert oil.tier == REJECTED
    assert oil.rejection_reason == "semantic_mismatch:work_type:painting"


def test_cross_cultural_topic_does_not_let_one_region_fill_the_carousel() -> None:
    topic = {
        "topic_id": "compare_flowers_across_cultures",
        "title_en": "How Different Cultures Painted the Same Subject: Flowers",
        "category": "cross_cultural_dialogue",
        "selection_criteria": {"search_queries": ["flower still life"], "required_keywords": ["flower"]},
    }
    dutch = [_work(f"nl_{i}", f"Still Life with Flowers {i}", artist=f"Dutch Painter {i}", context_region="europe",
                   quality_score=99.0) for i in range(6)]
    asian = [_work(f"jp_{i}", f"Flowers of the Four Seasons {i}", artist=f"Japanese Painter {i}",
                   context_region="east_asia", quality_score=80.0) for i in range(3)]
    indian = [_work("in_0", "Flowers in a Mughal Garden", artist="Mughal Painter", context_region="south_asia",
                    quality_score=70.0)]
    result = select_artworks_for_topic(topic, candidates=[*dutch, *asian, *indian], min_works=6, target_works=6)
    assert result.sufficient is True
    regions = [item["context_region"] for item in result.selected]
    assert regions.count("europe") <= 3 and len(set(regions)) >= 3  # K9: at least 3 regions
    # K9 (PREF-025): two regions are a shortfall for an "across cultures" title, never a filled package.
    two = select_artworks_for_topic(topic, candidates=[*dutch, *asian], min_works=6, target_works=6)
    assert two.sufficient is False


def test_still_life_genre_label_is_one_cue_not_two() -> None:
    topic = {
        "topic_id": "motif_shells_and_corals",
        "title_en": "Spiral Geometry: Seashells in Still Life and Prints",
        "category": "shared_motif",
        "selection_criteria": {"search_queries": ["seashell still life", "shell print"]},
    }
    assert assess_artwork_relevance(_work("f", "Still Life with Flowers"), topic).tier == REJECTED
