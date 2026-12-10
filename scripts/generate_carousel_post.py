#!/usr/bin/env python3
"""Generate one Artfolio carousel draft with a cover, artwork slides, and EN/TR captions.

Uses existing repository modules only (curatorial_topics, curatorial_selector, carousel_design, carousel_copy).
Strict rules:
- Never publishes to Instagram or writes to R2 production queues.
- Rejects artworks with uncertain or restricted rights.
- Enforces a hard wall-clock timeout (default: 300s) and reports the exact failing stage on timeout.
"""

from __future__ import annotations

import argparse
from dataclasses import replace as dataclass_replace
import json
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.carousel_caption import format_ordered_museum_credits  # noqa: E402
from src.carousel_copy import CarouselCopyBundle, build_curatorial_caption_bundle  # noqa: E402
from src.carousel_preflight import MAX_CAROUSEL_ARTWORKS  # noqa: E402
from src.carousel_studio_server import CarouselStudioService  # noqa: E402
from src.cover_headline_editor import (  # noqa: E402
    generate_cover_headline,
    resolve_cover_headline_from_brief,
)
from src.carousel_design import (  # noqa: E402
    ARTFOLIO_COVER_PALETTES,
    load_font,
    choose_palette_for_artworks,
)
from src.curatorial_selector import (  # noqa: E402
    DEFAULT_FALLBACK_COUNT,
    _artwork_audit_summary,
    is_public_domain_candidate,
    load_library_candidates_for_topic,
    select_artworks_for_topic,
)
from src.curatorial_topics import load_topic_pool, score_topic_candidate  # noqa: E402


class GenerationTimeoutError(BaseException):
    """Raised when single-post generation exceeds the hard wall-clock budget."""


_CURRENT_STAGE = "init"
_CURRENT_TOPIC_ID = ""
_START_MONOTONIC = 0.0
_TIMEOUT_SECONDS = 300


def _timeout_handler(signum: int, frame: Any) -> None:
    elapsed = time.monotonic() - _START_MONOTONIC
    raise GenerationTimeoutError(
        f"Hard timeout exceeded ({elapsed:.1f}s > {_TIMEOUT_SECONDS}s) during stage='{_CURRENT_STAGE}' "
        f"(topic='{_CURRENT_TOPIC_ID or 'unselected'}')."
    )


def _check_deadline(stage: str, deadline: float) -> None:
    global _CURRENT_STAGE
    _CURRENT_STAGE = stage
    if time.monotonic() >= deadline:
        elapsed = time.monotonic() - _START_MONOTONIC
        raise GenerationTimeoutError(
            f"Hard timeout exceeded ({elapsed:.1f}s > {_TIMEOUT_SECONDS}s) at stage='{stage}' "
            f"(topic='{_CURRENT_TOPIC_ID or 'unselected'}')."
        )


def _is_valid_image_file(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 1024:
        return False
    try:
        with Image.open(path) as im:
            im.verify()
        return True
    except Exception:
        return False


def _has_verified_metadata(art: dict[str, Any]) -> bool:
    return bool(
        is_public_domain_candidate(art)
        and str(art.get("source_url") or "").startswith("https://")
        and str(art.get("year") or "").strip().lower() not in {"", "unknown", "unknown date"}
    )


def _summarize_library_origin(
    artworks: list[dict[str, Any]],
    *,
    from_brief_artworks: bool = False,
) -> str:
    """Derive library_origin strictly from each selected artwork's provenance."""
    origins: set[str] = set()
    for art in artworks:
        explicit = str(art.get("library_origin") or "").strip()
        if explicit:
            origins.add(explicit)
        else:
            origins.add("reviewed_brief" if from_brief_artworks else "unknown")
    if not origins:
        return "unknown"
    return next(iter(origins)) if len(origins) == 1 else "mixed"


def _build_selection_audit(
    *,
    mode: str,
    preselected_fallbacks: list[dict[str, Any]],
    replacements: list[dict[str, Any]],
    failed_candidates: list[dict[str, Any]],
    cover: dict[str, Any],
    works: list[dict[str, Any]],
) -> dict[str, Any]:
    """Attach cover/slide roles to fallback replacement records for Studio and source manifests."""
    final_by_slot: dict[int, dict[str, Any]] = {0: cover}
    for idx, art in enumerate(works, start=1):
        final_by_slot[idx] = art

    enriched_replacements: list[dict[str, Any]] = []
    for entry in replacements:
        rec = dict(entry)
        slot_index = int(rec.get("slot_index", 0))
        rec["slot"] = "cover" if slot_index == 0 else "artwork"
        rec["slide_number"] = slot_index + 1
        enriched_replacements.append(rec)
        target_art = final_by_slot.get(slot_index)
        if target_art is not None:
            target_art["fallback_replacement"] = dict(rec)

    return {
        "mode": mode,
        "preselected_fallbacks": [_artwork_audit_summary(fb) for fb in preselected_fallbacks],
        "replacements": enriched_replacements,
        "failed_candidates": [dict(item) for item in failed_candidates],
    }


def _usable_artwork(art: dict[str, Any]) -> bool:
    if not _has_verified_metadata(art):
        return False
    path = art.get("local_path") or art.get("image_path")
    if not path or not _is_valid_image_file(Path(path)):
        return False
    art["image_path"] = str(Path(path).resolve())
    return True


def _render_contact_sheet(slide_paths: list[Path], title: str, dest: Path) -> None:
    """Render a clean Hopper-style contact sheet of all generated slides."""
    thumbs = [Image.open(p).convert("RGB") for p in slide_paths]
    if not thumbs:
        return
    cols = min(4, len(thumbs))
    rows = (len(thumbs) + cols - 1) // cols
    tw, th = 360, 450
    pad, header_h = 28, 92
    w = pad + cols * (tw + pad)
    h = header_h + pad + rows * (th + pad + 26)
    sheet = Image.new("RGB", (w, h), (18, 17, 15))
    draw = ImageDraw.Draw(sheet)

    draw.rectangle((pad, 26, pad + 10, 36), fill=(182, 58, 46))
    draw.text((pad + 20, 22), "ARTFOLIO  AUTO-GENERATED DRAFT", font=load_font(16, serif=False, bold=True), fill=(182, 174, 162), anchor="lt")
    draw.text((pad, 48), title[:82], font=load_font(28, serif=True), fill=(244, 239, 230), anchor="lt")
    draw.line((pad, header_h - 4, w - pad, header_h - 4), fill=(58, 55, 50), width=1)

    lbl_font = load_font(15, serif=False)
    for idx, im in enumerate(thumbs):
        r, c = divmod(idx, cols)
        x = pad + c * (tw + pad)
        y = header_h + pad + r * (th + pad + 26)
        sheet.paste(im.resize((tw, th), Image.Resampling.LANCZOS), (x, y))
        label = "01 - COVER" if idx == 0 else f"{idx + 1:02d} - ARTWORK"
        draw.text((x, y + th + 6), label, font=lbl_font, fill=(168, 160, 148), anchor="lt")

    sheet.save(dest, format="JPEG", quality=88, optimize=True)


def _pick_candidate_topics(
    pool: list[dict[str, Any]],
    *,
    topic_id: str | None,
    slot: int | None,
    history_path: Path,
) -> list[dict[str, Any]]:
    if topic_id:
        matches = [t for t in pool if str(t.get("topic_id")) == topic_id]
        if not matches:
            raise ValueError(f"Topic ID not found in pool: {topic_id!r}")
        return matches

    used_topics: set[str] = set()
    if history_path.is_file():
        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                used_topics = {str(x) for x in data}
            elif isinstance(data, dict):
                used_topics = {str(x) for x in data.get("used_topic_ids", [])}
        except (OSError, ValueError):
            used_topics = set()

    # Deterministic 4x/day rotation across the 1,000-topic pool
    now = datetime.now(timezone.utc)
    day_ordinal = now.toordinal()
    effective_slot = slot if slot is not None else (now.hour // 6)
    start_idx = (day_ordinal * 4 + effective_slot) % len(pool)

    rotated = pool[start_idx:] + pool[:start_idx]
    fresh = [t for t in rotated if str(t.get("topic_id")) not in used_topics]
    eligible = fresh or rotated
    formats = ("visual_discovery", "comparative_art")
    preferred = formats[effective_slot % len(formats)]
    ordered = {category: [topic for topic in eligible if topic.get("category") == category]
               for category in formats}
    alternate = formats[(effective_slot + 1) % len(formats)]
    priority = ordered[preferred][:3] + ordered[alternate][:1]
    prioritized_ids = {topic["topic_id"] for topic in priority}
    return priority + [topic for topic in eligible if topic["topic_id"] not in prioritized_ids]


def _record_used_topic(history_path: Path, topic_id: str) -> None:
    used: list[str] = []
    if history_path.is_file():
        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                used = [str(x) for x in data.get("used_topic_ids", [])]
            elif isinstance(data, list):
                used = [str(x) for x in data]
        except (OSError, ValueError):
            used = []
    if topic_id not in used:
        used.append(topic_id)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history_path.write_text(
        json.dumps({"updated_at_utc": datetime.now(timezone.utc).isoformat(), "used_topic_ids": used[-1000:]}, indent=2) + "\n",
        encoding="utf-8",
    )


def generate_one_post(args: argparse.Namespace) -> dict[str, Any]:
    global _START_MONOTONIC, _TIMEOUT_SECONDS, _CURRENT_TOPIC_ID
    _START_MONOTONIC = time.monotonic()
    _TIMEOUT_SECONDS = max(1, min(300, args.timeout))
    deadline = _START_MONOTONIC + _TIMEOUT_SECONDS
    previous_handler = signal.signal(signal.SIGALRM, _timeout_handler)
    signal.alarm(_TIMEOUT_SECONDS)
    out_root = Path(args.output_dir).resolve()
    try:
        _check_deadline("load_topic_pool", deadline)
        pool = load_topic_pool(Path(args.topic_pool))
        history_path = Path(args.history_file)
        brief = json.loads(Path(args.editorial_brief).read_text()) if args.editorial_brief else None
        if brief and not args.topic_id:
            raise ValueError("--editorial-brief requires --topic-id")
        if not brief and not args.use_existing_gemini:
            raise ValueError("Automated caption model unavailable. Supply a reviewed --editorial-brief or explicitly enable the existing Gemini integration.")
        library_db = Path(args.library_db).resolve() if args.library_db else None
        inventory_arg = getattr(args, "library_inventory", None)
        library_inventory = Path(inventory_arg).resolve() if inventory_arg else None
        if library_db and not library_db.is_file():
            raise ValueError(f"Existing artwork library not found: {library_db}")
        if library_inventory and not library_inventory.is_file():
            raise ValueError(f"Existing artwork inventory not found: {library_inventory}")
        studio_dir = Path(args.studio_dir) if args.studio_dir else out_root / "studio"
        studio = CarouselStudioService(studio_dir)
        recent = sorted(studio.list_packages(), key=lambda p: p["created_at"])[-3:]
        candidates = _pick_candidate_topics(
            pool, topic_id=args.topic_id, slot=args.slot, history_path=history_path,
        )
        from_brief_artworks = bool(brief and "artworks" in brief)
        used_library_inventory = library_inventory is not None and not from_brief_artworks
        required_works = args.min_works + 1
        target_works = args.target_works + 1
        offline_inventory_shortfall: tuple[str, int, int, int] | None = None
        fallback_exhausted_error: str | None = None
        selection_audit: dict[str, Any] = {
            "mode": "manual_brief" if brief else "automatic",
            "preselected_fallbacks": [],
            "replacements": [],
            "failed_candidates": [],
        }
        for topic in candidates[:5]:
            _CURRENT_TOPIC_ID = topic["topic_id"]
            _check_deadline("select_artworks", deadline)
            topic = dict(topic)
            topic["editorial_score"] = score_topic_candidate(topic).total
            local = (
                brief["artworks"] if from_brief_artworks
                else load_library_candidates_for_topic(
                    topic, library_db=library_db, library_inventory=library_inventory,
                )
            )
            selection = select_artworks_for_topic(
                topic, candidates=local, min_works=required_works,
                target_works=len(local) + 1, cache_dir=Path(args.cache_dir),
            )
            selected = [art for art in selection.selected if _usable_artwork(art)]
            preselected_fallbacks: list[dict[str, Any]] = []
            replacements: list[dict[str, Any]] = []
            failed_candidates: list[dict[str, Any]] = []

            if brief:
                # Explicitly pinned manual selections must never be silently replaced with fallbacks.
                if len(selected) < required_works:
                    if args.offline and used_library_inventory:
                        eligible_metadata_count = sum(_has_verified_metadata(art) for art in selection.selected)
                        if eligible_metadata_count >= required_works:
                            candidate_shortfall = (
                                topic["topic_id"],
                                eligible_metadata_count,
                                len(selected),
                                required_works,
                            )
                            if offline_inventory_shortfall is None or (
                                candidate_shortfall[2], candidate_shortfall[1]
                            ) > (
                                offline_inventory_shortfall[2], offline_inventory_shortfall[1]
                            ):
                                offline_inventory_shortfall = candidate_shortfall
                        continue
                    if not args.offline and used_library_inventory:
                        pinned_check = select_artworks_for_topic(
                            topic,
                            candidates=local,
                            min_works=required_works,
                            target_works=target_works,
                            cache_dir=Path(args.cache_dir),
                            download_images=True,
                            pinned_ids=brief.get("artwork_ids") or (),
                        )
                        if not pinned_check.sufficient:
                            detail = "; ".join(pinned_check.notes) or "Pinned artworks failed image verification."
                            raise ValueError(
                                f"Pinned manual selection for topic '{topic['topic_id']}' failed and was not "
                                f"silently replaced: {detail}"
                            )
                        selected = [art for art in pinned_check.selected if _usable_artwork(art)]
                    if len(selected) < required_works:
                        continue
                keyed = {art["canonical_id"]: art for art in selected}
                ordered_ids = brief["artwork_ids"]
                if len(set(ordered_ids)) != len(ordered_ids) or not all(aid in keyed for aid in ordered_ids):
                    raise ValueError("Reviewed selection contains repeated or ineligible works")
                selected = [keyed[aid] for aid in ordered_ids]
                if not required_works <= len(selected) <= target_works:
                    raise ValueError("Reviewed selection does not match the requested slide count")
            else:
                if len(selected) >= target_works:
                    # Keep up to 3 eligible fallback candidates recorded when cached works already suffice.
                    cached_ids = {art["canonical_id"] for art in selected[:target_works]}
                    preselected_fallbacks = [
                        art for art in selection.selected
                        if art["canonical_id"] not in cached_ids and _has_verified_metadata(art)
                    ][:DEFAULT_FALLBACK_COUNT]
                elif not args.offline:
                    _check_deadline("download_images" if used_library_inventory else "fetch_museum_artworks", deadline)
                    download_pool = [art for art in local if _has_verified_metadata(art)] if used_library_inventory else local
                    expanded = select_artworks_for_topic(
                        topic, candidates=download_pool, min_works=required_works,
                        target_works=target_works, cache_dir=Path(args.cache_dir),
                        download_images=used_library_inventory,
                        fetch_live=not used_library_inventory,
                        fallback_count=DEFAULT_FALLBACK_COUNT,
                    )
                    expanded_usable = [art for art in expanded.selected if _usable_artwork(art)]
                    if len(expanded_usable) >= required_works or len(expanded_usable) > len(selected):
                        selected = expanded_usable
                        preselected_fallbacks = list(expanded.fallbacks)
                        replacements = list(expanded.replacements)
                        failed_candidates = list(expanded.failed_candidates)
                    if len(selected) < required_works and expanded.fallbacks_exhausted:
                        failed_desc = ", ".join(
                            f"{item.get('canonical_id')} ({item.get('reason')})"
                            for item in expanded.failed_candidates
                        )
                        fallback_exhausted_error = (
                            f"Fallback artworks exhausted for topic '{topic['topic_id']}': "
                            f"only {len(selected)} of {required_works} required usable artworks succeeded after "
                            f"trying {len(expanded.fallbacks)} pre-selected fallback candidate(s). "
                            f"Failed artworks: {failed_desc}."
                        )
                if len(selected) < required_works:
                    if args.offline and used_library_inventory:
                        eligible_metadata_count = sum(_has_verified_metadata(art) for art in selection.selected)
                        if eligible_metadata_count >= required_works:
                            candidate_shortfall = (
                                topic["topic_id"],
                                eligible_metadata_count,
                                len(selected),
                                required_works,
                            )
                            if offline_inventory_shortfall is None or (
                                candidate_shortfall[2], candidate_shortfall[1]
                            ) > (
                                offline_inventory_shortfall[2], offline_inventory_shortfall[1]
                            ):
                                offline_inventory_shortfall = candidate_shortfall
                    continue

            final_selection = selected[:target_works]
            final_ids = [str(art.get("canonical_id") or "") for art in final_selection]
            if len(set(final_ids)) != len(final_ids):
                raise ValueError("Selected cover and inner artworks must be unique.")
            cover, *works = final_selection
            selection_audit = _build_selection_audit(
                mode="manual_brief" if brief else "automatic",
                preselected_fallbacks=preselected_fallbacks,
                replacements=replacements,
                failed_candidates=failed_candidates,
                cover=cover,
                works=works,
            )
            break
        else:
            if fallback_exhausted_error is not None:
                raise ValueError(fallback_exhausted_error)
            if offline_inventory_shortfall is not None and library_inventory is not None:
                shortfall_topic_id, matched_count, local_count, required_count = offline_inventory_shortfall
                _CURRENT_TOPIC_ID = shortfall_topic_id
                raise ValueError(
                    f"Offline inventory '{library_inventory.name}' matched {matched_count} eligible artworks "
                    f"for topic '{shortfall_topic_id}', but only {local_count} of {required_count} required "
                    f"usable local images were found in '{Path(args.cache_dir).resolve()}'. "
                    "Provide cached local images or omit --offline to allow image downloads."
                )
            raise ValueError("Insufficient eligible, dated and sourced artworks with usable images for a distinct cover and inner slides.")

        _check_deadline("write_caption", deadline)
        if brief:
            headline_editor = resolve_cover_headline_from_brief(
                brief, artworks=works, cover_artwork=cover,
            )
            bundle = CarouselCopyBundle(
                cover_headline=brief["headline"], opening_hook=brief["hook_en"],
                narrative_paragraph=brief["body_en"], hashtags=brief.get("hashtags", []),
                closing_question=None, seo_keywords=[],
            )
            caption_tr = brief["caption_tr"]
        else:
            headline_editor = generate_cover_headline(
                topic, works, cover_artwork=cover, allow_gemini=True,
            )
            skill_root = ROOT / ".agents" / "skills"
            voice = (skill_root / "ig-human" / "voice.md").read_text(encoding="utf-8")
            caption_rules = (skill_root / "ig-caption" / "SKILL.md").read_text(encoding="utf-8")
            result = build_curatorial_caption_bundle(
                topic, works, allow_gemini=True,
                headline_editor=headline_editor,
                editorial_guidance=voice + "\n" + caption_rules + (
                    "\nWrite a 4 to 6 word cover headline. Keep the English editorial caption "
                    "under 80 words before credits, with one concrete visual observation "
                    "and a faithful, equally concise Turkish translation."
                ),
            )
            if not result.used_gemini:
                raise ValueError("The existing Gemini integration returned no usable bilingual caption.")
            bundle, caption_tr = result.bundle, result.caption_tr
            if (
                headline_editor.get("status") == "grounded"
                and str(headline_editor.get("headline_en") or "").strip()
            ):
                bundle = dataclass_replace(
                    bundle, cover_headline=str(headline_editor["headline_en"]).strip()
                )
        credits = format_ordered_museum_credits(works)
        tags = " ".join(bundle.hashtags)
        cover_credit = format_ordered_museum_credits([cover]).removeprefix("1. ")
        caption = "\n\n".join(part for part in (
            bundle.opening_hook, bundle.narrative_paragraph, bundle.closing_question, tags,
            credits, f"Cover: {cover_credit}",
        ) if part)
        caption_tr = "\n\n".join(part for part in (
            caption_tr, tags if brief else "", credits, f"Kapak: {cover_credit}",
        ) if part)
        cover_mode = getattr(args, "cover_mode", None)
        allowed_palettes = (
            ARTFOLIO_COVER_PALETTES[cover_mode] if cover_mode else
            tuple(p for pair in ARTFOLIO_COVER_PALETTES.values() for p in pair)
        )
        palette = choose_palette_for_artworks(
            [cover], recent_palettes=[p["palette"] for p in recent], allowed_palettes=allowed_palettes,
        )
        cover_template = next(mode for mode, palettes in ARTFOLIO_COVER_PALETTES.items() if palette in palettes)
        draft = dict(
            artworks=works, topic=topic, cover_artwork=cover, copy_bundle=bundle,
            caption=caption, caption_tr=caption_tr, cover_template=cover_template,
            palette=palette, slide_style="artfolio_gallery",
            selection_audit=selection_audit,
            cover_headline_editor=headline_editor,
        )

        _check_deadline("studio_draft", deadline)
        studio = CarouselStudioService(studio_dir, draft_generator=lambda: draft)
        package = studio.generate_drafts()[0]
        post_dir = studio.package_slides_dir(package["id"]).parent
        slide_paths = [post_dir / "slides" / name for name in package["slides"]]
        (post_dir / "caption_en.txt").write_text(caption + "\n", encoding="utf-8")
        (post_dir / "caption_tr.txt").write_text(caption_tr + "\n", encoding="utf-8")
        _render_contact_sheet(slide_paths, bundle.cover_headline, post_dir / "preview_all_slides.jpg")
        fields = (
            "canonical_id", "title", "artist", "year", "medium", "museum",
            "source_url", "image_url", "credit_line", "license", "rights_status", "is_public_domain",
            "rights_source", "usage_restrictions", "presentation_note", "library_origin",
            "fallback_replacement",
        )
        sources = {
            "cover": {key: cover.get(key) for key in fields if key != "fallback_replacement" or cover.get(key) is not None},
            "artworks": [
                {key: art.get(key) for key in fields if key != "fallback_replacement" or art.get(key) is not None}
                for art in works
            ],
            "selection_audit": selection_audit,
        }
        (post_dir / "sources.json").write_text(json.dumps(sources, indent=2, ensure_ascii=False) + "\n")
        _check_deadline("finish_draft", deadline)
        quality_passed = package["preflight"]["passed"] and package["editorial_quality"]["passed"]
        library_origin = _summarize_library_origin(
            [cover, *works],
            from_brief_artworks=from_brief_artworks,
        )
        meta = {
            "status": "draft_ready" if quality_passed else "draft_blocked",
            "published": False, "topic_id": topic["topic_id"], "category": topic["category"],
            "artwork_count": len(works), "cover_family": cover_template, "palette": palette,
            "caption_origin": "reviewed_brief" if brief else "existing_gemini",
            "cover_headline_status": headline_editor.get("status"),
            "cover_headline_source": headline_editor.get("source"),
            "cover_headline_visual_access": headline_editor.get("visual_access"),
            "library_origin": library_origin,
            "sqlite_artworks_used": sum(art.get("library_origin") == "sqlite" for art in [cover, *works]),
            "inventory_artworks_used": sum(art.get("library_origin") == "inventory_csv" for art in [cover, *works]),
            "preselected_fallbacks_count": len(selection_audit["preselected_fallbacks"]),
            "fallback_replacements_count": len(selection_audit["replacements"]),
            "total_duration_s": round(time.monotonic() - _START_MONOTONIC, 3),
            "timeout_limit_s": _TIMEOUT_SECONDS, "output_dir": str(post_dir),
            "preflight": package["preflight"], "editorial_quality": package["editorial_quality"],
        }
        (post_dir / "run_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
        if quality_passed and not args.no_history:
            _record_used_topic(history_path, _CURRENT_TOPIC_ID)
        return meta
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate one draft Artfolio carousel post (max 300s, never publishes).")
    parser.add_argument("--topic-pool", default="data/curatorial_topic_pool.json", help="Path to 1,000-topic pool JSON")
    parser.add_argument("--topic-id", default=None, help="Specific topic_id to generate (optional)")
    parser.add_argument("--slot", type=int, choices=[0, 1, 2, 3], default=None, help="Daily slot index (0-3) for deterministic rotation")
    library_args = parser.add_mutually_exclusive_group()
    library_args.add_argument("--library-db", help="Path to an existing SQLite artwork library")
    library_args.add_argument("--library-inventory", help="Use COLLECTION-INVENTORY.csv or its original Artfolio ZIP")
    parser.add_argument("--output-dir", default="output/auto_posts", help="Directory where draft post folder is written")
    parser.add_argument("--studio-dir", help="Existing Studio workspace for draft review and approval")
    parser.add_argument("--cache-dir", default="output/image_cache", help="Directory for cached museum images")
    parser.add_argument("--history-file", default="output/auto_posts/used_topics.json", help="Tracks used topic_ids locally")
    parser.add_argument("--min-works", type=int, default=5, help="Minimum artwork slides (3-7)")
    parser.add_argument("--target-works", type=int, default=5, help="Target artwork slides (3-7)")
    parser.add_argument("--timeout", type=int, default=300, help="Hard wall-clock timeout in seconds (default: 300)")
    parser.add_argument("--no-ai", action="store_true", help="Disable model access")
    parser.add_argument("--use-existing-gemini", action="store_true", help="Explicitly opt into the existing Gemini integration")
    parser.add_argument("--editorial-brief", help="JSON with reviewed bilingual copy and an ordered, sourced local selection")
    parser.add_argument("--cover-mode", choices=ARTFOLIO_COVER_PALETTES, help="Override the automatically selected Artfolio cover mode")
    parser.add_argument("--offline", action="store_true", help="Use local library/pool only without live museum APIs")
    parser.add_argument("--no-history", action="store_true", help="Do not update used_topics.json")
    args = parser.parse_args()

    args.use_existing_gemini = args.use_existing_gemini and not args.no_ai
    args.min_works = max(3, min(MAX_CAROUSEL_ARTWORKS, args.min_works))
    args.target_works = max(args.min_works, min(MAX_CAROUSEL_ARTWORKS, args.target_works))

    try:
        meta = generate_one_post(args)
        print(json.dumps(meta, indent=2, ensure_ascii=False))
        return 0 if meta["status"] == "draft_ready" else 1
    except GenerationTimeoutError as exc:
        out_root = Path(args.output_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        report = {
            "status": "timeout",
            "reason": str(exc),
            "stage": _CURRENT_STAGE,
            "topic_id": _CURRENT_TOPIC_ID,
            "elapsed_s": round(time.monotonic() - _START_MONOTONIC, 3),
            "timeout_limit_s": _TIMEOUT_SECONDS,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
        (out_root / "timeout_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"TIMEOUT: {exc}", file=sys.stderr)
        return 124
    except Exception as exc:
        print(f"ERROR (stage={_CURRENT_STAGE}, topic={_CURRENT_TOPIC_ID}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
