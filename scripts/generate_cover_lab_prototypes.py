#!/usr/bin/env python3
"""Generate Artfolio Cover Lab V1's 36-cover prototype showcase across all 9 families & 36 compositions.

Uses exclusively rights-verified public-domain artworks from Artfolio's SQLite archive and local pool.
Measures exact render times, runs 10-check deterministic Technical QA, builds master Contact Sheet,
Instagram 3:4 / 1:1 Profile Grid Simulation, and Mobile Legibility Audit Sheet.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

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
from src.cover_lab.sheets import (  # noqa: E402
    build_contact_sheet,
    build_instagram_grid_simulation,
    build_mobile_legibility_sheet,
)

# 36 curated briefs covering ALL 9 design families, ALL 36 compositions, diverse artists, periods,
# requested themes, AND multi-approach studies (e.g. Hammershøi & Vermeer & Monet shown in distinct families).
# Note: Hopper and Magritte are intentionally omitted because they have 0 verified public-domain works in archive.
CURATED_36: list[dict[str, Any]] = [
    # 1. Layered Typography (4)
    {
        "slug": "01_canaletto_water_mirror",
        "composition_id": "lt_dual_knockout_bridge",
        "palette_id": "bone_cobalt",
        "headline": "Water as a Mirror",
        "topic": "Reflections and architecture in Venice",
        "artwork_id": "nga_32589",
        "artist_fallback": "Canaletto",
    },
    {
        "slug": "02_vermeer_red_hat_depth",
        "composition_id": "lt_subject_depth_sandwich",
        "palette_id": "obsidian_matte",
        "headline": "Held in Scarlet Light",
        "topic": "The gaze in portraiture and Vermeer light",
        "artwork_id": "nga_60",
        "artist_fallback": "Vermeer",
    },
    {
        "slug": "03_klimt_color_seam",
        "composition_id": "lt_split_seam_bleed",
        "palette_id": "raw_ochre_ink",
        "headline": "Pattern Before Form",
        "topic": "Gustav Klimt geometry and chromatic surface",
        "artwork_id": "nga_56662",
        "artist_fallback": "Klimt",
    },
    {
        "slug": "04_munch_winter_glyph",
        "composition_id": "lt_glyph_aperture_mask",
        "palette_id": "gallery_chalk",
        "headline": "Nordic Winter Silence",
        "topic": "Edvard Munch landscape psychology",
        "artwork_id": "smk_DEP717",
        "artist_fallback": "Munch",
    },

    # 2. Cinematic Editorial (4)
    {
        "slug": "05_turner_fire_letterbox",
        "composition_id": "ce_widescreen_letterbox",
        "palette_id": "prussian_night",
        "headline": "The Night London Burned",
        "topic": "Turner sublime fire and water drama",
        "artwork_id": "cleveland_122351",
        "artist_fallback": "Turner",
    },
    {
        "slug": "06_cassatt_boating_daylight",
        "composition_id": "ce_daylight_poster",
        "palette_id": "cerulean_sky",
        "headline": "Summer Across Still Water",
        "topic": "Daylight cinema framing in Impressionist painting",
        "artwork_id": "nga_46569",
        "artist_fallback": "Cassatt",
    },
    {
        "slug": "07_caravaggio_shadow_stage",
        "composition_id": "ce_chiaroscuro_stage",
        "palette_id": "espresso_linen",
        "headline": "Where Darkness Cuts Light",
        "topic": "Caravaggio light and shadow theatricality",
        "artwork_id": "cleveland_148758",
        "artist_fallback": "Caravaggio",
    },
    {
        "slug": "08_hammershoi_sunlight_strip",
        "composition_id": "ce_vertical_credits_strip",
        "palette_id": "slate_blue_paper",
        "headline": "Rooms Built From Silence",
        "topic": "Vilhelm Hammershøi solitude and domestic stillness",
        "artwork_id": "smk_KMS3696",
        "artist_fallback": "Hammersh",
    },

    # 3. Color Block (4)
    {
        "slug": "09_monet_red_kerchief_vermilion",
        "composition_id": "cb_vermilion_aperture",
        "palette_id": "vermilion_chalk",
        "headline": "One Flash of Red",
        "topic": "Meaning of red in winter snow painting",
        "artwork_id": "cleveland_135382",
        "artist_fallback": "Monet",
    },
    {
        "slug": "10_botticelli_youth_curtain",
        "composition_id": "cb_horizon_curtain",
        "palette_id": "klein_cobalt",
        "headline": "The Unblinking Gaze",
        "topic": "Renaissance portraiture and psychological distance",
        "artwork_id": "nga_21",
        "artist_fallback": "Botticelli",
    },
    {
        "slug": "11_cezanne_mountain_swiss",
        "composition_id": "cb_swiss_duotone_blocks",
        "palette_id": "bone_cobalt",
        "headline": "Geometry Inside Nature",
        "topic": "Paul Cezanne structural color planes",
        "artwork_id": "cleveland_135185",
        "artist_fallback": "Cezanne",
    },
    {
        "slug": "12_vangogh_poplars_checker",
        "composition_id": "cb_checker_gallery_strip",
        "palette_id": "newsprint_ink",
        "headline": "Four Rhythms of Yellow",
        "topic": "Van Gogh brushwork and color meaning",
        "artwork_id": "cleveland_135310",
        "artist_fallback": "Gogh",
    },

    # 4. Quiet Editorial (4)
    {
        "slug": "13_hammershoi_solitude_monograph",
        "composition_id": "qe_monograph_plate",
        "palette_id": "cool_plaster",
        "headline": "Painting the Quiet Hour",
        "topic": "Painting silence in Nordic interiors",
        "artwork_id": "cleveland_87891",
        "artist_fallback": "Hammersh",
    },
    {
        "slug": "14_whistler_wharf_margin",
        "composition_id": "qe_asym_margin_essay",
        "palette_id": "cotton_oxblood",
        "headline": "Silver Mist and Distance",
        "topic": "Whistler tonalism and quiet solitude",
        "artwork_id": "nga_1238",
        "artist_fallback": "Whistler",
    },
    {
        "slug": "15_corot_meditating_card",
        "composition_id": "qe_framed_index_card",
        "palette_id": "parchment_umber",
        "headline": "Stillness Before Speech",
        "topic": "Solitude in nineteenth century portraiture",
        "artwork_id": "cleveland_126773",
        "artist_fallback": "Corot",
    },
    {
        "slug": "16_sargent_repose_folio",
        "composition_id": "qe_double_rule_folio",
        "palette_id": "blush_archival",
        "headline": "The Architecture of Silk",
        "topic": "Changing ideals of beauty in portraiture",
        "artwork_id": "nga_35080",
        "artist_fallback": "Sargent",
    },

    # 5. Fragment & Detail (4)
    {
        "slug": "17_rembrandt_gaze_slit",
        "composition_id": "fd_macro_gaze_slit",
        "palette_id": "obsidian_matte",
        "headline": "What Eyes Refuse to Say",
        "topic": "The gaze in Rembrandt portraits",
        "artwork_id": "cleveland_124089",
        "artist_fallback": "Rembrandt",
    },
    {
        "slug": "18_ingres_moitessier_collage",
        "composition_id": "fd_multi_scale_collage",
        "palette_id": "pine_forest",
        "headline": "Details of Constructed Beauty",
        "topic": "Ideals of beauty and porcelain stillness",
        "artwork_id": "nga_32696",
        "artist_fallback": "Ingres",
    },
    {
        "slug": "19_redon_flowers_strips",
        "composition_id": "fd_specimen_triptych_strips",
        "palette_id": "sage_stone",
        "headline": "Three Studies of Bloom",
        "topic": "Odilon Redon color symbolism and flowers",
        "artwork_id": "cleveland_115067",
        "artist_fallback": "Redon",
    },
    {
        "slug": "20_manet_morisot_macro",
        "composition_id": "fd_extreme_closeup_overlay",
        "palette_id": "crimson_velvet",
        "headline": "Inside One Black Glance",
        "topic": "Portrait gaze and psychological immediacy",
        "artwork_id": "cleveland_135336",
        "artist_fallback": "Manet",
    },

    # 6. Bold Statement (4)
    {
        "slug": "21_goya_portrait_brutalist",
        "composition_id": "bs_brutalist_stack",
        "palette_id": "cadmium_ochre",
        "headline": "Goya Never Flattered Power",
        "topic": "Francisco Goya psychological honesty and rebellion",
        "artwork_id": "cleveland_123490",
        "artist_fallback": "Goya",
    },
    {
        "slug": "22_munch_lady_signal_bar",
        "composition_id": "bs_censor_bar_portrait",
        "palette_id": "charcoal_chartreuse",
        "headline": "Why Portraits Look Back",
        "topic": "Edvard Munch uneasy gaze and modern anxiety",
        "artwork_id": "smk_KMS2096",
        "artist_fallback": "Munch",
    },
    {
        "slug": "23_hokusai_sea_diagonal",
        "composition_id": "bs_diagonal_poster_cut",
        "palette_id": "viridian_signal",
        "headline": "Motion Carved in Wood",
        "topic": "Hokusai graphic economy and wave rhythm",
        "artwork_id": "cleveland_152435",
        "artist_fallback": "Hokusai",
    },
    {
        "slug": "24_delacroix_cavalry_wall",
        "composition_id": "bs_typographic_wall_window",
        "palette_id": "tangerine_chalk",
        "headline": "Color as Revolt",
        "topic": "Romantic color passion and painterly force",
        "artwork_id": "cleveland_95259",
        "artist_fallback": "Delacroix",
    },

    # 7. Conceptual Editorial (4)
    {
        "slug": "25_monet_mist_color_diagram",
        "composition_id": "co_color_metaphor_diagram",
        "palette_id": "sulfur_slate",
        "headline": "The Secret Grammar of Pigment",
        "topic": "Meaning of color in nineteenth century painting",
        "artwork_id": "aic_16564",
        "artist_fallback": "Monet",
    },
    {
        "slug": "26_degas_gallery_arch",
        "composition_id": "co_silhouette_aperture",
        "palette_id": "terracotta_bone",
        "headline": "Looking Through Another Frame",
        "topic": "Degas framing and visual voyeurism",
        "artwork_id": "cleveland_135238",
        "artist_fallback": "Degas",
    },
    {
        "slug": "27_rembrandt_night_watch_split",
        "composition_id": "co_dual_contrast_metaphor",
        "palette_id": "silver_gelatin",
        "headline": "Half Shadow, Half Gold",
        "topic": "Light and shadow as emotional architecture",
        "artwork_id": "rijksmuseum_SK-C-5",
        "artist_fallback": "Rembrandt",
    },
    {
        "slug": "28_elgreco_symbolic_plate",
        "composition_id": "co_symbolic_collage_plate",
        "palette_id": "indigo_archival",
        "headline": "When Proportion Breaks Reality",
        "topic": "El Greco distortion and spiritual beauty",
        "artwork_id": "smk_KMSsp146",
        "artist_fallback": "El Greco",
    },

    # 8. Experimental Graphic Design (4)
    {
        "slug": "29_courbet_calm_sea_risograph",
        "composition_id": "ex_risograph_duotone",
        "palette_id": "bone_cobalt",
        "headline": "Horizon Pressed in Cobalt",
        "topic": "Courbet geological weight and sea solitude",
        "artwork_id": "met_436005",
        "artist_fallback": "Courbet",
    },
    {
        "slug": "30_goya_huntsman_halftone",
        "composition_id": "ex_halftone_optical_screen",
        "palette_id": "warm_umber_gold",
        "headline": "Beneath the Royal Mask",
        "topic": "Goya printmaking optics and satire",
        "artwork_id": "nga_93",
        "artist_fallback": "Goya",
    },
    {
        "slug": "31_degas_portrait_frosted",
        "composition_id": "ex_kinetic_echo_type",
        "palette_id": "plum_nocturne",
        "headline": "Memory Blurs the Edges",
        "topic": "Psychological solitude in Degas portraits",
        "artwork_id": "cleveland_135265",
        "artist_fallback": "Degas",
    },
    {
        "slug": "32_constable_clouds_ribbons",
        "composition_id": "ex_split_slice_displacement",
        "palette_id": "graphite_cobalt",
        "headline": "Weather Sliced in Five",
        "topic": "John Constable moving skies and light studies",
        "artwork_id": "cleveland_147017",
        "artist_fallback": "Constable",
    },

    # 9. Archival Spine & Specimen (4)
    {
        "slug": "33_millet_fields_spine",
        "composition_id": "as_criterion_vertical_spine",
        "palette_id": "pine_forest",
        "headline": "Twilight After Labor",
        "topic": "Millet quiet dignity and dusk light",
        "artwork_id": "cleveland_146752",
        "artist_fallback": "Millet",
    },
    {
        "slug": "34_hokusai_performers_dossier",
        "composition_id": "as_exhibition_pass_card",
        "palette_id": "gallery_chalk",
        "headline": "Stagecraft on Paper",
        "topic": "Japanese print exhibition archive study",
        "artwork_id": "mia_8581",
        "artist_fallback": "Hokusai",
    },
    {
        "slug": "35_vangogh_planes_contact_sheet",
        "composition_id": "as_contact_sheet_index",
        "palette_id": "obsidian_matte",
        "headline": "Four Brushstrokes of Autumn",
        "topic": "Van Gogh close looking contact sheet",
        "artwork_id": "cleveland_125249",
        "artist_fallback": "Gogh",
    },
    {
        "slug": "36_sorolla_light_arched_diptych",
        "composition_id": "as_arched_specimen_diptych",
        "palette_id": "moss_editorial",
        "headline": "Sunlight as Physical Weight",
        "topic": "Sorolla Mediterranean brightness and portrait warmth",
        "artwork_id": "mia_137809",
        "artist_fallback": "Sorolla",
    },
]


def resolve_verified_artwork(bridge: ArtworkLibraryBridge, spec: dict[str, Any], used_ids: set[str]) -> ArtworkRecord:
    aid = spec.get("artwork_id")
    if aid:
        rec = bridge.get_by_id(aid)
        if rec is not None and rec.rights_verified:
            try:
                bridge.ensure_local_image(rec, timeout=25.0)
                return rec
            except Exception as exc:
                print(f"  [warn] Primary {aid} download failed ({exc}), trying artist fallback...")

    cands = bridge.search(artist=spec.get("artist_fallback", ""), exclude_ids=used_ids, limit=8)
    for rec in cands:
        try:
            bridge.ensure_local_image(rec, timeout=25.0)
            return rec
        except Exception:
            continue

    # Last resort: verified pre-downloaded local pool
    local = bridge.search(query=spec.get("topic", ""), exclude_ids=used_ids, local_only=True, limit=8)
    if not local:
        local = bridge.search(query="", exclude_ids=used_ids, local_only=True, limit=8)
    for rec in local:
        bridge.ensure_local_image(rec)
        return rec
    raise RuntimeError(f"No verified artwork found for {spec['slug']}")


def main() -> int:
    paths = resolve_cover_lab_paths()
    ds = CoverDesignSystem.load(paths.design_system_path)
    bridge = ArtworkLibraryBridge(paths=paths)
    brain = CoverLabSecondBrain(paths=paths)
    director = CreativeDirector(ds)

    out_root = paths.lab_output_dir
    proto_dir = out_root / "prototypes"
    proto_dir.mkdir(parents=True, exist_ok=True)

    # Clear prior prototype PNGs/JSONs for clean deterministic 36-cover showcase
    for old in proto_dir.glob("*"):
        if old.is_file():
            old.unlink()

    used_artwork_ids: set[str] = set()
    recent_history: list[dict[str, Any]] = []
    manifest_items: list[dict[str, Any]] = []
    render_times_ms: list[int] = []
    t_all = time.perf_counter()

    with CoverRenderEngine(design_system=ds, paths=paths) as engine:
        for idx, spec in enumerate(CURATED_36, 1):
            art = resolve_verified_artwork(bridge, spec, used_artwork_ids)
            used_artwork_ids.add(art.canonical_id)
            trimmed, vis_profile = analyze_artwork(art.local_path)

            brief = director.direct(
                topic_title=spec["topic"],
                headline_override=spec["headline"],
                artwork=art,
                visual_profile=vis_profile,
                forced_composition_id=spec["composition_id"],
                forced_palette_id=spec.get("palette_id"),
                recent_covers=recent_history,
                variation_index=idx,
            )

            png_path = proto_dir / f"{spec['slug']}.png"
            result = engine.render(
                brief=brief,
                artwork=art,
                output_png=png_path,
                visual_profile=vis_profile,
                trimmed_image=trimmed,
                recent_covers=recent_history,
                save_html=False,
            )
            render_times_ms.append(result.render_ms)

            item = {
                "cover_id": f"proto-{idx:02d}",
                "slug": spec["slug"],
                "topic_title": spec["topic"],
                "headline": brief.headline,
                "family_id": brief.family_id,
                "composition_id": brief.composition_id,
                "palette_id": brief.palette_id,
                "typography_id": brief.typography_id,
                "texture_id": brief.texture_id,
                "crop_mode": brief.crop_mode,
                "headline_pattern": brief.headline_pattern,
                "artwork_id": art.canonical_id,
                "artist": art.artist,
                "artwork_title": art.title,
                "museum": art.museum,
                "rights_status": art.rights_status,
                "dhash": result.qa_report.rendered_dhash,
                "render_ms": result.render_ms,
                "repair_attempts": result.repair_attempts,
                "qa_passed": result.qa_report.technical_passed,
                "qa_report": result.qa_report.to_dict(),
                "dom_metrics": result.dom_metrics,
                "output_png": str(png_path),
                "brief": brief.to_dict(),
                "artwork": art.to_dict(),
            }
            png_path.with_suffix(".json").write_text(
                json.dumps(item, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            brain.record_generated_cover(item, autosave=False)
            recent_history.append(item)
            manifest_items.append(item)

            status_tag = "PASS" if result.qa_report.technical_passed else f"FAIL({result.qa_report.blocking_failures})"
            print(
                f"[{idx:02d}/36] {spec['slug']:34s} | {brief.family_id:20s} | "
                f"{brief.palette_id:18s} | {result.render_ms:4d}ms | {status_tag}"
            )

    brain.save()
    total_sec = round(time.perf_counter() - t_all, 2)

    # Build Contact Sheet, Instagram Profile Grid Simulation, and 9-Family Mobile Audit Sheet
    cs_items = [
        {
            "png_path": it["output_png"],
            "family_id": it["family_id"],
            "composition_id": it["composition_id"],
            "headline": it["headline"],
            "artist": it["artist"],
        }
        for it in manifest_items
    ]
    contact_sheet = build_contact_sheet(
        cs_items,
        out_root / "contact_sheet_all_covers.png",
        columns=6,
        paths=paths,
    )

    # Interleave families organically for realistic @artfolio.db 15-post Instagram profile grid
    grid_order_indices = [0, 8, 12, 16, 20, 32, 24, 28, 4, 1, 9, 13, 17, 21, 33]
    grid_paths = [Path(manifest_items[i]["output_png"]) for i in grid_order_indices if i < len(manifest_items)]
    ig_grid = build_instagram_grid_simulation(
        grid_paths,
        out_root / "instagram_grid_simulation.png",
        paths=paths,
    )

    # One representative from each of the 9 families for mobile feed + 1:1 thumbnail audit
    family_reps = [manifest_items[i] for i in (0, 4, 8, 12, 16, 20, 24, 28, 32)]
    mobile_sheet = build_mobile_legibility_sheet(
        [
            {
                "png_path": it["output_png"],
                "family_id": it["family_id"],
                "headline": it["headline"],
            }
            for it in family_reps
        ],
        out_root / "mobile_preview_samples.png",
        paths=paths,
    )

    passed_cnt = sum(1 for it in manifest_items if it["qa_passed"])
    report = {
        "total_prototypes": len(manifest_items),
        "technical_qa_passed": passed_cnt,
        "technical_qa_failed": len(manifest_items) - passed_cnt,
        "failed_slugs": [it["slug"] for it in manifest_items if not it["qa_passed"]],
        "total_wall_seconds": total_sec,
        "render_ms_min": min(render_times_ms),
        "render_ms_median": int(statistics.median(render_times_ms)),
        "render_ms_mean": int(round(statistics.mean(render_times_ms))),
        "render_ms_max": max(render_times_ms),
        "diversity": summarize_portfolio_diversity(manifest_items, ds),
        "excluded_copyright_artists_note": [
            "Edward Hopper (0 verified public-domain works in Artfolio SQLite archive; copyright protected)",
            "René Magritte (0 verified public-domain works in Artfolio SQLite archive; copyright protected)",
        ],
        "artifacts": {
            "prototypes_dir": str(proto_dir),
            "contact_sheet": str(contact_sheet),
            "instagram_grid_simulation": str(ig_grid),
            "mobile_preview_samples": str(mobile_sheet),
        },
        "items": [
            {
                "cover_id": it["cover_id"],
                "slug": it["slug"],
                "family_id": it["family_id"],
                "composition_id": it["composition_id"],
                "palette_id": it["palette_id"],
                "typography_id": it["typography_id"],
                "headline": it["headline"],
                "artist": it["artist"],
                "artwork_id": it["artwork_id"],
                "museum": it["museum"],
                "rights_status": it["rights_status"],
                "render_ms": it["render_ms"],
                "qa_passed": it["qa_passed"],
                "blocking_failures": it["qa_report"]["blocking_failures"],
                "apca_headline_lc": it["qa_report"]["technical_metrics"].get("apca_headline_lc"),
                "dom_overflow_px": it["qa_report"]["technical_metrics"].get("dom_max_overflow_px"),
            }
            for it in manifest_items
        ],
    }
    report_path = out_root / "benchmark_and_qa_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps({k: v for k, v in report.items() if k != "items"}, indent=2))
    return 0 if passed_cnt == len(manifest_items) else 1


if __name__ == "__main__":
    raise SystemExit(main())
