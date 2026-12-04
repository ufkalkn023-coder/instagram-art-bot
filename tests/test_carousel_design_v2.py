"""Tests for ARTFOLIO Visual Design V2 (`src/carousel_design.py`)."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from src.carousel_design import (
    COVER_FAMILIES_V2,
    PALETTES,
    PALETTES_V2,
    PROFILE_GRID_SAFE_BOX,
    choose_cover_family,
    choose_palette_for_artworks,
    contrast_ratio,
    render_artwork_slide,
    render_cover_slide,
    render_phone_preview,
    validate_cover_safe_zone,
)


def _make_painting(width: int, height: int, base_rgb: tuple[int, int, int], seed: int = 42) -> Image.Image:
    rng = np.random.default_rng(seed)
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    for ch in range(3):
        grad = np.linspace(max(0, base_rgb[ch] - 25), min(255, base_rgb[ch] + 25), width, dtype=np.float32)
        noise = rng.integers(-8, 9, size=(height, width))
        arr[:, :, ch] = np.clip(grad[None, :] + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def _sample_artworks() -> list[dict]:
    return [
        {
            "title": "The Starry Night",
            "artist": "Vincent van Gogh",
            "year": "1889",
            "museum": "MoMA",
            "image": _make_painting(900, 720, (42, 78, 138), seed=1),
        },
        {
            "title": "Impression, Sunrise",
            "artist": "Claude Monet",
            "year": "1872",
            "museum": "Musee Marmottan",
            "image": _make_painting(840, 640, (186, 112, 68), seed=2),
        },
        {
            "title": "The Great Wave",
            "artist": "Katsushika Hokusai",
            "year": "1831",
            "museum": "The Met",
            "image": _make_painting(960, 660, (58, 110, 140), seed=3),
        },
    ]


def test_all_nine_v2_palettes_pass_wcag_aa_and_legacy_aliases_match():
    assert len(PALETTES_V2) == 9
    for name, palette in PALETTES_V2.items():
        ratio = contrast_ratio(palette.background, palette.ink)
        assert ratio >= 4.5, f"Palette {name} failed WCAG AA contrast: {ratio:.2f}:1"

    assert PALETTES["light"] == PALETTES_V2["warm_ivory"]
    assert PALETTES["dark"] == PALETTES_V2["charcoal"]


def test_all_ten_v2_cover_families_render_exact_4_5_and_are_distinct():
    assert len(COVER_FAMILIES_V2) == 10
    artworks = _sample_artworks()
    rendered: dict[str, np.ndarray] = {}

    for family in COVER_FAMILIES_V2:
        img = render_cover_slide(
            artworks,
            "How 19th-Century Painters Captured Night?",
            template=family,
            palette="warm_ivory",
            subtitle="Curated archival study",
            kicker="Nocturne Studies",
            year_label="1831-1889",
        )
        assert img.size == (1080, 1350)
        assert img.mode == "RGB"
        rendered[family] = np.asarray(img, dtype=np.int16)

    names = list(COVER_FAMILIES_V2)
    for idx, left in enumerate(names):
        for right in names[idx + 1 :]:
            mean_diff = float(np.mean(np.abs(rendered[left] - rendered[right])))
            assert mean_diff > 3.5, f"Cover families {left} and {right} are too visually similar ({mean_diff:.2f})"


def test_long_headline_wraps_cleanly_and_strips_em_dashes(monkeypatch):
    artworks = _sample_artworks()
    long_headline = "Why Northern Renaissance Painters Hid Microscopic Symbols Inside Domestic Mirrors — A Visual Study"
    orig_text = ImageDraw.ImageDraw.text

    for family in ("full_bleed", "editorial_split", "typography_first", "question_cover", "minimal_gallery"):
        drawn: list[str] = []

        def _capture(self, xy, text, *args, **kwargs):
            drawn.append(str(text))
            return orig_text(self, xy, text, *args, **kwargs)

        monkeypatch.setattr(ImageDraw.ImageDraw, "text", _capture)
        img = render_cover_slide(artworks, long_headline, template=family, palette="midnight_blue")
        monkeypatch.setattr(ImageDraw.ImageDraw, "text", orig_text)

        assert img.size == (1080, 1350)
        joined = " ".join(drawn)
        assert "—" not in joined
        assert "Northern" in joined


def test_panoramic_and_vertical_artwork_layouts_never_crop_or_distort():
    cases = [
        ("panoramic_scroll", 2400, 600, "auto"),
        ("tall_portrait", 500, 2000, "auto"),
        ("wide_full_work", 2000, 700, "full_work"),
    ]
    for label, w, h, style in cases:
        arr = np.full((h, w, 3), (25, 165, 145), dtype=np.uint8)
        band = max(14, min(w, h) // 20)
        arr[:band, :, :] = (230, 35, 35)
        arr[-band:, :, :] = (35, 210, 45)
        arr[:, :band, :] = (35, 55, 235)
        arr[:, -band:, :] = (235, 190, 25)
        img = Image.fromarray(arr)

        slide = render_artwork_slide(
            {"title": f"Study {label}", "artist": "Archival Master", "year": "1842"},
            img,
            palette="gallery_white",
            slide_style=style,
        )
        assert slide.size == (1080, 1350)

        canvas = np.asarray(slide, dtype=np.int16)
        chroma = canvas.max(axis=2) - canvas.min(axis=2)
        ys, xs = np.where(chroma > 60)
        assert len(xs) > 0 and len(ys) > 0

        rendered_w = int(xs.max() - xs.min() + 1)
        rendered_h = int(ys.max() - ys.min() + 1)
        expected_ratio = w / h
        actual_ratio = rendered_w / rendered_h
        assert abs(actual_ratio - expected_ratio) / expected_ratio < 0.03

        patch = canvas[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        assert np.any((patch[:6, :, 0] > 180) & (patch[:6, :, 1] < 90))
        assert np.any((patch[-6:, :, 1] > 160) & (patch[-6:, :, 0] < 90))
        assert np.any((patch[:, :6, 2] > 180) & (patch[:, :6, 0] < 90))
        assert np.any((patch[:, -6:, 0] > 180) & (patch[:, -6:, 1] > 140))


def test_inner_slide_styles_render_expected_elements_without_handle(monkeypatch):
    artworks = _sample_artworks()
    orig_text = ImageDraw.ImageDraw.text

    def _render_and_capture(**kwargs):
        drawn: list[str] = []

        def _capture(self, xy, text, *args, **kw):
            drawn.append(str(text))
            return orig_text(self, xy, text, *args, **kw)

        monkeypatch.setattr(ImageDraw.ImageDraw, "text", _capture)
        img = render_artwork_slide(artworks[0], artworks[0]["image"], palette="deep_burgundy", **kwargs)
        monkeypatch.setattr(ImageDraw.ImageDraw, "text", orig_text)
        assert img.size == (1080, 1350)
        assert img.mode == "RGB"
        joined = " ".join(drawn)
        assert "@artfolio.db" not in joined
        assert "—" not in joined
        return img, joined

    _, txt_full = _render_and_capture(slide_style="full_work")
    assert "The Starry Night" in txt_full

    _, txt_ctx = _render_and_capture(
        slide_style="editorial_context",
        context_note="Painted from the asylum window in Saint-Remy — using swirling impasto.",
    )
    assert "Saint-Remy" in txt_ctx

    _, txt_chrono = _render_and_capture(slide_style="chronological")
    assert "1889" in txt_chrono

    _, txt_detail = _render_and_capture(
        slide_style="detail_callout",
        detail_crop_box=(0.25, 0.25, 0.65, 0.65),
        context_note="Close brush texture on the cypress edge.",
    )
    assert "DETAIL" in txt_detail

    _, txt_diptych = _render_and_capture(
        slide_style="diptych_compare",
        companion_artwork=artworks[1],
        companion_image=artworks[1]["image"],
    )
    assert "The Starry Night" in txt_diptych
    assert "Impression, Sunrise" in txt_diptych


def test_cover_safe_zone_validation_and_cover_palette_selectors():
    valid = validate_cover_safe_zone([(80, 200, 1000, 460), (120, 900, 960, 1180)])
    assert valid.is_valid
    assert bool(valid) is True
    assert valid.violations == ()

    invalid = validate_cover_safe_zone([(20, 80, 1060, 1300)], safe_box=PROFILE_GRID_SAFE_BOX)
    assert not invalid.is_valid
    assert len(invalid.violations) == 4

    # Panoramic hero selects horizontal_cover
    panoramic_work = [{"title": "Panorama", "width": 2400, "height": 1000}]
    assert choose_cover_family({"category": "visual_collection", "title": "Wide Horizons"}, panoramic_work) == (
        "horizontal_cover"
    )

    # Anti-repetition avoids immediately preceding cover family
    assert choose_cover_family(
        {"category": "visual_question", "title": "Why Did Dutch Painters Paint Lemons?"},
        _sample_artworks(),
        recent_covers=["question_cover"],
    ) != "question_cover"

    # Palette selector avoids repeating last palette
    dark_blue_works = [{"image": _make_painting(200, 200, (24, 42, 88), seed=9)}]
    first_pal = choose_palette_for_artworks(dark_blue_works)
    assert first_pal in PALETTES_V2
    second_pal = choose_palette_for_artworks(dark_blue_works, recent_palettes=[first_pal])
    assert second_pal in PALETTES_V2
    assert second_pal != first_pal


def test_render_phone_preview_contact_sheet():
    artworks = _sample_artworks()
    cover = render_cover_slide(artworks, "Three Views of Water", template="minimal_gallery", palette="cool_stone")
    slides = [
        cover,
        render_artwork_slide(artworks[0], artworks[0]["image"], palette="cool_stone"),
        render_artwork_slide(artworks[1], artworks[1]["image"], palette="cool_stone"),
    ]
    sheet = render_phone_preview(slides, title="Three Views of Water")
    assert sheet.mode == "RGB"
    assert sheet.width > 800
    assert sheet.height > 400
