#!/usr/bin/env python3
"""Launch the local loopback 1-page Artfolio Carousel Studio."""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.carousel_caption import format_carousel_caption  # noqa: E402
from src.carousel_copy import build_carousel_copy_bundle  # noqa: E402
from src.carousel_preflight import MAX_CAROUSEL_ARTWORKS, MIN_CAROUSEL_ARTWORKS  # noqa: E402
from src.carousel_studio_server import (  # noqa: E402
    DEFAULT_STUDIO_PORT,
    CarouselStudioService,
    StudioError,
    create_studio_server,
)
from src.feed_content import PreparedFeedContent  # noqa: E402
from src.feed_queue import APPROVED_APPROVAL_STATUS, PreparedFeedQueue  # noqa: E402
from src.models import CONFIRMED_RIGHTS_STATUSES, normalize_artwork_id  # noqa: E402
from src.museum_pool import (  # noqa: E402
    VERIFIED_RIGHTS_STATUSES,
    fetch_verified_museum_pool,
    select_balanced_carousel_candidates,
)
from src.r2_feed_queue import R2PreparedFeedQueue  # noqa: E402

_DEFAULT_THEMES = (
    "Quiet Works from Museum Collections",
    "Light and Form Across Collections",
    "Studies in Color and Shadow",
    "Portraits and Interiors in Daylight",
    "Landscape Studies in Natural Light",
)


def _load_published_ids(history_path: Path) -> set[str]:
    if not history_path.is_file():
        return set()
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    ids: set[str] = set()
    entries = data if isinstance(data, list) else data.get("posts", []) if isinstance(data, dict) else []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for key in ("artwork_id", "canonical_id", "id"):
            val = entry.get(key)
            if val:
                ids.add(str(val).strip())
        for art in entry.get("artworks", []):
            if isinstance(art, dict):
                for key in ("artwork_id", "canonical_id", "id"):
                    val = art.get(key)
                    if val:
                        ids.add(str(val).strip())
    return ids


def _load_last_published(history_path: Path) -> dict[str, Any] | None:
    if not history_path.is_file():
        return None
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries = data if isinstance(data, list) else data.get("posts", []) if isinstance(data, dict) else []
    for entry in reversed(entries):
        if isinstance(entry, dict):
            return {
                "id": entry.get("id") or entry.get("package_id") or "unknown",
                "theme_title": entry.get("theme_title") or entry.get("title") or "Published Carousel",
                "published_at": entry.get("published_at") or entry.get("timestamp"),
            }
    return None


def _normalize_studio_artwork(raw: dict[str, Any]) -> dict[str, Any]:
    art = dict(raw)
    raw_id = art.get("id") or art.get("canonical_id") or art.get("artwork_id") or art.get("source_key") or ""
    canonical_id = normalize_artwork_id(str(raw_id).strip()) if str(raw_id).strip() else ""
    if canonical_id:
        art["id"] = canonical_id
        art.setdefault("canonical_id", canonical_id)
    source = str(art.get("source") or (canonical_id.split("_", 1)[0] if "_" in canonical_id else "")).strip()
    if source:
        art["source"] = source
    date_val = str(art.get("year") or art.get("date") or "").strip()
    if date_val:
        art.setdefault("year", date_val)
        art.setdefault("date", date_val)
    museum_val = str(art.get("museum") or art.get("institution") or art.get("source") or "").strip()
    if museum_val:
        art["museum"] = museum_val
    if not art.get("artwork_url") and art.get("museum_url"):
        art["artwork_url"] = art["museum_url"]
    if art.get("rights_status") in VERIFIED_RIGHTS_STATUSES and art.get("is_public_domain") is None:
        art["is_public_domain"] = True
    return art


def _has_complete_credit_fields(art: dict[str, Any]) -> bool:
    return all(
        str(art.get(key) or "").strip()
        for key in ("artist", "title", "medium", "museum")
    ) and bool(str(art.get("year") or art.get("date") or "").strip())


def _load_local_pool_candidates(pool_dir: Path) -> list[dict[str, Any]]:
    candidates_paths = [pool_dir / "pool_index.json"]
    fallback_index = pool_dir.parent / "pool_index.json"
    if fallback_index != candidates_paths[0]:
        candidates_paths.append(fallback_index)

    for index_path in candidates_paths:
        if not index_path.is_file():
            continue
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = payload.get("artworks", []) if isinstance(payload, dict) else []
        loaded: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            normalized = _normalize_studio_artwork(item)
            image_path = normalized.get("image_path")
            if not image_path or not Path(str(image_path)).is_file():
                continue
            if (
                normalized.get("is_public_domain") is not True
                and normalized.get("rights_status") not in CONFIRMED_RIGHTS_STATUSES
            ):
                continue
            loaded.append(normalized)
        if loaded:
            return loaded
    return []


def build_studio_draft_generator(
    pool_dir: Path,
    *,
    published_ids_provider: Callable[[], set[str]] | None = None,
    fetcher: Callable[..., dict[str, Any]] = fetch_verified_museum_pool,
    default_count: int = 4,
):
    """Build a Studio draft_generator using local pool/fetcher + balanced selection + copy bundle."""
    theme_cycle = itertools.cycle(_DEFAULT_THEMES)

    def _generator(
        *,
        use_gemini: bool = False,
        theme_title: str = "",
        exclude_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        blocked_ids = set(exclude_ids or ())
        if published_ids_provider is not None:
            blocked_ids.update(published_ids_provider())

        candidates = _load_local_pool_candidates(pool_dir)
        eligible = [c for c in candidates if c.get("id") and c["id"] not in blocked_ids]

        if len(eligible) < MIN_CAROUSEL_ARTWORKS:
            try:
                fetched = fetcher(
                    pool_dir,
                    target_count=max(len(candidates) + 12, MIN_CAROUSEL_ARTWORKS + 6),
                )
                fetched_rows = fetched.get("artworks", []) if isinstance(fetched, dict) else []
                candidates = [
                    _normalize_studio_artwork(item)
                    for item in fetched_rows
                    if isinstance(item, dict)
                    and item.get("image_path")
                    and Path(str(item["image_path"])).is_file()
                ]
                eligible = [c for c in candidates if c.get("id") and c["id"] not in blocked_ids]
            except Exception as error:
                if len(eligible) < MIN_CAROUSEL_ARTWORKS:
                    raise StudioError(
                        503,
                        f"Museum artwork pool unavailable ({type(error).__name__}): {error}",
                    ) from error

        complete_candidates = [c for c in eligible if _has_complete_credit_fields(c)]
        selection_pool = complete_candidates if len(complete_candidates) >= MIN_CAROUSEL_ARTWORKS else eligible

        target = min(max(MIN_CAROUSEL_ARTWORKS, default_count), MAX_CAROUSEL_ARTWORKS)
        selected: list[dict[str, Any]] = []
        for candidate_count in range(target, MIN_CAROUSEL_ARTWORKS - 1, -1):
            picked = select_balanced_carousel_candidates(
                selection_pool,
                count=candidate_count,
                published_ids=blocked_ids,
            )
            if len(picked) >= MIN_CAROUSEL_ARTWORKS:
                selected = [dict(item) for item in picked]
                break

        if len(selected) < MIN_CAROUSEL_ARTWORKS:
            raise StudioError(
                503,
                "Not enough eligible high-resolution museum artworks to form a carousel.",
            )

        resolved_theme = theme_title.strip() or next(theme_cycle)
        bundle = build_carousel_copy_bundle(
            selected,
            theme_title=resolved_theme,
            allow_gemini=use_gemini,
        )
        caption = format_carousel_caption(bundle, selected)
        return {
            "theme_title": bundle.cover_headline or resolved_theme,
            "artworks": selected,
            "copy_bundle": bundle,
            "caption": caption,
        }

    return _generator


def build_studio_on_approve(
    queue_dir: Path,
    *,
    use_r2: bool = False,
    r2_queue_factory: Callable[[Path], R2PreparedFeedQueue] | None = None,
):
    """Build an on_approve callback writing approved Studio carousels into PreparedFeedQueue (and R2 if enabled)."""

    def _on_approve(manifest: dict[str, Any], package_dir: Path) -> None:
        slides_dir = package_dir / "slides"
        slide_paths = tuple(str(slides_dir / name) for name in manifest.get("slides", []))
        artworks = tuple(_normalize_studio_artwork(art) for art in manifest.get("artworks", []))
        metadata = {
            "approval_status": APPROVED_APPROVAL_STATUS,
            "studio_package_id": manifest.get("id"),
            "cover_template": manifest.get("cover_template"),
            "palette": manifest.get("palette"),
        }
        try:
            content = PreparedFeedContent(
                "carousel",
                artworks,
                slide_paths,
                str(manifest.get("caption") or ""),
                publication_metadata=metadata,
                theme_id=manifest.get("theme_id"),
                theme_family=manifest.get("theme_family"),
                carousel_format=manifest.get("carousel_format"),
            )
            local_queue = PreparedFeedQueue(queue_dir)
            queue_pkg_id = local_queue.enqueue_package(content)
            if use_r2:
                remote = (
                    r2_queue_factory(queue_dir / ".r2-sync")
                    if r2_queue_factory is not None
                    else R2PreparedFeedQueue(queue_dir / ".r2-sync")
                )
                remote.enqueue_package(local_queue, queue_pkg_id)
        except (ValueError, RuntimeError, OSError, KeyError) as error:
            raise StudioError(422, f"Queue approval sync failed: {error}") from error

    return _on_approve


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve the local Artfolio Carousel Studio.")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_STUDIO_PORT,
        help=f"Loopback TCP port (default: {DEFAULT_STUDIO_PORT})",
    )
    parser.add_argument(
        "--studio-dir",
        type=Path,
        default=ROOT / "data" / "studio",
        help="Directory for draft/approved carousel studio packages",
    )
    parser.add_argument(
        "--history-path",
        type=Path,
        default=ROOT / "data" / "history.json",
        help="Optional publication history JSON for published IDs and last-published status",
    )
    parser.add_argument(
        "--pool-dir",
        type=Path,
        default=ROOT / "data" / "pool",
        help="Directory containing pool_index.json and cached museum images",
    )
    parser.add_argument(
        "--queue-dir",
        type=Path,
        default=ROOT / "data" / "feed_queue",
        help="Local PreparedFeedQueue directory for approved Studio carousels",
    )
    parser.add_argument(
        "--r2",
        action="store_true",
        help="Also upload approved Studio packages into private R2PreparedFeedQueue",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the local Studio URL in the default browser on startup",
    )
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    def _published_provider() -> set[str]:
        return _load_published_ids(args.history_path)

    service = CarouselStudioService(
        args.studio_dir,
        draft_generator=build_studio_draft_generator(
            args.pool_dir,
            published_ids_provider=_published_provider,
        ),
        published_ids_provider=_published_provider,
        on_approve=build_studio_on_approve(args.queue_dir, use_r2=args.r2),
        last_published=_load_last_published(args.history_path),
    )
    try:
        with create_studio_server(service, port=args.port) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"ARTFOLIO Carousel Studio: {url}", flush=True)
            if args.open:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except Exception as error:
        print(f"Carousel Studio failed ({type(error).__name__}): {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
