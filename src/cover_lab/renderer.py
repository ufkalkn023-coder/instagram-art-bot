"""Multi-layer Cover Render Engine (Pillow/NumPy pre-processing + Playwright Chromium PNG).

Features:
- Persistent headless Chromium browser pool (reduces per-cover render time to ~0.4-1.4s on M2).
- Safe Pillow image preparation: border trimming, 4-ROI fragment slicing, 3-strip slicing,
  gaze-slit extraction, foreground subject RGBA masking, and risograph/halftone/silver-gelatin/frosted transforms.
- Live Chromium DOM autofit and overflow/font-size telemetry returned for Technical QA.
- Bounded auto-repair (up to 2 attempts if DOM overflow or contrast fails).
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from src.cover_lab.artwork_analysis import (
    ArtworkVisualProfile,
    analyze_artwork,
    apply_print_effect,
    extract_subject_foreground_rgba,
)
from src.cover_lab.artwork_bridge import ArtworkRecord
from src.cover_lab.creative_director import CreativeBrief
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.layouts import PreparedAssets, render_cover_html
from src.cover_lab.paths import CoverLabPaths, resolve_cover_lab_paths
from src.cover_lab.quality import CoverQAReport, audit_cover_render

CHROME_CANDIDATES = (
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
)


@dataclass
class RenderResult:
    png_path: Path
    html_path: Path | None
    brief: CreativeBrief
    qa_report: CoverQAReport
    dom_metrics: dict[str, Any]
    render_ms: int
    repair_attempts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "png_path": str(self.png_path),
            "html_path": str(self.html_path) if self.html_path else None,
            "render_ms": self.render_ms,
            "repair_attempts": self.repair_attempts,
            "dom_metrics": dict(self.dom_metrics),
            "qa_report": self.qa_report.to_dict(),
            "brief": self.brief.to_dict(),
        }


def _crop_normalized(img: Image.Image, box: tuple[float, float, float, float]) -> Image.Image:
    w, h = img.size
    x0 = max(0, min(w - 2, int(round(box[0] * w))))
    y0 = max(0, min(h - 2, int(round(box[1] * h))))
    x1 = max(x0 + 2, min(w, int(round(box[2] * w))))
    y1 = max(y0 + 2, min(h, int(round(box[3] * h))))
    return img.crop((x0, y0, x1, y1))


def _save_jpeg(img: Image.Image, path: Path, max_edge: int = 1600) -> str:
    work = img.convert("RGB")
    if max(work.size) > max_edge:
        work = work.copy()
        work.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    work.save(path, format="JPEG", quality=92)
    return path.resolve().as_uri()


def _prepare_assets_for_brief(
    *,
    trimmed_img: Image.Image,
    visual_profile: ArtworkVisualProfile,
    brief: CreativeBrief,
    design_system: CoverDesignSystem,
    scratch_dir: Path,
) -> PreparedAssets:
    pal = design_system.palettes[brief.palette_id]
    comp = design_system.compositions[brief.composition_id]
    main_uri = _save_jpeg(trimmed_img, scratch_dir / "main.jpg", max_edge=1800)

    fg_uri: str | None = None
    fg_conf = visual_profile.subject_foreground_confidence
    if comp.layering_mode == "subject_depth_sandwich":
        # Work at 1200px max edge for fast crisp cutout
        work = trimmed_img.copy()
        work.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
        rgba, fg_conf = extract_subject_foreground_rgba(work)
        fg_path = scratch_dir / "foreground.png"
        rgba.save(fg_path, format="PNG")
        fg_uri = fg_path.resolve().as_uri()

    mono_uri: str | None = None
    if comp.layout_engine in ("bs_censor_bar_portrait", "co_dual_contrast_metaphor"):
        mono = apply_print_effect(trimmed_img, "archival_sepia_tint")
        mono_uri = _save_jpeg(mono, scratch_dir / "mono.jpg", max_edge=1600)

    effect_uri: str | None = None
    if comp.layout_engine == "ex_risograph_duotone":
        dark_hex = pal.ink if pal.luminance_mode == "light" else pal.ground
        light_hex = pal.ground if pal.luminance_mode == "light" else pal.knockout_ink
        riso = apply_print_effect(
            trimmed_img,
            "risograph_duotone",
            ink_dark_hex=dark_hex,
            ink_light_hex=light_hex,
            accent_hex=pal.accent,
        )
        effect_uri = _save_jpeg(riso, scratch_dir / "riso.jpg", max_edge=1500)
    elif comp.layout_engine == "ex_halftone_optical_screen":
        roi0 = _crop_normalized(trimmed_img, visual_profile.roi_boxes_norm[0])
        work = roi0.copy()
        work.thumbnail((1100, 1100), Image.Resampling.LANCZOS)
        half = apply_print_effect(work, "halftone_screen")
        effect_uri = _save_jpeg(half, scratch_dir / "halftone.jpg", max_edge=1100)

    frosted_uri: str | None = None
    if comp.layout_engine == "ex_kinetic_echo_type":
        work = trimmed_img.copy()
        work.thumbnail((900, 900), Image.Resampling.LANCZOS)
        frosted = apply_print_effect(work, "frosted_vignette")
        frosted_uri = _save_jpeg(frosted, scratch_dir / "frosted.jpg", max_edge=900)

    roi_uris: list[str] | None = None
    if comp.crop_mode in ("multi_roi_4", "multi_slit_4", "diptych_details_2", "macro_zoom_2x"):
        roi_uris = []
        for idx, box in enumerate(visual_profile.roi_boxes_norm[:4]):
            # Expand box slightly if artwork is lower-res to avoid blurry upscaling
            if visual_profile.max_safe_zoom < 1.5:
                cx = (box[0] + box[2]) / 2.0
                cy = (box[1] + box[3]) / 2.0
                half = 0.24
                box = (
                    max(0.0, cx - half),
                    max(0.0, cy - half),
                    min(1.0, cx + half),
                    min(1.0, cy + half),
                )
            crop = _crop_normalized(trimmed_img, box)
            roi_uris.append(_save_jpeg(crop, scratch_dir / f"roi_{idx}.jpg", max_edge=1200))

    strip_uris: list[str] | None = None
    if comp.crop_mode == "vertical_strips_3":
        strip_uris = []
        for idx, (x0, x1) in enumerate(((0.08, 0.36), (0.36, 0.64), (0.64, 0.92))):
            crop = _crop_normalized(trimmed_img, (x0, 0.08, x1, 0.92))
            strip_uris.append(_save_jpeg(crop, scratch_dir / f"strip_{idx}.jpg", max_edge=1100))

    gaze_slit_uri: str | None = None
    if comp.crop_mode == "macro_gaze_slit":
        gy = visual_profile.gaze_band_y
        if visual_profile.orientation == "portrait":
            # Lock onto upper portrait eye band (22%-34% from top) rather than collar/torso
            gy = max(0.22, min(0.32, gy))
        y0 = max(0.05, gy - 0.095)
        y1 = min(0.95, gy + 0.095)
        fx = visual_profile.focal_xy[0]
        x0 = max(0.04, fx - 0.36)
        x1 = min(0.96, fx + 0.36)
        slit = _crop_normalized(trimmed_img, (x0, y0, x1, y1))
        gaze_slit_uri = _save_jpeg(slit, scratch_dir / "gaze_slit.jpg", max_edge=1400)

    return PreparedAssets(
        main_uri=main_uri,
        foreground_uri=fg_uri,
        foreground_confidence=fg_conf,
        mono_uri=mono_uri,
        effect_uri=effect_uri,
        frosted_uri=frosted_uri,
        roi_uris=roi_uris,
        strip_uris=strip_uris,
        gaze_slit_uri=gaze_slit_uri,
    )


class CoverRenderEngine:
    """Thread-safe Playwright Chromium cover renderer with persistent browser reuse."""

    def __init__(
        self,
        design_system: CoverDesignSystem | None = None,
        paths: CoverLabPaths | None = None,
    ):
        self.paths = paths or resolve_cover_lab_paths()
        self.ds = design_system or CoverDesignSystem.load(self.paths.design_system_path)
        self._lock = threading.Lock()
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._owner_thread_id: int | None = None

    def _detect_chrome_executable(self) -> str | None:
        for cand in CHROME_CANDIDATES:
            if cand.is_file():
                return str(cand)
        return None

    def _ensure_page(self):
        # Playwright sync API is bound to the creating thread; handle worker threads cleanly.
        from playwright.sync_api import sync_playwright

        tid = threading.get_ident()
        if self._page is not None and self._owner_thread_id == tid:
            return self._page, False

        pw = sync_playwright().start()
        exe = self._detect_chrome_executable()
        launch_kwargs: dict[str, Any] = {"headless": True}
        if exe:
            launch_kwargs["executable_path"] = exe
        try:
            browser = pw.chromium.launch(**launch_kwargs)
        except Exception:
            # Fallback to Playwright's bundled Chromium if system Chrome fails
            browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1080, "height": 1350},
            device_scale_factor=1,
        )
        page = context.new_page()

        if self._page is None:
            self._pw = pw
            self._browser = browser
            self._context = context
            self._page = page
            self._owner_thread_id = tid
            return page, False
        return (pw, browser, page), True

    def close(self) -> None:
        with self._lock:
            for obj, method in (
                (self._context, "close"),
                (self._browser, "close"),
                (self._pw, "stop"),
            ):
                if obj is not None:
                    try:
                        getattr(obj, method)()
                    except Exception:
                        pass
            self._page = None
            self._context = None
            self._browser = None
            self._pw = None
            self._owner_thread_id = None

    def __enter__(self) -> "CoverRenderEngine":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def render(
        self,
        *,
        brief: CreativeBrief,
        artwork: ArtworkRecord,
        output_png: Path,
        visual_profile: ArtworkVisualProfile | None = None,
        trimmed_image: Image.Image | None = None,
        recent_covers: list[dict[str, Any]] | None = None,
        inner_slide_artwork_ids: set[str] | None = None,
        save_html: bool = False,
        max_repairs: int = 2,
        enrichment: Any = None,
    ) -> RenderResult:
        t0 = time.perf_counter()
        if artwork.local_path is None or not artwork.local_path.is_file():
            raise FileNotFoundError(f"Artwork {artwork.canonical_id} local file missing.")

        if trimmed_image is None or visual_profile is None:
            trimmed_image, visual_profile = analyze_artwork(artwork.local_path)

        output_png = Path(output_png)
        output_png.parent.mkdir(parents=True, exist_ok=True)
        saved_html_path = output_png.with_suffix(".html") if save_html else None

        scratch = Path(tempfile.mkdtemp(prefix="artfolio_cover_render_"))
        try:
            assets = _prepare_assets_for_brief(
                trimmed_img=trimmed_image,
                visual_profile=visual_profile,
                brief=brief,
                design_system=self.ds,
                scratch_dir=scratch,
            )

            comp = self.ds.compositions[brief.composition_id]
            palette = self.ds.palettes[brief.palette_id]
            typo = self.ds.typography_pairings[brief.typography_id]

            font_scales = [1.0, 0.86, 0.74]
            attempts = 0
            last_qa: CoverQAReport | None = None
            last_dom: dict[str, Any] = {}

            for attempt_idx in range(min(len(font_scales), max_repairs + 1)):
                attempts = attempt_idx
                html_doc = render_cover_html(
                    brief=brief,
                    comp=comp,
                    palette=palette,
                    typo=typo,
                    visual_profile=visual_profile,
                    assets=assets,
                    fonts_dir=self.paths.fonts_dir,
                    legacy_fonts_dir=self.paths.legacy_fonts_dir,
                    font_scale=font_scales[attempt_idx],
                )
                if enrichment is not None:
                    from src.design_harvest.cover_lab_bridge import (
                        apply_design_library_enrichment_to_html,
                    )

                    html_doc = apply_design_library_enrichment_to_html(
                        html_doc,
                        enrichment,
                        accent_hex=palette.accent,
                        ink_hex=palette.ink,
                        ground_hex=palette.ground,
                    )
                html_file = scratch / f"cover_attempt_{attempt_idx}.html"
                html_file.write_text(html_doc, encoding="utf-8")

                dom_metrics = self._capture_png(html_file, output_png)
                last_dom = dom_metrics

                qa = audit_cover_render(
                    png_path=output_png,
                    brief=brief,
                    artwork=artwork,
                    design_system=self.ds,
                    dom_metrics=dom_metrics,
                    recent_covers=recent_covers,
                    inner_slide_artwork_ids=inner_slide_artwork_ids,
                )
                last_qa = qa
                if saved_html_path is not None:
                    saved_html_path.write_text(html_doc, encoding="utf-8")

                # Stop early on pass or if failure is non-layout (e.g. rights)
                if qa.technical_passed or qa.technical_checks.get("zero_dom_overflow", True):
                    break

            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            assert last_qa is not None
            return RenderResult(
                png_path=output_png,
                html_path=saved_html_path,
                brief=brief,
                qa_report=last_qa,
                dom_metrics=last_dom,
                render_ms=elapsed_ms,
                repair_attempts=attempts,
            )
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _capture_png(self, html_file: Path, output_png: Path) -> dict[str, Any]:
        with self._lock:
            page_or_tuple, ephemeral = self._ensure_page()
            if ephemeral:
                pw, browser, page = page_or_tuple
            else:
                page = page_or_tuple
                pw = browser = None
            try:
                page.goto(html_file.resolve().as_uri(), wait_until="load")
                page.evaluate("() => document.fonts.ready")
                dom_metrics = page.evaluate(
                    "() => window.__coverLabFitAndMeasure ? window.__coverLabFitAndMeasure() : {}"
                )
                page.screenshot(path=str(output_png), type="png")
                return dict(dom_metrics or {})
            finally:
                if ephemeral:
                    try:
                        browser.close()
                    except Exception:
                        pass
                    try:
                        pw.stop()
                    except Exception:
                        pass
