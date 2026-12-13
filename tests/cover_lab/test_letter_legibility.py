"""Letter legibility blocks covers (owner decision 2026-12-10).

Any headline word, stopwords included, with a letter less than 60% visible blocks the cover.
The ARTFOLIO brand mark is measured too. Unlike headline words, whose probe holds background
contrast constant to isolate occlusion, the brand probe compares the final pixels with the
mark painted black on white, so a mark that dissolves into a bright window counts as hidden
just like one covered by a cutout.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.cover_lab.artwork_analysis import analyze_artwork
from src.cover_lab.artwork_bridge import ArtworkLibraryBridge
from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.headline_visibility import (
    MIN_LETTER_VISIBLE_RATIO,
    evaluate_brand_legibility,
    evaluate_headline_visibility,
)
from src.cover_lab.quality import audit_cover_render
from src.cover_lab.renderer import CoverRenderEngine


def _measured(*words: dict) -> dict:
    return {"status": "measured", "headline_visible_ratio": 0.95, "words": list(words)}


def _word(text: str, content: bool, ratio: float, letter: float | None) -> dict:
    return {"text": text, "content_word": content, "visible_ratio": ratio, "min_letter_ratio": letter,
            "measured": True}


def test_threshold_is_sixty_percent() -> None:
    assert MIN_LETTER_VISIBLE_RATIO == 0.6


def test_occluded_stopword_letter_now_blocks() -> None:
    ok, blocked = evaluate_headline_visibility(_measured(_word("From", False, 0.354, 0.093)))
    assert ok is False
    assert blocked and blocked[0].startswith("From")


@pytest.mark.parametrize(("letter", "expected"), [(0.59, False), (0.61, True)])
def test_letter_threshold_applies_to_every_word(letter: float, expected: bool) -> None:
    for content in (True, False):
        ok, _ = evaluate_headline_visibility(_measured(_word("Roman", content, 0.9, letter)))
        assert ok is expected


def test_single_letter_word_uses_its_word_ratio() -> None:
    ok, _ = evaluate_headline_visibility(_measured(_word("a", False, 0.5, None)))
    assert ok is False


def test_brand_evaluation() -> None:
    assert evaluate_brand_legibility(None) == (True, [])
    assert evaluate_brand_legibility({"status": "no_brand"}) == (True, [])
    ok, why = evaluate_brand_legibility({"status": "measured", "marks": [
        {"text": "ARTFOLIO", "visible_ratio": 0.8, "min_letter_ratio": 0.41}]})
    assert ok is False and why == ["ARTFOLIO:letter=0.41"]
    assert evaluate_brand_legibility({"status": "probe_error", "error": "x"})[0] is False


def _page(tmp_path: Path, name: str, body: str) -> Path:
    html = tmp_path / f"{name}.html"
    html.write_text(
        "<!doctype html><html><head><style>"
        "html,body{margin:0;width:1080px;height:1350px;background:#2a2622}"
        ".brand{position:absolute;top:60px;left:60px;font:700 96px Arial,sans-serif;letter-spacing:0.1em}"
        "</style></head><body>" + body + "</body></html>",
        encoding="utf-8",
    )
    return html


@pytest.fixture(scope="module")
def engine():
    with CoverRenderEngine(CoverDesignSystem.load()) as eng:
        yield eng


def test_brand_on_clear_ground_is_legible(engine, tmp_path: Path) -> None:
    html = _page(tmp_path, "clear", '<div class="brand" data-role="brand" style="color:#f4f1ea">ARTFOLIO</div>')
    probe = engine._capture_png(html, tmp_path / "clear.png")["brand_legibility"]
    assert probe["status"] == "measured"
    assert probe["marks"][0]["min_letter_ratio"] >= MIN_LETTER_VISIBLE_RATIO
    assert evaluate_brand_legibility(probe)[0] is True


def test_brand_dissolving_into_bright_patch_is_flagged(engine, tmp_path: Path) -> None:
    body = ('<div style="position:absolute;top:40px;left:300px;width:400px;height:160px;background:#f2efe8"></div>'
            '<div class="brand" data-role="brand" style="color:#fbfaf6">ARTFOLIO</div>')
    probe = engine._capture_png(_page(tmp_path, "glare", body), tmp_path / "glare.png")["brand_legibility"]
    assert probe["marks"][0]["min_letter_ratio"] < MIN_LETTER_VISIBLE_RATIO
    assert evaluate_brand_legibility(probe)[0] is False


def test_brand_covered_by_layer_above_is_flagged(engine, tmp_path: Path) -> None:
    body = ('<div class="brand" data-role="brand" style="color:#f4f1ea">ARTFOLIO</div>'
            '<div style="position:absolute;top:40px;left:330px;width:250px;height:160px;background:#5a4a3a;z-index:5"></div>')
    probe = engine._capture_png(_page(tmp_path, "cover", body), tmp_path / "cover.png")["brand_legibility"]
    assert evaluate_brand_legibility(probe)[0] is False


def test_illegible_brand_fails_technical_qa(engine, tmp_path: Path) -> None:
    ds = CoverDesignSystem.load()
    art = ArtworkLibraryBridge().search(query="", local_only=True, limit=1)[0]
    trimmed, prof = analyze_artwork(art.local_path)
    brief = CreativeDirector(ds).direct(topic_title="Quiet Rooms", artwork=art, visual_profile=prof,
                                        forced_composition_id="co_color_metaphor_diagram")
    result = engine.render(brief=brief, artwork=art, output_png=tmp_path / "c.png",
                           visual_profile=prof, trimmed_image=trimmed)
    assert result.qa_report.technical_checks["brand_mark_legible"] is True
    dom = dict(result.dom_metrics)
    dom["brand_legibility"] = {"status": "measured", "marks": [
        {"text": "ARTFOLIO", "visible_ratio": 0.7, "min_letter_ratio": 0.3}]}
    qa = audit_cover_render(png_path=tmp_path / "c.png", brief=brief, artwork=art, design_system=ds, dom_metrics=dom)
    assert qa.technical_checks["brand_mark_legible"] is False
    assert qa.technical_passed is False
    assert any(f.startswith("brand_mark_illegible:") for f in qa.blocking_failures)
