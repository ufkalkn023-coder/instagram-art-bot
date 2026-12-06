"""End-to-end rendering and Technical QA tests using real Playwright Chromium and local museum art."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from src.cover_lab.artwork_analysis import analyze_artwork
from src.cover_lab.artwork_bridge import ArtworkLibraryBridge
from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.renderer import CoverRenderEngine


def test_real_render_across_five_distinct_families_passes_technical_qa(tmp_path: Path) -> None:
    ds = CoverDesignSystem.load()
    bridge = ArtworkLibraryBridge()
    local_works = bridge.search(query="", local_only=True, limit=3)
    assert local_works, "Expected pre-downloaded verified local artworks in Artfolio pool"
    art = local_works[0]
    trimmed, prof = analyze_artwork(art.local_path)
    director = CreativeDirector(ds)

    target_comps = (
        "lt_dual_knockout_bridge",
        "lt_subject_depth_sandwich",
        "co_color_metaphor_diagram",
        "ex_risograph_duotone",
        "as_criterion_vertical_spine",
    )

    with CoverRenderEngine(ds) as engine:
        for comp_id in target_comps:
            brief = director.direct(
                topic_title="Light as Architecture",
                headline_override="Light as a Frame",
                artwork=art,
                visual_profile=prof,
                forced_composition_id=comp_id,
            )
            out_png = tmp_path / f"{comp_id}.png"
            result = engine.render(
                brief=brief,
                artwork=art,
                output_png=out_png,
                visual_profile=prof,
                trimmed_image=trimmed,
            )
            assert out_png.is_file()
            with Image.open(out_png) as im:
                assert im.size == (1080, 1350)
                assert (im.format or "").upper() == "PNG"
            assert result.qa_report.technical_passed is True, (
                f"{comp_id} failed QA: {result.qa_report.blocking_failures}"
            )
            assert result.qa_report.aesthetic_review["human_review_status"] == "pending"
            assert result.qa_report.aesthetic_review["fabricated_score_policy"] == "strictly_prohibited"
            assert result.render_ms < 15_000
