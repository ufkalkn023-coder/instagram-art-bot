"""Multi-layer Cover Render Engine (Pillow/NumPy pre-processing + Playwright Chromium PNG).

Features:
- Persistent headless Chromium browser pool (reduces per-cover render time to ~0.4-1.4s on M2).
- Safe Pillow image preparation: border trimming, 4-ROI fragment slicing, 3-strip slicing,
  gaze-slit extraction, foreground subject RGBA masking, and risograph/halftone/silver-gelatin/frosted transforms.
- Live Chromium DOM autofit and overflow/font-size telemetry returned for Technical QA.
- Bounded auto-repair (up to 2 attempts if DOM overflow or contrast fails).
- Pixel-truth headline visibility probe for layered pages (``data-occluder`` layers) with
  in-family occlusion repair: shift the type block, carve the cutout away from content words,
  then try the family's next composition before reporting a failing QA.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, replace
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
from src.cover_lab.face_guard import probe_page as probe_faces
from src.cover_lab.headline_visibility import (
    evaluate_headline_visibility,
    plan_headline_shift,
    score_brand_marks,
    score_word_visibility,
    subject_alpha_on_canvas,
)
from src.cover_lab.layouts_editorial import detail_box
from src.cover_lab.layouts import PreparedAssets, render_cover_html
from src.cover_lab.paths import CoverLabPaths, resolve_cover_lab_paths
from src.cover_lab.quality import CoverQAReport, audit_cover_render
from src.design_harvest.headline_fonts import locked_typography_keeps_headline
from src.phone_legibility import check_cover_page

VISIBILITY_CHECK = "headline_words_visible"
WIDOW_CHECK = "headline_last_line_ok"
FACE_CHECK = "text_clear_of_faces"
PHONE_CHECK = "phone_legible"
CARVE_CONFIG = {"pad": 12, "feather": 7}
CANVAS_SIZE = (1080, 1350)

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

    # Parametric compositions opt into derived assets through ``params.assets`` instead of
    # being special-cased by engine id here: "foreground", "mono", "roi", "strips".
    wanted = set((comp.params or {}).get("assets") or ())

    fg_uri: str | None = None
    fg_conf = visual_profile.subject_foreground_confidence
    if comp.layering_mode == "subject_depth_sandwich" or "foreground" in wanted:
        # Work at 1200px max edge for fast crisp cutout
        work = trimmed_img.copy()
        work.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
        rgba, fg_conf = extract_subject_foreground_rgba(work)
        fg_path = scratch_dir / "foreground.png"
        rgba.save(fg_path, format="PNG")
        fg_uri = fg_path.resolve().as_uri()

    mono_uri: str | None = None
    if comp.layout_engine in ("bs_censor_bar_portrait", "co_dual_contrast_metaphor") or "mono" in wanted:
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
    if comp.crop_mode in ("multi_roi_4", "multi_slit_4", "diptych_details_2", "macro_zoom_2x", "whole_plus_detail") or "roi" in wanted:
        roi_uris = []
        for idx in range(len(visual_profile.roi_boxes_norm[:4])):
            # Expands the box on lower-res works to avoid blurry upscaling; shared with the
            # layouts that mark the detail on the whole work so the mark matches the crop.
            box = detail_box(visual_profile, idx)
            crop = _crop_normalized(trimmed_img, box)
            roi_uris.append(_save_jpeg(crop, scratch_dir / f"roi_{idx}.jpg", max_edge=1200))

    strip_uris: list[str] | None = None
    if comp.crop_mode == "vertical_strips_3" or "strips" in wanted:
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


_BRAND_PROBE_CSS = """
html.qa-hide-brand [data-role="brand"], html.qa-hide-brand [data-role="brand"] * { visibility: hidden !important; }
html.qa-brand-ref, html.qa-brand-ref body { background: #ffffff !important; background-image: none !important; }
html.qa-brand-ref body * { visibility: hidden !important; }
html.qa-brand-ref [data-role="brand"], html.qa-brand-ref [data-role="brand"] * {
  visibility: visible !important; color: #000000 !important; -webkit-text-fill-color: #000000 !important;
  -webkit-text-stroke: 0 !important; text-shadow: none !important; background: transparent !important;
  mix-blend-mode: normal !important; filter: none !important; opacity: 1 !important;
}
html.qa-brand-ref.qa-hide-brand [data-role="brand"], html.qa-brand-ref.qa-hide-brand [data-role="brand"] * {
  visibility: hidden !important;
}
"""

_BRAND_STATE_JS = """
(classes) => {
  const root = document.documentElement;
  root.classList.remove('qa-hide-brand', 'qa-brand-ref');
  for (const c of classes) root.classList.add(c);
  return document.body.getBoundingClientRect().width;
}
"""

_BRAND_MARKS_JS = """
() => Array.from(document.querySelectorAll('[data-role="brand"]')).map((el) => {
  const cs = getComputedStyle(el);
  const range = document.createRange();
  range.selectNodeContents(el);
  const r = range.getBoundingClientRect();
  return { text: (el.textContent || '').trim(), x: r.left, y: r.top, w: r.width, h: r.height,
           shown: cs.visibility !== 'hidden' && cs.display !== 'none' && parseFloat(cs.opacity) > 0 };
}).filter((m) => m.text && m.w > 0 && m.h > 0 && m.shown)
"""

_FONT_VAR_PROBE_JS = r"""
() => {
  const rules = [];
  const walk = (list) => {
    for (const r of list) {
      if (r instanceof CSSStyleRule) rules.push(r);
      else if (r.cssRules) walk(r.cssRules);
    }
  };
  for (const sheet of document.styleSheets) { try { walk(sheet.cssRules); } catch (e) {} }
  const varRe = /var\(\s*(--[\w-]+)\s*(,)?/g;
  const fontDecls = (style) => [style.getPropertyValue('font-family'), style.getPropertyValue('font')]
    .filter((v) => v && v.includes('var('));
  const targets = [];
  for (const r of rules) {
    const decls = fontDecls(r.style);
    if (!decls.length) continue;
    let els = [];
    try { els = Array.from(document.querySelectorAll(r.selectorText)); } catch (e) {}
    for (const el of els) targets.push([el, decls]);
  }
  for (const el of document.querySelectorAll('[style]')) {
    const decls = fontDecls(el.style);
    if (decls.length) targets.push([el, decls]);
  }
  const unresolved = new Set();
  for (const [el, decls] of targets) {
    const cs = getComputedStyle(el);
    for (const d of decls) {
      for (const m of d.matchAll(varRe)) {
        if (!m[2] && !cs.getPropertyValue(m[1]).trim()) unresolved.add(m[1]);
      }
    }
  }
  const families = new Set();
  const hlSel = '[data-role="headline"], [data-sync-mirror], .hl-front, .hl-back, .knockout-front, .knockout-back';
  for (const el of document.querySelectorAll(hlSel)) families.add(getComputedStyle(el).fontFamily);
  const italicAccents = [];
  for (const el of document.querySelectorAll('[data-role="headline"] em, .hl-italic, .conn-italic, .front-title')) {
    const cs = getComputedStyle(el);
    if (!(el.textContent || '').trim()) continue;
    italicAccents.push({ text: el.textContent.trim().slice(0, 40), family: cs.fontFamily, style: cs.fontStyle });
  }
  return {
    status: 'measured',
    italic_accents: italicAccents,
    checked_declarations: targets.length,
    unresolved_vars: Array.from(unresolved).sort(),
    computed_families: Array.from(families),
  };
}
"""


def _inject_before_body_end(html_doc: str, snippet: str) -> str:
    idx = html_doc.rfind("</body>")
    if idx == -1:
        return html_doc + snippet
    return html_doc[:idx] + snippet + "\n" + html_doc[idx:]


def _shift_snippet(dy: int) -> str:
    return f"<style>[data-occlusion-shift] {{ transform: translateY({int(dy)}px); }}</style>"


def _carve_snippet() -> str:
    import json

    return f"<script>window.__coverLabCarveConfig = {json.dumps(CARVE_CONFIG)};</script>"


_THREAD_BROWSER = threading.local()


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
        self._shared: dict[str, Any] | None = None
        self._context = None
        self._page = None
        self._owner_thread_id: int | None = None

    def _detect_chrome_executable(self) -> str | None:
        for cand in CHROME_CANDIDATES:
            if cand.is_file():
                return str(cand)
        return None

    def _launch_browser(self, pw: Any) -> Any:
        exe = self._detect_chrome_executable()
        launch_kwargs: dict[str, Any] = {"headless": True}
        if exe:
            launch_kwargs["executable_path"] = exe
        try:
            return pw.chromium.launch(**launch_kwargs)
        except Exception:
            # Fallback to Playwright's bundled Chromium if system Chrome fails
            return pw.chromium.launch(headless=True)

    def _acquire_shared(self) -> dict[str, Any]:
        """One Playwright driver + browser per thread, shared by every engine in that thread.

        Playwright's sync API runs an event loop per driver, so a second ``sync_playwright()``
        in a thread that already has one fails ("Sync API inside the asyncio loop"). Studio
        builds a Cover Lab service per package, so engines must share the thread's driver.
        """
        from playwright.sync_api import sync_playwright

        state = getattr(_THREAD_BROWSER, "state", None)
        if state is None or state["closed"] or not state["browser"].is_connected():
            pw = sync_playwright().start()
            state = {"pw": pw, "browser": self._launch_browser(pw), "refs": 0, "closed": False}
            _THREAD_BROWSER.state = state
        state["refs"] += 1
        return state

    @staticmethod
    def _release_shared(state: dict[str, Any] | None) -> None:
        if state is None or state["closed"]:
            return
        state["refs"] -= 1
        if state["refs"] > 0:
            return
        state["closed"] = True
        for obj, method in ((state["browser"], "close"), (state["pw"], "stop")):
            try:
                getattr(obj, method)()
            except Exception:
                pass

    def _ensure_page(self):
        # Playwright sync API is bound to the creating thread; handle worker threads cleanly.
        tid = threading.get_ident()
        if self._page is not None and self._owner_thread_id == tid:
            return self._page, False

        state = self._acquire_shared()
        context = state["browser"].new_context(
            viewport={"width": 1080, "height": 1350},
            device_scale_factor=1,
        )
        page = context.new_page()

        if self._page is None:
            self._shared = state
            self._context = context
            self._page = page
            self._owner_thread_id = tid
            return page, False
        return (state, context, page), True

    def close(self) -> None:
        with self._lock:
            if self._context is not None:
                try:
                    self._context.close()
                except Exception:
                    pass
            self._release_shared(self._shared)
            self._shared = None
            self._page = None
            self._context = None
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
        occlusion_repair: bool = True,
        allow_composition_swap: bool = True,
    ) -> RenderResult:
        """Render one cover, run Technical QA, and apply bounded in-family repairs.

        ``occlusion_repair=False`` keeps the first layout even when the headline visibility
        probe fails (used to document the unrepaired state). ``allow_composition_swap=False``
        keeps a manually pinned composition: only shift/carve repairs are attempted.
        """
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

            def run_attempt(html_doc: str, tag: str) -> tuple[dict[str, Any], CoverQAReport]:
                html_file = scratch / f"cover_attempt_{tag}.html"
                html_file.write_text(html_doc, encoding="utf-8")
                dom_metrics = self._capture_png(html_file, output_png)
                qa = audit_cover_render(
                    png_path=output_png,
                    brief=brief,
                    artwork=artwork,
                    design_system=self.ds,
                    dom_metrics=dom_metrics,
                    recent_covers=recent_covers,
                    inner_slide_artwork_ids=inner_slide_artwork_ids,
                )
                if saved_html_path is not None:
                    saved_html_path.write_text(html_doc, encoding="utf-8")
                return dom_metrics, qa

            font_scales = [1.0, 0.86, 0.74]
            attempts = 0
            last_qa: CoverQAReport | None = None
            last_dom: dict[str, Any] = {}
            base_html = ""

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

                    page_enrichment = enrichment
                    if locked_typography_keeps_headline(comp, typo) and getattr(enrichment, "font_asset", None):
                        # A locked composition keeps its own type voice when that voice is sans;
                        # a serif or mono locked headline takes the pooled sans font (2026-12-10).
                        page_enrichment = replace(enrichment, font_asset=None)
                    html_doc = apply_design_library_enrichment_to_html(
                        html_doc,
                        page_enrichment,
                        accent_hex=palette.accent,
                        ink_hex=palette.ink,
                        ground_hex=palette.ground,
                    )
                base_html = html_doc
                last_dom, last_qa = run_attempt(html_doc, str(attempt_idx))

                # Stop early on pass or if failure is non-layout (e.g. rights)
                if last_qa.technical_passed or last_qa.technical_checks.get("zero_dom_overflow", True):
                    break

            assert last_qa is not None
            repairs: list[dict[str, Any]] = []

            def visibility_ok(qa: CoverQAReport) -> bool:
                return bool(qa.technical_checks.get(VISIBILITY_CHECK, True))

            if occlusion_repair and not visibility_ok(last_qa):
                vis = dict(last_dom.get("headline_visibility") or {})

                # (i) Shift the shiftable type block to the band with least subject overlap.
                fg_path = scratch / "foreground.png"
                if vis.get("shift_nodes") and fg_path.is_file():
                    with Image.open(fg_path) as fg:
                        alpha = subject_alpha_on_canvas(
                            fg.convert("RGBA"),
                            canvas_size=CANVAS_SIZE,
                            object_position=(
                                round(visual_profile.focal_xy[0] * 100) / 100.0,
                                round(visual_profile.focal_xy[1] * 100) / 100.0,
                            ),
                        )
                    plan = plan_headline_shift(
                        visibility=vis, subject_alpha=alpha, shift_nodes=vis["shift_nodes"]
                    )
                    if plan is not None:
                        attempts += 1
                        dom, qa = run_attempt(
                            _inject_before_body_end(base_html, _shift_snippet(plan["dy"])), "shift"
                        )
                        repairs.append({"repair": "shift_type_block", **plan, "passed": visibility_ok(qa)})
                        last_dom, last_qa = dom, qa

                # (ii) Keep the cutout but feather-carve it away from content words only.
                if not visibility_ok(last_qa) and "carve" in (vis.get("occluders") or []):
                    attempts += 1
                    dom, qa = run_attempt(_inject_before_body_end(base_html, _carve_snippet()), "carve")
                    repairs.append({"repair": "carve_occluder_from_content_words", "passed": visibility_ok(qa)})
                    last_dom, last_qa = dom, qa

            # (iii) Try the family's other compositions before handing back a failing QA: after
            # failed occlusion repairs, when the headline wraps to a single-word last line
            # (that composition's line breaks cannot change; another layout often fits), or
            # when text covers a face or cannot be read at phone size.
            widowed = not last_qa.technical_checks.get(WIDOW_CHECK, True)
            occluded = occlusion_repair and not visibility_ok(last_qa)
            # Text over a face in the artwork (#95): another layout usually places it elsewhere.
            # Like occlusion, these repairs are off when the caller documents the unrepaired state.
            faced = occlusion_repair and not last_qa.technical_checks.get(FACE_CHECK, True)
            small_text = occlusion_repair and not last_qa.technical_checks.get(PHONE_CHECK, True)
            if allow_composition_swap and (occluded or widowed or faced or small_text):
                for alt in self.ds.compositions_for_family(comp.family_id):
                    if alt.id == comp.id or not self.ds.is_selectable(alt.id):
                        continue
                    alt_brief = replace(
                        brief,
                        composition_id=alt.id,
                        crop_mode=alt.crop_mode,
                        layering_mode=alt.layering_mode,
                        generation_method=alt.generation_method,
                    )
                    alt_png = scratch / f"swap_{alt.id}.png"
                    alt_result = self.render(
                        brief=alt_brief,
                        artwork=artwork,
                        output_png=alt_png,
                        visual_profile=visual_profile,
                        trimmed_image=trimmed_image,
                        recent_covers=recent_covers,
                        inner_slide_artwork_ids=inner_slide_artwork_ids,
                        save_html=save_html,
                        max_repairs=max_repairs,
                        enrichment=enrichment,
                        allow_composition_swap=False,
                    )
                    attempts += 1
                    repairs.append(
                        {
                            "repair": "next_family_composition",
                            "composition_id": alt.id,
                            "passed": alt_result.qa_report.technical_passed,
                        }
                    )
                    if alt_result.qa_report.technical_passed:
                        shutil.copyfile(alt_png, output_png)
                        if saved_html_path is not None and alt_result.html_path is not None:
                            shutil.copyfile(alt_result.html_path, saved_html_path)
                        dom = dict(alt_result.dom_metrics)
                        dom["occlusion_repairs"] = repairs
                        return RenderResult(
                            png_path=output_png,
                            html_path=saved_html_path,
                            brief=alt_brief,
                            qa_report=alt_result.qa_report,
                            dom_metrics=dom,
                            render_ms=int(round((time.perf_counter() - t0) * 1000)),
                            repair_attempts=attempts + alt_result.repair_attempts,
                        )
                # Every swap failed: output_png still holds this composition's last
                # repaired attempt (swaps render into scratch), so QA stays failing.

            if repairs:
                last_dom = dict(last_dom)
                last_dom["occlusion_repairs"] = repairs

            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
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
                shared, context, page = page_or_tuple
            else:
                page = page_or_tuple
                shared = context = None
            try:
                page.goto(html_file.resolve().as_uri(), wait_until="load")
                page.evaluate("() => document.fonts.ready")
                dom_metrics = page.evaluate(
                    "() => window.__coverLabFitAndMeasure ? window.__coverLabFitAndMeasure() : {}"
                )
                page.screenshot(path=str(output_png), type="png")
                dom_metrics = dict(dom_metrics or {})
                dom_metrics["font_probe"] = self._probe_font_vars(page)
                dom_metrics["headline_visibility"] = self._probe_headline_visibility(page, output_png)
                dom_metrics["brand_legibility"] = self._probe_brand_legibility(page, output_png)
                faces_png = output_png.with_name(output_png.stem + ".no_text.png")
                try:
                    dom_metrics["face_guard"] = probe_faces(page, faces_png)
                finally:
                    faces_png.unlink(missing_ok=True)
                dom_metrics["phone_legibility"] = check_cover_page(page, output_png)
                return dom_metrics
            finally:
                if ephemeral:
                    try:
                        context.close()
                    except Exception:
                        pass
                    self._release_shared(shared)

    @staticmethod
    def _probe_brand_legibility(page: Any, full_png: Path) -> dict[str, Any]:
        """Measure how much of each ARTFOLIO brand mark survives in the final image.

        Four captures per mark (see ``score_brand_marks``); the probe styles are injected here so
        any page with ``data-role="brand"`` can be measured, and classes are always removed.
        """
        try:
            marks = page.evaluate(_BRAND_MARKS_JS)
        except Exception as exc:  # a failed probe must fail closed, not pass as "no brand"
            return {"status": "probe_error", "error": f"{type(exc).__name__}: {exc}"[:200]}
        if not marks:
            return {"status": "no_brand"}
        cw, ch = CANVAS_SIZE
        pad = 4
        shots: list[dict[str, Any]] = []
        try:
            page.add_style_tag(content=_BRAND_PROBE_CSS)
            with Image.open(full_png) as full_im:
                full_rgb = full_im.convert("RGB")
            for m in marks:
                x0, y0 = max(0, int(m["x"]) - pad), max(0, int(m["y"]) - pad)
                x1, y1 = min(cw, int(m["x"] + m["w"]) + pad + 1), min(ch, int(m["y"] + m["h"]) + pad + 1)
                if x1 <= x0 or y1 <= y0:
                    continue
                clip = {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}
                shot: dict[str, Any] = {"text": m["text"], "clip": clip, "normal": full_rgb.crop((x0, y0, x1, y1))}
                for key, classes in (
                    ("no_brand", ["qa-hide-brand"]),
                    ("reference", ["qa-brand-ref"]),
                    ("reference_bare", ["qa-brand-ref", "qa-hide-brand"]),
                ):
                    page.evaluate(_BRAND_STATE_JS, classes)
                    shot[key] = page.screenshot(clip=clip, type="png")
                shots.append(shot)
        except Exception as exc:  # pragma: no cover - defensive
            return {"status": "probe_error", "error": f"{type(exc).__name__}: {exc}"[:200]}
        finally:
            try:
                page.evaluate(_BRAND_STATE_JS, [])
            except Exception:
                pass
        return score_brand_marks(shots)

    @staticmethod
    def _probe_font_vars(page: Any) -> dict[str, Any]:
        """List custom properties used in font-family/font declarations that resolve to nothing.

        A ``var(--x)`` without a fallback whose ``--x`` is undefined on the element makes the
        whole declaration invalid at computed-value time: Chromium silently falls back to the
        inherited family (Times by default). Computed styles cannot show this, so the probe
        reads the matched stylesheet rules and inline styles.
        """
        try:
            return page.evaluate(_FONT_VAR_PROBE_JS)
        except Exception as exc:  # a probe failure must not pass silently as "resolved"
            return {"status": "probe_error", "error": str(exc)[:200], "unresolved_vars": [], "computed_families": []}

    @staticmethod
    def _probe_headline_visibility(page: Any, full_png: Path) -> dict[str, Any]:
        """Score headline words under occluders from clipped captures (see headline_visibility).

        Only headline nodes that an occluder paints above (z-order hit test) are captured, one
        tight clip per node; the "normal" capture is cropped from the already saved full PNG.
        """
        t0 = time.perf_counter()

        def elapsed() -> int:
            return int(round((time.perf_counter() - t0) * 1000))

        try:
            probe = page.evaluate(
                "() => window.__coverLabOcclusionProbe ? window.__coverLabOcclusionProbe() : null"
            )
        except Exception as exc:  # pragma: no cover - defensive
            return {"status": "probe_error", "error": f"{type(exc).__name__}: {exc}"[:200]}
        if probe is None:
            # Every Cover Lab page injects the probe; its absence means the page could not be
            # measured, which must fail closed rather than pass as "no occluders".
            return {"status": "probe_error", "error": "occlusion probe hook missing", "probe_ms": elapsed()}
        if not probe.get("has_occluders"):
            return {"status": "no_occluders", "probe_ms": elapsed()}
        words = list(probe.get("words") or [])
        if not words:
            return {"status": "no_headline_words", "occluders": probe.get("occluders") or []}
        occludable = {int(n) for n in probe.get("occludable_nodes") or []}
        cw, ch = CANVAS_SIZE
        pad = 12
        segments: list[dict[str, Any]] = []
        clear_words = [w for w in words if int(w.get("node", 0)) not in occludable]
        try:
            with Image.open(full_png) as full_im:
                full_rgb = full_im.convert("RGB")
            for node in sorted(occludable):
                node_words = [w for w in words if int(w.get("node", 0)) == node]
                x0 = max(0, int(min(w["x0"] for w in node_words)) - pad)
                y0 = max(0, int(min(w["y0"] for w in node_words)) - pad)
                x1 = min(cw, int(max(w["x1"] for w in node_words)) + pad + 1)
                y1 = min(ch, int(max(w["y1"] for w in node_words)) + pad + 1)
                if x1 <= x0 or y1 <= y0:
                    continue
                clip = {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}
                shots: dict[str, Any] = {"normal": full_rgb.crop((x0, y0, x1, y1))}
                for key, hide_hl, hide_occ in (
                    ("no_headline", True, False),
                    ("no_occluders", False, True),
                    ("bare", True, True),
                ):
                    page.evaluate("([h, o]) => window.__coverLabOcclusionState(h, o)", [hide_hl, hide_occ])
                    shots[key] = page.screenshot(clip=clip, type="png")
                segments.append({"clip": clip, "words": node_words, **shots})
        except Exception as exc:  # pragma: no cover - defensive
            return {"status": "probe_error", "error": f"{type(exc).__name__}: {exc}"[:200]}
        finally:
            try:
                page.evaluate("() => window.__coverLabOcclusionState(false, false)")
            except Exception:
                pass
        result = score_word_visibility(segments=segments, clear_words=clear_words)
        result["occluders"] = probe.get("occluders") or []
        result["occludable_nodes"] = sorted(occludable)
        result["shift_nodes"] = probe.get("shift_nodes") or []
        result["clips"] = [seg["clip"] for seg in segments]
        result["probe_ms"] = elapsed()
        passed, blocked = evaluate_headline_visibility(result)
        result["passed"] = passed
        result["occluded_content_words"] = blocked
        return result
