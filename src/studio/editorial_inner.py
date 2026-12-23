"""Studio inner slides from the owner-approved editorial slide library (src/editorial_slides).

Turned on by default (owner selection 2026-12-08). ``ARTFOLIO_EDITORIAL_SLIDES=off`` or
``config.EDITORIAL_SLIDES_MODE = "off"`` restores the legacy Pillow inner slides exactly.

Per carousel: every inner work becomes a ``SlideWork`` (legacy viewer title and credit
helpers, scanner borders trimmed with the legacy trimmer, original colours untouched), the
planner picks roles and designs, and one Chromium page renders them. A slide whose design
fails the library QA tries the next planned design; when none passes, or the renderer is not
available, that slide is drawn by the legacy path and the reason is recorded in the package.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from src.artwork_metadata import display_artist_name, display_title, states_bce
from src.editorial_slides.analysis import analyze, ensure_contrast, hexc
from src.editorial_slides.engine import Renderer, SlideContext
from src.contain_policy import allowed_inner_designs, contain_only_enabled
from src.editorial_slides.registry import DESIGNS, get_design
from src.editorial_slides.render import build_html
from src.editorial_slides.sequence import SURNAME_DESIGNS, SlotInput, plan_carousel
from src.editorial_slides.suitability import traits as slide_traits
from src.editorial_slides.work import SlideWork, clean

logger = logging.getLogger(__name__)

ENV_FLAG = "ARTFOLIO_EDITORIAL_SLIDES"
ENGINE_EDITORIAL = "editorial_slides"
ENGINE_LEGACY = "legacy"
MAX_ATTEMPTS = 3
RUN_HEAD_MAX = 26

_OFF = {"0", "off", "false", "no", "legacy"}
_ON = {"1", "on", "true", "yes"}

# Designs whose palette is the family default: a carousel accent can be shared safely.
# The others derive ground, ink or accent from the artwork (A07 mat, B05 field, N palettes)
# or carry a signature colour (B03 vermilion, B08 acid) and keep their own approved look.
THEMEABLE = frozenset({"A01", "A03", "A04", "A06", "A10", "B01", "B09", "C01", "C02", "C03", "C04", "C07", "C08", "C10"})
# darkest light ground among themeable designs (C03 specimen sheet)
_DARKEST_LIGHT_GROUND = "#dcd9d3"
ACCENT_MIN_CONTRAST = 4.6

_MULTI_PANEL = re.compile(r"\b(triptych|diptych|polyptych|altarpiece|altar\s*piece|wings?|predella|folding screen)\b", re.I)
_YEAR = re.compile(r"\b(1\d{3}|20\d{2})\b")
_FAMILY_NAME_FIRST = re.compile(r"\b(chin(a|ese)|japan(ese)?|korea(n)?|vietnam(ese)?)\b", re.I)


# ---------------------------------------------------------------- configuration
def editorial_slides_enabled(explicit: bool | None = None) -> bool:
    """Explicit argument > ``ARTFOLIO_EDITORIAL_SLIDES`` > ``config.EDITORIAL_SLIDES_MODE`` (default on)."""
    if explicit is not None:
        return bool(explicit)
    value = os.environ.get(ENV_FLAG)
    if value is None:
        try:
            import config as app_config

            value = str(getattr(app_config, "EDITORIAL_SLIDES_MODE", "on"))
        except ImportError:  # pragma: no cover - config.py always exists in the repo
            value = "on"
    value = value.strip().lower()
    if value in _OFF:
        return False
    if value not in _ON:
        logger.warning("[editorial_slides] unknown %s value %r; using on", ENV_FLAG, value)
    return True


# ---------------------------------------------------------------- artwork records
def _licence(artwork: Mapping[str, Any]) -> str:
    text = " ".join(str(artwork.get(k) or "") for k in ("image_license", "license")).lower()
    if "cc0" in text:
        return "CC0-1.0"
    if "public domain" in text or "pdm" in text or str(artwork.get("rights_status") or "") == "CONFIRMED_PUBLIC_DOMAIN":
        return "PDM-1.0"
    return "OPEN_ACCESS"


def slide_record(artwork: Mapping[str, Any]) -> dict[str, Any]:
    """Map a Studio artwork to the library record, using the same viewer title and credit as legacy."""
    title = display_title(clean(str(artwork.get("title") or "")))
    return {
        "canonical_id": str(artwork.get("canonical_id") or artwork.get("id") or ""),
        "title": title,
        "display_title": title,
        "artist_name": clean(display_artist_name(artwork.get("artist") or artwork.get("artist_name") or "")),
        "creation_date": clean(str(artwork.get("year") or artwork.get("date") or artwork.get("creation_date") or "")),
        "museum_name": clean(str(artwork.get("museum") or artwork.get("museum_name") or "")),
        "classification": clean(str(artwork.get("classification") or artwork.get("medium") or "")),
        "culture": clean(str(artwork.get("culture") or "")),
        "category": str(artwork.get("category") or ""),
        "image_license": _licence(artwork),
    }


def is_multi_panel(artwork: Mapping[str, Any]) -> bool:
    if str(artwork.get("category") or "") == "multi_panel":
        return True
    text = " ".join(str(artwork.get(k) or "") for k in ("title", "medium", "classification"))
    return bool(_MULTI_PANEL.search(text))


def family_name_first(artwork: Mapping[str, Any]) -> bool:
    """East Asian makers: the family name comes first, so the library's surname rule would misfire."""
    if "east_asia" in {str(artwork.get("region") or ""), str(artwork.get("context_region") or "")}:
        return True
    text = " ".join(str(artwork.get(k) or "") for k in ("culture", "cultural_origin", "origin_place"))
    return bool(_FAMILY_NAME_FIRST.search(text))


def _kind_text(artwork: Mapping[str, Any]) -> str:
    parts = [str(artwork.get(k) or "").strip() for k in ("classification", "medium")]
    return "; ".join(p for p in parts if p)


def slot_input(artwork: Mapping[str, Any], work: SlideWork) -> SlotInput:
    """Planner input for one work: suitability traits plus Studio-level guards."""
    return SlotInput(
        cid=work.cid,
        traits=slide_traits(work),
        kind=_kind_text(artwork),
        year=_year(artwork),
        multi_panel=is_multi_panel(artwork),
        blocked=SURNAME_DESIGNS if family_name_first(artwork) else frozenset(),
    )


def _year(artwork: Mapping[str, Any]) -> int | None:
    date = str(artwork.get("year") or artwork.get("date") or "")
    m = None if states_bce(date) else _YEAR.search(date)
    return int(m.group(1)) if m else None


def _working_image(src: Path, scratch: Path, index: int) -> Path:
    """Scanner borders trimmed with the legacy trimmer; the file itself is never modified."""
    from src.carousel_design import trim_scanner_borders
    from src.image_cache_policy import load_working_rgb

    from PIL import Image

    working = trim_scanner_borders(load_working_rgb(src))
    with Image.open(src) as raw:
        same = raw.format == "JPEG" and raw.size == working.size and raw.mode == "RGB"
    if same:
        return src
    out = scratch / f"work_{index:02d}.jpg"
    working.save(out, format="JPEG", quality=95)
    return out


# ---------------------------------------------------------------- browser
@contextmanager
def thread_browser() -> Iterator[Any]:
    """The per-thread Chromium Cover Lab shares (EXP-BOT-040), started here if none is running.

    Playwright's sync API allows one driver per thread, and the host should run one Chromium
    at a time, so inner slides borrow Cover Lab's browser instead of launching their own.
    """
    from src.cover_lab import renderer as cover_renderer

    state = getattr(cover_renderer._THREAD_BROWSER, "state", None)
    if state is None or state["closed"] or not state["browser"].is_connected():
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        try:
            exe = next((str(c) for c in cover_renderer.CHROME_CANDIDATES if c.is_file()), None)
            try:
                browser = pw.chromium.launch(headless=True, **({"executable_path": exe} if exe else {}))
            except Exception:
                browser = pw.chromium.launch(headless=True)
        except Exception:
            pw.stop()
            raise
        state = {"pw": pw, "browser": browser, "refs": 0, "closed": False}
        cover_renderer._THREAD_BROWSER.state = state
    state["refs"] += 1
    try:
        yield state["browser"]
    finally:
        cover_renderer.CoverRenderEngine._release_shared(state)


@contextmanager
def _open_renderer(cache_dir: Path) -> Iterator[Renderer]:
    with thread_browser() as browser, Renderer(cache_dir, browser=browser) as renderer:
        yield renderer


# ---------------------------------------------------------------- carousel theme
def carousel_accent(cover_artwork: Mapping[str, Any] | None, works: Sequence[SlideWork]) -> str | None:
    """One accent for the carousel, taken from the cover artwork so inner slides answer the cover."""
    paths: list[Path] = []
    if cover_artwork and (cover_artwork.get("image_path") or cover_artwork.get("path")):
        paths.append(Path(str(cover_artwork.get("image_path") or cover_artwork.get("path"))))
    paths.extend(w.path for w in works[:1])
    for path in paths:
        try:
            accent = analyze(path).get("accent")
        except Exception:
            continue
        if accent:
            return ensure_contrast(hexc(accent), _DARKEST_LIGHT_GROUND, ACCENT_MIN_CONTRAST)
    return None


def _run_head(topic: Mapping[str, Any] | None) -> str | None:
    title = clean(str((topic or {}).get("title_en") or ""))
    return title if 0 < len(title) <= RUN_HEAD_MAX else None


def _seed(topic: Mapping[str, Any] | None, headline: str) -> str:
    topic = topic or {}
    return str(topic.get("topic_id") or topic.get("id") or headline or "artfolio")


# ---------------------------------------------------------------- rendering
def _slide_entry(index: int, name: str, artwork: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "slide": name,
        "index": index,
        "canonical_id": str(artwork.get("canonical_id") or artwork.get("id") or ""),
        "role": None,
        "design_id": None,
        "engine": ENGINE_LEGACY,
        "qa_issues": [],
        "attempts": [],
        "fallback_reason": None,
        "render_ms": 0,
    }


def render_inner_slides(
    artworks: Sequence[Mapping[str, Any]],
    *,
    slide_names: Sequence[str],
    target_dir: Path,
    render_indices: set[int],
    legacy_indices: set[int],
    legacy_render: Callable[[int], None],
    cover_artwork: Mapping[str, Any] | None,
    topic: Mapping[str, Any] | None,
    headline: str,
    previous: Mapping[str, Any] | None = None,
    recent: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Render inner slides (1-based ``render_indices``) and return the package record.

    Slides outside ``render_indices`` were already copied by the caller; their previous
    designs are pinned so a partial re-render keeps the carousel's rhythm and avoids repeats.
    ``legacy_indices`` are drawn by ``legacy_render`` on request (single-slide style choice).
    """
    started = time.perf_counter()
    prev_slides = {
        int(s.get("index")): s
        for s in (previous or {}).get("slides", [])
        if isinstance(s, Mapping) and isinstance(s.get("index"), int)
    }
    entries = [_slide_entry(i, slide_names[i - 1], a) for i, a in enumerate(artworks, start=1)]
    report: dict[str, Any] = {
        "engine": ENGINE_EDITORIAL,
        "enabled": True,
        "family": None,
        "theme": {},
        "slides": entries,
    }

    for i, entry in enumerate(entries, start=1):
        if i not in render_indices:
            old = prev_slides.get(i)
            if old and old.get("canonical_id") == entry["canonical_id"]:
                entries[i - 1] = {**dict(old), "slide": entry["slide"], "index": i}
            else:
                entry["fallback_reason"] = "kept_existing_slide"

    def fallback(i: int, reason: str) -> None:
        legacy_render(i)
        e = entries[i - 1]
        e.update(engine=ENGINE_LEGACY, design_id=None, fallback_reason=reason)

    with tempfile.TemporaryDirectory(prefix="artfolio_inner_") as scratch_name:
        scratch = Path(scratch_name)
        works: dict[int, SlideWork] = {}
        slots: list[SlotInput] = []
        broken: dict[int, str] = {}
        for i, art in enumerate(artworks, start=1):
            try:
                src = Path(str(art.get("image_path") or art.get("path") or ""))
                work = SlideWork(record=slide_record(art), path=_working_image(src, scratch, i))
                works[i] = work
                slots.append(slot_input(art, work))
            except Exception as error:  # unreadable image or record: this slide stays legacy
                broken[i] = f"work_unavailable: {type(error).__name__}"
                slots.append(SlotInput(cid=str(art.get("canonical_id") or i), traits={}, kind=""))

        idx_map = [k for k in range(1, len(slots) + 1) if k not in broken]  # plan position -> slide index
        pinned = {
            pos: str(entries[k - 1]["design_id"])
            for pos, k in enumerate(idx_map)
            if k not in render_indices and entries[k - 1].get("design_id")
        }
        slot_plan = {}
        if idx_map:
            plan = plan_carousel([slots[k - 1] for k in idx_map], seed=_seed(topic, headline), pinned=pinned,
                                recent=recent,
                                allowed=allowed_inner_designs(set(DESIGNS)) if contain_only_enabled() else None)
            report["family"] = plan.family
            slot_plan = {idx_map[p.index]: p for p in plan.slots}
        accent = carousel_accent(cover_artwork, list(works.values()))
        if accent:
            report["theme"] = {"accent": accent}
        run_head = _run_head(topic)
        for i, p in slot_plan.items():
            if i in render_indices:
                entries[i - 1]["role"] = p.role

        used = {e["design_id"] for k, e in enumerate(entries, start=1) if k not in render_indices and e.get("design_id")}
        todo = sorted(render_indices)
        for i in todo:
            if i in broken:
                fallback(i, broken[i])
            elif i in legacy_indices:
                fallback(i, "owner_requested_legacy_style")
        editorial_todo = [i for i in todo if i not in broken and i not in legacy_indices]
        if editorial_todo:
            try:
                with _open_renderer(scratch) as renderer:
                    for i in editorial_todo:
                        _render_one(i, renderer, works[i], slot_plan.get(i), entries[i - 1], used, scratch,
                                    target_dir, accent, run_head, fallback)
            except Exception as error:
                logger.warning("[editorial_slides] renderer unavailable: %s", type(error).__name__)
                reason = f"renderer_unavailable: {type(error).__name__}: {str(error)[:160]}"
                for i in editorial_todo:
                    if entries[i - 1]["engine"] != ENGINE_EDITORIAL:
                        fallback(i, reason)

    rendered = [entries[i - 1] for i in render_indices if 1 <= i <= len(entries)]
    report["fallback_count"] = sum(1 for e in rendered if e["engine"] == ENGINE_LEGACY)
    report["qa_issue_count"] = sum(len(a.get("qa_issues") or []) for e in rendered for a in e["attempts"])
    report["render_ms"] = int(round((time.perf_counter() - started) * 1000))
    if rendered and all(str(e.get("fallback_reason") or "").startswith("renderer_unavailable") for e in rendered):
        report["engine"] = ENGINE_LEGACY
    return report


def _render_one(i, renderer, work, plan, entry, used, scratch, target_dir, accent, run_head, fallback) -> None:
    candidates = [d for d in (plan.candidates if plan else ()) if d not in used][:MAX_ATTEMPTS]
    if not candidates:
        fallback(i, "no_suitable_design")
        return
    out_name = entry["slide"]
    for design_id in candidates:
        theme = {"accent": accent} if accent and design_id in THEMEABLE else {}
        ctx = SlideContext(num=i, run_head=run_head, theme=theme, cache_dir=scratch)
        staged = scratch / f"stage_{i:02d}_{design_id}.jpg"
        try:
            probe = renderer.render_html(build_html(design_id, work, ctx, enforce_rules=True), staged)
            issues = list(probe.get("qa_issues") or [])
            ms = int(probe.get("render_ms") or 0)
        except Exception as error:
            issues, ms = [f"render_error:{type(error).__name__}"], 0
        entry["attempts"].append({"design_id": design_id, "qa_issues": issues, "render_ms": ms})
        if not issues:
            shutil.move(str(staged), str(Path(target_dir) / out_name))
            used.add(design_id)
            entry.update(engine=ENGINE_EDITORIAL, design_id=design_id, qa_issues=[], render_ms=ms,
                         family=get_design(design_id).family, fallback_reason=None)
            return
    fallback(i, "qa_failed")
