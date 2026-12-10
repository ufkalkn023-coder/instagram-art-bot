"""Tests for 4:5 mobile editorial carousel design (`src/carousel_design.py`)."""

from __future__ import annotations

import re

import numpy as np
from PIL import Image, ImageDraw

from src.carousel_design import (
    CoverTemplate,
    PaletteMode,
    render_artwork_slide,
    render_cover_slide,
    trim_scanner_borders,
)


def _make_painting(width: int, height: int, base_rgb: tuple[int, int, int]) -> Image.Image:
    """Create a synthetic textured color painting with distinct edge markers."""
    rng = np.random.default_rng(42)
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
            "image": _make_painting(900, 720, (42, 78, 138)),
        },
        {
            "title": "Impression, Sunrise",
            "artist": "Claude Monet",
            "year": "1872",
            "image": _make_painting(840, 640, (186, 112, 68)),
        },
        {
            "title": "The Great Wave",
            "artist": "Katsushika Hokusai",
            "year": "1831",
            "image": _make_painting(960, 660, (58, 110, 140)),
        },
    ]


def test_all_three_cover_templates_render_exact_4_5_in_light_and_dark(monkeypatch):
    artworks = _sample_artworks()
    templates: tuple[CoverTemplate, ...] = ("hero_triptych", "single_editorial", "split_duo")
    palettes: tuple[PaletteMode, ...] = ("light", "dark")

    rendered: dict[tuple[CoverTemplate, PaletteMode], np.ndarray] = {}

    orig_text = ImageDraw.ImageDraw.text

    for palette in palettes:
        for template in templates:
            drawn_strings: list[str] = []

            def _capture_text(self, xy, text, *args, **kwargs):
                drawn_strings.append(str(text))
                return orig_text(self, xy, text, *args, **kwargs)

            monkeypatch.setattr(ImageDraw.ImageDraw, "text", _capture_text)
            img = render_cover_slide(
                artworks,
                "Nocturnes in Prussian Blue",
                template=template,
                palette=palette,
            )
            monkeypatch.setattr(ImageDraw.ImageDraw, "text", orig_text)

            assert img.size == (1080, 1350)
            assert img.mode == "RGB"
            joined = "\n".join(drawn_strings)
            assert "@artfolio.db" in joined
            assert "Nocturnes" in joined
            assert "—" not in joined
            rendered[(template, palette)] = np.asarray(img, dtype=np.int16)

    # Distinct pixel output across all three templates within each palette
    for palette in palettes:
        t1 = rendered[("hero_triptych", palette)]
        t2 = rendered[("single_editorial", palette)]
        t3 = rendered[("split_duo", palette)]
        assert float(np.mean(np.abs(t1 - t2))) > 5.0
        assert float(np.mean(np.abs(t1 - t3))) > 5.0
        assert float(np.mean(np.abs(t2 - t3))) > 5.0

    # Distinct pixel output between light and dark palettes for each template
    for template in templates:
        light_arr = rendered[(template, "light")]
        dark_arr = rendered[(template, "dark")]
        assert float(np.mean(light_arr)) > float(np.mean(dark_arr)) + 40.0


def test_inner_slide_renders_title_and_short_credit_only_without_slide_numbers(monkeypatch):
    artwork = {
        "title": "Water Lilies",
        "artist": "Claude Monet",
        "year": "1906",
        "body": "This narrative body must never appear on an inner slide.",
        "slide_number": "02 / 06",
        "header": "RUNNING HEADER SHOULD NOT APPEAR",
        "handle": "@artfolio.db",
    }
    image = _make_painting(900, 750, (70, 118, 96))

    orig_text = ImageDraw.ImageDraw.text

    for palette in ("light", "dark"):
        drawn_strings: list[str] = []

        def _capture_text(self, xy, text, *args, **kwargs):
            drawn_strings.append(str(text))
            return orig_text(self, xy, text, *args, **kwargs)

        monkeypatch.setattr(ImageDraw.ImageDraw, "text", _capture_text)
        slide = render_artwork_slide(artwork, image, palette=palette)
        monkeypatch.setattr(ImageDraw.ImageDraw, "text", orig_text)

        assert slide.size == (1080, 1350)
        assert slide.mode == "RGB"

        joined = " ".join(drawn_strings)
        assert "Water Lilies" in joined
        assert "Claude Monet, 1906" in joined
        assert "narrative body" not in joined
        assert "RUNNING HEADER" not in joined
        assert "@artfolio.db" not in joined
        assert "—" not in joined
        assert not re.search(r"\b0?\d\s*/\s*0?\d\b", joined)


def test_extreme_aspect_ratios_never_crop_artwork():
    cases = [
        ("tall_scroll", 400, 2400),
        ("wide_panorama", 2400, 500),
    ]

    for label, w, h in cases:
        # Bright teal interior with distinct vivid edge bands on all 4 sides
        arr = np.full((h, w, 3), (20, 160, 150), dtype=np.uint8)
        band = max(12, min(w, h) // 25)
        arr[:band, :, :] = (230, 30, 30)       # top: red
        arr[-band:, :, :] = (30, 210, 40)      # bottom: green
        arr[:, :band, :] = (30, 50, 235)       # left: blue
        arr[:, -band:, :] = (235, 190, 20)     # right: yellow
        img = Image.fromarray(arr)

        slide = render_artwork_slide(
            {"title": f"Study ({label})", "artist": "Master Artisan", "year": "1750"},
            img,
            palette="light",
        )
        assert slide.size == (1080, 1350)

        canvas = np.asarray(slide, dtype=np.int16)
        # Paper background is near (246, 241, 232); artwork pixels have high saturation
        chroma = canvas.max(axis=2) - canvas.min(axis=2)
        mask = chroma > 60
        ys, xs = np.where(mask)
        assert len(xs) > 0 and len(ys) > 0

        rendered_w = int(xs.max() - xs.min() + 1)
        rendered_h = int(ys.max() - ys.min() + 1)
        expected_ratio = w / h
        actual_ratio = rendered_w / rendered_h
        assert abs(actual_ratio - expected_ratio) / expected_ratio < 0.03

        # Verify all 4 edge markers survived (no cropping on any side)
        art_patch = canvas[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        assert np.any((art_patch[:6, :, 0] > 180) & (art_patch[:6, :, 1] < 90))       # top red
        assert np.any((art_patch[-6:, :, 1] > 160) & (art_patch[-6:, :, 0] < 90))     # bottom green
        assert np.any((art_patch[:, :6, 2] > 180) & (art_patch[:, :6, 0] < 90))       # left blue
        assert np.any((art_patch[:, -6:, 0] > 180) & (art_patch[:, -6:, 1] > 140))    # right yellow


def test_trim_scanner_borders_keeps_real_frame_strips_calibration_bar():
    # Case 1: Painting with a synthetic grayscale calibration strip on the right (48px)
    painting = _make_painting(600, 500, (150, 95, 65))
    cal_w = 48
    with_cal = Image.new("RGB", (600 + cal_w, 500))
    with_cal.paste(painting, (0, 0))
    cal_arr = np.zeros((500, cal_w, 3), dtype=np.uint8)
    steps = [10, 55, 105, 155, 205, 248]
    step_h = 500 // len(steps)
    for idx, level in enumerate(steps):
        y0 = idx * step_h
        y1 = 500 if idx == len(steps) - 1 else (idx + 1) * step_h
        cal_arr[y0:y1, :, :] = (level, level, level)
    with_cal.paste(Image.fromarray(cal_arr), (600, 0))

    trimmed_cal = trim_scanner_borders(with_cal)
    assert trimmed_cal.size[0] <= 604
    assert trimmed_cal.size[0] >= 596
    assert trimmed_cal.size[1] == 500

    # Case 2: Painting inside a real dark wooden museum frame (40px border all around)
    rng = np.random.default_rng(7)
    frame_w, frame_h = 600, 500
    frame_arr = np.zeros((frame_h, frame_w, 3), dtype=np.uint8)
    wood_noise = rng.integers(-6, 7, size=(frame_h, frame_w))
    frame_arr[:, :, 0] = np.clip(54 + wood_noise, 0, 255).astype(np.uint8)
    frame_arr[:, :, 1] = np.clip(35 + wood_noise, 0, 255).astype(np.uint8)
    frame_arr[:, :, 2] = np.clip(21 + wood_noise, 0, 255).astype(np.uint8)
    framed = Image.fromarray(frame_arr)
    framed.paste(_make_painting(520, 420, (120, 140, 175)), (40, 40))

    kept_frame = trim_scanner_borders(framed)
    assert kept_frame.size == (frame_w, frame_h)
