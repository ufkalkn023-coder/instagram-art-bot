"""Pixel-truth headline visibility QA and in-family occlusion repair for layered_typography.

Regression for the Veronese "The Annunciation" cover where the subject cutout hid
"ANNUNCIATION" while every existing Technical QA check passed.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

import src.cover_lab.renderer as renderer_mod
from src.cover_lab.artwork_analysis import analyze_artwork
from src.cover_lab.artwork_bridge import ArtworkLibraryBridge, ArtworkRecord
from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.headline_visibility import (
    evaluate_headline_visibility,
    is_content_word,
    score_word_visibility,
)
from src.cover_lab.renderer import CoverRenderEngine

ANNUNCIATION_HEADLINE = "The Annunciation: Doorways, Light, and Quiet Shock"
VERONESE_ID = "cleveland_127572"


# ---------------------------------------------------------------------------
# Pure scoring (no Chromium)
# ---------------------------------------------------------------------------


def test_stopwords_are_not_content_words() -> None:
    assert not is_content_word("The")
    assert not is_content_word("and,")
    assert not is_content_word("&")
    assert is_content_word("Annunciation:")
    assert is_content_word("Doorways,")


def _segment(cover_cols: slice | None, cover_rows: slice | None = None) -> dict:
    ground = np.full((60, 200, 3), 230, dtype=np.int16)
    text = ground.copy()
    text[10:50, 10:190] = 20  # one solid "word" box
    occluder = np.full_like(ground, 120)
    normal = text.copy()
    no_headline = ground.copy()
    if cover_cols is not None:
        rows = cover_rows or slice(0, 60)
        normal[rows, cover_cols] = occluder[rows, cover_cols]
        no_headline[rows, cover_cols] = occluder[rows, cover_cols]
    word = {"text": "DOORWAYS", "node": 0, "x0": 10, "y0": 10, "x1": 190, "y1": 50}
    return {
        "clip": {"x": 0, "y": 0, "width": 200, "height": 60},
        "words": [word],
        "normal": normal,
        "no_headline": no_headline,
        "no_occluders": text,
        "bare": ground,
    }


def test_word_ratio_and_letter_slices() -> None:
    clear = score_word_visibility(segments=[_segment(None)])
    assert clear["words"][0]["visible_ratio"] == 1.0
    assert evaluate_headline_visibility(clear)[0]

    # First two of eight letters erased: word ratio stays ~0.75 but a letter slice hits 0.
    erased = score_word_visibility(segments=[_segment(slice(0, 55))])
    word = erased["words"][0]
    assert 0.6 < word["visible_ratio"] < 0.85
    assert word["min_letter_ratio"] == 0.0
    ok, blocked = evaluate_headline_visibility(erased)
    assert not ok and "letter" in blocked[0]

    # Subject cresting over the foot of every letter (~15%, like the real 0.85 cases): allowed.
    crest = score_word_visibility(segments=[_segment(slice(0, 200), slice(44, 60))])
    assert crest["words"][0]["min_letter_ratio"] >= 0.6
    assert evaluate_headline_visibility(crest)[0]


def test_unmeasured_pages_pass_and_probe_errors_fail_closed() -> None:
    assert evaluate_headline_visibility(None) == (True, [])
    assert evaluate_headline_visibility({"status": "no_occluders"})[0]
    assert not evaluate_headline_visibility({"status": "probe_error", "error": "x"})[0]


# ---------------------------------------------------------------------------
# Real Chromium renders
# ---------------------------------------------------------------------------


def _synthetic_artwork(tmp_path: Path) -> ArtworkRecord:
    rng = np.random.default_rng(7)
    w, h = 1200, 1500
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = np.stack(
        [170 + 50 * (xx / w), 150 + 40 * (yy / h), 120 + 30 * np.sin(xx / 90.0)], axis=2
    ) + rng.normal(0, 9, (h, w, 3))
    img = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(img)
    for _ in range(40):
        x, y, r = int(rng.integers(0, w)), int(rng.integers(0, h)), int(rng.integers(20, 90))
        col = tuple(int(c) for c in rng.integers(30, 220, 3))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=col)
    img = img.filter(ImageFilter.GaussianBlur(2))
    path = tmp_path / "synthetic_artwork.jpg"
    img.save(path, quality=92)
    return ArtworkRecord(
        canonical_id="synthetic_occlusion_case",
        title="Synthetic Study",
        artist="Test Painter",
        date_display="c. 1580",
        museum="Test Museum",
        museum_url="",
        image_url="",
        local_path=path,
        rights_status="PUBLIC_DOMAIN",
        width=w,
        height=h,
    )


def _patch_subject_mask(monkeypatch: pytest.MonkeyPatch, box_norm: tuple[float, float, float, float]) -> None:
    """Deterministic subject cutout: opaque inside ``box_norm`` (x0, y0, x1, y1 of the image)."""

    def fake_extract(rgb_image: Image.Image) -> tuple[Image.Image, float]:
        w, h = rgb_image.size
        alpha = Image.new("L", (w, h), 0)
        x0, y0, x1, y1 = box_norm
        ImageDraw.Draw(alpha).rectangle((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)), fill=255)
        rgba = rgb_image.convert("RGBA")
        rgba.putalpha(alpha)
        return rgba, 0.9

    monkeypatch.setattr(renderer_mod, "extract_subject_foreground_rgba", fake_extract)


def _brief(ds: CoverDesignSystem, art: ArtworkRecord, prof, composition_id: str, headline: str):
    return CreativeDirector(ds).direct(
        topic_title=headline,
        headline_override=headline,
        artwork=art,
        visual_profile=prof,
        forced_composition_id=composition_id,
        forced_palette_id="parchment_umber",
    )


def _word(result, text: str) -> dict:
    words = result.dom_metrics["headline_visibility"]["words"]
    return next(w for w in words if w["text"].lower().startswith(text.lower()))


@pytest.fixture(scope="module")
def engine():
    ds = CoverDesignSystem.load()
    with CoverRenderEngine(ds) as eng:
        yield eng


def test_cutout_over_type_block_is_flagged_then_repaired_in_family(
    engine: CoverRenderEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Full-height column across the centre of the canvas: like Veronese's doorway column it
    # passes straight through "ANNUNCIATION", so no vertical shift can clear it.
    _patch_subject_mask(monkeypatch, (0.28, 0.0, 0.52, 1.0))
    art = _synthetic_artwork(tmp_path)
    trimmed, prof = analyze_artwork(art.local_path)
    brief = _brief(engine.ds, art, prof, "lt_subject_depth_sandwich", ANNUNCIATION_HEADLINE)

    before = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "before.png",
        visual_profile=prof, trimmed_image=trimmed, occlusion_repair=False,
    )
    # Every legacy check still passes: only the pixel-truth checks see the occlusion (the word
    # visibility probe, and the phone OCR check, which cannot read the hidden word either).
    legacy = {k: v for k, v in before.qa_report.technical_checks.items()
              if k not in ("headline_words_visible", "phone_legible")}
    assert all(legacy.values()), legacy
    assert before.qa_report.technical_checks["headline_words_visible"] is False
    assert before.qa_report.technical_passed is False
    assert _word(before, "Annunciation")["visible_ratio"] < 0.6
    assert any("headline_words_occluded" in f for f in before.qa_report.blocking_failures)

    after = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "after.png",
        visual_profile=prof, trimmed_image=trimmed,
    )
    assert after.qa_report.technical_passed is True, after.qa_report.blocking_failures
    assert after.brief.family_id == "layered_typography"
    assert after.brief.composition_id == "lt_subject_depth_sandwich"  # cutout kept, carved
    repairs = after.dom_metrics["occlusion_repairs"]
    assert repairs[-1]["repair"] == "carve_occluder_from_content_words" and repairs[-1]["passed"]
    assert _word(after, "Annunciation")["visible_ratio"] >= 0.95
    assert after.qa_report.technical_metrics["headline_visible_ratio"] >= 0.8


def test_layered_cover_without_occlusion_passes_unchanged(
    engine: CoverRenderEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Subject sits in the lower middle, clear of the type block.
    _patch_subject_mask(monkeypatch, (0.3, 0.5, 0.7, 0.8))
    art = _synthetic_artwork(tmp_path)
    trimmed, prof = analyze_artwork(art.local_path)
    brief = _brief(engine.ds, art, prof, "lt_subject_depth_sandwich", ANNUNCIATION_HEADLINE)
    result = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "clear.png",
        visual_profile=prof, trimmed_image=trimmed,
    )
    vis = result.dom_metrics["headline_visibility"]
    assert vis["status"] == "measured"
    assert result.qa_report.technical_passed is True, result.qa_report.blocking_failures
    assert "occlusion_repairs" not in result.dom_metrics
    assert result.repair_attempts == 0
    assert result.brief.composition_id == "lt_subject_depth_sandwich"
    assert min(w["visible_ratio"] for w in vis["words"] if w["visible_ratio"] is not None) >= 0.95


def test_bridge_art_plane_tuck_is_allowed_and_swap_respects_pinning(
    engine: CoverRenderEngine, tmp_path: Path
) -> None:
    art = _synthetic_artwork(tmp_path)
    trimmed, prof = analyze_artwork(art.local_path)
    brief = _brief(engine.ds, art, prof, "lt_dual_knockout_bridge", "Light as a Frame")

    # Deliberate depth: the art plane tucks over the foot of the top word and still passes.
    tucked = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "bridge.png",
        visual_profile=prof, trimmed_image=trimmed,
    )
    assert tucked.qa_report.technical_passed is True, tucked.qa_report.blocking_failures
    light = _word(tucked, "Light")
    assert light["measured"] and 0.6 <= light["visible_ratio"] < 1.0
    assert "occlusion_repairs" not in tucked.dom_metrics

    # With a stricter floor the solid art plane cannot be carved, so the renderer tries the
    # family's next composition; a pinned composition stays put and reports the failure.
    original_rules = dict(engine.ds.qa_rules)
    engine.ds.qa_rules["min_content_word_visible_ratio"] = 0.99
    try:
        pinned = engine.render(
            brief=brief, artwork=art, output_png=tmp_path / "pinned.png",
            visual_profile=prof, trimmed_image=trimmed, allow_composition_swap=False,
        )
        assert pinned.qa_report.technical_passed is False
        assert pinned.brief.composition_id == "lt_dual_knockout_bridge"

        swapped = engine.render(
            brief=brief, artwork=art, output_png=tmp_path / "swapped.png",
            visual_profile=prof, trimmed_image=trimmed,
        )
        assert swapped.qa_report.technical_passed is True, swapped.qa_report.blocking_failures
        assert swapped.brief.family_id == "layered_typography"
        assert swapped.brief.composition_id != "lt_dual_knockout_bridge"
        assert swapped.dom_metrics["occlusion_repairs"][-1]["repair"] == "next_family_composition"
    finally:
        engine.ds.qa_rules.clear()
        engine.ds.qa_rules.update(original_rules)


def test_real_veronese_annunciation_regression(engine: CoverRenderEngine, tmp_path: Path) -> None:
    art = ArtworkLibraryBridge().get_by_id(VERONESE_ID)
    if art is None or art.local_path is None or not art.local_path.is_file():
        pytest.skip("Veronese Annunciation image not cached locally (covered by the synthetic case).")
    trimmed, prof = analyze_artwork(art.local_path)
    brief = _brief(engine.ds, art, prof, "lt_subject_depth_sandwich", ANNUNCIATION_HEADLINE)
    before = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "veronese_before.png",
        visual_profile=prof, trimmed_image=trimmed, occlusion_repair=False,
    )
    assert before.qa_report.technical_checks["headline_words_visible"] is False
    assert _word(before, "Annunciation")["visible_ratio"] < 0.6

    after = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "veronese_after.png",
        visual_profile=prof, trimmed_image=trimmed,
    )
    assert after.qa_report.technical_passed is True, after.qa_report.blocking_failures
    assert after.brief.family_id == "layered_typography"
    assert _word(after, "Annunciation")["visible_ratio"] >= 0.95


def test_single_word_last_line_tries_the_next_family_composition(
    engine: CoverRenderEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A headline that wraps to a single-word last line in one composition used to fall back
    to the legacy cover (rejected by the contain policy); the renderer now tries the family's
    other compositions first (curated Zurbarán spec, 2026-12-13)."""
    import src.cover_lab.quality as quality_mod

    real = quality_mod.headline_single_word_last_lines
    calls = {"n": 0}

    def widow_once(probe):
        calls["n"] += 1
        return ["time"] if calls["n"] == 1 else real(probe)

    art = _synthetic_artwork(tmp_path)
    trimmed, prof = analyze_artwork(art.local_path)
    brief = _brief(engine.ds, art, prof, "lt_dual_knockout_bridge", "Light as a Frame")

    monkeypatch.setattr(quality_mod, "headline_single_word_last_lines", widow_once)
    pinned = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "pinned.png",
        visual_profile=prof, trimmed_image=trimmed, allow_composition_swap=False,
    )
    assert pinned.qa_report.technical_checks["headline_last_line_ok"] is False
    assert pinned.brief.composition_id == "lt_dual_knockout_bridge"

    calls["n"] = 0
    swapped = engine.render(
        brief=brief, artwork=art, output_png=tmp_path / "swapped.png",
        visual_profile=prof, trimmed_image=trimmed,
    )
    assert swapped.qa_report.technical_passed is True, swapped.qa_report.blocking_failures
    assert swapped.brief.family_id == "layered_typography"
    assert swapped.brief.composition_id != "lt_dual_knockout_bridge"
    assert swapped.dom_metrics["occlusion_repairs"][-1]["repair"] == "next_family_composition"
