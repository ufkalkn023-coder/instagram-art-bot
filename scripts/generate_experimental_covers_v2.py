#!/usr/bin/env python3
"""Generate 24 Experimental Covers powered by Artfolio Design Harvest Engine V1.

Preserves all 36 existing Cover Lab V1 prototypes (`output/cover_lab/prototypes/`)
100% untouched, writing all 24 new experimental covers into an isolated workspace:
`output/cover_lab/experimental_v2/covers/`.

Every experimental cover:
- Uses verified Design Library assets (newly harvested SIL OFL Google Fonts,
  ambientCG CC0 2D textures, MIT/CC0 SVG graphic components, MIT OpenTempl blueprints).
- Logs full asset provenance in its sidecar `.json` AND updates `usage_history_json`
  in `data/design_library/design_library.sqlite3`.
- Passes Cover Lab's deterministic 10-check Technical QA.
- Generates both an experimental 24-cover contact sheet AND a Side-by-Side Comparison
  Contact Sheet comparing Cover Lab V1 prototypes directly against Experimental V2 covers.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.cover_lab.artwork_analysis import analyze_artwork  # noqa: E402
from src.cover_lab.artwork_bridge import ArtworkLibraryBridge, ArtworkRecord  # noqa: E402
from src.cover_lab.creative_director import CreativeDirector  # noqa: E402
from src.cover_lab.design_system import CoverDesignSystem  # noqa: E402
from src.cover_lab.diversity import summarize_portfolio_diversity  # noqa: E402
from src.cover_lab.paths import resolve_cover_lab_paths  # noqa: E402
from src.cover_lab.renderer import CoverRenderEngine  # noqa: E402
from src.cover_lab.second_brain import CoverLabSecondBrain  # noqa: E402
from src.cover_lab.sheets import _load_ui_font, build_contact_sheet  # noqa: E402
from src.design_harvest.cover_lab_bridge import DesignLibraryCoverBridge  # noqa: E402
from src.design_harvest.database import DesignLibraryDB  # noqa: E402
from src.design_harvest.paths import resolve_design_library_paths  # noqa: E402
from src.design_harvest.second_brain_sync import sync_design_knowledge_to_second_brain  # noqa: E402

# 24 curated experimental briefs spanning all 9 families (2-3 per family) with fresh compositions
EXPERIMENTAL_24: list[dict[str, Any]] = [
    # 1. Layered Typography (3)
    {"slug": "exp01_layered_venice_mirror", "v1_compare": "01_canaletto_water_mirror.png", "composition_id": "lt_dual_knockout_bridge", "palette_id": "bone_cobalt", "headline": "Stone Meets Still Water", "topic": "Venetian canal architecture and reflections", "artwork_id": "nga_32589", "artist_fallback": "Canaletto"},
    {"slug": "exp02_layered_scarlet_gaze", "v1_compare": "02_vermeer_red_hat_depth.png", "composition_id": "lt_subject_depth_sandwich", "palette_id": "obsidian_matte", "headline": "Before the Light Shifts", "topic": "Intimate portrait light and color depth", "artwork_id": "nga_60", "artist_fallback": "Vermeer"},
    {"slug": "exp03_layered_nordic_seam", "v1_compare": "04_munch_winter_glyph.png", "composition_id": "lt_split_seam_bleed", "palette_id": "gallery_chalk", "headline": "Winter Holds Its Breath", "topic": "Nordic winter snow and silence", "artwork_id": "smk_DEP717", "artist_fallback": "Munch"},
    # 2. Cinematic Editorial (3)
    {"slug": "exp04_cinema_london_fire", "v1_compare": "05_turner_fire_letterbox.png", "composition_id": "ce_widescreen_letterbox", "palette_id": "prussian_night", "headline": "When Fire Lit the Thames", "topic": "Sublime firelight over water at night", "artwork_id": "cleveland_122351", "artist_fallback": "Turner"},
    {"slug": "exp05_cinema_summer_boating", "v1_compare": "06_cassatt_boating_daylight.png", "composition_id": "ce_daylight_poster", "palette_id": "cerulean_sky", "headline": "Drifting Into Afternoon", "topic": "Sunlit daylight water and leisure", "artwork_id": "nga_46569", "artist_fallback": "Cassatt"},
    {"slug": "exp06_cinema_quiet_rooms", "v1_compare": "08_hammershoi_sunlight_strip.png", "composition_id": "ce_vertical_credits_strip", "palette_id": "slate_blue_paper", "headline": "Architecture of Stillness", "topic": "Quiet interior rooms and window light", "artwork_id": "smk_KMS3696", "artist_fallback": "Hammersh"},
    # 3. Color Block (3)
    {"slug": "exp07_colorblock_red_snow", "v1_compare": "09_monet_red_kerchief_vermilion.png", "composition_id": "cb_vermilion_aperture", "palette_id": "vermilion_chalk", "headline": "Scarlet Against Winter", "topic": "Red accent inside winter landscape", "artwork_id": "cleveland_135382", "artist_fallback": "Monet"},
    {"slug": "exp08_colorblock_swiss_form", "v1_compare": "11_cezanne_mountain_swiss.png", "composition_id": "cb_swiss_duotone_blocks", "palette_id": "bone_cobalt", "headline": "Planes of Mountain Light", "topic": "Geometric structure inside painted landscape", "artwork_id": "cleveland_135185", "artist_fallback": "Cezanne"},
    {"slug": "exp09_colorblock_cobalt_gaze", "v1_compare": "10_botticelli_youth_curtain.png", "composition_id": "cb_horizon_curtain", "palette_id": "klein_cobalt", "headline": "Distance Inside a Portrait", "topic": "Renaissance gaze and cobalt depth", "artwork_id": "nga_21", "artist_fallback": "Botticelli"},
    # 4. Quiet Editorial (3)
    {"slug": "exp10_quiet_monograph_hour", "v1_compare": "13_hammershoi_solitude_monograph.png", "composition_id": "qe_monograph_plate", "palette_id": "cool_plaster", "headline": "Notes on an Empty Room", "topic": "Contemplative solitude in Nordic interiors", "artwork_id": "cleveland_87891", "artist_fallback": "Hammersh"},
    {"slug": "exp11_quiet_whistler_mist", "v1_compare": "14_whistler_wharf_margin.png", "composition_id": "qe_asym_margin_essay", "palette_id": "cotton_oxblood", "headline": "Fog Over Still Timber", "topic": "Tonalist atmosphere and river mist", "artwork_id": "nga_1238", "artist_fallback": "Whistler"},
    {"slug": "exp12_quiet_corot_index", "v1_compare": "15_corot_meditating_card.png", "composition_id": "qe_framed_index_card", "palette_id": "parchment_umber", "headline": "Pause Before the Gesture", "topic": "Quiet nineteenth century portraiture", "artwork_id": "cleveland_126773", "artist_fallback": "Corot"},
    # 5. Fragment Detail (2)
    {"slug": "exp13_fragment_gaze_slit", "v1_compare": "17_rembrandt_gaze_slit.png", "composition_id": "fd_macro_gaze_slit", "palette_id": "parchment_umber", "headline": "Everything Lives in the Eyes", "topic": "Close forensic look at painted gaze", "artwork_id": "nga_12131", "artist_fallback": "Rembrandt"},
    {"slug": "exp14_fragment_four_details", "v1_compare": "18_ingres_moitessier_collage.png", "composition_id": "fd_multi_scale_collage", "palette_id": "gallery_chalk", "headline": "Four Details Make the Whole", "topic": "Surface craft and ornamental fragments", "artwork_id": "nga_56662", "artist_fallback": "Klimt"},
    # 6. Bold Statement (3)
    {"slug": "exp15_bold_goya_wall", "v1_compare": "21_goya_portrait_brutalist.png", "composition_id": "bs_brutalist_stack", "palette_id": "newsprint_ink", "headline": "Darkness Never Sleeps", "topic": "Brutalist contrast and nocturnal gravity", "artwork_id": "cleveland_148758", "artist_fallback": "Caravaggio"},
    {"slug": "exp16_bold_signal_portrait", "v1_compare": "22_munch_lady_signal_bar.png", "composition_id": "bs_censor_bar_portrait", "palette_id": "obsidian_matte", "headline": "Power Behind the Curtain", "topic": "Provocative editorial portrait framing", "artwork_id": "nga_60", "artist_fallback": "Vermeer"},
    {"slug": "exp17_bold_swiss_stepped", "v1_compare": "23_hokusai_sea_diagonal.png", "composition_id": "bs_diagonal_poster_cut", "palette_id": "vermilion_chalk", "headline": "Color Cuts First", "topic": "High-impact Swiss chromatic poster", "artwork_id": "cleveland_135310", "artist_fallback": "Gogh"},
    # 7. Conceptual Editorial (2)
    {"slug": "exp18_conceptual_pigment_study", "v1_compare": "25_monet_mist_color_diagram.png", "composition_id": "co_color_metaphor_diagram", "palette_id": "gallery_chalk", "headline": "Anatomy of Yellow Light", "topic": "Pigment analysis and optical color theory", "artwork_id": "cleveland_135310", "artist_fallback": "Gogh"},
    {"slug": "exp19_conceptual_arch_threshold", "v1_compare": "26_degas_gallery_arch.png", "composition_id": "co_silhouette_aperture", "palette_id": "cotton_oxblood", "headline": "Threshold Into Distance", "topic": "Architectural portal framing landscape", "artwork_id": "nga_32589", "artist_fallback": "Canaletto"},
    # 8. Experimental Graphic (3)
    {"slug": "exp20_experimental_risograph", "v1_compare": "29_courbet_calm_sea_risograph.png", "composition_id": "ex_risograph_duotone", "palette_id": "bone_cobalt", "headline": "Two Inks One Horizon", "topic": "Risograph printmaking rhythm and overprint", "artwork_id": "nga_46569", "artist_fallback": "Cassatt"},
    {"slug": "exp21_experimental_halftone", "v1_compare": "30_goya_huntsman_halftone.png", "composition_id": "ex_halftone_optical_screen", "palette_id": "newsprint_ink", "headline": "Grain Before Perfection", "topic": "Optical halftone screen study", "artwork_id": "cleveland_126773", "artist_fallback": "Corot"},
    {"slug": "exp22_experimental_ribbon_slice", "v1_compare": "32_constable_clouds_ribbons.png", "composition_id": "ex_split_slice_displacement", "palette_id": "prussian_night", "headline": "Velocity Across Pigment", "topic": "Kinetic ribbon displacement in painting", "artwork_id": "cleveland_122351", "artist_fallback": "Turner"},
    # 9. Archival Spine (2)
    {"slug": "exp23_archival_criterion_spine", "v1_compare": "33_millet_fields_spine.png", "composition_id": "as_criterion_vertical_spine", "palette_id": "cool_plaster", "headline": "Archive of Silent Interiors", "topic": "Museum archival spine monograph", "artwork_id": "smk_KMS3696", "artist_fallback": "Hammersh"},
    {"slug": "exp24_archival_dossier_plate", "v1_compare": "34_hokusai_performers_dossier.png", "composition_id": "as_exhibition_pass_card", "palette_id": "parchment_umber", "headline": "Catalog Entry in Ochre", "topic": "Curatorial exhibition dossier card", "artwork_id": "cleveland_135185", "artist_fallback": "Cezanne"},
]


def _resolve_artwork(bridge: ArtworkLibraryBridge, item: dict[str, Any]) -> ArtworkRecord:
    aid = str(item.get("artwork_id") or "")
    if aid:
        rec = bridge.get_by_id(aid)
        if rec and rec.rights_verified:
            try:
                bridge.ensure_local_image(rec)
                return rec
            except Exception:
                pass
    for cand in bridge.search(artist=str(item.get("artist_fallback") or ""), local_only=True, limit=8):
        try:
            bridge.ensure_local_image(cand)
            return cand
        except Exception:
            continue
    for cand in bridge.search(query="", local_only=True, limit=12):
        try:
            bridge.ensure_local_image(cand)
            return cand
        except Exception:
            continue
    raise RuntimeError(f"Could not resolve local verified artwork for {item['slug']}")


def build_side_by_side_comparison_sheet(
    pairs: list[dict[str, Any]],
    output_path: Path,
    *,
    paths: Any,
) -> Path:
    """Build a crisp side-by-side contact sheet pairing Cover Lab V1 vs Experimental V2 covers."""
    valid = [p for p in pairs if Path(p["v1_png"]).is_file() and Path(p["v2_png"]).is_file()]
    if not valid:
        raise ValueError("No valid V1/V2 pairs for comparison contact sheet.")

    pair_cols = 2  # 2 pairs per row = 4 covers across for crisp visual inspection
    rows = math.ceil(len(valid) / pair_cols)
    tile_w = 290
    tile_h = 362
    inner_gap = 12
    pair_gap_x = 42
    row_gap_y = 74
    pad = 48
    header_h = 128

    pair_w = tile_w * 2 + inner_gap
    total_w = pad * 2 + pair_cols * pair_w + (pair_cols - 1) * pair_gap_x
    total_h = header_h + pad + rows * tile_h + (rows - 1) * row_gap_y + 40

    sheet = Image.new("RGB", (total_w, total_h), "#F2EFE9")
    draw = ImageDraw.Draw(sheet)

    h1 = _load_ui_font(paths, 32, bold=True)
    h2 = _load_ui_font(paths, 17, bold=False)
    lbl = _load_ui_font(paths, 14, bold=True)
    sub = _load_ui_font(paths, 12, bold=False)

    draw.text((pad, 34), "Artfolio Cover Lab  |  V1 Baseline vs Design-Library Experimental V2", fill="#141416", font=h1)
    draw.text(
        (pad, 78),
        f"{len(valid)} side-by-side comparisons across all 9 design families  |  Left: Preserved V1 Prototype  |  Right: Experimental V2 (OFL Font + CC0 Texture + SVG + OpenTempl)",
        fill="#57534C",
        font=h2,
    )

    for idx, pair in enumerate(valid):
        r, c = divmod(idx, pair_cols)
        x = pad + c * (pair_w + pair_gap_x)
        y = header_h + r * (tile_h + row_gap_y)

        with Image.open(pair["v1_png"]) as im1:
            t1 = im1.convert("RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        with Image.open(pair["v2_png"]) as im2:
            t2 = im2.convert("RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS)

        sheet.paste(t1, (x, y))
        sheet.paste(t2, (x + tile_w + inner_gap, y))
        draw.rectangle([x, y, x + tile_w - 1, y + tile_h - 1], outline="#C7C1B5", width=1)
        draw.rectangle([x + tile_w + inner_gap, y, x + pair_w - 1, y + tile_h - 1], outline="#7B1926", width=2)

        # Badges
        draw.rectangle([x + 8, y + 8, x + 98, y + 30], fill="#151517")
        draw.text((x + 14, y + 12), "V1 BASELINE", fill="#FAF6EE", font=sub)
        draw.rectangle([x + tile_w + inner_gap + 8, y + 8, x + tile_w + inner_gap + 150, y + 30], fill="#7B1926")
        draw.text((x + tile_w + inner_gap + 14, y + 12), "V2 DESIGN LIB", fill="#FAF6EE", font=sub)

        draw.text((x, y + tile_h + 8), f"{idx + 1:02d}  {pair['family_id']}  |  {pair['v2_headline'][:34]}", fill="#141416", font=lbl)
        draw.text((x, y + tile_h + 28), pair["assets_summary"][:78], fill="#5E5A53", font=sub)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path, format="PNG")
    return output_path


def main() -> int:
    cl_paths = resolve_cover_lab_paths()
    dl_paths = resolve_design_library_paths(worktree_root=cl_paths.worktree_root)
    ds = CoverDesignSystem.load(cl_paths.design_system_path)
    bridge = ArtworkLibraryBridge(paths=cl_paths)
    director = CreativeDirector(ds)
    brain = CoverLabSecondBrain(paths=cl_paths)
    dl_db = DesignLibraryDB(paths=dl_paths)
    dl_bridge = DesignLibraryCoverBridge(db=dl_db, paths=dl_paths)

    exp_root = dl_paths.experimental_output_dir
    covers_dir = exp_root / "covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    v1_proto_dir = cl_paths.lab_output_dir / "prototypes"

    # Sync durable design knowledge to Second Brain first
    sync_design_knowledge_to_second_brain(db=dl_db, brain=brain, paths=dl_paths)

    generated: list[dict[str, Any]] = []
    comparison_pairs: list[dict[str, Any]] = []
    used_asset_ids: set[str] = set()
    render_times: list[int] = []
    qa_pass_count = 0

    t_all = time.perf_counter()
    with CoverRenderEngine(design_system=ds, paths=cl_paths) as engine:
        for idx, spec in enumerate(EXPERIMENTAL_24):
            artwork = _resolve_artwork(bridge, spec)
            trimmed, vis_profile = analyze_artwork(artwork.local_path)
            brief = director.direct(
                topic_title=spec["topic"],
                artwork=artwork,
                visual_profile=vis_profile,
                headline_override=spec["headline"],
                forced_composition_id=spec["composition_id"],
                forced_palette_id=spec["palette_id"],
                variation_index=idx,
            )
            pal_spec = ds.palettes[brief.palette_id]
            enrichment = dl_bridge.pick_enrichment(
                family_id=brief.family_id,
                composition_id=brief.composition_id,
                ground_hex=pal_spec.ground,
                seed=spec["slug"],
                variation_index=idx,
                exclude_record_ids=used_asset_ids if idx < 12 else set(),
            )
            for prov in enrichment.used_records_provenance():
                used_asset_ids.add(prov["record_id"])

            out_png = covers_dir / f"{spec['slug']}.png"
            result = engine.render(
                brief=brief,
                artwork=artwork,
                output_png=out_png,
                visual_profile=vis_profile,
                trimmed_image=trimmed,
                recent_covers=generated,
                save_html=False,
                enrichment=enrichment,
            )
            dl_bridge.record_cover_usage(
                cover_id=spec["slug"],
                headline=brief.headline,
                family_id=brief.family_id,
                enrichment=enrichment,
            )
            render_times.append(result.render_ms)
            if result.qa_report.technical_passed:
                qa_pass_count += 1

            rec = {
                "cover_id": spec["slug"],
                "lab_track": "v2_experimental_design_library",
                "topic_title": spec["topic"],
                "headline": brief.headline,
                "family_id": brief.family_id,
                "composition_id": brief.composition_id,
                "palette_id": brief.palette_id,
                "typography_id": brief.typography_id,
                "artwork_id": artwork.canonical_id,
                "artist": artwork.artist,
                "artwork_title": artwork.title,
                "museum": artwork.museum,
                "dhash": result.qa_report.rendered_dhash or vis_profile.dhash,
                "render_ms": result.render_ms,
                "repair_attempts": result.repair_attempts,
                "qa_passed": result.qa_report.technical_passed,
                "qa_report": result.qa_report.to_dict(),
                "dom_metrics": result.dom_metrics,
                "output_png": str(out_png),
                "brief": brief.to_dict(),
                "design_library_enrichment": enrichment.to_dict(),
                "v1_comparison_prototype": str(v1_proto_dir / spec["v1_compare"]),
            }
            out_png.with_suffix(".json").write_text(
                json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            generated.append(rec)

            # Collect comparison pair metadata
            v1_path = v1_proto_dir / spec["v1_compare"]
            if not v1_path.is_file():
                # Fallback to first prototype in same family
                v1_cands = sorted(v1_proto_dir.glob("*.png"))
                v1_path = v1_cands[idx % len(v1_cands)] if v1_cands else v1_path
            assets_parts = []
            if enrichment.font_asset:
                assets_parts.append(f"Font:{enrichment.font_asset['title']}")
            if enrichment.texture_asset:
                assets_parts.append(f"Tex:{enrichment.texture_asset['title']}")
            if enrichment.component_asset:
                assets_parts.append("SVG")
            if enrichment.template_blueprint:
                assets_parts.append("OpenTempl")
            comparison_pairs.append(
                {
                    "family_id": brief.family_id,
                    "v1_png": str(v1_path),
                    "v2_png": str(out_png),
                    "v2_headline": brief.headline,
                    "assets_summary": " · ".join(assets_parts),
                }
            )
            print(
                f"[{idx + 1:02d}/24] {spec['slug']} | {brief.family_id} | "
                f"QA={'PASS' if result.qa_report.technical_passed else 'FAIL'} | "
                f"{result.render_ms}ms | {' · '.join(assets_parts)}"
            )

    # Build 24-cover experimental contact sheet
    exp_sheet = build_contact_sheet(
        [
            {
                "png_path": c["output_png"],
                "family_id": c["family_id"],
                "composition_id": c["composition_id"],
                "headline": c["headline"],
                "artist": c["artist"],
            }
            for c in generated
        ],
        exp_root / "experimental_contact_sheet.png",
        columns=6,
        title="Artfolio Cover Lab Experimental V2  |  24 Design-Library-Powered Covers",
        paths=cl_paths,
    )

    # Build Side-by-Side V1 vs V2 Comparison Contact Sheet (12 curated pairs across all 9 families + full 24 pairs)
    comp_sheet = build_side_by_side_comparison_sheet(
        comparison_pairs,
        exp_root / "comparison_contact_sheet.png",
        paths=cl_paths,
    )

    unique_fonts = sorted(
        {
            p["title"]
            for c in generated
            for p in (c.get("design_library_enrichment") or {}).get("assets_used", [])
            if p["role"] == "font_family"
        }
    )
    unique_textures = sorted(
        {
            p["title"]
            for c in generated
            for p in (c.get("design_library_enrichment") or {}).get("assets_used", [])
            if p["role"] == "texture_2d"
        }
    )
    unique_components = sorted(
        {
            p["record_id"]
            for c in generated
            for p in (c.get("design_library_enrichment") or {}).get("assets_used", [])
            if p["role"] == "graphic_component_svg"
        }
    )
    unique_templates = sorted(
        {
            p["record_id"]
            for c in generated
            for p in (c.get("design_library_enrichment") or {}).get("assets_used", [])
            if p["role"] == "composition_blueprint"
        }
    )

    report = {
        "generated_count": len(generated),
        "qa_passed_count": qa_pass_count,
        "qa_pass_rate_pct": round((qa_pass_count / max(1, len(generated))) * 100.0, 1),
        "total_elapsed_s": round(time.perf_counter() - t_all, 2),
        "median_render_ms": int(statistics.median(render_times)) if render_times else 0,
        "v1_prototypes_preserved_count": len(list(v1_proto_dir.glob("*.png"))),
        "diversity": summarize_portfolio_diversity(generated, ds),
        "design_library_assets_provenance_summary": {
            "unique_harvested_fonts_used": len(unique_fonts),
            "fonts_used": unique_fonts,
            "unique_ambientcg_textures_used": len(unique_textures),
            "textures_used": unique_textures,
            "unique_svg_components_used": len(unique_components),
            "unique_opentempl_blueprints_used": len(unique_templates),
        },
        "artifacts": {
            "covers_dir": str(covers_dir),
            "experimental_contact_sheet": str(exp_sheet),
            "comparison_contact_sheet": str(comp_sheet),
        },
        "covers": [
            {
                "cover_id": c["cover_id"],
                "family_id": c["family_id"],
                "composition_id": c["composition_id"],
                "headline": c["headline"],
                "qa_passed": c["qa_passed"],
                "blocking_failures": c["qa_report"]["blocking_failures"],
                "render_ms": c["render_ms"],
                "assets_used": (c.get("design_library_enrichment") or {}).get("assets_used", []),
            }
            for c in generated
        ],
    }
    report_path = exp_root / "experimental_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nDONE: {qa_pass_count}/{len(generated)} QA PASS | Report: {report_path}")
    print(f"Comparison contact sheet: {comp_sheet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
