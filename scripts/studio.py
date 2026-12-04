#!/usr/bin/env python3
"""Launch the local loopback 1-page Artfolio Carousel Studio."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.carousel_copy import build_curatorial_caption_bundle  # noqa: E402
from src.carousel_design import (  # noqa: E402
    choose_cover_family,
    choose_palette_for_artworks,
)
from src.carousel_preflight import MAX_CAROUSEL_ARTWORKS, MIN_CAROUSEL_ARTWORKS  # noqa: E402
from src.carousel_studio_server import (  # noqa: E402
    DEFAULT_STUDIO_PORT,
    CarouselStudioService,
    StudioError,
    create_studio_server,
)
from src.curatorial_selector import (  # noqa: E402
    build_inclusion_reasons,
    parse_year_span,
    select_artworks_for_topic,
    suggest_replacement_artwork,
)
from src.curatorial_topics import discover_topics, load_topic_pool  # noqa: E402
from src.feed_content import PreparedFeedContent  # noqa: E402
from src.feed_queue import APPROVED_APPROVAL_STATUS, PreparedFeedQueue  # noqa: E402
from src.models import CONFIRMED_RIGHTS_STATUSES, normalize_artwork_id  # noqa: E402
from src.museum_pool import (  # noqa: E402
    VERIFIED_RIGHTS_STATUSES,
    fetch_verified_museum_pool,
    select_balanced_carousel_candidates,
)
from src.r2_feed_queue import R2PreparedFeedQueue  # noqa: E402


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
    if not art.get("source_url"):
        source_url = art.get("artwork_url") or art.get("museum_url")
        if source_url:
            art["source_url"] = str(source_url)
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


def _build_local_fallback_topic(
    selected: list[dict[str, Any]],
    *,
    theme_title: str = "",
) -> dict[str, Any]:
    """Build a grounded, non-generic topic dict from selected local-pool artworks."""
    years: list[int] = []
    for art in selected:
        span = parse_year_span(art.get("year") or art.get("date") or art.get("creation_date"))
        if span is not None:
            years.extend([span[0], span[1]])
    sources = sorted({str(a.get("source") or "met").strip().lower() for a in selected if a.get("source")}) or ["met"]

    if years:
        min_y, max_y = min(years), max(years)
        if min_y == max_y:
            title_en = theme_title.strip() or f"Paintings Dated to {min_y}"
            title_tr = f"{min_y} Yilina Tarihlenen Resimler"
            criteria: dict[str, Any] = {
                "search_queries": [str(min_y)],
                "exact_year": min_y,
                "min_works": MIN_CAROUSEL_ARTWORKS,
                "target_works": len(selected),
            }
            category = "specific_year"
            desc_en = f"Verified public-domain paintings dated precisely to {min_y}."
            desc_tr = f"Kesin olarak {min_y} yilina tarihlenen dogrulanmis kamu mali resimler."
        else:
            title_en = theme_title.strip() or f"Paintings Created Between {min_y} and {max_y}"
            title_tr = f"{min_y} ile {max_y} Arasinda Uretilen Resimler"
            criteria = {
                "search_queries": [f"{min_y}-{max_y}"],
                "year_range": [min_y, max_y],
                "min_works": MIN_CAROUSEL_ARTWORKS,
                "target_works": len(selected),
            }
            category = "date_range_period"
            desc_en = f"A chronological selection of verified museum paintings made between {min_y} and {max_y}."
            desc_tr = f"{min_y} ile {max_y} yillari arasinda uretilen dogrulanmis muze resimlerinden kronolojik secki."
        topic_id = f"local_span_{min_y}_{max_y}"
        format_type = "C"
    else:
        title_en = theme_title.strip() or "Surface and Brushwork in Historic Oil Painting"
        title_tr = "Tarihi Yagliboya Resimde Yuzey ve Firca Izi"
        criteria = {
            "search_queries": ["oil on canvas"],
            "min_works": MIN_CAROUSEL_ARTWORKS,
            "target_works": len(selected),
        }
        category = "medium_technique"
        format_type = "A"
        desc_en = "Close visual studies of brushwork, light, and surface across verified public-domain paintings."
        desc_tr = "Dogrulanmis kamu mali resimlerde firca izi, isik ve yuzey incelemeleri."
        topic_id = "local_surface_brushwork"

    breakdown = {
        "curiosity": 13,
        "thematic_link": 17,
        "visual_appeal": 13,
        "originality": 8,
        "save_potential": 8,
        "share_potential": 8,
        "source_reliability": 14,
        "completeness": 5,
    }
    return {
        "topic_id": topic_id,
        "title_en": title_en,
        "title_tr": title_tr,
        "category": category,
        "format_type": format_type,
        "description_en": desc_en,
        "description_tr": desc_tr,
        "selection_criteria": criteria,
        "potential_sources": sources,
        "cover_family": "editorial_split",
        "palette": "warm_ivory",
        "estimated_slides": len(selected) + 1,
        "score_breakdown": breakdown,
        "editorial_score": sum(breakdown.values()),
        "verification_status": "verified_ready",
    }


def _enrich_selected_artworks(
    selected: list[dict[str, Any]],
    topic: dict[str, Any],
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    for item in selected:
        art = _normalize_studio_artwork(item)
        if not art.get("inclusion_reason_en") or not art.get("inclusion_reason_tr"):
            reason_en, reason_tr = build_inclusion_reasons(
                art,
                topic,
                list(art.get("matched_keywords") or ()),
            )
            art.setdefault("inclusion_reason_en", reason_en)
            art.setdefault("inclusion_reason_tr", reason_tr)
        enriched.append(art)
    return enriched


def build_studio_draft_generator(
    pool_dir: Path,
    *,
    published_ids_provider: Callable[[], set[str]] | None = None,
    fetcher: Callable[..., dict[str, Any]] = fetch_verified_museum_pool,
    default_count: int = 4,
):
    """Build a V2 Topic-First Studio draft_generator with graceful offline local-pool fallback."""
    recent_covers: list[str] = []
    recent_palettes: list[str] = []

    def _generator(
        *,
        use_gemini: bool = False,
        theme_title: str = "",
        topic_id: str | None = None,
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
        discovered = discover_topics(selection_pool, limit=50)

        chosen_topic: dict[str, Any] | None = None
        selected: list[dict[str, Any]] = []

        if topic_id:
            all_topics = [*discovered, *load_topic_pool()]
            matched_topic = next(
                (t for t in all_topics if str(t.get("topic_id") or "").strip().lower() == topic_id.strip().lower()),
                None,
            )
            if matched_topic is not None:
                res = select_artworks_for_topic(
                    matched_topic,
                    candidates=selection_pool,
                    fetch_live=False,
                    excluded_ids=blocked_ids,
                    min_works=MIN_CAROUSEL_ARTWORKS,
                    target_works=target,
                )
                if res.sufficient:
                    chosen_topic = dict(matched_topic)
                    selected = [dict(item) for item in res.selected]

        if not selected:
            for candidate_topic in discovered:
                res = select_artworks_for_topic(
                    candidate_topic,
                    candidates=selection_pool,
                    fetch_live=False,
                    excluded_ids=blocked_ids,
                    min_works=MIN_CAROUSEL_ARTWORKS,
                    target_works=target,
                )
                if res.sufficient:
                    chosen_topic = dict(candidate_topic)
                    selected = [dict(item) for item in res.selected]
                    break

        if len(selected) < MIN_CAROUSEL_ARTWORKS:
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

        if chosen_topic is None:
            chosen_topic = _build_local_fallback_topic(selected, theme_title=theme_title)
        elif theme_title.strip():
            chosen_topic = dict(chosen_topic)
            chosen_topic["title_en"] = theme_title.strip()

        enriched_selected = _enrich_selected_artworks(selected, chosen_topic)
        copy_result = build_curatorial_caption_bundle(
            chosen_topic,
            enriched_selected,
            allow_gemini=use_gemini,
        )
        cover_family = choose_cover_family(
            chosen_topic,
            enriched_selected,
            recent_covers=recent_covers,
        )
        palette = choose_palette_for_artworks(
            enriched_selected,
            recent_palettes=recent_palettes,
        )
        recent_covers.append(cover_family)
        recent_palettes.append(palette)

        return {
            "theme_title": copy_result.title_en or chosen_topic.get("title_en") or "Historic Paintings",
            "title_tr": copy_result.title_tr or chosen_topic.get("title_tr") or "",
            "topic": chosen_topic,
            "artworks": enriched_selected,
            "copy_bundle": copy_result.bundle,
            "caption": copy_result.caption_en,
            "caption_tr": copy_result.caption_tr,
            "cover_template": cover_family,
            "palette": palette,
        }

    return _generator


def build_studio_replacement_provider(pool_dir: Path):
    """Build a Studio single-artwork replacement provider backed by the local pool."""

    def _replace(
        *,
        topic: dict[str, Any],
        current_ids: set[str],
        excluded_ids: set[str],
    ) -> dict[str, Any] | None:
        candidates = _load_local_pool_candidates(pool_dir)
        suggested = suggest_replacement_artwork(
            topic,
            current_ids=current_ids,
            candidates=candidates,
            excluded_ids=excluded_ids,
        )
        if suggested is None:
            return None
        return _normalize_studio_artwork(suggested)

    return _replace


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
        replacement_provider=build_studio_replacement_provider(args.pool_dir),
        local_artworks_provider=lambda: _load_local_pool_candidates(args.pool_dir),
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
