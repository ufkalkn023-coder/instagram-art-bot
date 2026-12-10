"""A cover whose font-family references an undefined CSS custom property must fail Technical QA.

`font-family: "DL_x", var(--font-display), serif` with `--font-display` defined nowhere is
invalid at computed-value time, so Chromium drops the whole declaration and the headline
inherits the browser default serif (Times). DOM boxes, APCA and pixel visibility all still
pass, so the probe has to read the stylesheet itself.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.cover_lab.artwork_analysis import analyze_artwork
from src.cover_lab.artwork_bridge import ArtworkLibraryBridge
from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.paths import resolve_cover_lab_paths
from src.cover_lab.quality import audit_cover_render
from src.cover_lab.renderer import CoverRenderEngine
from src.design_harvest.cover_lab_bridge import DesignLibraryEnrichment

# Not typography-locked, so the harvested display font reaches its headline.
_COMPOSITION = "co_color_metaphor_diagram"


@pytest.fixture(scope="module")
def cover_setup():
    ds = CoverDesignSystem.load()
    art = ArtworkLibraryBridge().search(query="", local_only=True, limit=1)[0]
    trimmed, prof = analyze_artwork(art.local_path)
    brief = CreativeDirector(ds).direct(
        topic_title="Quiet Rooms", artwork=art, visual_profile=prof, forced_composition_id=_COMPOSITION
    )
    font_file = resolve_cover_lab_paths().fonts_dir / "Archivo-Regular.ttf"
    assert font_file.is_file()
    enrichment = DesignLibraryEnrichment(
        font_asset={"local_file_path": str(font_file), "title": "ProbeFace", "record_id": "test"}
    )
    return ds, art, trimmed, prof, brief, enrichment


def test_probe_reports_undefined_font_vars(tmp_path: Path, cover_setup) -> None:
    ds = cover_setup[0]
    html = tmp_path / "probe.html"
    html.write_text(
        "<!doctype html><html><head><style>"
        ':root { --defined-face: "Georgia"; }'
        '.a { font-family: "DL_X", var(--font-display), serif !important; }'
        ".b { font-family: var(--defined-face), serif; }"
        ".c { font-family: var(--missing-with-fallback, sans-serif); }"
        "</style></head><body>"
        '<h1 class="a">Alpha</h1><h2 class="b">Beta</h2><h3 class="c">Gamma</h3>'
        '<p style="font-family: var(--inline-missing), serif">Delta</p>'
        "</body></html>",
        encoding="utf-8",
    )
    with CoverRenderEngine(ds) as engine:
        dom = engine._capture_png(html, tmp_path / "probe.png")
    probe = dom["font_probe"]
    assert probe["status"] == "measured"
    assert sorted(probe["unresolved_vars"]) == ["--font-display", "--inline-missing"]


def test_cover_with_undefined_font_var_fails_qa(tmp_path: Path, cover_setup) -> None:
    ds, art, trimmed, prof, brief, enrichment = cover_setup
    with CoverRenderEngine(ds) as engine:
        result = engine.render(
            brief=brief, artwork=art, output_png=tmp_path / "ok.png",
            visual_profile=prof, trimmed_image=trimmed, enrichment=enrichment,
        )
    dom = dict(result.dom_metrics)
    dom["font_probe"] = {"status": "measured", "unresolved_vars": ["--font-display"], "computed_families": []}
    qa = audit_cover_render(
        png_path=tmp_path / "ok.png", brief=brief, artwork=art, design_system=ds, dom_metrics=dom
    )
    assert qa.technical_checks["font_vars_resolved"] is False
    assert qa.technical_passed is False
    assert any(f.startswith("font_var_unresolved:") for f in qa.blocking_failures)


def test_design_library_font_renders_with_resolved_stack(tmp_path: Path, cover_setup) -> None:
    ds, art, trimmed, prof, brief, enrichment = cover_setup
    with CoverRenderEngine(ds) as engine:
        result = engine.render(
            brief=brief, artwork=art, output_png=tmp_path / "dl.png",
            visual_profile=prof, trimmed_image=trimmed, enrichment=enrichment,
        )
    probe = result.dom_metrics["font_probe"]
    assert probe["unresolved_vars"] == []
    assert result.qa_report.technical_checks["font_vars_resolved"] is True
    assert result.qa_report.technical_passed, result.qa_report.blocking_failures
    assert any(fam.strip('"').startswith('DL_ProbeFace') for fam in probe["computed_families"]), probe


def test_typography_locked_cover_keeps_own_font(tmp_path: Path, cover_setup) -> None:
    ds, art, trimmed, prof, _brief, enrichment = cover_setup
    brief = CreativeDirector(ds).direct(
        topic_title="Quiet Rooms", artwork=art, visual_profile=prof, forced_composition_id="bs_table_cover"
    )
    with CoverRenderEngine(ds) as engine:
        result = engine.render(
            brief=brief, artwork=art, output_png=tmp_path / "lock.png",
            visual_profile=prof, trimmed_image=trimmed, enrichment=enrichment,
        )
    probe = result.dom_metrics["font_probe"]
    assert probe["unresolved_vars"] == []
    assert not any("DL_ProbeFace" in fam for fam in probe["computed_families"])
