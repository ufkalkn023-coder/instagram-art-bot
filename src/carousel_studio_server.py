"""Loopback-only 1-page local browser Studio for Artfolio carousel review and generation."""

from __future__ import annotations

import copy
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from PIL import Image

from src.carousel_caption import format_carousel_caption
from src.carousel_copy import CarouselCopyBundle, build_carousel_copy_bundle
from src.carousel_design import (
    PALETTES,
    VALID_COVER_TEMPLATES,
    CoverTemplate,
    PaletteMode,
    render_artwork_slide,
    render_cover_slide,
)
from src.carousel_preflight import MIN_CAROUSEL_ARTWORKS, PreflightResult, run_carousel_preflight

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


def _render_slides_into(
    artworks: list[dict[str, Any]],
    *,
    headline: str,
    cover_template: CoverTemplate,
    palette: PaletteMode,
    handle: str,
    target_dir: Path,
) -> list[str]:
    target_dir.mkdir(parents=True, exist_ok=True)
    slide_names: list[str] = []

    cover_image = render_cover_slide(
        artworks,
        headline,
        template=cover_template,
        palette=palette,
        handle=handle,
    )
    cover_name = "slide_01_cover.jpg"
    cover_image.save(target_dir / cover_name, format="JPEG", quality=92, optimize=True)
    slide_names.append(cover_name)

    for idx, artwork in enumerate(artworks, start=2):
        image_path = artwork.get("image_path") or artwork.get("path")
        if not image_path:
            raise StudioError(400, f"Artwork {idx - 1} is missing image_path.")
        with Image.open(image_path) as opened:
            rgb_image = opened.convert("RGB")
        rendered = render_artwork_slide(artwork, rgb_image, palette=palette)
        slide_name = f"slide_{idx:02d}.jpg"
        rendered.save(target_dir / slide_name, format="JPEG", quality=92, optimize=True)
        slide_names.append(slide_name)

    return slide_names


class CarouselStudioService:
    """File-backed state and atomic operations for the local Carousel Studio."""

    def __init__(
        self,
        studio_dir: Path | str,
        *,
        draft_generator: DraftGenerator | None = None,
        published_ids_provider: PublishedIdsProvider | None = None,
        on_approve: OnApproveCallback | None = None,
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
        return result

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
        cover_template: CoverTemplate = "hero_triptych",
        palette: PaletteMode = "light",
        exclude_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        if self._draft_generator is None:
            raise StudioError(
                503,
                "No draft generator is configured. Start the studio with a draft generator.",
            )
        if cover_template not in VALID_COVER_TEMPLATES:
            raise StudioError(400, f"Unsupported cover template: {cover_template}")
        if palette not in PALETTES:
            raise StudioError(400, f"Unsupported palette: {palette}")

        raw = self._draft_generator(
            use_gemini=use_gemini,
            theme_title=theme_title,
            exclude_ids=set(exclude_ids or ()),
        )
        artworks = [dict(a) for a in raw.get("artworks", [])]
        if not artworks:
            raise StudioError(500, "Draft generator returned zero artworks.")

        resolved_theme = str(raw.get("theme_title") or theme_title or "Works from Museum Collections")
        raw_bundle = raw.get("copy_bundle")
        if isinstance(raw_bundle, CarouselCopyBundle):
            bundle = raw_bundle
        elif isinstance(raw_bundle, dict):
            bundle = _bundle_from_dict(raw_bundle)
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
                headline=bundle.cover_headline,
                cover_template=cover_template,
                palette=palette,
                handle=handle,
                target_dir=tmp_slides,
            )
            caption = format_carousel_caption(bundle, artworks)
            staged_paths = [tmp_slides / name for name in slide_names]
            preflight = run_carousel_preflight(
                staged_paths,
                caption,
                artworks,
                self._published_ids(),
            )
            tmp_slides.rename(slides_dir)
            now = _utc_now_iso()
            manifest = {
                "id": package_id,
                "status": "draft",
                "theme_title": resolved_theme,
                "cover_template": cover_template,
                "palette": palette,
                "handle": handle,
                "artworks": artworks,
                "copy_bundle": _bundle_to_dict(bundle),
                "caption": caption,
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
        cover_template: CoverTemplate = "hero_triptych",
        palette: PaletteMode = "light",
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
                    cover_template=cover_template,
                    palette=palette,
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
    ) -> dict[str, Any]:
        pkg_dir = self._package_dir(package_id)
        slides_dir = pkg_dir / "slides"
        tmp_slides = pkg_dir / f".slides_tmp_{uuid4().hex[:8]}"
        backup_slides = pkg_dir / f".slides_bak_{uuid4().hex[:8]}"

        try:
            slide_names = _render_slides_into(
                artworks,
                headline=bundle.cover_headline,
                cover_template=cover_template,
                palette=palette,
                handle=str(manifest.get("handle") or "@artfolio.db"),
                target_dir=tmp_slides,
            )
            caption = format_carousel_caption(bundle, artworks)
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
            updated["copy_bundle"] = _bundle_to_dict(bundle)
            updated["caption"] = caption
            updated["slides"] = slide_names
            updated["preflight"] = _preflight_to_dict(preflight)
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
            manifest["updated_at"] = _utc_now_iso()

            if not preflight.passed:
                manifest["sync_ready"] = False
                _atomic_write_json(self._manifest_path(package_id), manifest)
                raise StudioError(
                    422,
                    "Preflight validation failed.",
                    payload={
                        "error": "Preflight validation failed.",
                        "preflight": preflight_dict,
                        "violations": list(preflight.errors),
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

    def update_slides(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            artworks: list[dict[str, Any]] = copy.deepcopy(manifest.get("artworks", []))
            action = str(payload.get("action") or "").strip().lower()

            if action == "remove":
                if "artwork_id" in payload:
                    target_id = str(payload["artwork_id"])
                    match_idx = next(
                        (i for i, a in enumerate(artworks) if str(a.get("id")) == target_id),
                        None,
                    )
                    if match_idx is None:
                        raise StudioError(404, f"Artwork not found in package: {target_id}")
                    new_artworks = artworks[:match_idx] + artworks[match_idx + 1 :]
                elif "index" in payload:
                    idx = payload["index"]
                    if type(idx) is not int or not (0 <= idx < len(artworks)):
                        raise StudioError(400, "Invalid artwork index.")
                    new_artworks = artworks[:idx] + artworks[idx + 1 :]
                else:
                    raise StudioError(400, "Remove requires artwork_id or index.")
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
            else:
                raise StudioError(400, "Unsupported slide action; expected 'remove' or 'reorder'.")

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
            has_template = "cover_template" in payload and payload["cover_template"] is not None
            has_palette = "palette" in payload and payload["palette"] is not None
            if not has_template and not has_palette:
                raise StudioError(400, "Provide cover_template and/or palette.")

            cover_template = (
                str(payload["cover_template"])
                if has_template
                else str(manifest.get("cover_template", "hero_triptych"))
            )
            palette = (
                str(payload["palette"])
                if has_palette
                else str(manifest.get("palette", "light"))
            )
            if cover_template not in VALID_COVER_TEMPLATES:
                raise StudioError(400, f"Unsupported cover_template: {cover_template}")
            if palette not in PALETTES:
                raise StudioError(400, f"Unsupported palette: {palette}")

            bundle = _bundle_from_dict(manifest["copy_bundle"])
            return self._atomic_rerender_package(
                package_id,
                artworks=copy.deepcopy(manifest.get("artworks", [])),
                cover_template=cover_template,  # type: ignore[arg-type]
                palette=palette,  # type: ignore[arg-type]
                bundle=bundle,
                manifest=manifest,
            )


def render_studio_html() -> str:
    """Return the self-contained 1-page Studio HTML/CSS/JS application."""
    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Artfolio Carousel Stüdyosu</title>
<style>
  :root {{
    --bg: #f5f1ea;
    --surface: #ffffff;
    --ink: #221f1c;
    --muted: #6c665e;
    --border: #ddd5c9;
    --accent: #2f2a25;
    --ok: #266b46;
    --ok-bg: #e7f5ed;
    --bad: #a62d2d;
    --bad-bg: #fbeaea;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: var(--bg);
    color: var(--ink);
    line-height: 1.45;
  }}
  header {{
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 20px;
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    align-items: center;
    justify-content: space-between;
  }}
  .brand h1 {{ margin: 0; font-size: 18px; letter-spacing: 0.02em; }}
  .brand small {{ color: var(--muted); font-size: 12px; }}
  .status-strip {{
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    font-size: 13px;
  }}
  .pill {{
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 4px 12px;
  }}
  .pill.ok {{ background: var(--ok-bg); color: var(--ok); border-color: #b7e2c9; }}
  .pill.bad {{ background: var(--bad-bg); color: var(--bad); border-color: #f0c0c0; }}
  .gen-bar {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    font-size: 13px;
  }}
  button, select {{
    font: inherit;
    padding: 7px 12px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--ink);
    cursor: pointer;
  }}
  button.primary {{
    background: var(--accent);
    color: #fff;
    border-color: var(--accent);
  }}
  button.approve {{
    background: var(--ok);
    color: #fff;
    border-color: var(--ok);
  }}
  button.reject {{
    background: var(--bad);
    color: #fff;
    border-color: var(--bad);
  }}
  button:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  #error-banner {{
    display: none;
    background: var(--bad-bg);
    color: var(--bad);
    padding: 10px 20px;
    border-bottom: 1px solid #f0c0c0;
    font-size: 13px;
  }}
  main {{
    display: grid;
    grid-template-columns: 270px minmax(320px, 430px) 1fr;
    gap: 20px;
    padding: 20px;
    max-width: 1440px;
    margin: 0 auto;
  }}
  @media (max-width: 1024px) {{
    main {{ grid-template-columns: 1fr; }}
  }}
  .panel {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
  }}
  .pkg-list {{ display: flex; flex-direction: column; gap: 8px; }}
  .pkg-item {{
    text-align: left;
    padding: 10px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: var(--bg);
  }}
  .pkg-item.active {{ border-color: var(--accent); background: #fff; box-shadow: 0 0 0 1px var(--accent); }}
  .pkg-meta {{ display: flex; justify-content: space-between; font-size: 11px; color: var(--muted); margin-top: 4px; }}
  .phone-frame {{
    width: 100%;
    max-width: 390px;
    margin: 0 auto;
    aspect-ratio: 4 / 5;
    background: #1c1916;
    border-radius: 14px;
    overflow: hidden;
    border: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .phone-frame img {{ width: 100%; height: 100%; object-fit: contain; display: block; }}
  .carousel-nav {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-top: 10px;
    font-size: 13px;
  }}
  .thumbs {{
    display: flex;
    gap: 6px;
    overflow-x: auto;
    margin-top: 10px;
    padding-bottom: 4px;
  }}
  .thumbs img {{
    width: 48px;
    height: 60px;
    object-fit: cover;
    border-radius: 4px;
    border: 2px solid transparent;
    cursor: pointer;
  }}
  .thumbs img.active {{ border-color: var(--accent); }}
  .control-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-bottom: 12px;
  }}
  .artwork-row {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    padding: 6px 8px;
    border: 1px solid var(--border);
    border-radius: 6px;
    margin-bottom: 6px;
    font-size: 13px;
  }}
  .caption-box {{
    white-space: pre-wrap;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    font-size: 13px;
    max-height: 320px;
    overflow-y: auto;
  }}
  .violations {{
    margin: 8px 0 0;
    padding-left: 18px;
    color: var(--bad);
    font-size: 12px;
  }}
</style>
</head>
<body>
{CONFIG_MARKER}
<header>
  <div class="brand">
    <h1>Artfolio Carousel Stüdyosu</h1>
    <small>Yerel inceleme, stil ayarı ve yayın öncesi kontrol</small>
  </div>
  <div class="status-strip">
    <span class="pill" id="buffer-pill">Kuyruk: 0 / 7</span>
    <span class="pill" id="next-slot-pill">Sonraki yayın: planlanmadı</span>
    <span class="pill" id="last-pub-pill">Son paylaşım: yok</span>
  </div>
  <div class="gen-bar">
    <label>Taslak
      <select id="gen-count">
        <option value="1">1</option>
        <option value="2">2</option>
        <option value="3">3</option>
        <option value="5">5</option>
      </select>
    </label>
    <label><input type="checkbox" id="use-gemini"> Gemini metni kullan (isteğe bağlı)</label>
    <button class="primary" id="btn-generate">Taslak Üret</button>
  </div>
</header>
<div id="error-banner"></div>
<main>
  <section class="panel">
    <h3 style="margin-top:0">Paketler</h3>
    <div id="pkg-list" class="pkg-list"></div>
  </section>
  <section class="panel">
    <div class="phone-frame" id="phone-frame">
      <span style="color:#aaa;font-size:13px">Bir taslak seçin veya yeni taslak üretin</span>
    </div>
    <div class="carousel-nav">
      <button id="btn-prev">Önceki</button>
      <span id="slide-counter">0 / 0</span>
      <button id="btn-next">Sonraki</button>
    </div>
    <div class="thumbs" id="thumbs"></div>
  </section>
  <section class="panel">
    <div class="control-row" style="justify-content:space-between">
      <strong id="pkg-title">Paket seçilmedi</strong>
      <span class="pill" id="preflight-badge">Kontrol: -</span>
    </div>
    <div class="control-row">
      <label>Kapak
        <select id="cover-template">
          <option value="hero_triptych">Üçlü Kapak (Hero)</option>
          <option value="single_editorial">Tekil Editoryal</option>
          <option value="split_duo">İkili Bölünmüş</option>
        </select>
      </label>
      <label>Palet
        <select id="palette-mode">
          <option value="light">Açık Kağıt</option>
          <option value="dark">Koyu Galeri</option>
        </select>
      </label>
      <button id="btn-apply-style">Stili Uygula</button>
    </div>
    <div class="control-row">
      <button class="approve" id="btn-approve">R2 Kuyruğu İçin Onayla</button>
      <button class="reject" id="btn-reject">Reddet ve Yenisini Üret</button>
    </div>
    <h4 style="margin:12px 0 6px">Slaytlar ve Sıra</h4>
    <div id="artworks-list"></div>
    <h4 style="margin:12px 0 6px">Açıklama (Caption) <small id="caption-len" style="color:var(--muted)"></small></h4>
    <div class="caption-box" id="caption-box"></div>
    <ul class="violations" id="violations-list"></ul>
  </section>
</main>
<script>
(function() {{
  const cfg = JSON.parse(document.getElementById("studio-config").textContent || "{{}}");
  const TOKEN = cfg.token || "";
  let state = {{ packages: [], activeId: null, slideIdx: 0 }};
  let inFlight = false;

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
    ["btn-generate", "btn-apply-style", "btn-approve", "btn-reject"].forEach(id => {{
      const el = document.getElementById(id);
      if (el) el.disabled = busy;
    }});
    if (busy) {{
      document.querySelectorAll("#artworks-list button").forEach(btn => {{ btn.disabled = true; }});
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
      const message = (data.error || ("Request failed (HTTP " + resp.status + ")")) + detail;
      showError(message);
      throw new Error(message);
    }}
    return data;
  }}

  function statusLabel(status) {{
    const map = {{ draft: "Taslak", approved: "Onaylı", rejected: "Reddedildi", published: "Paylaşıldı" }};
    return map[status] || status || "";
  }}

  function activePkg() {{
    return state.packages.find(p => p.id === state.activeId) || null;
  }}

  function render() {{
    const listEl = document.getElementById("pkg-list");
    listEl.innerHTML = state.packages.map(p => {{
      const badge = p.preflight && p.preflight.passed ? "GEÇTİ" : "HATA";
      const cls = p.id === state.activeId ? "pkg-item active" : "pkg-item";
      return `<button class="${{cls}}" data-id="${{esc(p.id)}}">
        <div><strong>${{esc(p.theme_title)}}</strong></div>
        <div class="pkg-meta"><span>${{esc(statusLabel(p.status))}}</span><span>${{badge}}</span></div>
      </button>`;
    }}).join("") || "<small style='color:var(--muted)'>Henüz paket yok.</small>";

    listEl.querySelectorAll(".pkg-item").forEach(btn => {{
      btn.addEventListener("click", () => {{
        state.activeId = btn.dataset.id;
        state.slideIdx = 0;
        render();
      }});
    }});

    const pkg = activePkg();
    const frame = document.getElementById("phone-frame");
    const thumbs = document.getElementById("thumbs");
    if (!pkg) {{
      frame.innerHTML = "<span style='color:#aaa;font-size:13px'>Bir taslak seçin veya yeni taslak üretin</span>";
      thumbs.innerHTML = "";
      document.getElementById("slide-counter").textContent = "0 / 0";
      document.getElementById("pkg-title").textContent = "Paket seçilmedi";
      document.getElementById("caption-box").textContent = "";
      document.getElementById("artworks-list").innerHTML = "";
      document.getElementById("violations-list").innerHTML = "";
      return;
    }}

    const urls = pkg.slide_urls || [];
    if (state.slideIdx >= urls.length) state.slideIdx = Math.max(0, urls.length - 1);
    frame.innerHTML = urls[state.slideIdx]
      ? `<img src="${{esc(urls[state.slideIdx])}}" alt="Slayt önizleme">`
      : "<span style='color:#aaa'>Slayt yok</span>";
    document.getElementById("slide-counter").textContent = `${{state.slideIdx + 1}} / ${{urls.length}}`;
    thumbs.innerHTML = urls.map((u, i) =>
      `<img src="${{esc(u)}}" class="${{i === state.slideIdx ? "active" : ""}}" data-idx="${{i}}" alt="Küçük resim">`
    ).join("");
    thumbs.querySelectorAll("img").forEach(img => {{
      img.addEventListener("click", () => {{ state.slideIdx = Number(img.dataset.idx); render(); }});
    }});

    document.getElementById("pkg-title").textContent = `${{pkg.theme_title}} (${{statusLabel(pkg.status)}})`;
    const pf = pkg.preflight || {{ passed: false, errors: [] }};
    const pfBadge = document.getElementById("preflight-badge");
    pfBadge.textContent = pf.passed ? "Kontrol: GEÇTİ" : `Kontrol: HATA (${{(pf.errors || []).length}})`;
    pfBadge.className = "pill " + (pf.passed ? "ok" : "bad");

    document.getElementById("cover-template").value = pkg.cover_template || "hero_triptych";
    document.getElementById("palette-mode").value = pkg.palette || "light";

    const artworks = pkg.artworks || [];
    const artEl = document.getElementById("artworks-list");
    artEl.innerHTML = artworks.map((a, idx) => `
      <div class="artwork-row">
        <span>${{idx + 1}}. ${{esc(a.title)}} (${{esc(a.artist)}})</span>
        <span>
          <button data-act="up" data-idx="${{idx}}" ${{idx === 0 ? "disabled" : ""}}>Yukarı</button>
          <button data-act="down" data-idx="${{idx}}" ${{idx === artworks.length - 1 ? "disabled" : ""}}>Aşağı</button>
          <button data-act="remove" data-aid="${{esc(a.id)}}" ${{artworks.length <= 3 ? "disabled" : ""}}>Çıkar</button>
        </span>
      </div>
    `).join("");
    artEl.querySelectorAll("button").forEach(btn => {{
      btn.addEventListener("click", async () => {{
        if (inFlight) return;
        const act = btn.dataset.act;
        setActionBusy(true);
        try {{
          if (act === "remove") {{
            await apiPost(`/api/packages/${{pkg.id}}/slides`, {{ action: "remove", artwork_id: btn.dataset.aid }});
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

    const cap = pkg.caption || "";
    document.getElementById("caption-box").textContent = cap;
    document.getElementById("caption-len").textContent = `${{cap.length}} / 2200 karakter`;
    document.getElementById("violations-list").innerHTML = (pf.errors || [])
      .map(e => `<li>${{esc(e)}}</li>`).join("");
  }}

  async function refreshStatus(preferId) {{
    const resp = await fetch("/api/status");
    const data = await resp.json();
    const buf = document.getElementById("buffer-pill");
    buf.textContent = `Kuyruk: ${{data.approved_count}} / ${{data.buffer_target}}`;
    buf.className = "pill " + (data.approved_count >= data.buffer_target ? "ok" : "");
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
  document.getElementById("btn-generate").addEventListener("click", async () => {{
    if (inFlight) return;
    const count = Number(document.getElementById("gen-count").value || 1);
    const useGemini = document.getElementById("use-gemini").checked;
    setActionBusy(true);
    try {{
      const res = await apiPost("/api/generate", {{ count, use_gemini: useGemini }});
      const firstId = res.generated && res.generated.length ? res.generated[0].id : null;
      await refreshStatus(firstId);
    }} catch (err) {{
      showError((err && err.message) || "Taslak üretimi başarısız oldu");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-apply-style").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/style`, {{
        cover_template: document.getElementById("cover-template").value,
        palette: document.getElementById("palette-mode").value
      }});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Stil güncellenemedi");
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
            path = urlsplit(self.path).path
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
                    cover_template = str(payload.get("cover_template") or "hero_triptych")
                    palette = str(payload.get("palette") or "light")
                    generated = service.generate_drafts(
                        count=count,
                        use_gemini=use_gemini,
                        theme_title=theme_title,
                        cover_template=cover_template,  # type: ignore[arg-type]
                        palette=palette,  # type: ignore[arg-type]
                    )
                    self._json(201, {"generated": generated, "count": len(generated)})
                    return

                action_match = re.fullmatch(r"/api/packages/([^/]+)/(approve|reject|slides|style)", path)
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

                self._json(404, {"error": "Endpoint not found."})
            except StudioError as error:
                self._json(error.status, error.payload)
            except Exception as error:
                logger.warning("studio_post_failed error_type=%s", type(error).__name__)
                self._json(500, {"error": "Internal studio error."})

    server = HTTPServer(("127.0.0.1", port), StudioHandler)
    return server
