"""Loopback-only 1-page local browser Studio for Artfolio carousel review and generation."""

from __future__ import annotations

import copy
import hmac
import inspect
import io
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from PIL import Image

from src.carousel_caption import format_carousel_caption
from src.carousel_copy import (
    CarouselCopyBundle,
    build_carousel_copy_bundle,
    build_curatorial_caption_bundle,
)
from src.carousel_design import (
    PALETTES,
    VALID_COVER_TEMPLATES,
    VALID_SLIDE_STYLES,
    CoverTemplate,
    PaletteMode,
    SlideStyle,
    render_artwork_slide,
    render_cover_slide,
)
from src.carousel_preflight import MIN_CAROUSEL_ARTWORKS, PreflightResult, run_carousel_preflight
from src.curatorial_selector import suggest_replacement_artwork
from src.curatorial_topics import V2_COVER_FAMILIES, discover_topics
from src.editorial_quality_gate import evaluate_editorial_quality
from src.grid_preview import render_instagram_grid

logger = logging.getLogger(__name__)

DEFAULT_STUDIO_PORT = 38145
BUFFER_TARGET_DAYS = 7
MAX_REQUEST_BYTES = 256_000
MAX_GENERATE_COUNT = 7
CONFIG_MARKER = '<script id="studio-config" type="application/json">null</script>'

_PACKAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SLIDE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(?:jpg|jpeg|png)$", re.I)

DraftGenerator = Callable[..., dict[str, Any]]
PublishedIdsProvider = Callable[[], set[str]]
OnApproveCallback = Callable[[dict[str, Any], Path], None]
ReplacementProvider = Callable[..., dict[str, Any] | None]
LocalArtworksProvider = Callable[[], list[dict[str, Any]]]


class StudioError(Exception):
    """Structured HTTP-mapped error raised by CarouselStudioService."""

    def __init__(self, status: int, message: str, *, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.payload = payload or {"error": message}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_package_id(package_id: str) -> str:
    if not isinstance(package_id, str) or not _PACKAGE_ID_RE.fullmatch(package_id):
        raise StudioError(400, "Invalid package identifier.")
    return package_id


def _validate_slide_filename(filename: str) -> str:
    if not isinstance(filename, str) or not _SLIDE_NAME_RE.fullmatch(filename):
        raise StudioError(400, "Invalid slide filename.")
    return filename


def _bundle_to_dict(bundle: CarouselCopyBundle) -> dict[str, Any]:
    return {
        "cover_headline": bundle.cover_headline,
        "opening_hook": bundle.opening_hook,
        "narrative_paragraph": bundle.narrative_paragraph,
        "closing_question": bundle.closing_question,
        "hashtags": list(bundle.hashtags),
        "seo_keywords": list(bundle.seo_keywords),
    }


def _bundle_from_dict(data: dict[str, Any]) -> CarouselCopyBundle:
    return CarouselCopyBundle(
        cover_headline=str(data.get("cover_headline") or ""),
        opening_hook=str(data.get("opening_hook") or ""),
        narrative_paragraph=str(data.get("narrative_paragraph") or ""),
        closing_question=(
            str(data["closing_question"])
            if data.get("closing_question") is not None
            else None
        ),
        hashtags=[str(t) for t in data.get("hashtags", [])],
        seo_keywords=[str(k) for k in data.get("seo_keywords", [])],
    )


def _preflight_to_dict(result: PreflightResult) -> dict[str, Any]:
    raw = asdict(result)
    raw["errors"] = list(result.errors)
    return raw


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _normalize_artwork_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    art = dict(raw)
    if not art.get("source_url"):
        fallback_url = art.get("artwork_url") or art.get("museum_url")
        if fallback_url:
            art["source_url"] = str(fallback_url)
    for key in ("inclusion_reason_en", "inclusion_reason_tr", "source_url", "rights_status"):
        if key in raw and raw[key] is not None:
            art[key] = str(raw[key]).strip()
    return art


def _cover_kwargs_from_topic(topic: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(topic, dict) or not topic:
        return {}
    kwargs: dict[str, Any] = {}
    criteria = topic.get("selection_criteria") or {}
    if isinstance(criteria, dict):
        exact_year = criteria.get("exact_year")
        year_range = criteria.get("year_range")
        if exact_year is not None:
            kwargs["year_label"] = str(exact_year)
        elif isinstance(year_range, (list, tuple)) and len(year_range) == 2:
            kwargs["year_label"] = f"{year_range[0]} - {year_range[1]}"
    return kwargs


def _render_slides_into(
    artworks: list[dict[str, Any]],
    *,
    headline: str,
    cover_template: CoverTemplate,
    palette: PaletteMode,
    handle: str,
    target_dir: Path,
    slide_style: SlideStyle = "auto",
    topic: dict[str, Any] | None = None,
    existing_slides_dir: Path | None = None,
    render_cover: bool = True,
    render_inner_indices: set[int] | None = None,
    per_slide_styles: dict[int, SlideStyle] | None = None,
) -> list[str]:
    target_dir.mkdir(parents=True, exist_ok=True)
    slide_names: list[str] = []

    cover_name = "slide_01_cover.jpg"
    existing_cover = (existing_slides_dir / cover_name) if existing_slides_dir else None
    if not render_cover and existing_cover is not None and existing_cover.is_file():
        shutil.copy2(existing_cover, target_dir / cover_name)
    else:
        cover_kwargs = _cover_kwargs_from_topic(topic)
        cover_image = render_cover_slide(
            artworks,
            headline,
            template=cover_template,
            palette=palette,
            handle=handle,
            **cover_kwargs,
        )
        cover_image.save(target_dir / cover_name, format="JPEG", quality=92, optimize=True)
    slide_names.append(cover_name)

    total_artworks = len(artworks)
    for art_idx, artwork in enumerate(artworks, start=1):
        slide_name = f"slide_{art_idx + 1:02d}.jpg"
        existing_slide = (existing_slides_dir / slide_name) if existing_slides_dir else None
        should_render = render_inner_indices is None or art_idx in render_inner_indices
        if not should_render and existing_slide is not None and existing_slide.is_file():
            shutil.copy2(existing_slide, target_dir / slide_name)
            slide_names.append(slide_name)
            continue

        image_path = artwork.get("image_path") or artwork.get("path")
        if not image_path:
            raise StudioError(400, f"Artwork {art_idx} is missing image_path.")
        with Image.open(image_path) as opened:
            rgb_image = opened.convert("RGB")
        effective_style: SlideStyle = (
            per_slide_styles[art_idx]
            if per_slide_styles and art_idx in per_slide_styles
            else slide_style
        )
        context_note = str(artwork.get("inclusion_reason_en") or "").strip() or None
        rendered = render_artwork_slide(
            artwork,
            rgb_image,
            palette=palette,
            slide_style=effective_style,
            context_note=context_note,
            slide_number_label=f"{art_idx}/{total_artworks}",
        )
        rendered.save(target_dir / slide_name, format="JPEG", quality=92, optimize=True)
        slide_names.append(slide_name)

    return slide_names


def _call_with_supported_kwargs(fn: Callable[..., Any], **kwargs: Any) -> Any:
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw:
        return fn(**kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(**filtered)


class CarouselStudioService:
    """File-backed state and atomic operations for the local Carousel Studio."""

    def __init__(
        self,
        studio_dir: Path | str,
        *,
        draft_generator: DraftGenerator | None = None,
        published_ids_provider: PublishedIdsProvider | None = None,
        on_approve: OnApproveCallback | None = None,
        replacement_provider: ReplacementProvider | None = None,
        local_artworks_provider: LocalArtworksProvider | None = None,
        next_scheduled_slot: str | None = None,
        last_published: dict[str, Any] | None = None,
        error_state: str | None = None,
        buffer_target: int = BUFFER_TARGET_DAYS,
    ):
        self.studio_dir = Path(studio_dir).resolve()
        self.packages_dir = self.studio_dir / "packages"
        self.packages_dir.mkdir(parents=True, exist_ok=True)
        self._draft_generator = draft_generator
        self._published_ids_provider = published_ids_provider or (lambda: set())
        self._on_approve = on_approve
        self._replacement_provider = replacement_provider
        self._local_artworks_provider = local_artworks_provider
        self._next_scheduled_slot = next_scheduled_slot
        self._last_published = copy.deepcopy(last_published)
        self._error_state = error_state
        self.buffer_target = buffer_target
        self._lock = threading.RLock()

    def _package_dir(self, package_id: str) -> Path:
        safe_id = _validate_package_id(package_id)
        return self.packages_dir / safe_id

    def package_slides_dir(self, package_id: str) -> Path:
        return self._package_dir(package_id) / "slides"

    def _manifest_path(self, package_id: str) -> Path:
        return self._package_dir(package_id) / "manifest.json"

    def _load_manifest(self, package_id: str) -> dict[str, Any]:
        manifest = self._manifest_path(package_id)
        if not manifest.is_file():
            raise StudioError(404, f"Package not found: {package_id}")
        return json.loads(manifest.read_text(encoding="utf-8"))

    def _published_ids(self) -> set[str]:
        return {str(pid).strip() for pid in self._published_ids_provider() if str(pid).strip()}

    def _public_package(self, pkg: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(pkg)
        pkg_id = result["id"]
        version = result.get("revision", 1)
        result["slide_urls"] = [
            f"/api/packages/{pkg_id}/slides/{name}?v={version}"
            for name in result.get("slides", [])
        ]
        result.setdefault("slide_style", "auto")
        return result

    def _evaluate_editorial_quality(
        self,
        manifest: dict[str, Any],
        slide_paths: list[Path],
        *,
        preflight_passed: bool,
    ) -> dict[str, Any] | None:
        topic = manifest.get("topic")
        if not isinstance(topic, dict) or not topic:
            return None
        report = evaluate_editorial_quality(
            topic=topic,
            artworks=manifest.get("artworks", []),
            caption_en=str(manifest.get("caption") or ""),
            cover_family=str(manifest.get("cover_template") or "hero_triptych"),
            palette=str(manifest.get("palette") or "light"),
            slide_paths=slide_paths,
            technical_preflight_passed=preflight_passed,
        )
        return report.to_dict()

    def list_topics(
        self,
        *,
        category: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        if type(limit) is not int or not (1 <= limit <= 200):
            raise StudioError(400, "limit must be an integer between 1 and 200.")
        local_artworks = self._local_artworks_provider() if self._local_artworks_provider else []
        raw_topics = discover_topics(local_artworks, category=category or None, limit=limit)
        formatted: list[dict[str, Any]] = []
        for topic in raw_topics:
            item = dict(topic)
            item.setdefault("topic_id", "")
            item.setdefault("title_en", "")
            item.setdefault("title_tr", item.get("title_en", ""))
            item.setdefault("category", "")
            item.setdefault("description_en", "")
            item.setdefault("description_tr", "")
            item.setdefault("editorial_score", 0)
            item.setdefault("verification_status", "needs_verification")
            item.setdefault("cover_family", "editorial_split")
            item.setdefault("palette", "warm_ivory")
            item.setdefault("estimated_slides", 6)
            item.setdefault("potential_sources", [])
            formatted.append(item)
        return formatted

    def render_grid_preview(self, *, cols: int = 3, rows: int = 3) -> bytes:
        with self._lock:
            packages = [p for p in self.list_packages() if p.get("status") != "rejected"]
            cover_paths: list[Path] = []
            for pkg in packages:
                slides = pkg.get("slides") or []
                if not slides:
                    continue
                candidate = self.package_slides_dir(pkg["id"]) / slides[0]
                if candidate.is_file():
                    cover_paths.append(candidate)
                if len(cover_paths) >= cols * rows:
                    break
            grid_image = render_instagram_grid(cover_paths, cols=cols, rows=rows)
            buf = io.BytesIO()
            grid_image.save(buf, format="JPEG", quality=90, optimize=True)
            return buf.getvalue()

    def list_packages(self) -> list[dict[str, Any]]:
        with self._lock:
            items: list[dict[str, Any]] = []
            if not self.packages_dir.exists():
                return items
            for child in sorted(self.packages_dir.iterdir()):
                manifest = child / "manifest.json"
                if child.is_dir() and manifest.is_file():
                    try:
                        items.append(self._public_package(json.loads(manifest.read_text(encoding="utf-8"))))
                    except (OSError, ValueError):
                        continue
            items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
            return items

    def get_package(self, package_id: str) -> dict[str, Any]:
        with self._lock:
            return self._public_package(self._load_manifest(package_id))

    def get_slide_path(self, package_id: str, filename: str) -> Path:
        safe_id = _validate_package_id(package_id)
        safe_name = _validate_slide_filename(filename)
        slides_dir = self.package_slides_dir(safe_id).resolve()
        candidate = (slides_dir / safe_name).resolve()
        if candidate.parent != slides_dir or not candidate.is_file():
            raise StudioError(404, "Slide image not found.")
        return candidate

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            packages = self.list_packages()
            approved = [p for p in packages if p.get("status") == "approved"]
            drafts = [p for p in packages if p.get("status") == "draft"]
            rejected = [p for p in packages if p.get("status") == "rejected"]
            return {
                "approved_count": len(approved),
                "buffer_target": self.buffer_target,
                "draft_count": len(drafts),
                "rejected_count": len(rejected),
                "next_scheduled_slot": self._next_scheduled_slot,
                "last_published": copy.deepcopy(self._last_published),
                "error": self._error_state,
                "packages": packages,
            }

    def _create_draft_package(
        self,
        *,
        use_gemini: bool,
        theme_title: str = "",
        topic_id: str | None = None,
        cover_template: CoverTemplate | None = None,
        palette: PaletteMode | None = None,
        slide_style: SlideStyle = "auto",
        exclude_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        if self._draft_generator is None:
            raise StudioError(
                503,
                "No draft generator is configured. Start the studio with a draft generator.",
            )
        if cover_template is not None and cover_template not in VALID_COVER_TEMPLATES:
            raise StudioError(400, f"Unsupported cover template: {cover_template}")
        if palette is not None and palette not in PALETTES:
            raise StudioError(400, f"Unsupported palette: {palette}")
        if slide_style not in VALID_SLIDE_STYLES:
            raise StudioError(400, f"Unsupported slide_style: {slide_style}")

        raw = _call_with_supported_kwargs(
            self._draft_generator,
            use_gemini=use_gemini,
            theme_title=theme_title,
            topic_id=topic_id,
            exclude_ids=set(exclude_ids or ()),
        )
        artworks = [_normalize_artwork_metadata(dict(a)) for a in raw.get("artworks", [])]
        if not artworks:
            raise StudioError(500, "Draft generator returned zero artworks.")

        resolved_cover = str(
            cover_template or raw.get("cover_template") or raw.get("cover_family") or "hero_triptych"
        )
        resolved_palette = str(palette or raw.get("palette") or "light")
        resolved_slide_style = str(raw.get("slide_style") or slide_style or "auto")
        if resolved_cover not in VALID_COVER_TEMPLATES:
            raise StudioError(400, f"Unsupported cover template: {resolved_cover}")
        if resolved_palette not in PALETTES:
            raise StudioError(400, f"Unsupported palette: {resolved_palette}")
        if resolved_slide_style not in VALID_SLIDE_STYLES:
            raise StudioError(400, f"Unsupported slide_style: {resolved_slide_style}")

        topic = raw.get("topic") if isinstance(raw.get("topic"), dict) else None
        resolved_theme = str(
            raw.get("theme_title")
            or (topic.get("title_en") if topic else "")
            or theme_title
            or "Works from Museum Collections"
        )
        title_tr = str(raw.get("title_tr") or (topic.get("title_tr") if topic else "") or "")
        caption_tr = str(raw.get("caption_tr") or "")

        raw_bundle = raw.get("copy_bundle")
        if isinstance(raw_bundle, CarouselCopyBundle):
            bundle = raw_bundle
        elif isinstance(raw_bundle, dict):
            bundle = _bundle_from_dict(raw_bundle)
        elif topic is not None:
            copy_result = build_curatorial_caption_bundle(
                topic,
                artworks,
                allow_gemini=use_gemini,
            )
            bundle = copy_result.bundle
            if not caption_tr:
                caption_tr = copy_result.caption_tr
            if not title_tr:
                title_tr = copy_result.title_tr
        else:
            bundle = build_carousel_copy_bundle(
                artworks,
                theme_title=resolved_theme,
                allow_gemini=use_gemini,
            )

        handle = str(raw.get("handle") or "@artfolio.db")
        package_id = f"pkg-{uuid4().hex[:8]}"
        pkg_dir = self._package_dir(package_id)
        slides_dir = pkg_dir / "slides"
        tmp_slides = pkg_dir / f".slides_tmp_{uuid4().hex[:8]}"

        try:
            slide_names = _render_slides_into(
                artworks,
                headline=bundle.cover_headline or resolved_theme,
                cover_template=resolved_cover,  # type: ignore[arg-type]
                palette=resolved_palette,  # type: ignore[arg-type]
                handle=handle,
                target_dir=tmp_slides,
                slide_style=resolved_slide_style,  # type: ignore[arg-type]
                topic=topic,
            )
            caption = str(raw.get("caption") or format_carousel_caption(bundle, artworks))
            staged_paths = [tmp_slides / name for name in slide_names]
            preflight = run_carousel_preflight(
                staged_paths,
                caption,
                artworks,
                self._published_ids(),
            )
            now = _utc_now_iso()
            manifest: dict[str, Any] = {
                "id": package_id,
                "status": "draft",
                "theme_title": resolved_theme,
                "title_tr": title_tr,
                "cover_template": resolved_cover,
                "palette": resolved_palette,
                "slide_style": resolved_slide_style,
                "handle": handle,
                "artworks": artworks,
                "copy_bundle": _bundle_to_dict(bundle),
                "caption": caption,
                "caption_tr": caption_tr,
                "slides": slide_names,
                "preflight": _preflight_to_dict(preflight),
                "use_gemini": use_gemini,
                "sync_ready": False,
                "created_at": now,
                "updated_at": now,
                "approved_at": None,
                "replaced_by": None,
                "revision": 1,
            }
            if topic is not None:
                manifest["topic"] = copy.deepcopy(topic)
                editorial = self._evaluate_editorial_quality(
                    manifest,
                    staged_paths,
                    preflight_passed=preflight.passed,
                )
                if editorial is not None:
                    manifest["editorial_quality"] = editorial
            tmp_slides.rename(slides_dir)
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)
        except Exception:
            if pkg_dir.exists():
                shutil.rmtree(pkg_dir, ignore_errors=True)
            raise

    def generate_drafts(
        self,
        *,
        count: int = 1,
        use_gemini: bool = False,
        theme_title: str = "",
        topic_id: str | None = None,
        cover_template: CoverTemplate | None = None,
        palette: PaletteMode | None = None,
        slide_style: SlideStyle = "auto",
    ) -> list[dict[str, Any]]:
        if not isinstance(use_gemini, bool):
            raise StudioError(400, "use_gemini must be a boolean.")
        if type(count) is not int or not (1 <= count <= MAX_GENERATE_COUNT):
            raise StudioError(400, f"count must be an integer between 1 and {MAX_GENERATE_COUNT}.")
        with self._lock:
            seen_ids: set[str] = {
                str(art[key]).strip()
                for pkg in self.list_packages()
                if pkg.get("status") in {"draft", "approved"}
                for art in pkg.get("artworks", [])
                for key in ("id", "canonical_id", "artwork_id")
                if art.get(key) and str(art[key]).strip()
            }
            generated: list[dict[str, Any]] = []
            for _ in range(count):
                pkg = self._create_draft_package(
                    use_gemini=use_gemini,
                    theme_title=theme_title,
                    topic_id=topic_id,
                    cover_template=cover_template,
                    palette=palette,
                    slide_style=slide_style,
                    exclude_ids=set(seen_ids),
                )
                generated.append(pkg)
                for art in pkg.get("artworks", []):
                    for key in ("id", "canonical_id", "artwork_id"):
                        if art.get(key) and str(art[key]).strip():
                            seen_ids.add(str(art[key]).strip())
            return generated

    def _atomic_rerender_package(
        self,
        package_id: str,
        *,
        artworks: list[dict[str, Any]],
        cover_template: CoverTemplate,
        palette: PaletteMode,
        bundle: CarouselCopyBundle,
        manifest: dict[str, Any],
        slide_style: SlideStyle | None = None,
        caption_override: str | None = None,
        caption_tr_override: str | None = None,
        theme_title_override: str | None = None,
        render_cover: bool = True,
        render_inner_indices: set[int] | None = None,
        skip_slide_render: bool = False,
        per_slide_styles: dict[int, SlideStyle] | None = None,
    ) -> dict[str, Any]:
        pkg_dir = self._package_dir(package_id)
        slides_dir = pkg_dir / "slides"
        effective_slide_style: SlideStyle = (
            slide_style
            if slide_style is not None
            else str(manifest.get("slide_style") or "auto")  # type: ignore[assignment]
        )
        topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else None
        caption = (
            caption_override
            if caption_override is not None
            else format_carousel_caption(bundle, artworks)
        )

        if skip_slide_render:
            slide_names = list(manifest.get("slides", []))
            staged_paths = [slides_dir / name for name in slide_names]
            preflight = run_carousel_preflight(
                staged_paths,
                caption,
                artworks,
                self._published_ids(),
            )
            updated = copy.deepcopy(manifest)
            updated["artworks"] = artworks
            updated["cover_template"] = cover_template
            updated["palette"] = palette
            updated["slide_style"] = effective_slide_style
            updated["copy_bundle"] = _bundle_to_dict(bundle)
            updated["caption"] = caption
            if caption_tr_override is not None:
                updated["caption_tr"] = caption_tr_override
            if theme_title_override is not None:
                updated["theme_title"] = theme_title_override
            updated["preflight"] = _preflight_to_dict(preflight)
            editorial = self._evaluate_editorial_quality(
                updated,
                staged_paths,
                preflight_passed=preflight.passed,
            )
            if editorial is not None:
                updated["editorial_quality"] = editorial
            updated["updated_at"] = _utc_now_iso()
            updated["revision"] = int(manifest.get("revision", 1)) + 1
            if updated.get("status") == "approved":
                updated["status"] = "draft"
                updated["sync_ready"] = False
                updated["approved_at"] = None
            _atomic_write_json(self._manifest_path(package_id), updated)
            return self._public_package(updated)

        tmp_slides = pkg_dir / f".slides_tmp_{uuid4().hex[:8]}"
        backup_slides = pkg_dir / f".slides_bak_{uuid4().hex[:8]}"

        try:
            slide_names = _render_slides_into(
                artworks,
                headline=bundle.cover_headline or str(manifest.get("theme_title") or ""),
                cover_template=cover_template,
                palette=palette,
                handle=str(manifest.get("handle") or "@artfolio.db"),
                target_dir=tmp_slides,
                slide_style=effective_slide_style,
                topic=topic,
                existing_slides_dir=slides_dir if slides_dir.exists() else None,
                render_cover=render_cover,
                render_inner_indices=render_inner_indices,
                per_slide_styles=per_slide_styles,
            )
            staged_paths = [tmp_slides / name for name in slide_names]
            preflight = run_carousel_preflight(
                staged_paths,
                caption,
                artworks,
                self._published_ids(),
            )

            updated = copy.deepcopy(manifest)
            updated["artworks"] = artworks
            updated["cover_template"] = cover_template
            updated["palette"] = palette
            updated["slide_style"] = effective_slide_style
            updated["copy_bundle"] = _bundle_to_dict(bundle)
            updated["caption"] = caption
            if caption_tr_override is not None:
                updated["caption_tr"] = caption_tr_override
            if theme_title_override is not None:
                updated["theme_title"] = theme_title_override
            updated["slides"] = slide_names
            updated["preflight"] = _preflight_to_dict(preflight)
            editorial = self._evaluate_editorial_quality(
                updated,
                staged_paths,
                preflight_passed=preflight.passed,
            )
            if editorial is not None:
                updated["editorial_quality"] = editorial
            updated["updated_at"] = _utc_now_iso()
            updated["revision"] = int(manifest.get("revision", 1)) + 1
            if updated.get("status") == "approved":
                updated["status"] = "draft"
                updated["sync_ready"] = False
                updated["approved_at"] = None

            if slides_dir.exists():
                slides_dir.rename(backup_slides)
            try:
                tmp_slides.rename(slides_dir)
                _atomic_write_json(self._manifest_path(package_id), updated)
            except Exception:
                if slides_dir.exists():
                    shutil.rmtree(slides_dir, ignore_errors=True)
                if backup_slides.exists():
                    backup_slides.rename(slides_dir)
                raise
            finally:
                if backup_slides.exists():
                    shutil.rmtree(backup_slides, ignore_errors=True)

            return self._public_package(updated)
        finally:
            if tmp_slides.exists():
                shutil.rmtree(tmp_slides, ignore_errors=True)

    def approve_package(self, package_id: str) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            slides_dir = self.package_slides_dir(package_id)
            slide_paths = [slides_dir / name for name in manifest.get("slides", [])]
            preflight = run_carousel_preflight(
                slide_paths,
                str(manifest.get("caption") or ""),
                manifest.get("artworks", []),
                self._published_ids(),
            )
            preflight_dict = _preflight_to_dict(preflight)
            manifest["preflight"] = preflight_dict
            editorial = self._evaluate_editorial_quality(
                manifest,
                slide_paths,
                preflight_passed=preflight.passed,
            )
            if editorial is not None:
                manifest["editorial_quality"] = editorial
            manifest["updated_at"] = _utc_now_iso()

            if not preflight.passed:
                manifest["sync_ready"] = False
                _atomic_write_json(self._manifest_path(package_id), manifest)
                err_payload: dict[str, Any] = {
                    "error": "Preflight validation failed.",
                    "preflight": preflight_dict,
                    "violations": list(preflight.errors),
                }
                if editorial is not None:
                    err_payload["editorial_quality"] = editorial
                raise StudioError(
                    422,
                    "Preflight validation failed.",
                    payload=err_payload,
                )

            if editorial is not None and not editorial["passed"]:
                manifest["sync_ready"] = False
                _atomic_write_json(self._manifest_path(package_id), manifest)
                raise StudioError(
                    422,
                    "Editorial quality gate failed.",
                    payload={
                        "error": "Editorial quality gate failed.",
                        "preflight": preflight_dict,
                        "editorial_quality": editorial,
                        "violations": list(editorial.get("blocking_reasons") or []),
                    },
                )

            manifest["status"] = "approved"
            manifest["sync_ready"] = True
            manifest["approved_at"] = _utc_now_iso()
            if self._on_approve is not None:
                self._on_approve(copy.deepcopy(manifest), self._package_dir(package_id))
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def reject_package(self, package_id: str, *, use_gemini: bool = False) -> dict[str, Any]:
        if not isinstance(use_gemini, bool):
            raise StudioError(400, "use_gemini must be a boolean.")
        with self._lock:
            manifest = self._load_manifest(package_id)
            excluded = {str(a.get("id") or "") for a in manifest.get("artworks", []) if a.get("id")}
            replacement = self._create_draft_package(
                use_gemini=use_gemini,
                cover_template=manifest.get("cover_template", "hero_triptych"),
                palette=manifest.get("palette", "light"),
                slide_style=manifest.get("slide_style", "auto"),
                exclude_ids=excluded,
            )
            manifest["status"] = "rejected"
            manifest["sync_ready"] = False
            manifest["replaced_by"] = replacement["id"]
            manifest["updated_at"] = _utc_now_iso()
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return {
                "rejected": self._public_package(manifest),
                "replacement": replacement,
            }

    def _resolve_artwork_index(self, artworks: list[dict[str, Any]], payload: dict[str, Any], verb: str) -> int:
        if "artwork_id" in payload:
            target_id = str(payload["artwork_id"])
            match_idx = next(
                (i for i, a in enumerate(artworks) if str(a.get("id")) == target_id),
                None,
            )
            if match_idx is None:
                raise StudioError(404, f"Artwork not found in package: {target_id}")
            return match_idx
        if "index" in payload:
            idx = payload["index"]
            if type(idx) is not int or not (0 <= idx < len(artworks)):
                raise StudioError(400, "Invalid artwork index.")
            return idx
        raise StudioError(400, f"{verb} requires artwork_id or index.")

    def _find_replacement_artwork(
        self,
        manifest: dict[str, Any],
        artworks: list[dict[str, Any]],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        explicit = payload.get("replacement")
        if isinstance(explicit, dict) and explicit:
            return _normalize_artwork_metadata(explicit)

        current_ids = {
            str(a.get(k)).strip()
            for a in artworks
            for k in ("id", "canonical_id", "artwork_id")
            if a.get(k) and str(a.get(k)).strip()
        }
        excluded_ids = set(self._published_ids())
        topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else {
            "topic_id": manifest.get("id", "studio_topic"),
            "title_en": manifest.get("theme_title", ""),
        }

        if self._replacement_provider is not None:
            candidate = _call_with_supported_kwargs(
                self._replacement_provider,
                topic=topic,
                current_ids=current_ids,
                excluded_ids=excluded_ids,
                package=manifest,
            )
            if isinstance(candidate, dict) and candidate:
                return _normalize_artwork_metadata(candidate)

        if self._local_artworks_provider is not None:
            candidates = self._local_artworks_provider()
            suggested = suggest_replacement_artwork(
                topic,
                current_ids=current_ids,
                candidates=candidates,
                excluded_ids=excluded_ids,
            )
            if isinstance(suggested, dict) and suggested:
                return _normalize_artwork_metadata(suggested)

        raise StudioError(404, "No matching replacement artwork available for this topic.")

    def update_slides(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            artworks: list[dict[str, Any]] = copy.deepcopy(manifest.get("artworks", []))
            action = str(payload.get("action") or "").strip().lower()

            if action == "remove":
                match_idx = self._resolve_artwork_index(artworks, payload, "Remove")
                new_artworks = artworks[:match_idx] + artworks[match_idx + 1 :]
                if len(new_artworks) < MIN_CAROUSEL_ARTWORKS:
                    raise StudioError(
                        400,
                        f"At least {MIN_CAROUSEL_ARTWORKS} artworks are required in a carousel.",
                    )
            elif action == "reorder":
                if "order" in payload:
                    order = payload["order"]
                    if not isinstance(order, list) or len(order) != len(artworks):
                        raise StudioError(400, "Reorder requires a full list of artwork IDs.")
                    by_id = {str(a.get("id")): a for a in artworks}
                    order_ids = [str(item) for item in order]
                    if len(set(order_ids)) != len(artworks) or set(order_ids) != set(by_id.keys()):
                        raise StudioError(400, "Reorder list must match current package artwork IDs.")
                    new_artworks = [by_id[aid] for aid in order_ids]
                elif "from_index" in payload and "to_index" in payload:
                    from_idx = payload["from_index"]
                    to_idx = payload["to_index"]
                    if (
                        type(from_idx) is not int
                        or type(to_idx) is not int
                        or not (0 <= from_idx < len(artworks))
                        or not (0 <= to_idx < len(artworks))
                    ):
                        raise StudioError(400, "Invalid reorder indices.")
                    new_artworks = list(artworks)
                    moved = new_artworks.pop(from_idx)
                    new_artworks.insert(to_idx, moved)
                else:
                    raise StudioError(400, "Reorder requires order or from_index/to_index.")
            elif action == "replace":
                target_idx = self._resolve_artwork_index(artworks, payload, "Replace")
                replacement = self._find_replacement_artwork(manifest, artworks, payload)
                new_artworks = list(artworks)
                new_artworks[target_idx] = replacement
            else:
                raise StudioError(
                    400,
                    "Unsupported slide action; expected 'remove', 'reorder', or 'replace'.",
                )

            bundle = _bundle_from_dict(manifest["copy_bundle"])
            return self._atomic_rerender_package(
                package_id,
                artworks=new_artworks,
                cover_template=manifest.get("cover_template", "hero_triptych"),
                palette=manifest.get("palette", "light"),
                bundle=bundle,
                manifest=manifest,
            )

    def update_style(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            raw_cover = (
                payload["cover_template"]
                if "cover_template" in payload and payload["cover_template"] is not None
                else payload.get("cover_family")
            )
            has_template = raw_cover is not None
            has_palette = "palette" in payload and payload["palette"] is not None
            has_slide_style = "slide_style" in payload and payload["slide_style"] is not None
            has_headline = "cover_headline" in payload and payload["cover_headline"] is not None
            has_caption = "caption" in payload and payload["caption"] is not None
            has_caption_tr = "caption_tr" in payload and payload["caption_tr"] is not None

            if not (has_template or has_palette or has_slide_style or has_headline or has_caption or has_caption_tr):
                raise StudioError(
                    400,
                    "Provide cover_template, palette, slide_style, cover_headline, or caption.",
                )

            prev_cover = str(manifest.get("cover_template", "hero_triptych"))
            prev_palette = str(manifest.get("palette", "light"))
            prev_slide_style = str(manifest.get("slide_style", "auto"))

            cover_template = str(raw_cover) if has_template else prev_cover
            palette = str(payload["palette"]) if has_palette else prev_palette
            slide_style = str(payload["slide_style"]) if has_slide_style else prev_slide_style

            if cover_template not in VALID_COVER_TEMPLATES:
                raise StudioError(400, f"Unsupported cover_template: {cover_template}")
            if palette not in PALETTES:
                raise StudioError(400, f"Unsupported palette: {palette}")
            if slide_style not in VALID_SLIDE_STYLES:
                raise StudioError(400, f"Unsupported slide_style: {slide_style}")

            bundle = _bundle_from_dict(manifest["copy_bundle"])
            theme_title_override: str | None = None
            if has_headline:
                new_headline = str(payload["cover_headline"]).strip()
                if not new_headline:
                    raise StudioError(400, "cover_headline cannot be empty.")
                bundle = replace(bundle, cover_headline=new_headline)
                theme_title_override = new_headline

            caption_override: str | None = None
            if has_caption:
                caption_override = str(payload["caption"])
            elif manifest.get("caption") and not has_headline:
                caption_override = str(manifest["caption"])

            caption_tr_override = str(payload["caption_tr"]) if has_caption_tr else None

            palette_changed = palette != prev_palette
            cover_changed = palette_changed or cover_template != prev_cover or has_headline
            inner_changed = palette_changed or slide_style != prev_slide_style
            skip_slide_render = not cover_changed and not inner_changed
            render_inner_indices: set[int] | None = None if inner_changed else set()

            return self._atomic_rerender_package(
                package_id,
                artworks=copy.deepcopy(manifest.get("artworks", [])),
                cover_template=cover_template,  # type: ignore[arg-type]
                palette=palette,  # type: ignore[arg-type]
                slide_style=slide_style,  # type: ignore[arg-type]
                bundle=bundle,
                manifest=manifest,
                caption_override=caption_override,
                caption_tr_override=caption_tr_override,
                theme_title_override=theme_title_override,
                render_cover=cover_changed,
                render_inner_indices=render_inner_indices,
                skip_slide_render=skip_slide_render,
            )

    def regenerate_package(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            mode = str(payload.get("mode") or "").strip().lower()
            artworks: list[dict[str, Any]] = copy.deepcopy(manifest.get("artworks", []))
            bundle = _bundle_from_dict(manifest["copy_bundle"])
            current_cover = str(manifest.get("cover_template", "hero_triptych"))
            current_palette = str(manifest.get("palette", "light"))
            current_slide_style = str(manifest.get("slide_style", "auto"))

            if mode == "cover_only":
                raw_cover = payload.get("cover_template") or payload.get("cover_family")
                if raw_cover is not None:
                    next_cover = str(raw_cover)
                else:
                    if current_cover in V2_COVER_FAMILIES:
                        next_idx = (V2_COVER_FAMILIES.index(current_cover) + 1) % len(V2_COVER_FAMILIES)
                        next_cover = V2_COVER_FAMILIES[next_idx]
                    else:
                        next_cover = V2_COVER_FAMILIES[0]
                if next_cover not in VALID_COVER_TEMPLATES:
                    raise StudioError(400, f"Unsupported cover_template: {next_cover}")
                return self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=next_cover,  # type: ignore[arg-type]
                    palette=current_palette,  # type: ignore[arg-type]
                    slide_style=current_slide_style,  # type: ignore[arg-type]
                    bundle=bundle,
                    manifest=manifest,
                    caption_override=str(manifest.get("caption") or ""),
                    render_cover=True,
                    render_inner_indices=set(),
                )

            if mode == "caption_only":
                use_gemini = payload.get("use_gemini", False)
                if not isinstance(use_gemini, bool):
                    raise StudioError(400, "use_gemini must be a boolean.")
                topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else {
                    "topic_id": manifest.get("id", "studio_topic"),
                    "title_en": manifest.get("theme_title", "Works from Museum Collections"),
                    "title_tr": manifest.get("title_tr") or manifest.get("theme_title", ""),
                    "category": "visual_collection",
                    "format_type": "A",
                    "description_en": manifest.get("theme_title", ""),
                    "description_tr": manifest.get("title_tr") or "",
                }
                caption_result = build_curatorial_caption_bundle(
                    topic,
                    artworks,
                    allow_gemini=use_gemini,
                )
                return self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=current_cover,  # type: ignore[arg-type]
                    palette=current_palette,  # type: ignore[arg-type]
                    slide_style=current_slide_style,  # type: ignore[arg-type]
                    bundle=caption_result.bundle,
                    manifest=manifest,
                    caption_override=caption_result.caption_en,
                    caption_tr_override=caption_result.caption_tr,
                    skip_slide_render=True,
                )

            if mode == "single_slide":
                slide_index = payload.get("slide_index")
                if type(slide_index) is not int or not (1 <= slide_index <= len(artworks)):
                    raise StudioError(
                        400,
                        f"slide_index must be an integer between 1 and {len(artworks)}.",
                    )
                req_style = str(payload.get("slide_style") or current_slide_style)
                if req_style not in VALID_SLIDE_STYLES:
                    raise StudioError(400, f"Unsupported slide_style: {req_style}")
                return self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=current_cover,  # type: ignore[arg-type]
                    palette=current_palette,  # type: ignore[arg-type]
                    slide_style=current_slide_style,  # type: ignore[arg-type]
                    bundle=bundle,
                    manifest=manifest,
                    caption_override=str(manifest.get("caption") or ""),
                    render_cover=False,
                    render_inner_indices={slide_index},
                    per_slide_styles={slide_index: req_style},  # type: ignore[dict-item]
                )

            if mode == "alt_covers":
                candidates = [fam for fam in V2_COVER_FAMILIES if fam != current_cover]
                chosen_families = candidates[:3]
                slides_dir = self.package_slides_dir(package_id)
                slides_dir.mkdir(parents=True, exist_ok=True)
                topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else None
                cover_kwargs = _cover_kwargs_from_topic(topic)
                headline = bundle.cover_headline or str(manifest.get("theme_title") or "")
                handle = str(manifest.get("handle") or "@artfolio.db")
                alt_ver = uuid4().hex[:6]
                alternatives: list[dict[str, str]] = []
                for idx, fam in enumerate(chosen_families, start=1):
                    fname = f"alt_cover_{idx}.jpg"
                    target_path = slides_dir / fname
                    tmp_path = slides_dir / f".{fname}.{uuid4().hex[:6]}.tmp"
                    try:
                        img = render_cover_slide(
                            artworks,
                            headline,
                            template=fam,  # type: ignore[arg-type]
                            palette=current_palette,  # type: ignore[arg-type]
                            handle=handle,
                            **cover_kwargs,
                        )
                        img.save(tmp_path, format="JPEG", quality=92, optimize=True)
                        os.replace(tmp_path, target_path)
                    finally:
                        if tmp_path.exists():
                            tmp_path.unlink(missing_ok=True)
                    alternatives.append(
                        {
                            "cover_template": fam,
                            "filename": fname,
                            "url": f"/api/packages/{package_id}/slides/{fname}?v={alt_ver}",
                        }
                    )
                return {
                    "package_id": package_id,
                    "alternatives": alternatives,
                }

            raise StudioError(
                400,
                "Unsupported regenerate mode; expected 'cover_only', 'caption_only', 'single_slide', or 'alt_covers'.",
            )


def render_studio_html() -> str:
    """Return the self-contained 1-page Studio HTML/CSS/JS application."""
    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Artfolio · Carousel Stüdyosu</title>
<style>
  :root {{
    --dark-bar: #1a1816;
    --dark-rail: #1f1c19;
    --dark-border: #332e29;
    --dark-ink: #f3ece0;
    --dark-muted: #a69c8e;
    --gold: #c49a52;
    --gold-deep: #9c7738;
    --gold-soft: rgba(196, 154, 82, 0.16);
    --bg: #f1eae0;
    --panel: #faf6ef;
    --card: #ffffff;
    --ink: #241f1a;
    --muted: #6e655b;
    --border: #dfd5c6;
    --ok: #256442;
    --ok-bg: #e4f3ea;
    --ok-border: #b6dec5;
    --bad: #9e2f2b;
    --bad-bg: #fae9e8;
    --bad-border: #ebbdbc;
    --serif: "Iowan Old Style", "Palatino Linotype", "Book Antiqua", Georgia, serif;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ height: 100%; }}
  body {{
    margin: 0;
    font-family: var(--sans);
    background: var(--dark-bar);
    color: var(--ink);
    line-height: 1.45;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }}

  /* Top dark atelier header */
  .topbar {{
    height: 58px;
    background: linear-gradient(90deg, #171513 0%, #231f1b 55%, #2b241d 100%);
    border-bottom: 1px solid var(--dark-border);
    padding: 0 22px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-shrink: 0;
    color: var(--dark-ink);
  }}
  .brand {{
    display: flex;
    align-items: baseline;
    gap: 12px;
  }}
  .brand h1 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 24px;
    font-weight: 500;
    letter-spacing: 0.03em;
    color: #f6efe2;
  }}
  .brand .sep {{ color: #5b5247; font-weight: 300; }}
  .brand small {{
    font-family: var(--serif);
    font-style: italic;
    font-size: 14px;
    color: var(--dark-muted);
  }}
  .top-nav {{
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  .top-pill {{
    background: rgba(196, 154, 82, 0.16);
    border: 1px solid rgba(196, 154, 82, 0.45);
    color: #f3dfb7;
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 500;
    letter-spacing: 0.02em;
  }}
  .top-right {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .status-badge {{
    font-size: 12px;
    font-weight: 600;
    padding: 5px 12px;
    border-radius: 999px;
    border: 1px solid var(--dark-border);
    background: rgba(255,255,255,0.06);
    color: var(--dark-ink);
  }}
  .status-badge.ok {{ background: rgba(37, 100, 66, 0.28); border-color: #3c8f62; color: #b9f0d0; }}
  .status-badge.bad {{ background: rgba(158, 47, 43, 0.30); border-color: #c25550; color: #f8c6c4; }}

  #error-banner {{
    display: none;
    background: var(--bad-bg);
    color: var(--bad);
    padding: 9px 20px;
    border-bottom: 1px solid var(--bad-border);
    font-size: 13px;
    flex-shrink: 0;
  }}

  /* Workspace shell */
  .shell {{
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: 176px 270px minmax(360px, 1fr) 410px;
    background: var(--bg);
  }}
  @media (max-width: 1200px) {{
    body {{ overflow: auto; }}
    .shell {{ grid-template-columns: 1fr; height: auto; }}
  }}

  /* Left dark navigation rail */
  .rail {{
    background: var(--dark-rail);
    border-right: 1px solid var(--dark-border);
    padding: 18px 10px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    color: var(--dark-muted);
  }}
  .rail-btn {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    width: 100%;
    text-align: left;
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid transparent;
    background: transparent;
    color: #c9bfb0;
    font-size: 13px;
    cursor: pointer;
    transition: background 0.15s ease, color 0.15s ease;
  }}
  .rail-btn:hover {{ background: rgba(255,255,255,0.05); color: #fff; }}
  .rail-btn.active {{
    background: var(--gold-soft);
    border-color: rgba(196, 154, 82, 0.42);
    color: #f6e3be;
    font-weight: 600;
  }}
  .rail-count {{
    font-size: 11px;
    padding: 1px 7px;
    border-radius: 999px;
    background: rgba(255,255,255,0.10);
    color: #e8decb;
  }}
  .rail-foot {{
    margin-top: auto;
    padding: 12px 10px 4px;
    border-top: 1px solid var(--dark-border);
    font-size: 11px;
    color: #82786c;
    line-height: 1.5;
  }}

  /* Packages column */
  .col-packages {{
    background: var(--panel);
    border-right: 1px solid var(--border);
    padding: 18px 14px;
    display: flex;
    flex-direction: column;
    min-height: 0;
  }}
  .col-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 14px;
  }}
  .col-head h2 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 20px;
    font-weight: 500;
  }}
  .btn-gold {{
    background: linear-gradient(180deg, #b88f4c 0%, #967135 100%);
    color: #fffaf0;
    border: 1px solid #8a662e;
    border-radius: 7px;
    padding: 6px 11px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }}
  .btn-gold:hover {{ filter: brightness(1.06); }}
  .pkg-list {{
    display: flex;
    flex-direction: column;
    gap: 10px;
    overflow-y: auto;
    padding-right: 2px;
  }}
  .pkg-item {{
    display: flex;
    gap: 10px;
    align-items: center;
    width: 100%;
    text-align: left;
    padding: 9px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--card);
    cursor: pointer;
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
  }}
  .pkg-item:hover {{ border-color: var(--gold); }}
  .pkg-item.active {{
    border-color: var(--gold-deep);
    box-shadow: 0 0 0 1px var(--gold-deep), 0 4px 14px rgba(36, 31, 26, 0.08);
    background: #fffdf9;
  }}
  .pkg-thumb {{
    width: 44px;
    height: 55px;
    border-radius: 5px;
    object-fit: cover;
    background: #231f1b;
    flex-shrink: 0;
    border: 1px solid var(--border);
  }}
  .pkg-body {{ flex: 1; min-width: 0; }}
  .pkg-title-txt {{
    font-family: var(--serif);
    font-size: 14px;
    font-weight: 600;
    color: var(--ink);
    line-height: 1.25;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }}
  .pkg-meta {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 11px;
    color: var(--muted);
    margin-top: 6px;
  }}
  .mini-badge {{
    font-size: 10px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
  }}
  .mini-badge.ok {{ background: var(--ok-bg); color: var(--ok); }}
  .mini-badge.bad {{ background: var(--bad-bg); color: var(--bad); }}

  /* Center preview stage */
  .col-stage {{
    background: radial-gradient(circle at 50% 35%, #f7f2e9 0%, #ebe3d5 100%);
    padding: 20px 24px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-height: 0;
    overflow-y: auto;
  }}
  .stage-wrap {{
    position: relative;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 14px;
    width: 100%;
    max-width: 480px;
  }}
  .nav-circle {{
    width: 36px;
    height: 36px;
    border-radius: 50%;
    border: 1px solid rgba(36, 31, 26, 0.22);
    background: rgba(29, 26, 23, 0.86);
    color: #f5ede0;
    font-size: 18px;
    line-height: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    flex-shrink: 0;
    transition: transform 0.12s ease, background 0.15s ease;
  }}
  .nav-circle:hover {{ background: #12100e; transform: scale(1.05); }}
  .phone-frame {{
    width: 100%;
    max-width: 390px;
    aspect-ratio: 4 / 5;
    background: #1b1815;
    border-radius: 14px;
    overflow: hidden;
    border: 1px solid rgba(36, 31, 26, 0.18);
    box-shadow: 0 18px 42px rgba(28, 22, 16, 0.22);
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .phone-frame img {{ width: 100%; height: 100%; object-fit: contain; display: block; }}
  .stage-counter {{
    margin-top: 10px;
    font-size: 12px;
    color: var(--muted);
    letter-spacing: 0.04em;
  }}
  .thumbs {{
    display: flex;
    gap: 10px;
    justify-content: center;
    flex-wrap: wrap;
    margin-top: 12px;
  }}
  .thumb-slot {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    cursor: pointer;
  }}
  .thumb-slot img {{
    width: 54px;
    height: 68px;
    object-fit: cover;
    border-radius: 6px;
    border: 2px solid transparent;
    box-shadow: 0 2px 6px rgba(0,0,0,0.12);
    transition: border-color 0.15s ease, transform 0.12s ease;
  }}
  .thumb-slot img.active {{ border-color: var(--gold-deep); transform: translateY(-2px); }}
  .thumb-num {{ font-size: 11px; color: var(--muted); font-weight: 600; }}
  .thumb-slot.active .thumb-num {{ color: var(--ink); }}

  /* Right inspector */
  .col-inspector {{
    background: var(--panel);
    border-left: 1px solid var(--border);
    padding: 18px 18px 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
    min-height: 0;
    overflow-y: auto;
  }}
  .insp-header {{
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
  }}
  .insp-header h2 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 19px;
    font-weight: 600;
    line-height: 1.25;
  }}
  .pill {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 4px 11px;
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
  }}
  .pill.ok {{ background: var(--ok-bg); color: var(--ok); border-color: var(--ok-border); }}
  .pill.bad {{ background: var(--bad-bg); color: var(--bad); border-color: var(--bad-border); }}

  .card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
  }}
  .card-title {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin: 0 0 10px;
    font-size: 13px;
    font-weight: 700;
    color: var(--ink);
    letter-spacing: 0.01em;
  }}
  .style-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    align-items: end;
  }}
  .style-grid-bottom {{
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 8px;
    align-items: end;
    margin-top: 8px;
  }}
  .regen-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 10px;
  }}
  .btn-subtle {{
    background: #f5efe4;
    border: 1px solid var(--border);
    color: var(--ink);
    font-size: 11.5px;
    font-weight: 600;
    padding: 5px 9px;
    border-radius: 6px;
  }}
  .btn-subtle:hover {{ border-color: var(--gold); background: #efe6d7; }}
  .alt-covers-strip {{
    display: none;
    grid-template-columns: repeat(3, 1fr);
    gap: 8px;
    margin-top: 10px;
  }}
  .alt-covers-strip.visible {{ display: grid; }}
  .alt-cover-card {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    padding: 5px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: #faf6ef;
    cursor: pointer;
  }}
  .alt-cover-card:hover {{ border-color: var(--gold-deep); background: #fffdf8; }}
  .alt-cover-card img {{
    width: 100%;
    aspect-ratio: 4 / 5;
    object-fit: cover;
    border-radius: 5px;
    display: block;
  }}
  .alt-cover-card span {{
    font-size: 10.5px;
    font-weight: 600;
    color: var(--ink);
    text-align: center;
  }}
  .badge-group {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    justify-content: flex-end;
  }}
  .tab-bar {{
    display: inline-flex;
    gap: 4px;
    background: #efe7da;
    padding: 2px;
    border-radius: 7px;
  }}
  .tab-btn {{
    border: none;
    background: transparent;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    border-radius: 5px;
  }}
  .tab-btn.active {{
    background: var(--card);
    color: var(--ink);
    box-shadow: 0 1px 2px rgba(0,0,0,0.08);
  }}
  .art-reason {{
    font-size: 11px;
    color: #5b5145;
    margin-top: 2px;
    line-height: 1.3;
  }}
  .art-badges {{
    display: flex;
    align-items: center;
    gap: 6px;
    margin-top: 3px;
    flex-wrap: wrap;
  }}
  .art-tag {{
    font-size: 10px;
    font-weight: 600;
    padding: 1px 6px;
    border-radius: 999px;
    background: #eee6d8;
    color: #5e5346;
  }}
  .art-link {{
    font-size: 10.5px;
    color: var(--gold-deep);
    text-decoration: none;
    font-weight: 600;
  }}
  .art-link:hover {{ text-decoration: underline; }}

  /* Full-width alternate views (Konu Keşfi & Grid Önizleme) */
  .shell.alt-view {{
    grid-template-columns: 176px 1fr;
  }}
  .alt-panel {{
    display: none;
    background: var(--bg);
    padding: 22px 28px;
    overflow-y: auto;
    min-height: 0;
  }}
  .alt-panel.active {{ display: block; }}
  .alt-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 16px;
    flex-wrap: wrap;
  }}
  .alt-head h2 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 24px;
    font-weight: 500;
  }}
  .topic-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
    gap: 14px;
  }}
  .topic-card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 11px;
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .topic-top {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }}
  .topic-cat {{
    font-size: 10.5px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--gold-deep);
  }}
  .topic-title-en {{
    font-family: var(--serif);
    font-size: 16px;
    font-weight: 600;
    color: var(--ink);
  }}
  .topic-title-tr {{
    font-size: 13px;
    color: var(--muted);
  }}
  .topic-desc {{
    font-size: 12px;
    color: #5a5248;
    line-height: 1.4;
  }}
  .topic-foot {{
    margin-top: auto;
    padding-top: 8px;
    border-top: 1px solid #efe7da;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .grid-stage {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 14px;
  }}
  .grid-frame {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px;
    box-shadow: 0 12px 32px rgba(28, 22, 16, 0.14);
    max-width: 680px;
    width: 100%;
  }}
  .grid-frame img {{
    width: 100%;
    height: auto;
    display: block;
    border-radius: 8px;
  }}
  .field label {{
    display: block;
    font-size: 11px;
    color: var(--muted);
    margin-bottom: 4px;
    font-weight: 600;
  }}
  select, button {{
    font: inherit;
    font-size: 13px;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: var(--card);
    color: var(--ink);
    padding: 7px 10px;
  }}
  select {{ width: 100%; }}
  button {{ cursor: pointer; }}
  button:disabled {{ opacity: 0.42; cursor: not-allowed; }}
  .swatch-row {{
    display: flex;
    gap: 4px;
    margin-top: 6px;
  }}
  .swatch {{
    width: 14px;
    height: 14px;
    border-radius: 3px;
    border: 1px solid rgba(0,0,0,0.14);
  }}

  .artwork-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 7px 8px;
    border: 1px solid var(--border);
    border-radius: 8px;
    margin-bottom: 6px;
    background: #fcfaf6;
  }}
  .art-left {{
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
  }}
  .art-mini {{
    width: 34px;
    height: 42px;
    border-radius: 4px;
    object-fit: cover;
    border: 1px solid var(--border);
    background: #221f1c;
    flex-shrink: 0;
  }}
  .art-info {{ min-width: 0; }}
  .art-title {{
    font-size: 13px;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .art-sub {{
    font-size: 11px;
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .art-actions {{
    display: flex;
    gap: 4px;
    flex-shrink: 0;
  }}
  .icon-btn {{
    padding: 4px 8px;
    font-size: 12px;
    border-radius: 6px;
    background: var(--card);
  }}
  .icon-btn.del {{ color: var(--bad); border-color: var(--bad-border); }}

  .caption-box {{
    white-space: pre-wrap;
    background: #faf6ef;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 11px 12px;
    font-size: 12.5px;
    line-height: 1.5;
    max-height: 190px;
    overflow-y: auto;
    color: var(--ink);
  }}
  .violations {{
    margin: 8px 0 0;
    padding-left: 18px;
    color: var(--bad);
    font-size: 12px;
  }}
  .action-bar {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    margin-top: 2px;
  }}
  button.approve {{
    background: var(--ok);
    color: #fff;
    border-color: #1f5538;
    font-weight: 600;
    padding: 9px 12px;
  }}
  button.reject {{
    background: var(--bad);
    color: #fff;
    border-color: #842522;
    font-weight: 600;
    padding: 9px 12px;
  }}
  button.approve:hover, button.reject:hover {{ filter: brightness(1.07); }}

  /* Bottom dark footer bar */
  .footerbar {{
    height: 52px;
    background: var(--dark-bar);
    border-top: 1px solid var(--dark-border);
    padding: 0 20px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-shrink: 0;
    color: var(--dark-muted);
    font-size: 12.5px;
  }}
  .foot-status {{
    display: flex;
    align-items: center;
    gap: 18px;
    flex-wrap: wrap;
  }}
  .foot-pill {{
    color: #dfd6c7;
  }}
  .foot-pill.ok {{ color: #8fe0b1; font-weight: 600; }}
  .foot-gen {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .foot-gen label {{
    display: flex;
    align-items: center;
    gap: 6px;
    color: #d7cebf;
    font-size: 12.5px;
  }}
  .foot-gen select {{
    width: auto;
    background: #27231f;
    color: #f5ede0;
    border-color: var(--dark-border);
    padding: 5px 8px;
  }}
</style>
</head>
<body>
{CONFIG_MARKER}
<header class="topbar">
  <div class="brand">
    <h1>Artfolio</h1>
    <span class="sep">|</span>
    <small>Carousel Stüdyosu</small>
  </div>
  <nav class="top-nav">
    <span class="top-pill">Carousel</span>
  </nav>
  <div class="top-right">
    <span class="status-badge" id="top-preflight-badge">Kontrol: -</span>
  </div>
</header>

<div id="error-banner"></div>

<div class="shell" id="studio-shell">
  <aside class="rail">
    <button class="rail-btn active" data-filter="all">
      <span>Projeler</span>
      <span class="rail-count" id="count-all">0</span>
    </button>
    <button class="rail-btn" data-filter="topics">
      <span>Konu Keşfi</span>
      <span class="rail-count" id="count-topics">-</span>
    </button>
    <button class="rail-btn" data-filter="approved">
      <span>Onaylı Kuyruk</span>
      <span class="rail-count" id="count-approved">0</span>
    </button>
    <button class="rail-btn" data-filter="grid">
      <span>Grid Önizleme</span>
      <span class="rail-count">3x3</span>
    </button>
    <button class="rail-btn" data-filter="published">
      <span>Yayınlananlar</span>
      <span class="rail-count" id="count-published">0</span>
    </button>
    <div class="rail-foot">
      Carousel Stüdyosu V2<br>4:5 · Kırpmasız · Sıfır Em-Dash
    </div>
  </aside>

  <section class="alt-panel" id="topics-panel">
    <div class="alt-head">
      <h2>Konu Keşfi</h2>
      <div style="display:flex;gap:8px;align-items:center">
        <select id="topic-category-filter" style="width:auto;min-width:200px">
          <option value="">Tüm Kategoriler</option>
          <option value="artist_focus">Sanatçı Odağı</option>
          <option value="specific_year">Tek Bir Yıl</option>
          <option value="date_range_period">Dönem ve Çağ</option>
          <option value="historical_event">Tarihsel Dönüm Noktası</option>
          <option value="emotion_human">İnsan Duygusu</option>
          <option value="atmosphere_aesthetic">Atmosfer ve Işık</option>
          <option value="shared_motif">Ortak Motif</option>
          <option value="visual_contrast">Görsel Karşılaştırma</option>
          <option value="medium_technique">Teknik ve Malzeme</option>
          <option value="color_palette">Renk ve Pigment</option>
          <option value="place_city">Mekân ve Şehir</option>
        </select>
        <button class="btn-subtle" id="btn-refresh-topics">Yenile</button>
      </div>
    </div>
    <div class="topic-grid" id="topics-grid"></div>
  </section>

  <section class="alt-panel" id="grid-panel">
    <div class="alt-head">
      <h2>Instagram 3x3 Profil Grid Önizleme</h2>
      <button class="btn-subtle" id="btn-refresh-grid">Grid'i Yenile</button>
    </div>
    <div class="grid-stage">
      <div class="grid-frame">
        <img id="grid-preview-img" src="/api/grid" alt="Instagram 3x3 profil grid önizleme">
      </div>
      <small style="color:var(--muted)">Onaylı ve taslak paketlerin kapak görsellerinden oluşturulan 3:4 profil görünümü.</small>
    </div>
  </section>

  <section class="col-packages" id="col-packages">
    <div class="col-head">
      <h2>Paketler</h2>
      <button class="btn-gold" id="btn-new-pkg">+ Yeni Paket</button>
    </div>
    <div id="pkg-list" class="pkg-list"></div>
  </section>

  <section class="col-stage" id="col-stage">
    <div class="stage-wrap">
      <button class="nav-circle" id="btn-prev" title="Önceki slayt">&#8249;</button>
      <div class="phone-frame" id="phone-frame">
        <span style="color:#a69c8e;font-size:13px">Bir taslak seçin veya yeni taslak üretin</span>
      </div>
      <button class="nav-circle" id="btn-next" title="Sonraki slayt">&#8250;</button>
    </div>
    <div class="stage-counter" id="slide-counter">0 / 0</div>
    <div class="thumbs" id="thumbs"></div>
  </section>

  <section class="col-inspector" id="col-inspector">
    <div class="insp-header">
      <h2 id="pkg-title">Paket seçilmedi</h2>
      <div class="badge-group">
        <span class="pill" id="preflight-badge">Teknik Kontrol: -</span>
        <span class="pill" id="editorial-badge" style="display:none">Editoryal: -</span>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>Kapak ve Tasarım Stüdyosu V2</span></div>
      <div class="style-grid">
        <div class="field">
          <label for="cover-template">Kapak Ailesi</label>
          <select id="cover-template">
            <option value="full_bleed">Tam Ekran Görsel</option>
            <option value="editorial_split">Editoryal Bölünmüş</option>
            <option value="diptych">İkili Diptik</option>
            <option value="curated_collage">Küratöryel Kolaj</option>
            <option value="typography_first">Tipografi Odaklı</option>
            <option value="horizontal_cover">Yatay Galeri</option>
            <option value="artist_feature">Sanatçı Vurgusu</option>
            <option value="timeline_cover">Zaman Çizelgesi</option>
            <option value="question_cover">Görsel Soru</option>
            <option value="minimal_gallery">Minimal Galeri</option>
            <option value="hero_triptych">Üçlü Kapak (Klasik)</option>
            <option value="single_editorial">Editoryal Dergi (Klasik)</option>
            <option value="split_duo">İkili Bölünmüş (Klasik)</option>
          </select>
        </div>
        <div class="field">
          <label for="palette-mode">Renk Paleti</label>
          <select id="palette-mode">
            <option value="warm_ivory">Sıcak Fildişi</option>
            <option value="gallery_white">Galeri Beyazı</option>
            <option value="charcoal">Kömür Grisi</option>
            <option value="ink_black">Mürekkep Siyahı</option>
            <option value="deep_burgundy">Derin Bordo</option>
            <option value="midnight_blue">Gece Mavisi</option>
            <option value="muted_olive">Mat Zeytin</option>
            <option value="cool_stone">Soğuk Taş</option>
            <option value="soft_sand">Yumuşak Kum</option>
            <option value="light">Açık Kağıt (Klasik)</option>
            <option value="dark">Koyu Galeri (Klasik)</option>
          </select>
        </div>
      </div>
      <div class="style-grid-bottom">
        <div class="field">
          <label for="slide-style">İç Slayt Stili</label>
          <select id="slide-style">
            <option value="auto">Otomatik</option>
            <option value="full_work">Tam Eser</option>
            <option value="editorial_context">Editoryal Bağlam</option>
            <option value="chronological">Kronolojik</option>
            <option value="detail_callout">Detay Vurgulu</option>
          </select>
        </div>
        <button id="btn-apply-style" class="btn-gold">Uygula</button>
      </div>
      <div class="swatch-row" id="palette-swatches"></div>
      <div class="regen-row">
        <button class="btn-subtle" id="btn-alt-covers">Alternatif Kapaklar</button>
        <button class="btn-subtle" id="btn-regen-cover">Sadece Kapağı Yenile</button>
        <button class="btn-subtle" id="btn-regen-caption">Sadece Caption'ı Yenile</button>
      </div>
      <div class="alt-covers-strip" id="alt-covers-strip"></div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Slaytlar ve Eser Seçkisi</span>
        <small id="slides-count-label" style="color:var(--muted);font-weight:500"></small>
      </div>
      <div id="artworks-list"></div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Açıklama (Caption)</span>
        <div style="display:flex;align-items:center;gap:8px">
          <div class="tab-bar">
            <button class="tab-btn active" id="tab-cap-en" data-lang="en">EN</button>
            <button class="tab-btn" id="tab-cap-tr" data-lang="tr">TR</button>
          </div>
          <small id="caption-len" style="color:var(--muted);font-weight:500"></small>
        </div>
      </div>
      <div class="caption-box" id="caption-box"></div>
      <ul class="violations" id="violations-list"></ul>
    </div>

    <div class="action-bar">
      <button class="approve" id="btn-approve">R2 Kuyruğu İçin Onayla</button>
      <button class="reject" id="btn-reject">Reddet ve Yenisini Üret</button>
    </div>
  </section>
</div>

<footer class="footerbar">
  <div class="foot-status">
    <span class="foot-pill" id="buffer-pill">Kuyruk: 0 / 7</span>
    <span class="foot-pill" id="next-slot-pill">Sonraki yayın: planlanmadı</span>
    <span class="foot-pill" id="last-pub-pill">Son paylaşım: yok</span>
  </div>
  <div class="foot-gen">
    <label>Taslak
      <select id="gen-count">
        <option value="1">1</option>
        <option value="2">2</option>
        <option value="3">3</option>
        <option value="5">5</option>
      </select>
    </label>
    <label><input type="checkbox" id="use-gemini"> Gemini metni kullan</label>
    <button class="btn-gold" id="btn-generate">&#10022; Taslak Üret</button>
  </div>
</footer>

<script>
(function() {{
  const cfg = JSON.parse(document.getElementById("studio-config").textContent || "{{}}");
  const TOKEN = cfg.token || "";
  let state = {{
    packages: [],
    topics: [],
    activeId: null,
    slideIdx: 0,
    filter: "all",
    captionLang: "en",
    altCovers: []
  }};
  let inFlight = false;

  const PALETTE_SWATCHES = {{
    warm_ivory:    ["#f6f1e8", "#cec6ba", "#6c665e", "#262420"],
    gallery_white: ["#fafaf8", "#d6d4ce", "#60605e", "#181818"],
    charcoal:      ["#1c1916", "#4a443c", "#aca498", "#f4efe6"],
    ink_black:     ["#0e0e10", "#404046", "#a8a6a0", "#f5f3ee"],
    deep_burgundy: ["#3a161c", "#8e565c", "#ceb6b2", "#f8f1ea"],
    midnight_blue: ["#141f30", "#566c8a", "#acb8c8", "#f2f5f8"],
    muted_olive:   ["#2c3428", "#727c66", "#babeae", "#f4f3eb"],
    cool_stone:    ["#e4e6e8", "#b0b6be", "#585e66", "#1a1e24"],
    soft_sand:     ["#ece2d2", "#bcac94", "#685c4e", "#28211a"],
    light:         ["#f6f1e8", "#ded5c8", "#a8803e", "#262420"],
    dark:          ["#191715", "#2d2823", "#c59b56", "#f2ece1"]
  }};

  const COVER_LABELS = {{
    full_bleed: "Tam Ekran Görsel",
    editorial_split: "Editoryal Bölünmüş",
    diptych: "İkili Diptik",
    curated_collage: "Küratöryel Kolaj",
    typography_first: "Tipografi Odaklı",
    horizontal_cover: "Yatay Galeri",
    artist_feature: "Sanatçı Vurgusu",
    timeline_cover: "Zaman Çizelgesi",
    question_cover: "Görsel Soru",
    minimal_gallery: "Minimal Galeri",
    hero_triptych: "Üçlü Kapak",
    single_editorial: "Editoryal Dergi",
    split_duo: "İkili Bölünmüş"
  }};

  function esc(str) {{
    return String(str || "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;","'":"&#39;"}})[c]);
  }}

  function showError(msg) {{
    const el = document.getElementById("error-banner");
    if (!msg) {{ el.style.display = "none"; el.textContent = ""; return; }}
    el.textContent = msg;
    el.style.display = "block";
  }}

  function setActionBusy(busy) {{
    inFlight = busy;
    [
      "btn-generate", "btn-new-pkg", "btn-apply-style", "btn-approve", "btn-reject",
      "btn-alt-covers", "btn-regen-cover", "btn-regen-caption", "btn-refresh-topics", "btn-refresh-grid"
    ].forEach(id => {{
      const el = document.getElementById(id);
      if (el) el.disabled = busy;
    }});
    if (busy) {{
      document.querySelectorAll("#artworks-list button, #topics-grid button").forEach(btn => {{ btn.disabled = true; }});
    }} else {{
      render();
    }}
  }}

  async function apiPost(url, body) {{
    showError("");
    const resp = await fetch(url, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json", "X-Artfolio-Studio": TOKEN }},
      body: JSON.stringify(body || {{}})
    }});
    let data = {{}};
    try {{
      data = await resp.json();
    }} catch (_) {{
      data = {{}};
    }}
    if (!resp.ok) {{
      const detail = data.violations ? " (" + data.violations.join(", ") + ")" : "";
      const message = (data.error || ("İstek başarısız oldu (HTTP " + resp.status + ")")) + detail;
      showError(message);
      throw new Error(message);
    }}
    return data;
  }}

  function statusLabel(status) {{
    const map = {{ draft: "Taslak", approved: "Onaylı", rejected: "Reddedildi", published: "Paylaşıldı" }};
    return map[status] || status || "";
  }}

  function filteredPackages() {{
    if (state.filter === "approved") return state.packages.filter(p => p.status === "approved");
    if (state.filter === "published") return state.packages.filter(p => p.status === "published");
    return state.packages;
  }}

  function activePkg() {{
    const visible = filteredPackages();
    return visible.find(p => p.id === state.activeId) || state.packages.find(p => p.id === state.activeId) || null;
  }}

  function renderSwatches(palette) {{
    const colors = PALETTE_SWATCHES[palette] || PALETTE_SWATCHES.warm_ivory;
    document.getElementById("palette-swatches").innerHTML = colors
      .map(c => `<span class="swatch" style="background:${{c}}"></span>`).join("");
  }}

  async function loadTopics() {{
    const cat = document.getElementById("topic-category-filter").value || "";
    const qs = cat ? `?category=${{encodeURIComponent(cat)}}&limit=40` : "?limit=40";
    try {{
      const resp = await fetch(`/api/topics${{qs}}`);
      const data = await resp.json();
      state.topics = data.topics || [];
      document.getElementById("count-topics").textContent = String(state.topics.length);
      renderTopics();
    }} catch (err) {{
      showError((err && err.message) || "Konular yüklenemedi");
    }}
  }}

  function renderTopics() {{
    const grid = document.getElementById("topics-grid");
    if (!grid) return;
    grid.innerHTML = state.topics.map(t => {{
      const verified = t.verification_status === "verified_ready";
      const verCls = verified ? "mini-badge ok" : "mini-badge";
      const verTxt = verified ? "Hazır" : "Doğrulama Gerekli";
      return `<div class="topic-card">
        <div class="topic-top">
          <span class="topic-cat">${{esc(t.category)}}</span>
          <span class="mini-badge ok">${{esc(t.editorial_score)}}/100</span>
        </div>
        <div class="topic-title-en">${{esc(t.title_en)}}</div>
        <div class="topic-title-tr">${{esc(t.title_tr)}}</div>
        <div class="topic-desc">${{esc(t.description_tr || t.description_en)}}</div>
        <div class="topic-foot">
          <span class="${{verCls}}">${{verTxt}} · ${{esc(t.estimated_slides || 6)}} slayt</span>
          <button class="btn-gold" data-topic-id="${{esc(t.topic_id)}}">Bu Konudan Üret</button>
        </div>
      </div>`;
    }}).join("") || "<small style='color:var(--muted)'>Bu kategoride konu bulunamadı.</small>";

    grid.querySelectorAll("button[data-topic-id]").forEach(btn => {{
      btn.addEventListener("click", async () => {{
        if (inFlight) return;
        const topicId = btn.dataset.topicId;
        const useGemini = document.getElementById("use-gemini").checked;
        setActionBusy(true);
        try {{
          const res = await apiPost("/api/generate", {{ count: 1, topic_id: topicId, use_gemini: useGemini }});
          const firstId = res.generated && res.generated.length ? res.generated[0].id : null;
          state.filter = "all";
          state.altCovers = [];
          await refreshStatus(firstId);
        }} catch (err) {{
          showError((err && err.message) || "Konudan taslak üretimi başarısız oldu");
        }} finally {{
          setActionBusy(false);
        }}
      }});
    }});
  }}

  function renderAltCovers(pkg) {{
    const strip = document.getElementById("alt-covers-strip");
    if (!strip) return;
    if (!pkg || !state.altCovers.length) {{
      strip.classList.remove("visible");
      strip.innerHTML = "";
      return;
    }}
    strip.classList.add("visible");
    strip.innerHTML = state.altCovers.map(alt => `
      <div class="alt-cover-card" data-cover="${{esc(alt.cover_template)}}">
        <img src="${{esc(alt.url)}}" alt="${{esc(alt.cover_template)}}">
        <span>${{esc(COVER_LABELS[alt.cover_template] || alt.cover_template)}}</span>
      </div>
    `).join("");
    strip.querySelectorAll(".alt-cover-card").forEach(card => {{
      card.addEventListener("click", async () => {{
        if (inFlight) return;
        const fam = card.dataset.cover;
        setActionBusy(true);
        try {{
          await apiPost(`/api/packages/${{pkg.id}}/style`, {{ cover_template: fam }});
          state.altCovers = [];
          await refreshStatus(pkg.id);
        }} catch (err) {{
          showError((err && err.message) || "Alternatif kapak uygulanamadı");
        }} finally {{
          setActionBusy(false);
        }}
      }});
    }});
  }}

  function render() {{
    document.getElementById("count-all").textContent = String(state.packages.length);
    document.getElementById("count-approved").textContent = String(state.packages.filter(p => p.status === "approved").length);
    document.getElementById("count-published").textContent = String(state.packages.filter(p => p.status === "published").length);

    document.querySelectorAll(".rail-btn").forEach(btn => {{
      btn.classList.toggle("active", btn.dataset.filter === state.filter);
    }});

    const shell = document.getElementById("studio-shell");
    const isTopics = state.filter === "topics";
    const isGrid = state.filter === "grid";
    const isAlt = isTopics || isGrid;
    shell.classList.toggle("alt-view", isAlt);
    document.getElementById("topics-panel").classList.toggle("active", isTopics);
    document.getElementById("grid-panel").classList.toggle("active", isGrid);
    ["col-packages", "col-stage", "col-inspector"].forEach(id => {{
      document.getElementById(id).style.display = isAlt ? "none" : "";
    }});

    if (isTopics) {{
      renderTopics();
      return;
    }}
    if (isGrid) {{
      document.getElementById("grid-preview-img").src = `/api/grid?t=${{Date.now()}}`;
      return;
    }}

    const visible = filteredPackages();
    const listEl = document.getElementById("pkg-list");
    listEl.innerHTML = visible.map(p => {{
      const passed = p.preflight && p.preflight.passed && (!p.editorial_quality || p.editorial_quality.passed);
      const badgeText = passed ? "GEÇTİ" : "HATA";
      const badgeCls = passed ? "mini-badge ok" : "mini-badge bad";
      const cls = p.id === state.activeId ? "pkg-item active" : "pkg-item";
      const coverUrl = (p.slide_urls && p.slide_urls[0]) ? p.slide_urls[0] : "";
      const slideCount = (p.slide_urls || []).length;
      const thumbHtml = coverUrl
        ? `<img class="pkg-thumb" src="${{esc(coverUrl)}}" alt="Kapak">`
        : `<div class="pkg-thumb"></div>`;
      return `<button class="${{cls}}" data-id="${{esc(p.id)}}">
        ${{thumbHtml}}
        <div class="pkg-body">
          <div class="pkg-title-txt">${{esc(p.theme_title)}}</div>
          <div class="pkg-meta">
            <span>${{esc(statusLabel(p.status))}} · ${{slideCount}} slayt</span>
            <span class="${{badgeCls}}">${{badgeText}}</span>
          </div>
        </div>
      </button>`;
    }}).join("") || "<small style='color:var(--muted)'>Bu görünümde paket yok.</small>";

    listEl.querySelectorAll(".pkg-item").forEach(btn => {{
      btn.addEventListener("click", () => {{
        state.activeId = btn.dataset.id;
        state.slideIdx = 0;
        state.altCovers = [];
        render();
      }});
    }});

    const pkg = activePkg();
    const frame = document.getElementById("phone-frame");
    const thumbs = document.getElementById("thumbs");
    const topBadge = document.getElementById("top-preflight-badge");
    const edBadge = document.getElementById("editorial-badge");
    if (!pkg) {{
      frame.innerHTML = "<span style='color:#a69c8e;font-size:13px'>Bir taslak seçin veya yeni taslak üretin</span>";
      thumbs.innerHTML = "";
      document.getElementById("slide-counter").textContent = "0 / 0";
      document.getElementById("pkg-title").textContent = "Paket seçilmedi";
      document.getElementById("preflight-badge").textContent = "Teknik Kontrol: -";
      document.getElementById("preflight-badge").className = "pill";
      edBadge.style.display = "none";
      topBadge.textContent = "Kontrol: -";
      topBadge.className = "status-badge";
      document.getElementById("slides-count-label").textContent = "";
      document.getElementById("caption-box").textContent = "";
      document.getElementById("caption-len").textContent = "";
      document.getElementById("artworks-list").innerHTML = "";
      document.getElementById("violations-list").innerHTML = "";
      renderAltCovers(null);
      renderSwatches("warm_ivory");
      return;
    }}

    const urls = pkg.slide_urls || [];
    if (state.slideIdx >= urls.length) state.slideIdx = Math.max(0, urls.length - 1);
    frame.innerHTML = urls[state.slideIdx]
      ? `<img src="${{esc(urls[state.slideIdx])}}" alt="Slayt önizleme">`
      : "<span style='color:#a69c8e'>Slayt yok</span>";
    document.getElementById("slide-counter").textContent = `${{state.slideIdx + 1}} / ${{urls.length}}`;
    thumbs.innerHTML = urls.map((u, i) => `
      <div class="thumb-slot ${{i === state.slideIdx ? "active" : ""}}" data-idx="${{i}}">
        <img src="${{esc(u)}}" class="${{i === state.slideIdx ? "active" : ""}}" alt="Slayt ${{i + 1}}">
        <span class="thumb-num">${{i + 1}}</span>
      </div>
    `).join("");
    thumbs.querySelectorAll(".thumb-slot").forEach(slot => {{
      slot.addEventListener("click", () => {{ state.slideIdx = Number(slot.dataset.idx); render(); }});
    }});

    document.getElementById("pkg-title").textContent = `${{pkg.theme_title}} (${{statusLabel(pkg.status)}})`;
    const pf = pkg.preflight || {{ passed: false, errors: [] }};
    const pfText = pf.passed ? "Teknik Kontrol: GEÇTİ" : `Teknik Kontrol: HATA (${{(pf.errors || []).length}})`;
    const pfBadge = document.getElementById("preflight-badge");
    pfBadge.textContent = pfText;
    pfBadge.className = "pill " + (pf.passed ? "ok" : "bad");

    const eq = pkg.editorial_quality;
    if (eq && typeof eq.score === "number") {{
      edBadge.style.display = "inline-block";
      edBadge.textContent = `Editoryal: ${{eq.score}}/100`;
      edBadge.className = "pill " + (eq.passed ? "ok" : "bad");
      topBadge.textContent = `${{pf.passed ? "Teknik GEÇTİ" : "Teknik HATA"}} · Editoryal ${{eq.score}}/100`;
      topBadge.className = "status-badge " + (pf.passed && eq.passed ? "ok" : "bad");
    }} else {{
      edBadge.style.display = "none";
      topBadge.textContent = pfText;
      topBadge.className = "status-badge " + (pf.passed ? "ok" : "bad");
    }}

    document.getElementById("cover-template").value = pkg.cover_template || "full_bleed";
    const pal = pkg.palette || "warm_ivory";
    document.getElementById("palette-mode").value = pal;
    document.getElementById("slide-style").value = pkg.slide_style || "auto";
    renderSwatches(pal);
    renderAltCovers(pkg);

    const artworks = pkg.artworks || [];
    document.getElementById("slides-count-label").textContent = `${{artworks.length}} eser`;
    const artEl = document.getElementById("artworks-list");
    artEl.innerHTML = artworks.map((a, idx) => {{
      const slideUrl = urls[idx + 1] || "";
      const miniHtml = slideUrl
        ? `<img class="art-mini" src="${{esc(slideUrl)}}" alt="">`
        : `<div class="art-mini"></div>`;
      const metaLine = [a.artist, a.year, a.museum].filter(Boolean).join(" · ");
      const reasonTr = a.inclusion_reason_tr || a.inclusion_reason_en || "";
      const reasonHtml = reasonTr ? `<div class="art-reason">${{esc(reasonTr)}}</div>` : "";
      const rightsBadge = a.rights_status ? `<span class="art-tag">${{esc(a.rights_status)}}</span>` : "";
      const srcUrl = a.source_url || a.artwork_url || "";
      const srcLink = srcUrl ? `<a class="art-link" href="${{esc(srcUrl)}}" target="_blank" rel="noopener noreferrer">Müze Kaynağı ↗</a>` : "";
      const badgesHtml = (rightsBadge || srcLink) ? `<div class="art-badges">${{rightsBadge}}${{srcLink}}</div>` : "";
      return `
        <div class="artwork-row">
          <div class="art-left">
            ${{miniHtml}}
            <div class="art-info">
              <div class="art-title">${{idx + 1}}. ${{esc(a.title)}}</div>
              <div class="art-sub">${{esc(metaLine)}}</div>
              ${{reasonHtml}}
              ${{badgesHtml}}
            </div>
          </div>
          <div class="art-actions">
            <button class="icon-btn" data-act="up" data-idx="${{idx}}" ${{idx === 0 ? "disabled" : ""}} title="Yukarı">&#8593;</button>
            <button class="icon-btn" data-act="down" data-idx="${{idx}}" ${{idx === artworks.length - 1 ? "disabled" : ""}} title="Aşağı">&#8595;</button>
            <button class="icon-btn" data-act="replace" data-aid="${{esc(a.id)}}" title="Değiştir">Değiştir</button>
            <button class="icon-btn del" data-act="remove" data-aid="${{esc(a.id)}}" ${{artworks.length <= 3 ? "disabled" : ""}} title="Çıkar">&#10005;</button>
          </div>
        </div>
      `;
    }}).join("");
    artEl.querySelectorAll("button").forEach(btn => {{
      btn.addEventListener("click", async () => {{
        if (inFlight) return;
        const act = btn.dataset.act;
        setActionBusy(true);
        try {{
          if (act === "remove") {{
            await apiPost(`/api/packages/${{pkg.id}}/slides`, {{ action: "remove", artwork_id: btn.dataset.aid }});
          }} else if (act === "replace") {{
            await apiPost(`/api/packages/${{pkg.id}}/slides`, {{ action: "replace", artwork_id: btn.dataset.aid }});
          }} else {{
            const idx = Number(btn.dataset.idx);
            const to = act === "up" ? idx - 1 : idx + 1;
            await apiPost(`/api/packages/${{pkg.id}}/slides`, {{ action: "reorder", from_index: idx, to_index: to }});
          }}
          await refreshStatus(pkg.id);
        }} catch (err) {{
          showError((err && err.message) || "Slayt güncellenemedi");
        }} finally {{
          setActionBusy(false);
        }}
      }});
    }});

    document.getElementById("tab-cap-en").classList.toggle("active", state.captionLang === "en");
    document.getElementById("tab-cap-tr").classList.toggle("active", state.captionLang === "tr");
    const capEn = pkg.caption || "";
    const capTr = pkg.caption_tr || "Türkçe önizleme metni henüz üretilmedi. 'Sadece Caption\\'ı Yenile' ile oluşturabilirsiniz.";
    document.getElementById("caption-box").textContent = state.captionLang === "tr" ? capTr : capEn;
    document.getElementById("caption-len").textContent = `${{capEn.length}} / 2200 karakter`;

    const allViolations = [...(pf.errors || []), ...((eq && eq.blocking_reasons) || [])];
    document.getElementById("violations-list").innerHTML = allViolations
      .map(e => `<li>${{esc(e)}}</li>`).join("");
  }}

  async function refreshStatus(preferId) {{
    const resp = await fetch("/api/status");
    const data = await resp.json();
    const buf = document.getElementById("buffer-pill");
    buf.textContent = `Kuyruk: ${{data.approved_count}} / ${{data.buffer_target}}`;
    buf.className = "foot-pill " + (data.approved_count >= data.buffer_target ? "ok" : "");
    document.getElementById("next-slot-pill").textContent =
      "Sonraki yayın: " + (data.next_scheduled_slot || "planlanmadı");
    document.getElementById("last-pub-pill").textContent =
      "Son paylaşım: " + (data.last_published ? (data.last_published.theme_title || data.last_published.id) : "yok");
    if (data.error) showError(data.error);
    state.packages = data.packages || [];
    if (preferId && state.packages.some(p => p.id === preferId)) {{
      state.activeId = preferId;
    }} else if (!state.activeId || !state.packages.some(p => p.id === state.activeId)) {{
      state.activeId = state.packages.length ? state.packages[0].id : null;
    }}
    render();
  }}

  async function triggerGenerate(overrideCount) {{
    if (inFlight) return;
    const count = overrideCount || Number(document.getElementById("gen-count").value || 1);
    const useGemini = document.getElementById("use-gemini").checked;
    setActionBusy(true);
    try {{
      const res = await apiPost("/api/generate", {{ count, use_gemini: useGemini }});
      const firstId = res.generated && res.generated.length ? res.generated[0].id : null;
      state.filter = "all";
      state.altCovers = [];
      await refreshStatus(firstId);
    }} catch (err) {{
      showError((err && err.message) || "Taslak üretimi başarısız oldu");
    }} finally {{
      setActionBusy(false);
    }}
  }}

  document.querySelectorAll(".rail-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      state.filter = btn.dataset.filter || "all";
      if (state.filter === "topics") {{
        loadTopics();
      }} else if (state.filter !== "grid") {{
        const visible = filteredPackages();
        if (visible.length && !visible.some(p => p.id === state.activeId)) {{
          state.activeId = visible[0].id;
          state.slideIdx = 0;
        }}
      }}
      render();
    }});
  }});
  document.getElementById("topic-category-filter").addEventListener("change", () => loadTopics());
  document.getElementById("btn-refresh-topics").addEventListener("click", () => loadTopics());
  document.getElementById("btn-refresh-grid").addEventListener("click", () => {{
    document.getElementById("grid-preview-img").src = `/api/grid?t=${{Date.now()}}`;
  }});
  document.getElementById("tab-cap-en").addEventListener("click", () => {{ state.captionLang = "en"; render(); }});
  document.getElementById("tab-cap-tr").addEventListener("click", () => {{ state.captionLang = "tr"; render(); }});
  document.getElementById("palette-mode").addEventListener("change", e => {{
    renderSwatches(e.target.value);
  }});
  document.getElementById("btn-prev").addEventListener("click", () => {{
    const pkg = activePkg();
    if (!pkg || !pkg.slide_urls.length) return;
    state.slideIdx = (state.slideIdx - 1 + pkg.slide_urls.length) % pkg.slide_urls.length;
    render();
  }});
  document.getElementById("btn-next").addEventListener("click", () => {{
    const pkg = activePkg();
    if (!pkg || !pkg.slide_urls.length) return;
    state.slideIdx = (state.slideIdx + 1) % pkg.slide_urls.length;
    render();
  }});
  document.addEventListener("keydown", e => {{
    if (e.key === "ArrowLeft") document.getElementById("btn-prev").click();
    if (e.key === "ArrowRight") document.getElementById("btn-next").click();
  }});
  document.getElementById("btn-generate").addEventListener("click", () => triggerGenerate());
  document.getElementById("btn-new-pkg").addEventListener("click", () => triggerGenerate(1));
  document.getElementById("btn-apply-style").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/style`, {{
        cover_template: document.getElementById("cover-template").value,
        palette: document.getElementById("palette-mode").value,
        slide_style: document.getElementById("slide-style").value
      }});
      state.altCovers = [];
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Stil güncellenemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-alt-covers").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      const res = await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{ mode: "alt_covers" }});
      state.altCovers = res.alternatives || [];
      render();
    }} catch (err) {{
      showError((err && err.message) || "Alternatif kapaklar üretilemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-regen-cover").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{ mode: "cover_only" }});
      state.altCovers = [];
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Kapak yenilenemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-regen-caption").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    const useGemini = document.getElementById("use-gemini").checked;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{ mode: "caption_only", use_gemini: useGemini }});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Caption yenilenemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-approve").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/approve`, {{}});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Onaylama başarısız oldu");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-reject").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    const useGemini = document.getElementById("use-gemini").checked;
    setActionBusy(true);
    try {{
      const res = await apiPost(`/api/packages/${{pkg.id}}/reject`, {{ use_gemini: useGemini }});
      state.altCovers = [];
      await refreshStatus(res.replacement ? res.replacement.id : pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Reddetme başarısız oldu");
    }} finally {{
      setActionBusy(false);
    }}
  }});

  refreshStatus();
}})();
</script>
</body>
</html>
"""


def create_studio_server(
    service: CarouselStudioService,
    *,
    port: int = DEFAULT_STUDIO_PORT,
) -> HTTPServer:
    """Create a loopback-only HTTPServer for the local Carousel Studio."""
    token = secrets.token_urlsafe(32)
    html_template = render_studio_html()

    class StudioHandler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            # Never log request paths, tokens, or headers.
            pass

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            self._send(
                status,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        def _host_allowed(self) -> bool:
            return self.headers.get("Host") in {
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            }

        def _verify_post_security(self) -> bool:
            host = self.headers.get("Host", "")
            supplied = self.headers.get("X-Artfolio-Studio") or self.headers.get("X-CSRF-Token") or ""
            if (
                not self._host_allowed()
                or self.headers.get("Origin") != f"http://{host}"
                or not supplied.isascii()
                or not hmac.compare_digest(supplied, token)
            ):
                self._json(403, {"error": "Forbidden: invalid host, origin, or CSRF token."})
                return False
            return True

        def _read_json_body(self) -> dict[str, Any] | None:
            length_header = self.headers.get("Content-Length", "")
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if (
                self.headers.get("Transfer-Encoding")
                or content_type != "application/json"
                or not length_header.isdecimal()
                or not (1 <= int(length_header) <= MAX_REQUEST_BYTES)
            ):
                self._json(400, {"error": "Invalid JSON request body."})
                return None
            try:
                raw = self.rfile.read(int(length_header))
                parsed = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError, OSError):
                self._json(400, {"error": "Malformed JSON payload."})
                return None
            if not isinstance(parsed, dict):
                self._json(400, {"error": "JSON payload must be an object."})
                return None
            return parsed

        def do_GET(self) -> None:
            if not self._host_allowed():
                self._json(403, {"error": "Forbidden: use the local loopback Studio URL."})
                return
            parsed_url = urlsplit(self.path)
            path = parsed_url.path
            query = parse_qs(parsed_url.query)
            try:
                if path in {"/", "/index.html"}:
                    config_tag = (
                        '<script id="studio-config" type="application/json">'
                        + json.dumps({"token": token})
                        + "</script>"
                    )
                    page = html_template.replace(CONFIG_MARKER, config_tag, 1).encode("utf-8")
                    self._send(200, page, "text/html; charset=utf-8")
                    return

                if path == "/api/status":
                    self._json(200, service.get_status())
                    return

                if path == "/api/topics":
                    category_vals = query.get("category")
                    category = category_vals[0].strip() if category_vals and category_vals[0].strip() else None
                    limit_vals = query.get("limit")
                    limit = 30
                    if limit_vals and limit_vals[0].strip():
                        raw_limit = limit_vals[0].strip()
                        if not raw_limit.isdecimal():
                            raise StudioError(400, "limit must be a positive integer.")
                        limit = int(raw_limit)
                    topics = service.list_topics(category=category, limit=limit)
                    self._json(200, {"topics": topics, "count": len(topics)})
                    return

                if path == "/api/grid":
                    grid_bytes = service.render_grid_preview()
                    self._send(200, grid_bytes, "image/jpeg")
                    return

                if path == "/api/packages":
                    self._json(200, {"packages": service.list_packages()})
                    return

                slide_match = re.fullmatch(r"/api/packages/([^/]+)/slides/([^/]+)", path)
                if slide_match:
                    pkg_id = unquote(slide_match.group(1))
                    filename = unquote(slide_match.group(2))
                    slide_path = service.get_slide_path(pkg_id, filename)
                    ctype = "image/png" if slide_path.suffix.lower() == ".png" else "image/jpeg"
                    self._send(200, slide_path.read_bytes(), ctype)
                    return

                pkg_match = re.fullmatch(r"/api/packages/([^/]+)", path)
                if pkg_match:
                    pkg_id = unquote(pkg_match.group(1))
                    self._json(200, service.get_package(pkg_id))
                    return

                self._json(404, {"error": "Not found."})
            except StudioError as error:
                self._json(error.status, error.payload)
            except Exception as error:
                logger.warning("studio_get_failed error_type=%s", type(error).__name__)
                self._json(500, {"error": "Internal studio error."})

        def do_POST(self) -> None:
            if not self._verify_post_security():
                return
            payload = self._read_json_body()
            if payload is None:
                return
            path = urlsplit(self.path).path
            try:
                if path == "/api/generate":
                    count = payload.get("count", 1)
                    use_gemini = payload.get("use_gemini", False)
                    theme_title = str(payload.get("theme_title") or "")
                    raw_topic_id = payload.get("topic_id")
                    topic_id = str(raw_topic_id).strip() if raw_topic_id is not None and str(raw_topic_id).strip() else None
                    raw_cover = payload.get("cover_template") or payload.get("cover_family")
                    cover_template = str(raw_cover) if raw_cover else None
                    raw_palette = payload.get("palette")
                    palette = str(raw_palette) if raw_palette else None
                    slide_style = str(payload.get("slide_style") or "auto")
                    generated = service.generate_drafts(
                        count=count,
                        use_gemini=use_gemini,
                        theme_title=theme_title,
                        topic_id=topic_id,
                        cover_template=cover_template,  # type: ignore[arg-type]
                        palette=palette,  # type: ignore[arg-type]
                        slide_style=slide_style,  # type: ignore[arg-type]
                    )
                    self._json(201, {"generated": generated, "count": len(generated)})
                    return

                action_match = re.fullmatch(
                    r"/api/packages/([^/]+)/(approve|reject|slides|style|regenerate)", path
                )
                if action_match:
                    pkg_id = unquote(action_match.group(1))
                    action = action_match.group(2)
                    if action == "approve":
                        self._json(200, service.approve_package(pkg_id))
                        return
                    if action == "reject":
                        use_gemini = payload.get("use_gemini", False)
                        self._json(200, service.reject_package(pkg_id, use_gemini=use_gemini))
                        return
                    if action == "slides":
                        self._json(200, service.update_slides(pkg_id, payload))
                        return
                    if action == "style":
                        self._json(200, service.update_style(pkg_id, payload))
                        return
                    if action == "regenerate":
                        self._json(200, service.regenerate_package(pkg_id, payload))
                        return

                self._json(404, {"error": "Endpoint not found."})
            except StudioError as error:
                self._json(error.status, error.payload)
            except Exception as error:
                logger.warning("studio_post_failed error_type=%s", type(error).__name__)
                self._json(500, {"error": "Internal studio error."})

    server = HTTPServer(("127.0.0.1", port), StudioHandler)
    return server
