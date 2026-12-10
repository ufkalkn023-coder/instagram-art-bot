"""Tests for persistent editorial memory and semantic anti-repetition."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from src.editorial_memory import (
    EditorialMemory,
    check_repetition,
    compute_semantic_similarity,
)


def test_editorial_memory_persistence_roundtrip(tmp_path: Path):
    mem_path = tmp_path / "editorial_memory.json"
    memory = EditorialMemory(path=mem_path)
    assert memory.entries == []

    memory.record(
        topic_id="motif_women_reading",
        title_en="Women Reading: A Quiet Obsession Across Art History",
        alt_titles=["Readers in Quiet Rooms"],
        artwork_ids=["met_101", "aic_202"],
        artists=["Mary Cassatt", "Pierre-Auguste Renoir"],
        category="shared_motif",
        cover_family="curated_collage",
        palette="warm_ivory",
        published_at="2026-01-15T12:00:00+00:00",
        performance={"saves": 420, "shares": 95},
    )
    assert mem_path.is_file()

    reloaded = EditorialMemory(path=mem_path)
    assert len(reloaded.entries) == 1
    assert reloaded.entries[0]["topic_id"] == "motif_women_reading"
    assert reloaded.entries[0]["performance"]["saves"] == 420


def test_exact_and_semantic_title_repetition_detection():
    history = [
        {
            "topic_id": "emotion_solitude_stillness",
            "title_en": "Loneliness and Quiet Solitude in Painting",
            "alt_titles": ["Being Alone in Quiet Rooms"],
            "artwork_ids": ["met_1", "aic_2"],
            "artists": ["Edward Hopper", "Vilhelm Hammershoi"],
            "category": "emotion_human",
            "cover_family": "question_cover",
            "palette": "midnight_blue",
            "published_at": "2026-06-01T10:00:00+00:00",
        }
    ]

    # Exact topic_id / title match
    exact_report = check_repetition(
        {"topic_id": "emotion_solitude_stillness", "title_en": "Loneliness and Quiet Solitude in Painting"},
        [],
        history,
    )
    assert exact_report.blocked is True
    assert exact_report.exact_duplicate is True

    # Reworded semantic duplicate
    sim = compute_semantic_similarity(
        "Loneliness and Quiet Solitude in Painting",
        "Quiet Solitude and Isolation in Artworks",
    )
    assert sim >= 0.65
    semantic_report = check_repetition(
        {
            "topic_id": "new_slug_solitude",
            "title_en": "Quiet Solitude and Isolation in Artworks",
            "category": "atmosphere_aesthetic",
        },
        [],
        history,
    )
    assert semantic_report.blocked is True
    assert semantic_report.semantic_duplicate is True
    assert semantic_report.max_similarity >= 0.65

    # Clearly distinct topic passes
    distinct_report = check_repetition(
        {
            "topic_id": "geo_venice_water",
            "title_en": "Venice in Paint: Where Water Mirrors Every Wall",
            "category": "geography_city",
            "cover_family": "horizontal_cover",
            "palette": "warm_ivory",
        },
        ["cleveland_99"],
        history,
    )
    assert distinct_report.blocked is False
    assert distinct_report.exact_duplicate is False
    assert distinct_report.semantic_duplicate is False
    assert distinct_report.visual_warnings == ()


def test_artwork_reuse_context_and_cooldown_rules():
    history = [
        {
            "topic_id": "artist_monet_water_light",
            "title_en": "How Claude Monet Painted Moving Water and Light",
            "artwork_ids": ["met_monet_1", "aic_monet_2"],
            "artists": ["Claude Monet"],
            "category": "artist_focus",
            "cover_family": "artist_feature",
            "palette": "warm_ivory",
            "published_at": "2026-01-01T10:00:00+00:00",
        }
    ]

    # Blocked: same editorial category even after cooldown
    same_context = check_repetition(
        {
            "topic_id": "artist_monet_late",
            "title_en": "Monet's Late Garden Canvases",
            "category": "artist_focus",
        },
        ["met_monet_1"],
        history,
        reference_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
    )
    assert same_context.blocked is True
    assert len(same_context.artwork_conflicts) == 1
    assert same_context.artwork_conflicts[0]["reason"] == "same_or_similar_editorial_context"

    # Blocked: distinct category but within 90-day cooldown
    within_cooldown = check_repetition(
        {
            "topic_id": "year_1889_paintings",
            "title_en": "What Artists Painted in 1889",
            "category": "specific_year",
        },
        ["met_monet_1"],
        history,
        reference_time=datetime(2026, 2, 15, tzinfo=timezone.utc),
    )
    assert within_cooldown.blocked is True
    assert within_cooldown.artwork_conflicts[0]["reason"] == "within_artwork_cooldown"

    # Allowed: distinct editorial context AND past 90-day cooldown
    allowed_reuse = check_repetition(
        {
            "topic_id": "year_1889_paintings",
            "title_en": "What Artists Painted in 1889",
            "category": "specific_year",
            "cover_family": "timeline_cover",
            "palette": "ink_black",
        },
        ["met_monet_1"],
        history,
        reference_time=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    assert allowed_reuse.blocked is False
    assert len(allowed_reuse.artwork_conflicts) == 0
    assert len(allowed_reuse.artwork_reuses_allowed) == 1
    assert allowed_reuse.artwork_reuses_allowed[0]["reason"] == "distinct_context_after_cooldown"


def test_recent_visual_diversity_streak_warnings():
    history = [
        {
            "topic_id": "older_topic",
            "title_en": "Venice in Paint",
            "artwork_ids": ["met_1"],
            "category": "geography_city",
            "cover_family": "horizontal_cover",
            "palette": "soft_sand",
            "published_at": "2026-05-01T10:00:00+00:00",
        },
        {
            "topic_id": "latest_topic",
            "title_en": "Rain-Slicked Streets and Umbrellas in Paint",
            "artwork_ids": ["aic_2"],
            "category": "atmosphere_aesthetic",
            "cover_family": "full_bleed",
            "palette": "cool_stone",
            "published_at": "2026-06-01T10:00:00+00:00",
        },
    ]

    report = check_repetition(
        {
            "topic_id": "fog_and_mist",
            "title_en": "When Fog Softens the Entire World",
            "category": "atmosphere_aesthetic",
            "cover_family": "full_bleed",
            "palette": "cool_stone",
        },
        ["cma_5"],
        history,
    )
    assert report.blocked is False
    assert "consecutive_cover_family:full_bleed" in report.visual_warnings
    assert "consecutive_palette:cool_stone" in report.visual_warnings
    assert "consecutive_category:atmosphere_aesthetic" in report.visual_warnings
