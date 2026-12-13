"""Headline typesetting rules (owner decisions 2026-12-10).

1. Italic connector accents keep their word space. Design-library fonts load one upright face,
   so Chromium synthesizes the italic by slanting glyphs; the slant overhangs into the next
   space ("toGraveyard" in a condensed face). The gap after an italic word must stay close to
   an ordinary word gap.
2. The last line of a wrapped headline never holds a single word ("Genoa" alone).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.layouts import HEADLINE_TYPESETTING_CSS, _autofit_script
from src.cover_lab.renderer import CoverRenderEngine

_FONTS = Path(__file__).resolve().parents[2] / "assets" / "cover_lab" / "fonts"


@pytest.fixture(scope="module")
def engine():
    with CoverRenderEngine(CoverDesignSystem.load()) as eng:
        yield eng


def _page(tmp_path: Path, name: str, font_file: str, inner: str, width_px: int, size_px: int) -> Path:
    html = tmp_path / f"{name}.html"
    html.write_text(
        "<!doctype html><html><head><style>"
        f'@font-face {{ font-family: "DL_Probe"; src: url("{(_FONTS / font_file).as_uri()}"); '
        "font-weight: 100 900; font-style: normal; }"
        "html,body{margin:0;width:1080px;height:1350px;background:#ffffff}"
        f'h1{{position:absolute;left:60px;top:200px;width:{width_px}px;margin:0;font:400 {size_px}px "DL_Probe",sans-serif;'
        "line-height:1.0;letter-spacing:-0.01em;color:#111111}"
        ".hl-italic{font-style:italic}" + HEADLINE_TYPESETTING_CSS +
        "</style></head><body>"
        f'<h1 data-role="headline">{inner}</h1>{_autofit_script()}</body></html>',
        encoding="utf-8",
    )
    return html


def _ink_gap(png: Path, left: dict, right: dict) -> int:
    """Blank columns between the ink of two words on one line (ink measured, not layout boxes)."""
    arr = np.asarray(Image.open(png).convert("L")) < 160
    y0, y1 = int(min(left["y0"], right["y0"])), int(max(left["y1"], right["y1"]))
    band = arr[y0:y1]
    cols = np.flatnonzero(band.any(axis=0))
    mid = (left["x1"] + right["x0"]) / 2
    left_ink = cols[(cols >= left["x0"] - 2) & (cols <= mid)]
    right_ink = cols[(cols > mid) & (cols <= right["x1"] + 2)]
    return int(right_ink.min() - left_ink.max() - 1)


@pytest.mark.parametrize("font_file", ["BarlowCondensed-SemiBold.ttf", "HankenGrotesk-Regular.ttf"])
def test_space_after_synthesized_italic_matches_a_normal_word_space(engine, tmp_path: Path, font_file: str) -> None:
    html = _page(tmp_path, "italic", font_file,
                 'From Toy Animals <em class="hl-italic">to</em> Graveyard', 1000, 80)
    dom = engine._capture_png(html, tmp_path / "italic.png")
    words = [w for line in dom["headline_lines"]["nodes"][0]["lines"] for w in line]
    by_text = {w["text"]: w for w in words}
    normal_gap = _ink_gap(tmp_path / "italic.png", by_text["Toy"], by_text["Animals"])
    after_italic = _ink_gap(tmp_path / "italic.png", by_text["to"], by_text["Graveyard"])
    assert by_text["to"]["italic"] is True
    assert after_italic >= 0.7 * normal_gap, (after_italic, normal_gap)


def test_last_line_never_holds_a_single_word(engine, tmp_path: Path) -> None:
    # 520 px forces "Van Dyck's Miniature / Aristocrats of / Genoa" without the rule.
    html = _page(tmp_path, "widow", "HankenGrotesk-Regular.ttf",
                 "Van Dyck's Miniature Aristocrats of Genoa", 520, 64)
    dom = engine._capture_png(html, tmp_path / "widow.png")
    lines = dom["headline_lines"]["nodes"][0]["lines"]
    assert len(lines) >= 2
    assert len(lines[-1]) >= 2, [[w["text"] for w in ln] for ln in lines]


def test_last_line_rule_keeps_an_italic_last_word_with_its_neighbour(engine, tmp_path: Path) -> None:
    html = _page(tmp_path, "widow_it", "HankenGrotesk-Regular.ttf",
                 'Manet\'s Bold Take on Dutch Fish <em class="hl-italic">Tables</em>', 560, 64)
    dom = engine._capture_png(html, tmp_path / "widow_it.png")
    lines = dom["headline_lines"]["nodes"][0]["lines"]
    assert len(lines[-1]) >= 2, [[w["text"] for w in ln] for ln in lines]


def test_single_word_last_line_fails_technical_qa(engine, tmp_path: Path) -> None:
    from src.cover_lab.artwork_analysis import analyze_artwork
    from src.cover_lab.artwork_bridge import ArtworkLibraryBridge
    from src.cover_lab.creative_director import CreativeDirector
    from src.cover_lab.quality import audit_cover_render

    ds = CoverDesignSystem.load()
    art = ArtworkLibraryBridge().search(query="", local_only=True, limit=1)[0]
    trimmed, prof = analyze_artwork(art.local_path)
    brief = CreativeDirector(ds).direct(topic_title="Quiet Rooms", artwork=art, visual_profile=prof,
                                        forced_composition_id="co_color_metaphor_diagram")
    result = engine.render(brief=brief, artwork=art, output_png=tmp_path / "c.png",
                           visual_profile=prof, trimmed_image=trimmed)
    assert result.qa_report.technical_checks["headline_last_line_ok"] is True
    dom = dict(result.dom_metrics)
    dom["headline_lines"] = {"status": "measured", "nodes": [{"lines": [
        [{"text": "Aristocrats"}, {"text": "of"}], [{"text": "Genoa"}]]}]}
    qa = audit_cover_render(png_path=tmp_path / "c.png", brief=brief, artwork=art, design_system=ds, dom_metrics=dom)
    assert qa.technical_checks["headline_last_line_ok"] is False
    assert any(f.startswith("headline_single_word_last_line:") for f in qa.blocking_failures)


def test_explicit_line_breaks_do_not_glue_words(engine, tmp_path: Path) -> None:
    html = _page(tmp_path, "br", "HankenGrotesk-Regular.ttf", "Corot's Late<br>Trees Dwarf<br>Every Figure", 900, 64)
    dom = engine._capture_png(html, tmp_path / "br.png")
    lines = [[w["text"] for w in ln] for ln in dom["headline_lines"]["nodes"][0]["lines"]]
    assert lines == [["Corot's", "Late"], ["Trees", "Dwarf"], ["Every", "Figure"]]


def test_punctuation_after_an_italic_word_stays_part_of_it(engine, tmp_path: Path) -> None:
    html = _page(tmp_path, "punct", "HankenGrotesk-Regular.ttf", 'Fish <em class="hl-italic">Tables</em>. Now', 900, 64)
    dom = engine._capture_png(html, tmp_path / "punct.png")
    assert [w["text"] for w in dom["headline_lines"]["nodes"][0]["lines"][0]] == ["Fish", "Tables.", "Now"]


def test_designed_one_word_stack_is_not_a_widow() -> None:
    from src.cover_lab.quality import headline_single_word_last_lines

    stack = {"nodes": [{"lines": [[{"text": w}] for w in ("Dutch", "Dewdrops", "Meet", "Tables")]}]}
    assert headline_single_word_last_lines(stack) == []
    widow = {"nodes": [{"lines": [[{"text": "Pre-Raphaelite"}, {"text": "and"}], [{"text": "Detail"}]]}]}
    assert headline_single_word_last_lines(widow) == ["Detail"]


def test_last_two_words_bind_across_an_inline_picture(engine, tmp_path: Path) -> None:
    pill = '<span style="display:inline-block;width:90px;height:40px;background:#7a2a20"></span>'
    html = _page(tmp_path, "rebus", "HankenGrotesk-Regular.ttf",
                 f"Stark White, Emerald Green, and Pre-Raphaelite {pill} Detail", 560, 60)
    dom = engine._capture_png(html, tmp_path / "rebus.png")
    lines = dom["headline_lines"]["nodes"][0]["lines"]
    assert len(lines[-1]) >= 2, [[w["text"] for w in ln] for ln in lines]


def test_designed_one_word_column_is_not_rebound(engine, tmp_path: Path) -> None:
    # Every word on its own line by design: binding the last pair would only overflow the column.
    html = _page(tmp_path, "stack", "HankenGrotesk-Regular.ttf", "Dutch Dewdrops Meet Tilted Tables", 300, 64)
    dom = engine._capture_png(html, tmp_path / "stack.png")
    lines = dom["headline_lines"]["nodes"][0]["lines"]
    assert all(len(ln) == 1 for ln in lines), [[w["text"] for w in ln] for ln in lines]


def _vertical_page(tmp_path: Path, name: str, inner: str, height_px: int, size_px: int) -> Path:
    """A spine headline as the vertical layouts set it: vertical-rl turned 180 degrees."""
    html = tmp_path / f"{name}.html"
    html.write_text(
        "<!doctype html><html><head><style>"
        f'@font-face {{ font-family: "DL_Probe"; src: url("{(_FONTS / "HankenGrotesk-Regular.ttf").as_uri()}"); '
        "font-weight: 100 900; font-style: normal; }"
        "html,body{margin:0;width:1080px;height:1350px;background:#ffffff}"
        f'h1{{position:absolute;left:80px;top:80px;max-height:{height_px}px;margin:0;font:400 {size_px}px "DL_Probe",sans-serif;'
        "line-height:0.9;writing-mode:vertical-rl;transform:rotate(180deg);color:#111111}" + HEADLINE_TYPESETTING_CSS +
        "</style></head><body>"
        f'<h1 data-role="headline">{inner}</h1>{_autofit_script()}</body></html>',
        encoding="utf-8",
    )
    return html


def test_vertical_headline_lines_are_columns_in_reading_order(engine, tmp_path: Path) -> None:
    # A vertical headline's lines are columns. Grouping its words by height scattered them
    # ("only / printed death / his ...") and failed covers on a widow that was not there.
    html = _vertical_page(tmp_path, "spine", "Goya's plates printed only after his death", 700, 90)
    dom = engine._capture_png(html, tmp_path / "spine.png")
    lines = [[w["text"] for w in ln] for ln in dom["headline_lines"]["nodes"][0]["lines"]]
    assert len(lines) >= 2, lines
    assert [w for ln in lines for w in ln] == "Goya's plates printed only after his death".split(), lines
    assert len(lines[-1]) >= 2, lines
