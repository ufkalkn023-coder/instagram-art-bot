"""Tests for curatorial editorial families, 100-point scoring, topic pool, and discovery."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from src.curatorial_topics import (
    ALLOWED_SOURCES,
    CAROUSEL_FORMATS,
    DEFAULT_SCORE_WEIGHTS,
    EDITORIAL_FAMILIES,
    FORMAT_A,
    FORMAT_H,
    V2_COVER_FAMILIES,
    V2_PALETTES,
    discover_topics,
    is_generic_catalogue_title,
    load_topic_pool,
    register_editorial_family,
    score_topic_candidate,
)
from src.editorial_memory import EditorialMemory


def test_editorial_families_and_extensibility():
    required_families = {
        "artist_focus",
        "specific_year",
        "date_range_period",
        "historical_event",
        "emotion_human",
        "atmosphere_aesthetic",
        "shared_motif",
        "comparative_art",
        "art_movement",
        "geography_city",
        "artistic_technique",
        "artist_biography",
        "visual_discovery",
        "cross_cultural_dialogue",
    }
    assert required_families.issubset(set(EDITORIAL_FAMILIES.keys()))
    assert len(CAROUSEL_FORMATS) == 8
    assert CAROUSEL_FORMATS["A"] == FORMAT_A
    assert CAROUSEL_FORMATS["H"] == FORMAT_H

    try:
        custom = register_editorial_family(
            "architectural_spaces_test",
            label_en="Architectural Spaces",
            label_tr="Mimari Mekanlar",
            description_en="Domes, courtyards, and arches in museum paintings.",
            description_tr="Muze tablolarinda kubbeler, avlular ve kemerler.",
            default_format="A",
        )
        assert custom.family_id in EDITORIAL_FAMILIES
        with pytest.raises(ValueError):
            register_editorial_family(
                "architectural_spaces_test",
                label_en="Duplicate",
                label_tr="Tekrar",
                description_en="Duplicate",
                description_tr="Tekrar",
            )
    finally:
        EDITORIAL_FAMILIES.pop("architectural_spaces_test", None)


def test_score_topic_candidate_100_point_rubric_and_hard_vetoes():
    assert sum(DEFAULT_SCORE_WEIGHTS.values()) == 100

    strong = {
        "topic_id": "year_1889_test",
        "title_en": "What Artists Painted in 1889",
        "score_breakdown": {
            "curiosity": 14,
            "thematic_link": 18,
            "visual_appeal": 14,
            "originality": 8,
            "save_potential": 9,
            "share_potential": 8,
            "source_reliability": 14,
            "completeness": 5,
        },
    }
    res = score_topic_candidate(strong)
    assert res.total == 90
    assert res.accepted is True
    assert res.veto_reasons == ()

    # Hard veto 1: source_reliability < 10 even when total >= 80
    weak_source = {
        "topic_id": "weak_source_test",
        "title_en": "Moonlit Bridges Across Japan",
        "score_breakdown": {
            "curiosity": 15,
            "thematic_link": 20,
            "visual_appeal": 15,
            "originality": 10,
            "save_potential": 10,
            "share_potential": 10,
            "source_reliability": 9,
            "completeness": 5,
        },
    }
    res_src = score_topic_candidate(weak_source)
    assert res_src.total == 94
    assert res_src.accepted is False
    assert "source_reliability_below_minimum" in res_src.veto_reasons

    # Hard veto 2: thematic_link < 12 even when total >= 80
    weak_link = {
        "topic_id": "weak_link_test",
        "title_en": "Rainy Streets in Nineteenth-Century Europe",
        "score_breakdown": {
            "curiosity": 15,
            "thematic_link": 11,
            "visual_appeal": 15,
            "originality": 10,
            "save_potential": 10,
            "share_potential": 10,
            "source_reliability": 15,
            "completeness": 5,
        },
    }
    res_link = score_topic_candidate(weak_link)
    assert res_link.total == 91
    assert res_link.accepted is False
    assert "thematic_link_below_minimum" in res_link.veto_reasons

    # Hard veto 3: generic catalogue title even when total == 100
    generic = {
        "topic_id": "generic_test",
        "title_en": "Quiet Works from Museum Collections",
        "score_breakdown": dict(DEFAULT_SCORE_WEIGHTS),
    }
    res_gen = score_topic_candidate(generic)
    assert res_gen.total == 100
    assert res_gen.accepted is False
    assert "generic_catalogue_title" in res_gen.veto_reasons


@pytest.mark.parametrize(
    "title",
    [
        "Quiet Works from Museum Collections",
        "A Collection of Beautiful Artworks",
        "Exploring Art Through Time",
        "Masterpieces from Different Museums",
        "A Journey Through Art",
        "Timeless Beauty",
        "   ",
    ],
)
def test_banned_generic_catalogue_titles(title: str):
    assert is_generic_catalogue_title(title) is True


def test_specific_curatorial_titles_not_flagged_generic():
    assert is_generic_catalogue_title("What Artists Painted in 1889") is False
    assert is_generic_catalogue_title("Women Reading: A Quiet Obsession Across Art History") is False
    assert is_generic_catalogue_title("How Claude Monet Painted Moving Water and Light") is False


def test_curatorial_topic_pool_contract_and_balance():
    topics = load_topic_pool(Path("data/curatorial_topic_pool.json"))
    assert len(topics) >= 105

    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    category_counts: Counter[str] = Counter()
    statuses: Counter[str] = Counter()

    for topic in topics:
        tid = topic["topic_id"]
        assert tid not in seen_ids
        seen_ids.add(tid)

        title_en = topic["title_en"]
        assert title_en.lower() not in seen_titles
        seen_titles.add(title_en.lower())
        assert "\u2014" not in title_en
        assert "\u2014" not in topic["description_en"]
        assert not is_generic_catalogue_title(title_en)
        assert topic["title_tr"].strip()
        assert topic["description_tr"].strip()

        assert topic["category"] in EDITORIAL_FAMILIES
        assert topic["format_type"] in CAROUSEL_FORMATS
        assert topic["cover_family"] in V2_COVER_FAMILIES
        assert topic["palette"] in V2_PALETTES
        assert 6 <= topic["estimated_slides"] <= 8
        assert topic["verification_status"] in {"verified_ready", "needs_research"}
        assert topic["potential_sources"]
        assert all(s in ALLOWED_SOURCES for s in topic["potential_sources"])
        assert topic["selection_criteria"].get("search_queries")

        result = score_topic_candidate(topic)
        assert result.accepted is True, f"{tid} failed scoring: {result}"
        assert result.total == topic["editorial_score"]

        category_counts[topic["category"]] += 1
        statuses[topic["verification_status"]] += 1

    # Every registered editorial family must be represented.
    assert set(category_counts) == set(EDITORIAL_FAMILIES)
    assert min(category_counts.values()) >= 6
    # Verified-ready and needs_research must both be represented and separated
    assert statuses["verified_ready"] >= 80
    assert statuses["needs_research"] >= 8


def test_deterministic_topic_discovery_and_memory_filtering(tmp_path: Path):
    local_artworks = [
        {
            "canonical_id": f"met_{i}",
            "source": "met",
            "title": f"Moonlight Over River {i}",
            "artist_name": "Claude Monet",
            "creation_date": "1889",
            "description": "Nocturnal view with moonlight on water.",
        }
        for i in range(5)
    ]
    # Add an approximate date that must NOT form an exact year cluster
    for j in range(5):
        local_artworks.append(
            {
                "canonical_id": f"aic_approx_{j}",
                "source": "aic",
                "title": f"Study {j}",
                "artist_name": "Unknown Artist",
                "creation_date": "ca. 1877",
            }
        )

    discovered = discover_topics(local_artworks, limit=150)
    ids = {t["topic_id"] for t in discovered}
    assert "discovered_year_1889" in ids
    assert "discovered_artist_claude_monet" in ids
    assert "discovered_motif_moon" in ids
    assert "discovered_year_1877" not in ids

    # Memory filtering removes already-published topics
    memory = EditorialMemory(path=tmp_path / "memory.json")
    memory.record(
        topic_id="discovered_year_1889",
        title_en="What Artists Painted in 1889",
        artwork_ids=["met_0"],
        artists=["Claude Monet"],
        category="specific_year",
        cover_family="timeline_cover",
        palette="ink_black",
    )
    filtered = discover_topics(local_artworks, memory=memory, limit=150)
    filtered_ids = {t["topic_id"] for t in filtered}
    assert "discovered_year_1889" not in filtered_ids
    assert "year_1889_paintings" not in filtered_ids
