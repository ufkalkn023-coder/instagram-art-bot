#!/usr/bin/env python3
"""Launch the local loopback 1-page Artfolio Carousel Studio."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import webbrowser
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from collections.abc import MutableMapping
from typing import Any

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.carousel_caption import format_ordered_museum_credits  # noqa: E402
from src.caption_fact_check import check_caption_facts  # noqa: E402
from src.carousel_copy import build_curatorial_caption_bundle, load_caption_skill_guidance  # noqa: E402
from src.production_metrics import stage  # noqa: E402
from src.studio.review_feedback import StudioReviewFeedback  # noqa: E402
from src.cover_headline_editor import generate_cover_headline  # noqa: E402
from src.editorial_research_context import (  # noqa: E402
    attach_research_notes,
    build_research_context,
    research_lineage,
)
from src.research_briefs import attach_topic_brief  # noqa: E402
from src.carousel_design import (  # noqa: E402
    ARTFOLIO_COVER_PALETTES,
    choose_cover_family,
    choose_palette_for_artworks,
)
from src.carousel_preflight import MAX_CAROUSEL_ARTWORKS, MIN_CAROUSEL_ARTWORKS  # noqa: E402
from src.editorial_quality_gate import caption_independent_blockers  # noqa: E402
from src.carousel_studio_server import (  # noqa: E402
    DEFAULT_STUDIO_DIR,
    DEFAULT_STUDIO_PORT,
    CarouselStudioService,
    StudioError,
    create_studio_server,
)
from src.curatorial_selector import (  # noqa: E402
    DEFAULT_FALLBACK_COUNT,
    _artwork_audit_summary,
    _ensure_cached_image_with_reason,
    build_inclusion_reasons,
    load_archive_publish_ready_artworks,
    load_library_candidates_for_topic,
    select_artworks_for_topic,
    suggest_replacement_artwork,
)
from src.curatorial_relevance import build_topic_profile, suggest_alternative_topics  # noqa: E402
from src.curatorial_topics import discover_topics, load_topic_pool  # noqa: E402
from src.feed_content import PreparedFeedContent  # noqa: E402
from src.feed_queue import (  # noqa: E402
    APPROVED_APPROVAL_STATUS,
    ARTWORK_FIELDS,
    PreparedFeedQueue,
    QueueWithdrawRefused,
)
from src.feed_queue_sync import landed_in_r2  # noqa: E402
from src.models import CONFIRMED_RIGHTS_STATUSES, normalize_artwork_id  # noqa: E402
from src.museum_pool import (  # noqa: E402
    VERIFIED_RIGHTS_STATUSES,
    fetch_verified_museum_pool,
)
from src.publication_state import source_embargoed  # noqa: E402
from src.rights_policy import is_non_commercial_artwork  # noqa: E402
from src.r2_feed_queue import R2PreparedFeedQueue  # noqa: E402
from src.text_folding import fold_diacritics  # noqa: E402
from src.studio.cover_lab_adapter import (  # noqa: E402
    StudioCoverDesigner,
    cover_lab_dependencies_missing,
)

DEFAULT_ARCHIVE_DB = ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"
DEFAULT_CACHE_DIR = ROOT / "output" / "image_cache"
DEFAULT_STUDIO_INNER_COUNT = 5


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
            normalized.setdefault("library_origin", "local_pool")
            loaded.append(normalized)
        if loaded:
            return loaded
    return []


def _resolve_cache_dirs(pool_dir: Path, cache_dir: Path | None) -> tuple[Path, ...]:
    dirs: list[Path] = []
    seen: set[Path] = set()
    for candidate in (pool_dir / "images", cache_dir):
        if candidate is None:
            continue
        resolved = Path(candidate).resolve()
        if resolved not in seen:
            seen.add(resolved)
            dirs.append(Path(candidate))
    return tuple(dirs)


def _load_archive_candidates(
    library_db: Path | None,
    *,
    cache_dirs: Sequence[Path] = (),
) -> tuple[list[dict[str, Any]], str | None]:
    if library_db is None:
        return [], None
    db_path = Path(library_db)
    if not db_path.is_file():
        return [], f"sqlite_db_missing:{db_path.name}"
    try:
        rows = load_archive_publish_ready_artworks(db_path, cache_dirs=cache_dirs)
    except Exception as error:
        return [], f"sqlite_query_failed:{type(error).__name__}"
    normalized = [_normalize_studio_artwork(item) for item in rows]
    for item in normalized:
        item["library_origin"] = "sqlite"
    if not normalized:
        return [], "sqlite_no_publish_ready_artworks"
    return normalized, None


def _summarize_library_origin(artworks: Sequence[dict[str, Any]], *, default: str = "local_pool") -> str:
    origins = {
        str(art.get("library_origin") or "").strip()
        for art in artworks
        if str(art.get("library_origin") or "").strip()
    }
    if not origins:
        return default
    return next(iter(origins)) if len(origins) == 1 else "mixed"


def _append_cover_credit(
    caption_en: str,
    caption_tr: str,
    cover_artwork: dict[str, Any] | None,
) -> tuple[str, str]:
    if cover_artwork is None:
        return caption_en, caption_tr
    cover_credit = format_ordered_museum_credits([cover_artwork]).removeprefix("1. ").strip()
    if not cover_credit:
        return caption_en, caption_tr
    en_out = caption_en.strip()
    if f"Cover: {cover_credit}" not in en_out:
        en_out = f"{en_out}\n\nCover: {cover_credit}" if en_out else f"Cover: {cover_credit}"
    tr_out = caption_tr.strip()
    if f"Kapak: {cover_credit}" not in tr_out:
        tr_out = f"{tr_out}\n\nKapak: {cover_credit}" if tr_out else f"Kapak: {cover_credit}"
    return en_out, tr_out


def _build_studio_selection_audit(
    *,
    source: str,
    library_db: Path | None,
    source_fallback_reason: str | None,
    copy_origin: str,
    cover_artwork: dict[str, Any] | None,
    inner_artworks: list[dict[str, Any]],
    preselected_fallbacks: Sequence[dict[str, Any]] = (),
    replacements: Sequence[dict[str, Any]] = (),
    failed_candidates: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    all_works = ([cover_artwork, *inner_artworks] if cover_artwork is not None else list(inner_artworks))
    final_by_slot: dict[int, dict[str, Any]] = {}
    if cover_artwork is not None:
        final_by_slot[0] = cover_artwork
        for idx, art in enumerate(inner_artworks, start=1):
            final_by_slot[idx] = art
    else:
        for idx, art in enumerate(inner_artworks):
            final_by_slot[idx] = art

    enriched_replacements: list[dict[str, Any]] = []
    for entry in replacements:
        rec = dict(entry)
        slot_index = int(rec.get("slot_index", 0))
        rec["slot"] = "cover" if (cover_artwork is not None and slot_index == 0) else "artwork"
        rec["slide_number"] = slot_index + 1 if cover_artwork is not None else slot_index + 2
        enriched_replacements.append(rec)
        target_art = final_by_slot.get(slot_index)
        if target_art is not None:
            target_art["fallback_replacement"] = dict(rec)

    source_labels = {
        "sqlite_archive": "SQLite Arşiv (publish_ready)",
        "local_pool_fallback": "Yerel Havuz (güvenli geri dönüş)",
        "local_pool": "Yerel Havuz",
    }
    library_origin = _summarize_library_origin(all_works, default="sqlite" if source == "sqlite_archive" else "local_pool")
    sqlite_count = sum(1 for art in all_works if art.get("library_origin") == "sqlite")
    local_count = sum(1 for art in all_works if art.get("library_origin") == "local_pool")
    cache_hits = sum(1 for art in all_works if art.get("image_cache_hit") is True)
    downloaded_count = sum(1 for art in all_works if art.get("image_cache_hit") is False)

    return {
        "mode": "automatic",
        "source": source,
        "source_label": source_labels.get(source, source),
        "library_origin": library_origin,
        "archive_tier": "publish_ready" if sqlite_count > 0 else None,
        "library_db": str(library_db) if library_db is not None else None,
        "fallback_used": bool(source == "local_pool_fallback" or enriched_replacements),
        "source_fallback_used": source == "local_pool_fallback",
        "source_fallback_reason": source_fallback_reason,
        "copy_origin": copy_origin,
        "sqlite_artworks_used": sqlite_count,
        "local_pool_artworks_used": local_count,
        "cache_hits": cache_hits,
        "downloaded_count": downloaded_count,
        "preselected_fallbacks": [_artwork_audit_summary(fb) for fb in preselected_fallbacks],
        "replacements": enriched_replacements,
        "failed_candidates": [dict(item) for item in failed_candidates],
    }


def _curatorial_audit(
    selection: Any,
    *,
    cover_artwork: dict[str, Any] | None,
    inner_artworks: Sequence[dict[str, Any]],
    search_passes: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Studio-only editorial record: why each work is here, with its metadata evidence."""

    def _entry(art: dict[str, Any], slot: str) -> dict[str, Any]:
        ev = art.get("topic_evidence") or {}
        rel = ev.get("relevance") or {}
        return {
            "slot": slot,
            "canonical_id": str(art.get("canonical_id") or art.get("id") or ""),
            "title": art.get("title"),
            "artist": art.get("artist") or art.get("artist_name"),
            "tier": art.get("curatorial_tier") or ev.get("tier"),
            "strength": art.get("relevance_strength"),
            "reason_en": rel.get("reason_en") or ev.get("justification_en"),
            "reason_tr": rel.get("reason_tr") or ev.get("justification_tr"),
            "evidence": list(rel.get("evidence") or [])[:4],
            "source": {
                "museum": art.get("museum") or art.get("museum_name"),
                "url": art.get("source_url") or art.get("artwork_url"),
                "archive_tier": art.get("archive_tier") or "publish_ready",
            },
        }

    works = []
    if cover_artwork is not None:
        works.append(_entry(cover_artwork, "cover") | {
            "cover_reason_en": cover_artwork.get("cover_selection_reason_en"),
            "cover_reason_tr": cover_artwork.get("cover_selection_reason_tr"),
        })
    works.extend(_entry(art, f"inner_{i}") for i, art in enumerate(inner_artworks, start=1))
    return {
        "profile": getattr(selection, "profile", None),
        "composition": getattr(selection, "composition", None),
        "works": works,
        "rejected_candidates": list(getattr(selection, "rejected_candidates", ()) or ())[:25],
        "rejected_counts": dict(getattr(selection, "rejected_counts", {}) or {}),
        "search_passes": list(search_passes),
        "random_fallback_used": False,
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


def _selection_judge_review(
    topic: dict[str, Any],
    works: Sequence[dict[str, Any]],
    fallbacks: Sequence[dict[str, Any]],
    *,
    config: Any,
    library_db: Path | None,
) -> dict[str, Any]:
    """Model judge review flags for a finished selection (owner decision 2026-12-09).

    Runs after selection, never removes or swaps a work and never blocks publishing: any
    failure is recorded as a review flag and the draft continues.
    """
    from src import selection_judge

    if config is None or getattr(config, "mode", "off") == "off":
        return {"enabled": False, "status": "disabled", "needs_human_review": False, "blocks_publish": False}

    def _cid(item: Mapping[str, Any]) -> str:
        return str(item.get("canonical_id") or item.get("id") or "").strip()

    try:
        conn = None
        if library_db is not None and Path(library_db).is_file():
            conn = selection_judge.open_knowledge_db(Path(library_db))
        try:
            return selection_judge.review_selection(
                topic,
                [_cid(w) for w in works if _cid(w)],
                [_cid(f) for f in fallbacks if _cid(f)],
                config=config,
                conn=conn,
            )
        finally:
            if conn is not None:
                conn.close()
    except Exception as error:  # noqa: BLE001 - the judge must never stop draft production
        return {
            "enabled": True,
            "mode": getattr(config, "mode", None),
            "status": "error",
            "error": type(error).__name__,
            "needs_human_review": True,
            "blocks_publish": False,
            "review_reasons": ["judge_error"],
        }


def _publishable(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows the publisher accepts: no embargoed source (src/publication_state.py, EMBARGOED_SOURCES)
    and no non-commercial institution, also when an aggregator such as Wikidata lists the work."""
    return [r for r in rows if not source_embargoed(r.get("canonical_id") or r.get("id") or "")
            and not is_non_commercial_artwork(r)]


def topic_archive_candidates(
    topic: Mapping[str, Any],
    archive_eligible: Sequence[dict[str, Any]],
    *,
    library_db: Path | None,
    cache_dirs: Sequence[Path] = (),
    widened: bool = False,
) -> list[dict[str, Any]]:
    """Collect topic candidates: indexed archive search first, then term-matched archive rows.

    The whole archive is never handed to the selector as-is; only rows whose metadata
    mentions a profile term (or the topic artist) are considered. ``widened`` adds the
    rights-verified research tier (never used in library-only mode).
    """
    profile = build_topic_profile(dict(topic))
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    if library_db is not None:
        for item in load_library_candidates_for_topic(
            topic,
            library_db=library_db,
            publish_ready_only=not widened,
            include_pool_index=False,
            limit=300,
            cache_dirs=cache_dirs,
        ):
            norm = _normalize_studio_artwork(item)
            norm["library_origin"] = "sqlite"
            if widened:
                norm.setdefault("archive_tier", "research_only")
            cid = str(norm.get("canonical_id") or norm.get("id") or "").strip()
            if cid and cid not in seen:
                seen.add(cid)
                merged.append(norm)
    terms = [t for t in profile.search_terms if len(t) >= 3]
    # Folded on both sides: a topic spelled "Hammershoi" must find "Hammershøi" records.
    surname = fold_diacritics(profile.artist.split()[-1]).lower() if profile.artist else ""
    for item in archive_eligible:
        cid = str(item.get("canonical_id") or item.get("id") or "").strip()
        if not cid or cid in seen:
            continue
        blob = " ".join(
            str(item.get(k) or "") for k in ("title", "description", "style_or_period", "culture", "medium")
        ).lower() + " " + " ".join(str(x) for x in (item.get("subjects") or ())).lower()
        artist_blob = fold_diacritics(item.get("artist") or item.get("artist_name") or "").lower()
        if (surname and surname in artist_blob) or any(t in blob for t in terms) or (
            profile.structural_is_subject and not profile.artist
        ):
            seen.add(cid)
            merged.append(item)
    return merged


def build_studio_draft_generator(
    pool_dir: Path,
    *,
    published_ids_provider: Callable[[], set[str]] | None = None,
    fetcher: Callable[..., dict[str, Any]] = fetch_verified_museum_pool,
    default_count: int = 4,
    library_db: Path | None = None,
    cache_dir: Path | None = None,
    allow_image_download: bool = True,
    selection_judge: Any = None,
    library_only: bool = False,
    extra_topics: Callable[[], Sequence[dict[str, Any]]] | None = None,
):
    """Build a V2 Topic-First Studio draft_generator backed by SQLite publish_ready archive with local-pool fallback.

    ``extra_topics`` returns topics outside the pool that a pinned draft may name: the ones
    work-first specs carry (backlog #298, src/work_first.py).

    ``library_only`` (the autopilot, owner rule 2026-12-11): works come only from the
    publish_ready library; the widened research tier and the local pool are never searched.

    ``selection_judge`` (a ``selection_judge.JudgeConfig``) adds the model judge's review flags
    to ``selection_audit["judge"]``; ``None`` or mode ``off`` records it as disabled.
    """
    recent_covers: list[str] = []
    recent_palettes: list[str] = []
    cache_dirs = _resolve_cache_dirs(pool_dir, cache_dir)
    effective_cache_dir = Path(cache_dir) if cache_dir is not None else (pool_dir / "images")

    def _merge_topic_archive_candidates(
        topic: dict[str, Any],
        archive_eligible: list[dict[str, Any]],
        *,
        widened: bool = False,
    ) -> list[dict[str, Any]]:
        return topic_archive_candidates(topic, archive_eligible, library_db=library_db,
                                        cache_dirs=cache_dirs, widened=widened)

    def _finalize_draft(
        *,
        chosen_topic: dict[str, Any],
        selected: list[dict[str, Any]],
        use_gemini: bool,
        theme_title: str,
        source: str,
        source_fallback_reason: str | None,
        separate_cover: bool,
        preselected_fallbacks: Sequence[dict[str, Any]] = (),
        replacements: Sequence[dict[str, Any]] = (),
        failed_candidates: Sequence[dict[str, Any]] = (),
        selection: Any = None,
        search_passes: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        topic_copy = dict(chosen_topic)
        if theme_title.strip():
            topic_copy["title_en"] = theme_title.strip()

        enriched_all = _enrich_selected_artworks(selected, topic_copy)
        cover_artwork: dict[str, Any] | None = None
        if separate_cover:
            if len(enriched_all) < MIN_CAROUSEL_ARTWORKS + 1:
                raise StudioError(
                    422,
                    "Ayrı kapak ve iç slaytlar için yeterli benzersiz eser bulunamadı.",
                )
            seen_final_ids: set[str] = set()
            for art in enriched_all:
                cid = str(art.get("canonical_id") or art.get("id") or "").strip()
                if not cid or cid in seen_final_ids:
                    raise StudioError(422, "Seçilen kapak ve iç eserler benzersiz olmalıdır.")
                seen_final_ids.add(cid)
            # The selector puts the strongest primary work in slot 0 for the cover.
            cover_artwork = enriched_all[0]
            inner_artworks = enriched_all[1:]
        else:
            inner_artworks = enriched_all

        with stage("research"):
            research_context = build_research_context(
                topic_copy,
                inner_artworks,
                cover_artwork=cover_artwork,
                library_db=library_db,
            )
            attach_research_notes(
                [*([cover_artwork] if cover_artwork is not None else []), *inner_artworks],
                research_context,
            )
            # Series topics: episode brief from the YouTube archive, as rewrite-only facts.
            attach_topic_brief(
                research_context,
                topic_copy,
                [*([cover_artwork] if cover_artwork is not None else []), *inner_artworks],
            )

        precheck_blockers: list[str] = []
        if use_gemini:
            # Deterministic pre-model check: never pay for copy on a package that the
            # editorial gate will block on topic/artwork grounds whatever the copy says.
            with stage("pre_model_check"):
                precheck_blockers = caption_independent_blockers(
                    topic_copy, inner_artworks, cover_artwork=cover_artwork
                )
            if precheck_blockers:
                use_gemini = False
        with stage("headline"):
            headline_editor = (
                generate_cover_headline(
                    topic_copy,
                    inner_artworks,
                    cover_artwork=cover_artwork,
                    allow_gemini=True,
                )
                if use_gemini
                else None
            )
        with stage("caption"):
            copy_result = build_curatorial_caption_bundle(
                topic_copy,
                inner_artworks,
                allow_gemini=use_gemini,
                headline_editor=headline_editor,
                editorial_guidance=load_caption_skill_guidance() if use_gemini else "",
            )
        bundle = copy_result.bundle
        if headline_editor and headline_editor.get("status") == "grounded":
            bundle = replace(bundle, cover_headline=headline_editor["headline_en"])

        caption_en, caption_tr = _append_cover_credit(
            copy_result.caption_en,
            copy_result.caption_tr,
            cover_artwork,
        )

        if cover_artwork is not None:
            allowed_palettes = tuple(p for pair in ARTFOLIO_COVER_PALETTES.values() for p in pair)
            palette = choose_palette_for_artworks(
                [cover_artwork],
                recent_palettes=recent_palettes,
                allowed_palettes=allowed_palettes,
            )
            cover_family = next(
                mode for mode, palettes in ARTFOLIO_COVER_PALETTES.items() if palette in palettes
            )
            slide_style = "artfolio_gallery"
        else:
            cover_family = choose_cover_family(
                topic_copy,
                inner_artworks,
                recent_covers=recent_covers,
            )
            palette = choose_palette_for_artworks(
                inner_artworks,
                recent_palettes=recent_palettes,
            )
            slide_style = "auto"

        recent_covers.append(cover_family)
        recent_palettes.append(palette)

        selection_audit = _build_studio_selection_audit(
            source=source,
            library_db=library_db,
            source_fallback_reason=source_fallback_reason,
            copy_origin="existing_gemini" if copy_result.used_gemini else "offline_template",
            cover_artwork=cover_artwork,
            inner_artworks=inner_artworks,
            preselected_fallbacks=preselected_fallbacks,
            replacements=replacements,
            failed_candidates=failed_candidates,
        )
        selection_audit["research"] = research_lineage(research_context)
        selection_audit["model"] = {
            "requested": bool(use_gemini or precheck_blockers),
            "used": bool(copy_result.used_gemini),
            "provider": "existing_gemini" if (use_gemini or precheck_blockers) else None,
            "fallback_reason": (
                "model_skipped_precheck"
                if precheck_blockers
                else None if copy_result.used_gemini else copy_result.model_fallback_reason
            ),
            "headline_status": (headline_editor or {}).get("status") if headline_editor else "not_requested",
        }
        if precheck_blockers:
            selection_audit["model"]["precheck_blockers"] = precheck_blockers
        selection_audit["curatorial"] = _curatorial_audit(
            selection,
            cover_artwork=cover_artwork,
            inner_artworks=inner_artworks,
            search_passes=search_passes,
        )
        with stage("selection_judge"):
            selection_audit["judge"] = _selection_judge_review(
                chosen_topic,
                [*([cover_artwork] if cover_artwork is not None else []), *inner_artworks],
                preselected_fallbacks,
                config=selection_judge,
                library_db=library_db,
            )

        draft: dict[str, Any] = {
            "theme_title": copy_result.title_en or topic_copy.get("title_en") or "Historic Paintings",
            "title_tr": copy_result.title_tr or topic_copy.get("title_tr") or "",
            "topic": topic_copy,
            "artworks": inner_artworks,
            "copy_bundle": bundle,
            "cover_headline_editor": headline_editor,
            "caption": caption_en,
            "caption_tr": caption_tr,
            "cover_template": cover_family,
            "palette": palette,
            "slide_style": slide_style,
            "library_origin": selection_audit["library_origin"],
            "selection_audit": selection_audit,
            "research_context": research_context,
        }
        if cover_artwork is not None:
            draft["cover_artwork"] = cover_artwork
        return draft

    def _run_selection(
        topic: dict[str, Any],
        candidates: list[dict[str, Any]],
        blocked_ids: set[str],
        required_total: int,
        *,
        download: bool,
    ):
        with stage("artwork_search"):
            return _select(topic, candidates, blocked_ids, required_total, download=download)

    def _select(
        topic: dict[str, Any],
        candidates: list[dict[str, Any]],
        blocked_ids: set[str],
        required_total: int,
        *,
        download: bool,
        pinned_ids: Sequence[str] | None = None,
    ):
        if pinned_ids is None:  # a pinned work keeps its place: the gate names it as blocked
            candidates = _publishable(candidates)

        def _run(blocked: set[str]):
            return select_artworks_for_topic(
                topic,
                candidates=candidates,
                fetch_live=False,
                download_images=download,
                validate_local_images=True,
                prefer_cached=True,
                cache_dir=effective_cache_dir,
                cache_dirs=cache_dirs,
                excluded_ids=blocked,
                min_works=required_total,
                target_works=required_total,
                fallback_count=DEFAULT_FALLBACK_COUNT,
                pinned_ids=list(pinned_ids) if pinned_ids else None,
            )

        return _judged_selection(topic, _run, blocked_ids)

    def _judged_selection(topic: dict[str, Any], run: Callable[[set[str]], Any], blocked_ids: set[str]):
        """Round 4: the judge's topic-level verdict acts inside selection, for every slot.

        Every pass (archive, widened archive, local pool, pinned) goes through here, and the
        judge looks at the outcome, so image-resolution and download replacements are judged
        like any other slot. A judge failure never stops production: the plain selection is
        used and the post-selection review flags the package.
        """
        if selection_judge is None or getattr(selection_judge, "mode", "off") == "off":
            return run(set(blocked_ids))
        from src import selection_judge as sj

        conn = None
        try:
            if library_db is not None and Path(library_db).is_file():
                conn = sj.open_knowledge_db(Path(library_db))
            res, _excluded = sj.judge_filtered_selection(topic, run, set(blocked_ids), config=selection_judge,
                                                          conn=conn)
            return res
        except Exception as error:  # noqa: BLE001 - the judge must never stop draft production
            logger.warning("[judge] selection-time judging failed (%s); plain selection used", type(error).__name__)
            return run(set(blocked_ids))
        finally:
            if conn is not None:
                conn.close()

    def _pass_record(name: str, candidates: Sequence[Any], res: Any) -> dict[str, Any]:
        comp = res.composition or {}
        return {
            "pass": name,
            "candidates_considered": len(candidates),
            "qualified_primary": comp.get("qualified_primary_available", 0),
            "qualified_secondary": comp.get("qualified_secondary_available", 0),
            "selected": len(res.selected),
            "sufficient": bool(res.sufficient),
        }

    def _select_topic_with_widening(
        topic: dict[str, Any],
        archive_pool: list[dict[str, Any]],
        blocked_ids: set[str],
        required_total: int,
        *,
        widen: bool,
    ) -> tuple[Any, str, list[dict[str, Any]]]:
        """Search the curated archive, then (if allowed) the wider verified archive, then the local pool."""
        passes: list[dict[str, Any]] = []
        with stage("artwork_search"):
            candidates = _merge_topic_archive_candidates(topic, archive_pool)
        res = _run_selection(topic, candidates, blocked_ids, required_total, download=allow_image_download)
        passes.append(_pass_record("publish_ready_archive", candidates, res))
        if res.sufficient or not widen:
            return res, "sqlite_archive", passes

        # Broader but still topic-bound: rights-verified research tier of the same archive.
        with stage("artwork_search"):
            wide = _merge_topic_archive_candidates(topic, [], widened=True)
        merged = {str(c.get("canonical_id") or c.get("id")): c for c in candidates}
        for item in wide:
            merged.setdefault(str(item.get("canonical_id") or item.get("id")), item)
        wide_candidates = list(merged.values())
        wide_res = _run_selection(topic, wide_candidates, blocked_ids, required_total, download=allow_image_download)
        passes.append(_pass_record("widened_verified_archive", wide_candidates, wide_res))
        if wide_res.sufficient:
            return wide_res, "sqlite_archive_widened", passes

        local_rows = [
            c for c in _load_local_pool_candidates(pool_dir) if c.get("id") and c["id"] not in blocked_ids
        ]
        if local_rows:
            local_res = _run_selection(topic, [*wide_candidates, *local_rows], blocked_ids, required_total, download=False)
            passes.append(_pass_record("local_pool", local_rows, local_res))
            if local_res.sufficient:
                return local_res, "local_pool_fallback", passes
        best = wide_res if len(wide_res.selected) >= len(res.selected) else res
        return best, "insufficient", passes

    def _raise_insufficient(
        topic: dict[str, Any],
        res: Any,
        passes: Sequence[dict[str, Any]],
        required_total: int,
    ) -> None:
        shortfall = dict(res.shortfall or {})
        alternatives: list[dict[str, Any]] = []
        try:
            alternatives = suggest_alternative_topics(
                topic, load_topic_pool(), library_db, required_total=required_total
            )
        except Exception as error:  # suggestions are advisory; never mask the shortfall
            alternatives = [{"error": f"{type(error).__name__}"}]
        title = topic.get("title_en") or topic.get("topic_id")
        missing = shortfall.get("missing_works", 0)
        missing_primary = shortfall.get("missing_primary_works", 0)
        message = (
            f"'{title}' konusu için yeterli publish_ready arşiv eseri bulunamadı; genişletilmiş arama dahil "
            f"konuyla doğrulanabilir ilişkisi olan {len(res.selected)}/{required_total} eser var "
            f"(eksik {missing} eser, eksik {missing_primary} birincil eser). Paket konu dışı eserlerle tamamlanmadı."
        )
        raise StudioError(
            422,
            message,
            payload={
                "error": message,
                "status": "insufficient_relevant_artworks",
                "ready_for_publish": False,
                "topic_id": topic.get("topic_id"),
                "topic_title": title,
                "required_total": required_total,
                "shortfall": shortfall,
                "search_passes": list(passes),
                "profile": res.profile,
                "alternative_topics": alternatives,
                "manual_candidates": shortfall.get("manual_candidates", []),
                "rejected_examples": list(res.rejected_candidates[:12]),
            },
        )

    def _pinned_draft(
        *,
        topic_id: str,
        pinned_ids: Sequence[str],
        blocked_ids: set[str],
        use_gemini: bool,
        theme_title: str,
    ) -> dict[str, Any]:
        """Draft from an explicit ordered list (slot 0 is the cover), via the selector's pinned path.

        Every pinned work must still pass topic, rights and image checks; a failing work fails
        the draft (422) and is never replaced by another work.
        """
        pinned = [str(aid).strip() for aid in pinned_ids if str(aid).strip()]
        archive_pool: list[dict[str, Any]] = []
        if library_db is not None:
            archive_rows, archive_error = _load_archive_candidates(library_db, cache_dirs=cache_dirs)
            if not archive_rows:
                raise StudioError(503, f"Kütüphane okunamadı: {archive_error or 'boş'}")
            # Owner rule 2026-12-11: works come only from the publish_ready library.
            ready = {str(c.get("canonical_id") or c.get("id")) for c in archive_rows}
            not_ready = [aid for aid in pinned if aid not in ready]
            if not_ready:
                raise StudioError(400, f"Yayına hazır kütüphanede olmayan eser: {', '.join(not_ready)}")
            archive_pool = [c for c in archive_rows if c.get("id") and c["id"] not in blocked_ids]
        local_rows = _load_local_pool_candidates(pool_dir)
        wanted = topic_id.strip().lower()

        def _find_topic(topics: Iterable[Mapping[str, Any]]) -> Any:
            return next((t for t in topics if str(t.get("topic_id") or "").strip().lower() == wanted), None)

        topic = _find_topic([*load_topic_pool(), *(extra_topics() if extra_topics else ())])
        if topic is None:
            # Discovery reads the whole library, so it runs only for a topic no list knows.
            topic = _find_topic(discover_topics(archive_pool or local_rows, limit=80))
        if topic is None:
            raise StudioError(404, f"Konu bulunamadı: {topic_id}")
        merged: dict[str, dict[str, Any]] = {}
        groups: list[list[dict[str, Any]]] = []
        if library_db is not None:
            with stage("artwork_search"):
                groups.append(_merge_topic_archive_candidates(topic, archive_pool))
                groups.append(_merge_topic_archive_candidates(topic, [], widened=True))
            # A pinned work the term search missed is still offered to the selector's checks.
            groups.append([c for c in archive_pool if str(c.get("canonical_id") or c.get("id")) in set(pinned)])
        if library_only:
            # Only the publish_ready library: drop the widened research tier and the local pool.
            ready_ids = {str(c.get("canonical_id") or c.get("id")) for c in archive_pool}
            groups = [[c for c in group if str(c.get("canonical_id") or c.get("id")) in ready_ids]
                      for group in groups]
        else:
            groups.append(local_rows)
        for group in groups:
            for item in group:
                merged.setdefault(str(item.get("canonical_id") or item.get("id")), item)
        candidates = list(merged.values())
        res = _run_pinned_selection(topic, candidates, blocked_ids, pinned)
        if not (res.sufficient and len(res.selected) == len(pinned)):
            message = (
                f"Sabitlenmiş eser listesi '{topic.get('title_en') or topic_id}' konusu için kullanılamadı; "
                "başarısız eserler başka eserle değiştirilmedi."
            )
            raise StudioError(422, message, payload={
                "error": message,
                "status": "pinned_selection_failed",
                "topic_id": topic.get("topic_id"),
                "pinned_ids": pinned,
                "failed_candidates": list(res.failed_candidates),
                "notes": list(res.notes),
            })
        return _finalize_draft(
            chosen_topic=topic,
            selected=[dict(item) for item in res.selected],
            use_gemini=use_gemini,
            theme_title=theme_title,
            source="pinned_selection",
            source_fallback_reason=None,
            separate_cover=len(res.selected) >= MIN_CAROUSEL_ARTWORKS + 1,
            failed_candidates=res.failed_candidates,
            selection=res,
            search_passes=[_pass_record("pinned_selection", candidates, res)],
        )

    def _run_pinned_selection(
        topic: dict[str, Any],
        candidates: list[dict[str, Any]],
        blocked_ids: set[str],
        pinned: list[str],
    ):
        with stage("artwork_search"):
            return _select(topic, candidates, blocked_ids, len(pinned),
                           download=allow_image_download, pinned_ids=pinned)

    def _generator(
        *,
        use_gemini: bool = False,
        theme_title: str = "",
        topic_id: str | None = None,
        exclude_ids: set[str] | None = None,
        pinned_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        blocked_ids = set(exclude_ids or ())
        if published_ids_provider is not None:
            blocked_ids.update(published_ids_provider())
        if pinned_ids:
            if not topic_id:
                raise StudioError(400, "pinned_ids requires topic_id.")
            return _pinned_draft(
                topic_id=topic_id,
                pinned_ids=pinned_ids,
                blocked_ids=blocked_ids,
                use_gemini=use_gemini,
                theme_title=theme_title,
            )

        inner_target = min(max(MIN_CAROUSEL_ARTWORKS, default_count), MAX_CAROUSEL_ARTWORKS)
        required_total = inner_target + 1
        source_fallback_reason: str | None = None

        # 1) Primary path: SQLite archive (when library_db is configured)
        if library_db is not None:
            archive_rows, archive_error = _load_archive_candidates(library_db, cache_dirs=cache_dirs)
            archive_eligible = [
                c for c in archive_rows if c.get("id") and c["id"] not in blocked_ids
            ]
            archive_complete = [c for c in archive_eligible if _has_complete_credit_fields(c)]
            archive_pool = (
                archive_complete if len(archive_complete) >= required_total else archive_eligible
            )

            if archive_error is not None:
                source_fallback_reason = archive_error
            elif len(archive_pool) < required_total:
                source_fallback_reason = (
                    f"sqlite_insufficient_publish_ready:{len(archive_pool)}<{required_total}"
                )
            else:
                if topic_id:
                    discovered = discover_topics(archive_pool, limit=80)
                    all_topics = [*load_topic_pool(), *discovered]
                    matched_topic = next(
                        (
                            t
                            for t in all_topics
                            if str(t.get("topic_id") or "").strip().lower()
                            == topic_id.strip().lower()
                        ),
                        None,
                    )
                    if matched_topic is None:
                        raise StudioError(404, f"Konu bulunamadı: {topic_id}")
                    res, source, passes = _select_topic_with_widening(
                        matched_topic, archive_pool, blocked_ids, required_total, widen=not library_only
                    )
                    if res.sufficient and len(res.selected) >= required_total:
                        return _finalize_draft(
                            chosen_topic=matched_topic,
                            selected=[dict(item) for item in res.selected[:required_total]],
                            use_gemini=use_gemini,
                            theme_title=theme_title,
                            source=source,
                            source_fallback_reason=(
                                None if source == "sqlite_archive"
                                else f"publish_ready_topic_insufficient:{topic_id}"
                            ),
                            separate_cover=True,
                            preselected_fallbacks=res.fallbacks,
                            replacements=res.replacements,
                            failed_candidates=res.failed_candidates,
                            selection=res,
                            search_passes=passes,
                        )
                    _raise_insufficient(matched_topic, res, passes, required_total)

                # Automatic topic choice: only topics the archive can fill honestly.
                attempted: list[dict[str, Any]] = []
                for candidate_topic in discover_topics(archive_pool, limit=80):
                    res, source, passes = _select_topic_with_widening(
                        candidate_topic, archive_pool, blocked_ids, required_total, widen=False
                    )
                    if res.sufficient and len(res.selected) >= required_total:
                        return _finalize_draft(
                            chosen_topic=candidate_topic,
                            selected=[dict(item) for item in res.selected[:required_total]],
                            use_gemini=use_gemini,
                            theme_title=theme_title,
                            source=source,
                            source_fallback_reason=None,
                            separate_cover=True,
                            preselected_fallbacks=res.fallbacks,
                            replacements=res.replacements,
                            failed_candidates=res.failed_candidates,
                            selection=res,
                            search_passes=passes,
                        )
                    attempted.append({"topic_id": candidate_topic.get("topic_id"), **(res.composition or {})})
                source_fallback_reason = "sqlite_no_sufficient_topic_with_usable_images"

        # 2) Local pool path (no archive, or archive unusable). Topic-bound only:
        # the old "balanced random pick" filler is gone on purpose.
        if library_only:
            raise StudioError(422, "publish_ready kütüphanesi bu paket için yeterli değil (library_only).",
                              payload={"status": "library_insufficient", "reason": source_fallback_reason})
        candidates = _publishable(_load_local_pool_candidates(pool_dir))
        eligible = [c for c in candidates if c.get("id") and c["id"] not in blocked_ids]

        if len(eligible) < MIN_CAROUSEL_ARTWORKS:
            if not allow_image_download:
                reason_suffix = f" ({source_fallback_reason})" if source_fallback_reason else ""
                raise StudioError(
                    503,
                    f"Offline mode: not enough local museum artworks to form a carousel "
                    f"({len(eligible)}/{MIN_CAROUSEL_ARTWORKS} eligible){reason_suffix}.",
                )
            try:
                fetched = fetcher(
                    pool_dir,
                    target_count=max(len(candidates) + 12, MIN_CAROUSEL_ARTWORKS + 6),
                )
                fetched_rows = fetched.get("artworks", []) if isinstance(fetched, dict) else []
                candidates = _publishable(
                    _normalize_studio_artwork({**item, "library_origin": item.get("library_origin") or "local_pool"})
                    for item in fetched_rows
                    if isinstance(item, dict)
                    and item.get("image_path")
                    and Path(str(item["image_path"])).is_file()
                )
                eligible = [c for c in candidates if c.get("id") and c["id"] not in blocked_ids]
            except Exception as error:
                if len(eligible) < MIN_CAROUSEL_ARTWORKS:
                    raise StudioError(
                        503,
                        f"Museum artwork pool unavailable ({type(error).__name__}): {error}",
                    ) from error

        complete_candidates = [c for c in eligible if _has_complete_credit_fields(c)]
        selection_pool = complete_candidates if len(complete_candidates) >= MIN_CAROUSEL_ARTWORKS else eligible

        target = required_total if library_db is not None else inner_target
        discovered = discover_topics(selection_pool, limit=50)

        chosen_topic: dict[str, Any] | None = None
        selected: list[dict[str, Any]] = []
        chosen_res: Any = None

        topics_to_try: list[dict[str, Any]] = []
        if topic_id:
            all_topics = [*discovered, *load_topic_pool()]
            matched_topic = next(
                (t for t in all_topics if str(t.get("topic_id") or "").strip().lower() == topic_id.strip().lower()),
                None,
            )
            if matched_topic is None:
                raise StudioError(404, f"Konu bulunamadı: {topic_id}")
            topics_to_try = [matched_topic]
        else:
            topics_to_try = list(discovered)

        last_res: Any = None
        for candidate_topic in topics_to_try:
            res = select_artworks_for_topic(
                candidate_topic,
                candidates=selection_pool,
                fetch_live=False,
                download_images=False,
                excluded_ids=blocked_ids,
                min_works=MIN_CAROUSEL_ARTWORKS,
                target_works=target,
            )
            last_res = res
            if res.sufficient:
                chosen_topic = dict(candidate_topic)
                selected = [dict(item) for item in res.selected]
                chosen_res = res
                break

        if chosen_topic is None or len(selected) < MIN_CAROUSEL_ARTWORKS:
            if topic_id and last_res is not None:
                _raise_insufficient(topics_to_try[0], last_res, [_pass_record("local_pool", selection_pool, last_res)], target)
            raise StudioError(
                422,
                "Yerel havuzda konuyla tutarlı bir carousel oluşturacak kadar eser bulunamadı. "
                "Rastgele eserlerle tamamlama yapılmadı.",
                payload={
                    "error": "no_topic_with_enough_relevant_artworks",
                    "status": "insufficient_relevant_artworks",
                    "ready_for_publish": False,
                    "source_fallback_reason": source_fallback_reason,
                },
            )

        for item in selected:
            item.setdefault("library_origin", "local_pool")

        use_separate_cover = bool(library_db is not None and len(selected) >= required_total)
        return _finalize_draft(
            chosen_topic=chosen_topic,
            selected=selected[:required_total] if use_separate_cover else selected,
            use_gemini=use_gemini,
            theme_title=theme_title,
            source="local_pool_fallback" if library_db is not None else "local_pool",
            source_fallback_reason=source_fallback_reason,
            separate_cover=use_separate_cover,
            preselected_fallbacks=chosen_res.fallbacks,
            replacements=chosen_res.replacements,
            failed_candidates=chosen_res.failed_candidates,
            selection=chosen_res,
            search_passes=[_pass_record("local_pool", selection_pool, chosen_res)],
        )

    return _generator


def build_studio_replacement_provider(
    pool_dir: Path,
    *,
    library_db: Path | None = None,
    cache_dir: Path | None = None,
    allow_image_download: bool = True,
):
    """Build a Studio single-artwork replacement provider backed by SQLite publish_ready archive with local-pool fallback."""
    cache_dirs = _resolve_cache_dirs(pool_dir, cache_dir)
    effective_cache_dir = Path(cache_dir) if cache_dir is not None else (pool_dir / "images")

    def _replace(
        *,
        topic: dict[str, Any],
        current_ids: set[str],
        excluded_ids: set[str],
    ) -> dict[str, Any] | None:
        if library_db is not None:
            archive_rows, _ = _load_archive_candidates(library_db, cache_dirs=cache_dirs)
            archive_rows = _publishable(archive_rows)
            if archive_rows:
                suggested = suggest_replacement_artwork(
                    topic,
                    current_ids=current_ids,
                    candidates=archive_rows,
                    excluded_ids=excluded_ids,
                    cache_dir=effective_cache_dir,
                )
                if suggested is not None:
                    ok, _ = _ensure_cached_image_with_reason(
                        suggested,
                        cache_dir=effective_cache_dir,
                        allow_download=allow_image_download,
                        cache_dirs=cache_dirs,
                        require_valid_local=True,
                    )
                    if ok:
                        return _normalize_studio_artwork(suggested)

        candidates = _publishable(_load_local_pool_candidates(pool_dir))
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


def _settle_failed_r2_write(
    local_queue: PreparedFeedQueue, remote: R2PreparedFeedQueue, queue_id: str, error: Exception
) -> None:
    """Return when the package reached R2 after all; else free its works locally and re-raise.

    A timed-out write may still have been stored, and then the package is approved. Otherwise
    the local entry must go: Studio keeps the package a draft, so nothing would withdraw it and
    it would refuse every later package with the same works.
    """
    landed = landed_in_r2(remote, queue_id)
    logger.warning("queue_approval_r2_write_failed queue_id=%s landed=%s error_type=%s cause=%s", queue_id, landed,
                   type(error).__name__, type(error.__cause__).__name__)
    if landed:
        return
    try:
        local_queue.withdraw(queue_id)
    except (ValueError, RuntimeError, OSError) as rollback:  # the next autopilot run reconciles it
        logger.warning("queue_approval_rollback_failed queue_id=%s error_type=%s", queue_id, type(rollback).__name__)
    raise error


def build_studio_on_approve(
    queue_dir: Path,
    *,
    use_r2: bool = False,
    r2_queue_factory: Callable[[Path], R2PreparedFeedQueue] | None = None,
    protected_ids: Callable[[], Container[str]] | None = None,
):
    """Build an on_approve callback writing approved Studio carousels into PreparedFeedQueue (and R2 if enabled).

    With R2 a package is refused when the publisher would drop it: ``protected_ids`` is the
    publisher's block list (default ``history_tracker.get_posted_ids``).
    """

    def _refuse_blocked_works(content: PreparedFeedContent) -> None:
        from src import history_tracker

        try:
            protected = (protected_ids or history_tracker.get_posted_ids)()
        except Exception as error:  # botocore read errors share no base class with the state errors
            raise StudioError(422, "Queue approval sync failed: publication history is unreadable "
                                   f"({type(error).__name__}).") from error
        shown = [*content.publication_ids, *([content.cover_artwork["id"]] if content.cover_artwork else [])]
        blocked = [cid for cid in shown if cid in protected]
        if blocked:
            raise StudioError(422, "Queue approval refused: the publisher blocks these works (already published, "
                                   f"or a Met or Smithsonian work): {', '.join(blocked)}.")

    def _on_approve(manifest: dict[str, Any], package_dir: Path) -> None:
        # Defense in depth: only a package whose fresh publish gate passed may be queued
        # (awaiting_model, editorial_blocked and technical_failed never reach the queue).
        gate = manifest.get("publish_gate")
        if not isinstance(gate, dict) or gate.get("passed") is not True:
            raise StudioError(422, "Queue approval refused: publish gate has not passed for this package.")
        # Second, independent look at the copy being queued (dates, names, attribution, leaks).
        facts = check_caption_facts(manifest)
        if not facts.passed:
            codes = ", ".join(sorted({f.code for f in facts.errors}))
            raise StudioError(422, f"Queue approval refused: caption fact check found errors ({codes}).")
        # Round 4: an open judge review (or any other approval blocker) keeps it out of the queue.
        from src.publish_gate import approval_blockers

        blockers = approval_blockers(manifest)
        if blockers:
            codes = ", ".join(b["code"] for b in blockers)
            raise StudioError(422, f"Queue approval refused: approval blockers open ({codes}); review required.")
        slides_dir = package_dir / "slides"
        slide_paths = tuple(str(slides_dir / name) for name in manifest.get("slides", []))
        artworks = tuple(_normalize_studio_artwork(art) for art in manifest.get("artworks", []))
        cover = _normalize_studio_artwork(manifest["cover_artwork"]) if manifest.get("cover_artwork") else {}
        # Owner rule 2026-12-11: never, whoever approves and whatever licence an aggregator reports.
        refused = [str(art.get("id")) for art in (*artworks, cover) if art and is_non_commercial_artwork(art)]
        if refused:
            raise StudioError(422, "Queue approval refused: these works belong to an institution whose images are "
                                   f"for non-commercial use only: {', '.join(refused)}.")
        metadata = {
            "approval_status": APPROVED_APPROVAL_STATUS,
            "studio_package_id": manifest.get("id"),
            "cover_template": manifest.get("cover_template"),
            "palette": manifest.get("palette"),
            # Cover experiment arm (src/cover_experiment.py): lets reach be compared by arm later.
            **({"cover_experiment": manifest["cover_experiment"]} if manifest.get("cover_experiment") else {}),
            # The publisher checks the cover's rights again (src/feed_queue_rights.py).
            **({"cover_artwork": {k: v for k, v in cover.items() if k in ARTWORK_FIELDS}} if cover.get("id") else {}),
        }
        try:
            from src.info_slides import entries_from_manifest

            content = PreparedFeedContent(
                "carousel",
                artworks,
                slide_paths,
                str(manifest.get("caption") or ""),
                publication_metadata=metadata,
                theme_id=manifest.get("theme_id"),
                theme_family=manifest.get("theme_family"),
                carousel_format=manifest.get("carousel_format"),
                info_slides=entries_from_manifest(manifest),  # #99 timeline: a slide with no artwork
            )
            if use_r2:
                _refuse_blocked_works(content)
            local_queue = PreparedFeedQueue(queue_dir)
            queue_pkg_id = local_queue.enqueue_package(content)
            if use_r2:
                remote = (
                    r2_queue_factory(queue_dir / ".r2-sync")
                    if r2_queue_factory is not None
                    else R2PreparedFeedQueue(queue_dir / ".r2-sync")
                )
                try:
                    remote.enqueue_package(local_queue, queue_pkg_id)
                except (ValueError, RuntimeError, OSError, KeyError) as error:
                    _settle_failed_r2_write(local_queue, remote, queue_pkg_id, error)
        except (ValueError, RuntimeError, OSError, KeyError) as error:
            raise StudioError(422, f"Queue approval sync failed: {error}") from error

    return _on_approve


def build_studio_on_withdraw(
    queue_dir: Path,
    *,
    use_r2: bool = False,
    r2_queue_factory: Callable[[Path], R2PreparedFeedQueue] | None = None,
):
    """Build an on_withdraw callback taking an approved Studio package out of the feed queues.

    R2 goes first because that is the copy the publisher claims; the local queue follows.
    Both are idempotent, so a retry after a partial failure is safe.
    """

    def _on_withdraw(manifest: dict[str, Any]) -> dict[str, Any]:
        studio_id = manifest.get("id")
        if not isinstance(studio_id, str) or not studio_id:
            raise StudioError(400, "Queue withdrawal needs a Studio package id.")
        record: dict[str, Any] = {}
        try:
            if use_r2:
                remote = (
                    r2_queue_factory(queue_dir / ".r2-sync")
                    if r2_queue_factory is not None
                    else R2PreparedFeedQueue(queue_dir / ".r2-sync")
                )
                record["r2"] = remote.withdraw(studio_id)
            record["local"] = PreparedFeedQueue(queue_dir).withdraw(studio_id)
        except QueueWithdrawRefused as error:
            raise StudioError(409, f"Queue withdrawal refused: {error}") from error
        except (ValueError, RuntimeError, OSError, KeyError) as error:
            raise StudioError(503, f"Queue withdrawal failed; the package stays approved: {error}") from error
        return record

    return _on_withdraw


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
        default=DEFAULT_STUDIO_DIR,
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
        "--library-db",
        type=Path,
        default=DEFAULT_ARCHIVE_DB,
        help="SQLite artwork archive database for publish_ready automatic carousel generation",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="Directory for cached artwork images",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Disable live museum image downloads and rely on local cached images only",
    )
    parser.add_argument(
        "--selection-judge",
        choices=("off", "cache", "live"),
        default=None,
        help="Model judge review flags for drafts: off, cache (cached verdicts only) or live (paid "
        "Gemini calls under the monthly budget). Default: ARTFOLIO_SELECTION_JUDGE, else config "
        "(off). --offline never allows live calls.",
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
    parser.add_argument(
        "--cover-engine",
        choices=("cover_lab", "legacy"),
        default="cover_lab",
        help="Cover renderer for drafts: Cover Lab design system (default) or the legacy Pillow cover",
    )
    parser.add_argument(
        "--no-design-library",
        action="store_true",
        help="Render Cover Lab covers without Design Library textures, fonts, and marks",
    )
    parser.add_argument(
        "--editorial-memory",
        type=Path,
        default=Path(os.environ.get("ARTFOLIO_EDITORIAL_MEMORY") or ROOT / "data" / "editorial_memory.json"),
        help="Editorial memory written once per approved package (env ARTFOLIO_EDITORIAL_MEMORY)",
    )
    parser.add_argument(
        "--library-only",
        action="store_true",
        help="Select works only from the publish_ready library (no research tier, no local pool)",
    )
    parser.add_argument(
        "--no-review-memory",
        action="store_true",
        help="Do not write Studio decisions to the Second Brain or editorial memory",
    )
    return parser.parse_args(argv)


def build_review_feedback(args: argparse.Namespace) -> StudioReviewFeedback | None:
    """Explicit Studio decisions -> Second Brain (origin=user) and editorial memory."""
    if getattr(args, "no_review_memory", False):
        return None

    def _brain_factory() -> Any:
        from src.cover_lab.second_brain import CoverLabSecondBrain

        return CoverLabSecondBrain()

    return StudioReviewFeedback(
        brain_factory=None if cover_lab_dependencies_missing() else _brain_factory,
        editorial_memory_path=getattr(args, "editorial_memory", None),
    )


def build_cover_designer(args: argparse.Namespace) -> StudioCoverDesigner | None:
    """Return the Cover Lab designer, or None (legacy covers) when disabled or unavailable."""
    if getattr(args, "cover_engine", "cover_lab") != "cover_lab":
        return None
    missing = cover_lab_dependencies_missing()
    if missing:
        print(
            "Cover Lab disabled, legacy covers in use. Missing modules: " + ", ".join(missing),
            file=sys.stderr,
        )
        return None
    return StudioCoverDesigner(use_design_library=not getattr(args, "no_design_library", False))


def _selection_judge_config(args: argparse.Namespace) -> Any:
    from src.selection_judge import judge_config_from_env

    return judge_config_from_env(offline=bool(getattr(args, "offline", False)),
                                 mode=getattr(args, "selection_judge", None))


def curated_spec_topics() -> list[dict[str, Any]]:
    """Topics carried by work-first curated specs (read on every pinned draft, so a spec the
    nightly writer just promoted is found without restarting the Studio)."""
    from src.autopilot import load_curated_specs
    from src.work_first import embedded_topics

    try:
        return embedded_topics(load_curated_specs())
    except (OSError, ValueError):
        return []


def build_studio_service(args: argparse.Namespace, *,
                         extra_topics: Callable[[], Sequence[dict[str, Any]]] | None = None) -> CarouselStudioService:
    """Build the real CarouselStudioService wired to the SQLite archive with safe local-pool fallback."""
    cache_dirs = _resolve_cache_dirs(args.pool_dir, args.cache_dir)

    def _published_provider() -> set[str]:
        return _load_published_ids(args.history_path)

    def _local_artworks_provider() -> list[dict[str, Any]]:
        archive_rows, _ = _load_archive_candidates(args.library_db, cache_dirs=cache_dirs)
        return _publishable(archive_rows or _load_local_pool_candidates(args.pool_dir))

    return CarouselStudioService(
        args.studio_dir,
        draft_generator=build_studio_draft_generator(
            args.pool_dir,
            published_ids_provider=_published_provider,
            default_count=DEFAULT_STUDIO_INNER_COUNT,
            library_db=args.library_db,
            cache_dir=args.cache_dir,
            allow_image_download=not args.offline,
            selection_judge=_selection_judge_config(args),
            library_only=bool(getattr(args, "library_only", False)),
            extra_topics=extra_topics or curated_spec_topics,
        ),
        published_ids_provider=_published_provider,
        on_approve=build_studio_on_approve(args.queue_dir, use_r2=args.r2),
        on_withdraw=build_studio_on_withdraw(args.queue_dir, use_r2=args.r2),
        replacement_provider=build_studio_replacement_provider(
            args.pool_dir,
            library_db=args.library_db,
            cache_dir=args.cache_dir,
            allow_image_download=not args.offline,
        ),
        local_artworks_provider=_local_artworks_provider,
        last_published=_load_last_published(args.history_path),
        cover_designer=build_cover_designer(args),
        review_feedback=build_review_feedback(args),
    )


def load_r2_queue_credentials(environ: MutableMapping[str, str] | None = None, *, reader: Any = None) -> list[str]:
    """Fill the Cloudflare R2 queue and state variables from the Keychain collector profile.

    The launchd Studio service (``--r2``) starts with an empty environment, so approve and
    withdraw had no R2 credentials (withdraw answered 503, 2026-12-13). Only ``CLOUDFLARE_*``
    values are copied; existing environment values win. Returns the names still missing.
    """
    from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials

    target = os.environ if environ is None else environ
    loaded: dict[str, str] = {k: v for k, v in target.items() if k.startswith("CLOUDFLARE_")}
    kwargs = {"reader": reader} if reader is not None else {}
    present = load_keychain_credentials(COLLECTOR_PROFILE, loaded, **kwargs)
    for name, value in loaded.items():
        if name.startswith("CLOUDFLARE_") and value:
            target.setdefault(name, value)
    return [name for name, ok in present.items() if name.startswith("CLOUDFLARE_") and not ok]


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.r2:
        missing = load_r2_queue_credentials()
        if missing:
            print("Carousel Studio --r2: Keychain credentials missing: " + ", ".join(missing), file=sys.stderr)
            return 1
    service = build_studio_service(args)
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
