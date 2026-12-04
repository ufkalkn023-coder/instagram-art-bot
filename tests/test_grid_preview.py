"""Tests for Instagram 3x3 / 3x6 grid preview and diversity evaluator (`src/grid_preview.py`)."""

from __future__ import annotations

from PIL import Image

from src.grid_preview import evaluate_grid_diversity, render_instagram_grid


def _solid_cover(rgb: tuple[int, int, int]) -> Image.Image:
    return Image.new("RGB", (1080, 1350), rgb)


def test_render_instagram_grid_3x3_and_3x6_dimensions(tmp_path):
    covers: list[Image.Image] = [_solid_cover((30 + idx * 10, 60 + idx * 8, 90 + idx * 6)) for idx in range(18)]

    # Verify both PIL Image and Path inputs work seamlessly
    path_cover = tmp_path / "cover_0.png"
    covers[0].save(path_cover)
    mixed_inputs = [path_cover, *covers[1:9]]

    grid_3x3 = render_instagram_grid(mixed_inputs, cols=3, rows=3, cell_size=360, gap=6)
    assert grid_3x3.mode == "RGB"
    assert grid_3x3.size == (3 * 360 + 2 * 6, 3 * 480 + 2 * 6)

    grid_3x6 = render_instagram_grid(covers, cols=3, rows=6, cell_size=300, gap=4)
    assert grid_3x6.mode == "RGB"
    assert grid_3x6.size == (3 * 300 + 2 * 4, 6 * 400 + 5 * 4)


def test_evaluate_grid_diversity_detects_streaks_and_rewards_variety():
    diverse_posts = [
        {
            "cover_family": "full_bleed",
            "palette": "midnight_blue",
            "category": "nocturne",
            "artist": "Vincent van Gogh",
            "year": "1889",
        },
        {
            "cover_family": "editorial_split",
            "palette": "warm_ivory",
            "category": "artist_focus",
            "artist": "Johannes Vermeer",
            "year": "1665",
        },
        {
            "cover_family": "diptych",
            "palette": "charcoal",
            "category": "comparison",
            "artist": "Claude Monet",
            "year": "1872",
        },
        {
            "cover_family": "timeline_cover",
            "palette": "soft_sand",
            "category": "specific_year",
            "artist": "Katsushika Hokusai",
            "year": "1831",
        },
        {
            "cover_family": "curated_collage",
            "palette": "deep_burgundy",
            "category": "visual_collection",
            "artist": "Caravaggio",
            "year": "1601",
        },
        {
            "cover_family": "minimal_gallery",
            "palette": "gallery_white",
            "category": "aesthetic_collection",
            "artist": "Vilhelm Hammershoi",
            "year": "1905",
        },
    ]
    good = evaluate_grid_diversity(diverse_posts)
    assert good.is_diverse is True
    assert good.adjacent_cover_repeats == 0
    assert good.vertical_cover_repeats == 0
    assert good.max_palette_streak == 1
    assert good.light_count == 3
    assert good.dark_count == 3
    assert good.single_work_covers == 4
    assert good.multi_work_covers == 2
    assert good.unique_artists == 6
    assert good.score >= 95.0

    repetitive_posts = [
        {"cover_family": "full_bleed", "palette": "charcoal", "category": "nocturne", "artist": "Monet"},
        {"cover_family": "full_bleed", "palette": "charcoal", "category": "nocturne", "artist": "Monet"},
        {"cover_family": "full_bleed", "palette": "charcoal", "category": "nocturne", "artist": "Monet"},
        {"cover_family": "full_bleed", "palette": "charcoal", "category": "nocturne", "artist": "Monet"},
        {"cover_family": "minimal_gallery", "palette": "charcoal", "category": "nocturne", "artist": "Monet"},
    ]
    bad = evaluate_grid_diversity(repetitive_posts)
    assert bad.is_diverse is False
    assert bad.adjacent_cover_repeats == 3
    assert bad.max_cover_streak == 4
    assert bad.max_palette_streak == 5
    assert bad.score < 70.0
    assert len(bad.warnings) >= 3
