import argparse
import os
import sys
import logging
import inspect
import tempfile
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Sequence
from urllib.parse import urlsplit
from uuid import uuid4

import config
from src.aic_image_policy import get_aic_image_request_policy
from src import (
    art_fetcher,
    gemini_ai,
    history_tracker,
    image_processor,
    instagram_poster,
    publication_reconciliation,
    r2_media,
)
from src.carousel_archive import archive_published_carousel
from src.carousel_caption import format_carousel_caption
from src.carousel_preflight import run_carousel_preflight
from src.feed_operations import (
    PUBLISH_STATUS_ERROR,
    PUBLISH_STATUS_PUBLISHED,
    PUBLISH_STATUS_WAITING,
    record_carousel_publish_status,
)
from src.production_authorization import ProductionAuthorization, load_workflow_authorization
from src import feed_schedule, first_comment, museum_tagging
from src.carousel_featured import (
    derive_carousel_featured_presentation,
    render_carousel_featured_artwork,
)
from src.carousel_cover import (
    create_carousel_editorial_cover,
    EditorialCoverSelectionError,
    select_editorial_cover,
)
from src.carousel_editorial import (
    derive_carousel_editorial_facts,
    derive_cover_micro_facts,
    fallback_carousel_intro,
    fallback_editorial_subtitle,
    grounded_gemini_intro,
)
from src.carousel_plan import CarouselPlan, CoverAsset
from src.carousel_set_optimizer import CarouselSetOptimizationResult
from src.carousel_policy import ADAPTIVE_MAX_FEATURED_WORKS
from src.carousel_sequence import sequence_carousel_artworks
from src.feed_content import PreparedFeedContent
from src.carousel_themes import (
    CarouselFormat,
    CarouselThemeDefinition,
    ThemeEvidenceMode,
    ThemeFamily,
    get_default_theme_registry,
    plan_carousel_theme,
    primary_search_query,
)
from src.theme_acquisition import ThemeAcquisitionPolicy
from src.theme_fallback import ThemeAttemptPlanner
from src.theme_feasibility import (
    FeasibilityAttemptRanker,
    ThemeFeasibilityStorage,
    load_feasibility_state,
    record_theme_availability,
)
from src.production_config import (
    validate_carousel_production_preflight,
    validate_production_configuration,
    validate_reconciliation_configuration,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

CAROUSEL_THEME_ATTEMPT_LIMIT = 5
ARTFOLIO_SELECTION_THEME = CarouselThemeDefinition(
    id="artfolio_selection",
    title="Artfolio Selection",
    family=ThemeFamily.SUBJECT,
    format=CarouselFormat.THEMATIC_COLLECTION,
    description="A neutral selection of strong, safe artworks without a shared subject claim.",
    primary_queries=("museum art", "painting", "artwork"),
    secondary_queries=("open access art",),
)


class ProductionMode(str, Enum):
    CAROUSEL = "carousel"
    SINGLE = "single"
    AUTO = "auto"


def _format_adapter_reasons(values: dict[str, str]) -> str:
    return ",".join(
        f"{source}:{reason}" for source, reason in sorted(values.items())
    ) or "none"


def _log_adapter_capacity(run_state: art_fetcher.AcquisitionRunState) -> None:
    diagnostics = run_state.diagnostics()
    logger.info(
        "adapter_capacity active=%s unavailable=%s disabled_during_run=%s",
        ",".join(diagnostics["active_adapters"]) or "none",
        _format_adapter_reasons(diagnostics["unavailable_adapters"]),
        _format_adapter_reasons(diagnostics["runtime_disabled_adapters"]),
    )


def _get_grid_color_tone_for_run(dry_run: bool) -> str:
    """Read grid state without allowing dry-run to create a new row."""
    if dry_run:
        return history_tracker.get_grid_color_tone(read_only=True)
    return history_tracker.get_grid_color_tone()


def _cleanup_authoritatively_expired_media(
    publication_id: str, *, reason: str
) -> None:
    """Best-effort cleanup after the EXPIRED transition is durably persisted."""
    cleanup = r2_media.cleanup_publication_media(publication_id, reason=reason)
    if not cleanup.complete:
        return
    try:
        history_tracker.acknowledge_staging_media_cleanup(publication_id)
    except Exception as error:
        logger.exception(
            "r2_publication_cleanup_summary publication_id=%s "
            "result=ack_failed error=%s",
            publication_id,
            type(error).__name__,
        )


def _release_before_media_publish(
    artwork_ids: Sequence[str], publication_id: str, error: Exception,
    authorization: ProductionAuthorization | None,
) -> None:
    """Close a reservation whose attempt failed before ``media_publish`` was called.

    Nothing can be on Instagram then, so the unit expires at once; left PENDING it stops every
    later run until an operator reconciles it. The one exception is a container Meta already
    reports as PUBLISHED: it becomes AMBIGUOUS with its container id, which reconciliation never
    expires and the media-id recovery command can finalize.
    """
    if isinstance(error, instagram_poster.InstagramContainerAlreadyPublishedError):
        logger.error("pre_publish_container_already_published publication_id=%s", publication_id)
        try:
            history_tracker.start_publication_attempt(
                artwork_ids, error.container_id, expected_publication_id=publication_id,
                **({"authorization": authorization} if authorization is not None
                   and authorization.is_scheduled_feed else {}),
            )
        except Exception:
            logger.exception("published_container_evidence_not_recorded publication_id=%s", publication_id)
        history_tracker.mark_artworks_ambiguous(
            artwork_ids, "container_already_published", expected_publication_id=publication_id,
        )
        return
    history_tracker.mark_publication_not_published(
        artwork_ids,
        f"pre_publish_failure:{type(error).__name__}",
        authoritative=True,
        expected_publication_id=publication_id,
    )
    _cleanup_authoritatively_expired_media(publication_id, reason="pre_publish_failure")


def _unpublished_reason(artwork_ids: Sequence[str]) -> dict[str, str]:
    """``finish`` arguments for a failed attempt: a reason only when history proves nothing was posted."""
    from src.feed_queue import NOT_PUBLISHED_REASON
    try:
        outcome = history_tracker.publication_outcome(artwork_ids)
    except Exception:
        logger.exception("publication_outcome_unreadable package_outcome=unverified")
        return {}
    return {"reason": NOT_PUBLISHED_REASON} if outcome == "not_published" else {}


def _handle_pre_meta_staging_failure(
    artwork_ids: Sequence[str],
    publication_id: str,
    uploads: Sequence[r2_media.TempMediaUpload],
) -> None:
    """Expire and roll back media that this invocation never supplied to Meta."""
    expiration_persisted = False
    try:
        history_tracker.mark_publication_not_published(
            artwork_ids,
            "pre_meta_staging_failure",
            authoritative=True,
            expected_publication_id=publication_id,
        )
        expiration_persisted = True
    except Exception as error:
        logger.exception(
            "pre_meta_staging_expiration_failed publication_id=%s error=%s",
            publication_id,
            type(error).__name__,
        )

    try:
        r2_media.rollback_temp_media_uploads(publication_id, uploads)
        if not expiration_persisted:
            return
        cleanup = r2_media.cleanup_publication_media(
            publication_id,
            reason="pre_meta_staging_failure",
        )
    except Exception as error:
        logger.exception(
            "r2_publication_cleanup_summary publication_id=%s "
            "result=failed reason=pre_meta_staging_failure error=%s",
            publication_id,
            type(error).__name__,
        )
        return
    if cleanup.complete and expiration_persisted:
        try:
            history_tracker.acknowledge_staging_media_cleanup(publication_id)
        except Exception as error:
            logger.exception(
                "r2_publication_cleanup_summary publication_id=%s "
                "result=ack_failed error=%s",
                publication_id,
                type(error).__name__,
            )


def _get_published_instagram_permalink(
    media_id: str, access_token: str | None
) -> str | None:
    """Best-effort HTTPS permalink lookup after a proven media publish."""
    try:
        permalink = instagram_poster.get_instagram_permalink(media_id, access_token or "")
    except Exception as error:
        logger.warning(
            "instagram_permalink_lookup_failed media_id=%s error=%s",
            media_id,
            type(error).__name__,
        )
        return None
    if not isinstance(permalink, str) or permalink != permalink.strip():
        return None
    try:
        parsed = urlsplit(permalink)
        if parsed.scheme != "https" or not parsed.netloc:
            return None
        parsed.port
    except ValueError:
        return None
    return permalink


def _log_carousel_dry_run_success(plan: CarouselPlan, artifact_paths: list[str]) -> None:
    logger.info(
        "DRY RUN SUCCESS mode=carousel theme=%s cover_id=%s cover_mode=%s "
        "featured_count=%s total_slide_count=%s featured_ids=%s local_artifacts=%s history_mutation=skipped "
        "media_upload=skipped instagram_publish=skipped",
        plan.theme_id,
        plan.cover.canonical_id,
        plan.cover.mode.value,
        len(plan.featured_artworks),
        len(plan.publication_ids),
        ",".join(plan.featured_ids),
        ",".join(artifact_paths),
    )


def _cleanup_failed_theme_artifacts(artworks) -> None:
    """Remove only generated featured downloads when a later cover/theme gate fails."""
    for artwork in artworks or ():
        path = str(artwork.get("local_image_path", ""))
        if (
            os.path.dirname(os.path.abspath(path)) == os.path.abspath(config.DATA_DIR)
            and os.path.basename(path).startswith("output_raw_")
        ):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass


_GENERATED_ARTIFACT_PATTERNS = (
    ".image-download-*.tmp",
    "carousel_[0-9][0-9].jpg",
    "carousel_candidate_*.jpg",
    "carousel_cover.jpg",
    "carousel_final_*.jpg",
    "cover_candidate_*.jpg",
    "output_post.jpg",
    "output_raw_*.jpg",
    "raw_artwork.jpg",
    "single_*.jpg",
)


def _snapshot_generated_artifacts() -> set[Path]:
    """Capture existing generated files so local user artifacts are preserved."""
    data_directory = Path(config.DATA_DIR).absolute()
    return {
        path.absolute()
        for pattern in _GENERATED_ARTIFACT_PATTERNS
        for path in data_directory.glob(pattern)
        if path.is_file()
    }


def _cleanup_new_generated_artifacts(existing: set[Path]) -> None:
    """Remove only production artifacts created by the current invocation."""
    current = _snapshot_generated_artifacts()
    removed = 0
    for path in current - existing:
        try:
            path.unlink()
            removed += 1
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.warning(
                "production_cleanup_failed artifact=%s error=%s",
                path.name,
                type(error).__name__,
            )
    logger.info("production_cleanup_complete removed=%s", removed)


def _resolve_production_mode(args, now: datetime | None = None) -> ProductionMode:
    del now
    mode = ProductionMode(args.mode)
    if mode is not ProductionMode.AUTO:
        return mode
    publications = [
        row for row in history_tracker.get_recent_publications()
        if row.get("type") in {"single", "carousel"}
    ]
    if not publications:
        return ProductionMode.CAROUSEL
    latest = max(
        publications,
        key=lambda row: datetime.fromisoformat(row["posted_at"].replace("Z", "+00:00")),
    )
    return (
        ProductionMode.SINGLE if latest["type"] == "carousel"
        else ProductionMode.CAROUSEL
    )


def _format_single_caption(artwork: dict, analysis: dict | None) -> str:
    """Keep factual credits outside the optional generated editorial story."""
    credits = "\n".join(
        f"{label}: {str(artwork[key]).strip()}"
        for key, label in (
            ("title", "Title"), ("artist", "Artist"),
            ("date", "Date"), ("museum", "Collection"),
        )
        if artwork.get(key) and str(artwork[key]).strip()
    )
    hashtags = str((analysis or {}).get("hashtags") or "#Art #Artfolio #MuseumArt").strip()
    fixed = f"{credits}\n\n{hashtags}"
    if len(fixed) > 2200:
        raise ValueError("Single artwork credits exceed Instagram caption capacity")
    story = str((analysis or {}).get("caption") or "").strip()
    available = 2200 - len(fixed) - 2
    story = story[:max(0, available)].rstrip()
    return f"{credits}\n\n{story}\n\n{hashtags}" if story else fixed


def prepare_single_content(args, *, excluded_ids: set[str] | None = None,
                           theme_definition: CarouselThemeDefinition | None = None) -> PreparedFeedContent:
    """Select, render and write copy without reserving or publishing anything."""
    from src.instagram_image import InstagramImageNotPublishableError

    posted_ids = history_tracker.get_posted_ids()
    posted_ids.update(excluded_ids or ())
    candidates = art_fetcher.iter_single_post_candidates(
        posted_ids,
        max_candidates=art_fetcher.SINGLE_DIVERSITY_FINALIST_TARGET,
        **({"theme_definition": theme_definition} if theme_definition is not None else {}),
        **({"inventory_context": args.inventory_context} if getattr(args,"inventory_context",()) else {}),
    )
    artwork = None
    path = None
    try:
        for candidate in candidates:
            try:
                candidate_path = image_processor.create_feed_post(
                    candidate["local_image_path"],
                    output_path=os.path.join(getattr(args, "preparation_directory", None) or config.DATA_DIR,
                                             f"single_{uuid4().hex}.jpg"),
                )
            except InstagramImageNotPublishableError as error:
                reason = getattr(error.result.reason, "value", error.result.reason)
                logger.warning(
                    "single_candidate_unpublishable artwork_id=%s reason=%s",
                    candidate.get("id"), reason,
                )
                continue
            artwork = candidate
            path = candidate_path
            break
    finally:
        candidates.close()
    if artwork is None or path is None:
        if theme_definition is not None:
            from src.feed_editorial import ThematicSingleUnavailable
            raise ThematicSingleUnavailable("Themed single candidates failed image validation")
        raise RuntimeError(
            "No single artwork in the bounded candidate pool passed Instagram image validation"
        )

    analysis = None if getattr(args, "automatic_editorial", False) else gemini_ai.analyze_artwork(
        image_path=artwork["local_image_path"],
        title=artwork.get("title", ""), artist=artwork.get("artist", ""),
        date=artwork.get("date", ""), museum=artwork.get("museum", ""),
        medium=artwork.get("medium", ""), classification=artwork.get("classification", ""),
    )
    caption = _format_single_caption(artwork, analysis)
    return PreparedFeedContent("single", (artwork,), (path,), caption,
                               alt_text=(analysis or {}).get("alt_text") or artwork.get("alt_text"))


def run_single_post(args, authorization: ProductionAuthorization | None = None, *,
                    prepared_content: PreparedFeedContent | None = None):
    """Publish one securely selected artwork through the durable Feed lifecycle."""
    content = replace(prepared_content) if prepared_content is not None else prepare_single_content(args)
    return _run_single_post(args, authorization, prepared_content=content)


def _run_single_post(args, authorization: ProductionAuthorization | None = None, *,
                     prepared_content: PreparedFeedContent):
    content = prepared_content
    if content.publication_format != "single":
        raise ValueError("Single runner requires single prepared content")
    artwork, path, caption = dict(content.artworks[0]), content.media_paths[0], content.caption
    if args.dry_run:
        logger.info(
            "DRY RUN SUCCESS mode=single artwork_id=%s local_artifact=%s "
            "history_mutation=skipped media_upload=skipped instagram_publish=skipped",
            artwork["id"], path,
        )
        return

    artwork_ids = [artwork["id"]]
    publication_id = history_tracker.reserve_single_publication(
        artwork, authorization=authorization,
        **({"publication_metadata": content.publication_metadata} if content.publication_metadata else {}),
    )
    uploads: list[r2_media.TempMediaUpload] = []
    try:
        uploads.append(image_processor.upload_temp_media(path, publication_id))
    except Exception:
        _handle_pre_meta_staging_failure(artwork_ids, publication_id, uploads)
        raise
    publish_attempt_started = False
    boundary_skipped = False

    def before_publish(container_id: str, child_container_ids: tuple[str, ...]) -> None:
        nonlocal publish_attempt_started
        history_tracker.start_publication_attempt(
            artwork_ids, container_id, child_container_ids,
            expected_publication_id=publication_id,
            **({"authorization": authorization} if authorization is not None
               and authorization.is_scheduled_feed else {}),
        )
        publish_attempt_started = True

    access_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN")
    try:
        media_id = instagram_poster.post_to_instagram_graph_api(
            media_url=uploads[0].public_url, caption=caption,
            account_id=os.environ.get("INSTAGRAM_ACCOUNT_ID"), access_token=access_token,
            alt_text=content.alt_text,
            before_publish=before_publish,
        )
        if not publish_attempt_started:
            boundary_skipped = True
            history_tracker.mark_artworks_ambiguous(
                artwork_ids, "publisher_skipped_durable_boundary",
                expected_publication_id=publication_id,
            )
            raise RuntimeError("Instagram publisher skipped the durable publication boundary")
    except instagram_poster.InstagramPrePublishBoundaryError:
        history_tracker.mark_publication_not_published(
            artwork_ids, "pre_publish_boundary_failure", authoritative=True,
            expected_publication_id=publication_id,
        )
        _cleanup_authoritatively_expired_media(publication_id, reason="pre_publish_boundary_failure")
        raise
    except instagram_poster.InstagramPublishAmbiguousError:
        history_tracker.mark_artworks_ambiguous(
            artwork_ids, expected_publication_id=publication_id,
        )
        raise
    except instagram_poster.InstagramAPIError as error:
        if publish_attempt_started:
            history_tracker.mark_publication_not_published(
                artwork_ids, f"definitive_media_publish_rejection:{type(error).__name__}",
                authoritative=True, expected_publication_id=publication_id,
            )
            _cleanup_authoritatively_expired_media(publication_id, reason="definitive_media_publish_rejection")
        else:
            _release_before_media_publish(artwork_ids, publication_id, error, authorization)
        raise
    except Exception as error:
        if publish_attempt_started:
            history_tracker.mark_artworks_ambiguous(
                artwork_ids, f"unexpected_post_boundary_error:{type(error).__name__}",
                expected_publication_id=publication_id,
            )
        elif not boundary_skipped:
            _release_before_media_publish(artwork_ids, publication_id, error, authorization)
        raise

    try:
        history_tracker.record_publish_response(
            artwork_ids, media_id, expected_publication_id=publication_id,
        )
    except Exception:
        logger.exception("Single publish response persistence failed; durable container lock retained")
    history_tracker.confirm_artworks_and_record_publication(
        artwork_ids, media_id, "single", publication_id=publication_id,
        content_type="SINGLE_ARTWORK",
        permalink=_get_published_instagram_permalink(media_id, access_token),
    )
    logger.info("history_confirmed mode=single publication_id=%s media_id=%s", publication_id, media_id)
    return publication_id


SELECTION_MODEL_VERSION = "carousel_v1"
ENGAGEMENT_MODEL_VERSION = "disabled"
DEFAULT_COVER_VARIANT = "editorial"
DEFAULT_CAPTION_HOOK_TYPE = "visual_detail"


def _canonical_publish_slot(now: datetime) -> str:
    return f"slot_{(now.astimezone(timezone.utc).hour // 6) + 1}"


def _preceding_post_distance_minutes(now: datetime, *, publication_format: str = "carousel") -> float | None:
    try:
        publications = history_tracker.get_recent_publications()
    except Exception as error:
        logger.warning(
            "preceding_post_distance_unavailable error=%s",
            type(error).__name__,
        )
        return None
    previous_carousel = next(
        (
            publication
            for publication in reversed(publications)
            if publication.get("type") == publication_format
        ),
        None,
    )
    if previous_carousel is None:
        return None
    try:
        posted_at = datetime.fromisoformat(
            str(previous_carousel["posted_at"]).replace("Z", "+00:00")
        )
    except (KeyError, TypeError, ValueError):
        return None
    if posted_at.tzinfo is None or posted_at.utcoffset() is None:
        return None
    return max(0.0, (now - posted_at.astimezone(timezone.utc)).total_seconds() / 60)


@dataclass(frozen=True)
class _SelectedCarousel:
    artworks: list[dict]
    cover: CoverAsset
    theme: CarouselThemeDefinition
    caption_hook_type: str
    set_optimization: CarouselSetOptimizationResult | None


def _select_carousel_artworks(
    args, *, posted_ids: set[str], color_tone: str,
    selection_run_seed: art_fetcher.SelectionRunSeed, run_time: datetime,
    engagement_model: object, base_engagement_context: dict,
    exploration_selected: bool, theme_registry, theme_selection,
) -> _SelectedCarousel:
    """Rank and try bounded themes, retaining the neutral fallback and cleanup gates."""
    if hasattr(theme_selection, "ranked_themes"):
        ordered_candidates = theme_selection.ranked_themes(theme_registry)
        fallback_enabled = True
    else:
        # Compatibility for callers/tests supplying the former one-theme plan shape.
        ordered_candidates = (theme_selection.theme,)
        fallback_enabled = False
    ranked_scores = getattr(theme_selection, "ranked_scores", ())
    excluded_theme_ids = getattr(args, "excluded_theme_ids", set())
    ordered_candidates = tuple(theme for theme in ordered_candidates if theme.id not in excluded_theme_ids)
    base_scores = {
        score.theme_id: score.total
        for score in ranked_scores
        if hasattr(score, "theme_id") and hasattr(score, "total")
    }
    editorial_scores = dict(base_scores)
    if engagement_model is not None and engagement_model.confidence > 0:
        ordered_candidates = engagement_model.rank_themes(
            ordered_candidates,
            base_scores=base_scores,
            context=base_engagement_context,
            run_seed=selection_run_seed.value,
            exploration_selected=exploration_selected,
        )
        editorial_scores = {
            theme.id: engagement_model.theme_score(
                theme,
                base_score=base_scores.get(theme.id, 50.0),
                context=base_engagement_context,
                exploration_selected=exploration_selected,
            )
            for theme in ordered_candidates
        }

    attempted_themes: list[tuple[str, str]] = []
    actual_theme_attempt_order: list[str] = []
    acquisition_run_state = art_fetcher.AcquisitionRunState()
    museum_adapters = tuple(art_fetcher.get_museum_adapters())
    feasibility_storage = ThemeFeasibilityStorage()
    feasibility_state = load_feasibility_state(feasibility_storage)
    feasibility_ranker = FeasibilityAttemptRanker(
        editorial_scores=editorial_scores,
        state=feasibility_state,
        adapters=museum_adapters,
        run_state=acquisition_run_state,
        now=run_time,
        log_limit=CAROUSEL_THEME_ATTEMPT_LIMIT,
    )
    attempt_planner = ThemeAttemptPlanner(
        ordered_candidates,
        attempt_limit=CAROUSEL_THEME_ATTEMPT_LIMIT,
        ranker=feasibility_ranker.rank,
    )
    initial_attempt_plan = attempt_planner.preview()
    feasibility_ranker.log_shortlist(initial_attempt_plan)
    logger.info(
        "theme_attempt_plan themes=%s evidence_modes=%s",
        ",".join(theme.id for theme in initial_attempt_plan),
        ",".join(theme.evidence_mode.value for theme in initial_attempt_plan),
    )
    artworks = None
    cover = None
    acquisition = None
    set_optimization = None
    theme_definition = None
    caption_hook_type: str | None = None
    attempt = 0
    while candidate_theme := attempt_planner.next_theme():
        attempt += 1
        actual_theme_attempt_order.append(candidate_theme.id)
        search_query = primary_search_query(candidate_theme)
        candidate_hook_type = DEFAULT_CAPTION_HOOK_TYPE
        engagement_context = {
            **base_engagement_context,
            "carousel_theme": candidate_theme.id,
            "carousel_format": candidate_theme.format.value,
            "caption_hook_type": candidate_hook_type,
        }
        if attempted_themes:
            previous_failure = attempt_planner.failures[-1]
            logger.info(
                "theme_fallback from=%s to=%s attempt=%s previous_reason=%s",
                attempted_themes[-1][0],
                candidate_theme.id,
                attempt,
                previous_failure.reason,
            )
        logger.info(
            "carousel_theme_attempt theme=%s title=%r attempt=%s compatibility_query=%r",
            candidate_theme.id,
            candidate_theme.title,
            attempt,
            search_query,
        )
        candidate_acquisition = None
        candidate_set_optimization = None
        candidate_artworks = None
        availability_recorded = False
        try:
            selection = art_fetcher.fetch_themed_artworks(
                posted_ids,
                search_query,
                count=ADAPTIVE_MAX_FEATURED_WORKS,
                color_tone=color_tone,
                selection_run_seed=selection_run_seed,
                theme_definition=candidate_theme,
                return_acquisition=True,
                acquisition_run_state=acquisition_run_state,
                engagement_model=engagement_model,
                engagement_context=engagement_context,
                exploration_selected=exploration_selected,
                adapters=museum_adapters,
                **({"inventory_context": args.inventory_context} if getattr(args,"inventory_context",()) else {}),
            )
            if isinstance(selection, art_fetcher.ThemedArtworkSelection):
                candidate_artworks = list(selection.artworks)
                candidate_acquisition = selection.acquisition
                candidate_set_optimization = selection.set_optimization
            else:
                candidate_artworks = selection
                candidate_acquisition = None
            if candidate_acquisition is not None and not args.dry_run:
                record_theme_availability(
                    candidate_acquisition.availability,
                    theme=candidate_theme,
                    adapters=museum_adapters,
                    run_state=acquisition_run_state,
                    attempted_at=datetime.now(timezone.utc),
                    storage=feasibility_storage,
                )
                availability_recorded = True
            candidate_cover = select_editorial_cover(
                posted_ids=posted_ids,
                featured_artworks=candidate_artworks,
                theme=search_query,
                color_tone=color_tone,
                selection_run_seed=selection_run_seed,
                theme_definition=candidate_theme,
                acquisition=candidate_acquisition,
            )
        except (art_fetcher.CarouselSelectionError, EditorialCoverSelectionError) as error:
            if not fallback_enabled:
                raise
            _cleanup_failed_theme_artifacts(candidate_artworks)
            reason = getattr(error, "reason", type(error).__name__)
            attempted_themes.append((candidate_theme.id, reason))
            attempt_planner.record_failure(candidate_theme, reason)
            availability = getattr(error, "availability", None) or getattr(
                candidate_acquisition,
                "availability",
                None,
            )
            if availability is not None and not availability_recorded and not args.dry_run:
                record_theme_availability(
                    availability,
                    theme=candidate_theme,
                    adapters=museum_adapters,
                    run_state=acquisition_run_state,
                    attempted_at=datetime.now(timezone.utc),
                    storage=feasibility_storage,
                )
            logger.info(
                "theme_unavailable theme=%s reason=%s eligible=%s target=%s attempt=%s",
                candidate_theme.id,
                reason,
                getattr(availability, "estimated_safe_pool", "unknown"),
                getattr(availability, "target", "unknown"),
                attempt,
            )
            feasibility_ranker.log_shortlist(attempt_planner.remaining_preview())
            continue

        artworks = candidate_artworks
        cover = candidate_cover
        acquisition = candidate_acquisition
        set_optimization = candidate_set_optimization
        theme_definition = candidate_theme
        caption_hook_type = candidate_hook_type
        logger.info(
            "theme_attempt_succeeded theme=%s attempt=%s",
            candidate_theme.id,
            attempt,
        )
        break

    logger.info(
        "theme_attempt_order themes=%s",
        ",".join(actual_theme_attempt_order) or "none",
    )

    if theme_definition is None and fallback_enabled:
        generic_theme = ARTFOLIO_SELECTION_THEME
        generic_query = primary_search_query(generic_theme)
        generic_hook_type = DEFAULT_CAPTION_HOOK_TYPE
        generic_context = {
            **base_engagement_context,
            "carousel_theme": generic_theme.id,
            "carousel_format": generic_theme.format.value,
            "caption_hook_type": generic_hook_type,
        }
        candidate_artworks = None
        candidate_acquisition = None
        availability_recorded = False
        logger.info(
            "generic_production_fallback theme=%s title=%r after_failures=%s",
            generic_theme.id,
            generic_theme.title,
            len(attempted_themes),
        )
        try:
            selection = art_fetcher.fetch_themed_artworks(
                posted_ids,
                generic_query,
                count=ADAPTIVE_MAX_FEATURED_WORKS,
                color_tone=color_tone,
                selection_run_seed=selection_run_seed,
                theme_definition=generic_theme,
                return_acquisition=True,
                acquisition_policy=ThemeAcquisitionPolicy(
                    require_theme_relevance=False
                ),
                acquisition_run_state=acquisition_run_state,
                engagement_model=engagement_model,
                engagement_context=generic_context,
                exploration_selected=exploration_selected,
                adapters=museum_adapters,
            )
            if isinstance(selection, art_fetcher.ThemedArtworkSelection):
                candidate_artworks = list(selection.artworks)
                candidate_acquisition = selection.acquisition
                candidate_set_optimization = selection.set_optimization
            else:
                candidate_artworks = selection
                candidate_set_optimization = None
            if candidate_acquisition is not None and not args.dry_run:
                record_theme_availability(
                    candidate_acquisition.availability,
                    theme=generic_theme,
                    adapters=museum_adapters,
                    run_state=acquisition_run_state,
                    attempted_at=datetime.now(timezone.utc),
                    storage=feasibility_storage,
                )
                availability_recorded = True
            candidate_cover = select_editorial_cover(
                posted_ids=posted_ids,
                featured_artworks=candidate_artworks,
                theme=generic_query,
                color_tone=color_tone,
                selection_run_seed=selection_run_seed,
                theme_definition=generic_theme,
                acquisition=candidate_acquisition,
            )
        except (art_fetcher.CarouselSelectionError, EditorialCoverSelectionError) as error:
            _cleanup_failed_theme_artifacts(candidate_artworks)
            reason = getattr(error, "reason", type(error).__name__)
            attempted_themes.append((generic_theme.id, reason))
            availability = getattr(error, "availability", None) or getattr(
                candidate_acquisition,
                "availability",
                None,
            )
            if availability is not None and not availability_recorded and not args.dry_run:
                record_theme_availability(
                    availability,
                    theme=generic_theme,
                    adapters=museum_adapters,
                    run_state=acquisition_run_state,
                    attempted_at=datetime.now(timezone.utc),
                    storage=feasibility_storage,
                )
            logger.info(
                "generic_production_fallback_unavailable theme=%s reason=%s",
                generic_theme.id,
                reason,
            )
        else:
            artworks = candidate_artworks
            cover = candidate_cover
            acquisition = candidate_acquisition
            set_optimization = candidate_set_optimization
            theme_definition = generic_theme
            caption_hook_type = generic_hook_type
            logger.info(
                "generic_production_fallback_succeeded theme=%s featured=%s",
                generic_theme.id,
                len(candidate_artworks),
            )

    if (
        theme_definition is None
        or artworks is None
        or cover is None
        or caption_hook_type is None
    ):
        _log_adapter_capacity(acquisition_run_state)
        raise art_fetcher.CarouselThemeAvailabilityError(attempted_themes)

    _log_adapter_capacity(acquisition_run_state)

    if not args.dry_run:
        logger.info(
            "selection_complete mode=carousel featured=%s cover=%s",
            len(artworks),
            cover.canonical_id,
        )

    logger.info("Fetched %s artworks for the carousel.", len(artworks))
    logger.info("Selected editorial cover %s (%s).", cover.canonical_id, cover.mode.value)
    aic_images = get_aic_image_request_policy().diagnostics()
    logger.info(
        "aic_image_requests analysis_843=%s final_1686=%s fallback_843=%s "
        "rate_limited=%s recovered=%s failed=%s circuit_open=%s",
        aic_images.analysis_843,
        aic_images.final_1686,
        aic_images.fallback_843,
        aic_images.rate_limited,
        aic_images.recovered,
        aic_images.failed,
        aic_images.circuit_open,
    )
    logger.info(
        "carousel_theme_selected theme=%s family=%s format=%s availability_pool=%s "
        "featured=%s cover=%s queries_used=%s",
        theme_definition.id,
        theme_definition.family.value,
        theme_definition.format.value,
        acquisition.availability.estimated_safe_pool if acquisition is not None else "compatibility",
        len(artworks),
        cover.canonical_id,
        acquisition.availability.query_count if acquisition is not None else "compatibility",
    )

    return _SelectedCarousel(
        artworks, cover, theme_definition, caption_hook_type, set_optimization,
    )


def _build_carousel_content_plan(
    selected: _SelectedCarousel, *, selection_run_seed: art_fetcher.SelectionRunSeed,
    use_gemini: bool = True,
) -> CarouselPlan:
    """Sequence the selected works and build grounded copy and presentation assignments."""
    artworks = selected.artworks
    cover = selected.cover
    theme_definition = selected.theme
    caption_hook_type = selected.caption_hook_type
    set_optimization = selected.set_optimization
    sequence = sequence_carousel_artworks(
        artworks,
        theme=theme_definition,
        cover_visual_features=cover.visual_features,
    )
    artworks = list(sequence.ordered_artworks)

    editorial_facts = derive_carousel_editorial_facts(
        artworks,
        theme_id=theme_definition.id,
        theme_title=theme_definition.title,
        carousel_format=theme_definition.format,
    )
    logger.info(
        "carousel_editorial_facts theme=%s featured=%s artists=%s museums=%s date_span=%s",
        editorial_facts.theme_id,
        editorial_facts.featured_count,
        editorial_facts.distinct_artist_count,
        editorial_facts.distinct_museum_count,
        editorial_facts.date_span_label or "omitted",
    )
        
    analysis_parameters = inspect.signature(gemini_ai.analyze_carousel).parameters
    analysis_context = {}
    if "carousel_format" in analysis_parameters:
        analysis_context["carousel_format"] = theme_definition.format.value
    if "format_target" in analysis_parameters:
        analysis_context["format_target"] = (
            theme_definition.format_target.model_dump(mode="json", exclude_none=True)
            if theme_definition.format_target
            else None
        )
    if "editorial_facts" in analysis_parameters:
        analysis_context["editorial_facts"] = editorial_facts.as_dict()
    if "caption_hook_type" in analysis_parameters:
        analysis_context["caption_hook_type"] = caption_hook_type
    ai_analysis = (
        None
        if not use_gemini or theme_definition.id == ARTFOLIO_SELECTION_THEME.id
        else gemini_ai.analyze_carousel(
            theme_definition.title,
            artworks,
            **analysis_context,
        )
    )
    format_target_name = None
    if theme_definition.format_target:
        format_target_name = (
            theme_definition.format_target.artist_name
            or theme_definition.format_target.museum_name
        )
    fallback_intro = fallback_carousel_intro(editorial_facts, format_target_name)
    editorial_intro = grounded_gemini_intro(
        (ai_analysis or {}).get("editorial_intro"), editorial_facts, fallback_intro
    )
    selected_cover_variant = DEFAULT_COVER_VARIANT
    hashtags = (
        ai_analysis.get("hashtags", "#Art #Artfolio #ClassicArt #MuseumArt")
        if ai_analysis else "#Art #Artfolio #ClassicArt #MuseumArt"
    )
    theme_title = editorial_facts.theme_title
    editorial_subtitle = fallback_editorial_subtitle(editorial_facts)

    final_caption = format_carousel_caption(
        theme_title=theme_title,
        editorial_intro=editorial_intro,
        hashtags=hashtags,
        featured_artworks=artworks,
        cover_artwork=cover.artwork,
    )

    plan = CarouselPlan.build(
        theme=theme_definition,
        editorial_title=theme_title,
        editorial_subtitle=editorial_subtitle,
        cover_micro_facts=derive_cover_micro_facts(editorial_facts),
        editorial_facts=editorial_facts,
        caption_intro=editorial_intro,
        cover=cover,
        featured_artworks=artworks,
        caption=final_caption,
        cover_variant=selected_cover_variant,
        caption_hook_type=caption_hook_type,
        set_optimization=set_optimization,
        sequence=sequence,
    )

    return plan


def _render_carousel_content(args, plan: CarouselPlan, *, color_tone: str) -> list[str]:
    """Render the cover first and featured media in the plan's final order."""
    output_media_paths = [
        create_carousel_editorial_cover(
            cover=plan.cover,
            cover_variant=plan.cover_variant,
            editorial_title=plan.editorial_title,
            editorial_subtitle=plan.editorial_subtitle,
            micro_facts=plan.cover_micro_facts,
            output_path=os.path.join(getattr(args, "preparation_directory", None) or config.DATA_DIR,
                                     "carousel_cover.jpg"),
        )
    ]

    featured_presentation = derive_carousel_featured_presentation(
        plan.featured_artworks,
        cover_visual_features=plan.cover.visual_features,
        grid_color_tone=color_tone,
    )
    logger.info(
        "carousel_featured_presentation mode=%s field=%s median_luminance=%s",
        featured_presentation.mode.value,
        featured_presentation.field_family.value,
        featured_presentation.evidence_median_luminance,
    )

    for index, art in enumerate(plan.featured_artworks, start=1):
        render_result = render_carousel_featured_artwork(
            art["local_image_path"],
            presentation=featured_presentation,
            output_path=os.path.join(getattr(args, "preparation_directory", None) or config.DATA_DIR,
                                     f"carousel_{index:02d}.jpg"),
        )
        output_media_paths.append(render_result.output_path)

    return output_media_paths


def _carousel_publication_metadata(
    plan: CarouselPlan, *, base_engagement_context: dict,
) -> dict:
    """Record the delivered carousel plan and selection components."""
    publish_slot = base_engagement_context["publish_slot"]
    preceding_distance = base_engagement_context["preceding_post_distance_minutes"]
    editorial_quality = sum(
        (
            float(artwork.get("quality_score") or 0.0)
            if plan.theme.id == ARTFOLIO_SELECTION_THEME.id
            else 0.65 * float(artwork.get("theme_relevance_score") or 0.0)
            + 0.35 * float(artwork.get("quality_score") or 0.0)
        )
        for artwork in plan.featured_artworks
    ) / len(plan.featured_artworks)
    diversity_adjustment = 0.0
    if plan.set_optimization is not None:
        breakdown = plan.set_optimization.breakdown
        diversity_adjustment = (
            breakdown.total
            - breakdown.individual_strength
            - breakdown.engagement_prediction_adjustment
        )
    clamped_quality = max(0.0, min(100.0, round(editorial_quality, 3)))
    clamped_diversity = max(-10.0, min(10.0, round(diversity_adjustment, 3)))
    publication_metadata = {
        "selection_model_version": SELECTION_MODEL_VERSION,
        "engagement_model_version": ENGAGEMENT_MODEL_VERSION,
        "carousel_theme": plan.theme.id,
        "carousel_format": plan.theme.format.value,
        "featured_count": len(plan.featured_artworks),
        "cover_variant": plan.cover_variant,
        "caption_hook_type": plan.caption_hook_type,
        "publish_slot": publish_slot,
        "exploration_selected": False,
        "learned_score": clamped_quality,
        "engagement_confidence": 0.0,
        "quality_component": clamped_quality,
        "engagement_component": 0.0,
        "diversity_component": clamped_diversity,
        "exploration_component": 0.0,
        "engagement_features": {"publication_format": "carousel"},
        **(
            {
                "preceding_post_distance_minutes": round(preceding_distance, 3),
            }
            if preceding_distance is not None
            else {}
        ),
    }
    return publication_metadata


def prepare_carousel_content(args, *, excluded_ids: set[str] | None = None) -> PreparedFeedContent:
    logger.info("Running carousel post logic...")
    posted_ids = history_tracker.get_posted_ids()
    posted_ids.update(excluded_ids or ())
    color_tone = _get_grid_color_tone_for_run(args.dry_run)

    selection_run_seed = art_fetcher.resolve_selection_run_seed()
    run_time = datetime.now(timezone.utc)
    publish_slot = _canonical_publish_slot(run_time)
    preceding_distance = _preceding_post_distance_minutes(run_time)
    base_engagement_context = {
        "publication_format": "carousel",
        "publish_slot": publish_slot,
        "publication_weekday": run_time.strftime("%A").casefold(),
        "cover_variant": DEFAULT_COVER_VARIANT,
        "preceding_post_distance_minutes": preceding_distance,
    }
    theme_history = history_tracker.get_recent_carousel_theme_history()
    theme_registry = get_default_theme_registry()
    theme_selection = plan_carousel_theme(
        theme_registry,
        theme_history,
        run_seed=selection_run_seed.value,
        current_month=datetime.now(timezone.utc).month,
        eligible_evidence_modes=(ThemeEvidenceMode.METADATA,),
    )
    selected = _select_carousel_artworks(
        args, posted_ids=posted_ids, color_tone=color_tone,
        selection_run_seed=selection_run_seed, run_time=run_time,
        engagement_model=None, base_engagement_context=base_engagement_context,
        exploration_selected=False, theme_registry=theme_registry,
        theme_selection=theme_selection,
    )
    plan = _build_carousel_content_plan(
        selected, selection_run_seed=selection_run_seed,
        **({"use_gemini": False} if getattr(args, "automatic_editorial", False) else {}),
    )
    if getattr(args, "automatic_editorial", False):
        # Preserve legacy fail-closed behavior if the selected cover file became
        # unreadable before handoff, while skipping all legacy JPEG renders.
        from PIL import Image

        with Image.open(plan.cover.local_image_path) as cover_source:
            cover_source.load()
        output_media_paths = [
            plan.cover.artwork["local_image_path"],
            *(art["local_image_path"] for art in plan.featured_artworks),
        ]
    else:
        output_media_paths = _render_carousel_content(args, plan, color_tone=color_tone)

    if args.dry_run and not getattr(args, "prepare_only", False):
        _log_carousel_dry_run_success(plan, output_media_paths)
        return PreparedFeedContent("carousel", (dict(plan.cover.artwork), *map(dict, plan.featured_artworks)),
                                   tuple(output_media_paths), plan.caption)

    logger.info("media_prepared mode=carousel count=%s", len(output_media_paths))

    publication_metadata = _carousel_publication_metadata(
        plan, base_engagement_context=base_engagement_context,
    )

    return PreparedFeedContent(
        "carousel", (dict(plan.cover.artwork), *map(dict, plan.featured_artworks)),
        tuple(output_media_paths), plan.caption, publication_metadata=publication_metadata,
        theme_id=plan.theme.id, theme_family=plan.theme.family.value,
        carousel_format=plan.theme.format.value,
    )


def run_carousel_post(args, authorization: ProductionAuthorization | None = None, *,
                      prepared_content: PreparedFeedContent | None = None):
    content = prepared_content or prepare_carousel_content(args)
    return _run_carousel_post(args, authorization, prepared_content=content)


def _run_carousel_post(args, authorization: ProductionAuthorization | None = None, *,
                       prepared_content: PreparedFeedContent):
    content = prepared_content
    if content.publication_format != "carousel":
        raise ValueError("Carousel runner requires carousel prepared content")
    if args.dry_run:
        return
    output_media_paths = content.media_paths
    # All selection, copy, validation, and rendering has succeeded. Reserve
    # all variable-length canonical IDs together before any Instagram media operation.
    publication_id = history_tracker.reserve_carousel(
        None if content.is_composite_cover else dict(content.artworks[0]),
        [dict(art) for art in (content.artworks if content.is_composite_cover else content.artworks[1:])],
        theme_id=content.theme_id, theme_family=content.theme_family,
        carousel_format=content.carousel_format,
        publication_metadata=content.publication_metadata, authorization=authorization)
    logger.info("reservation_complete mode=carousel count=%s", len(content.publication_ids))
    media_uploads: list[r2_media.TempMediaUpload] = []
    try:
        for path in output_media_paths:
            media_uploads.append(
                image_processor.upload_temp_media(path, publication_id)
            )
    except Exception:
        _handle_pre_meta_staging_failure(
            content.publication_ids, publication_id, media_uploads
        )
        raise
    public_urls = [upload.public_url for upload in media_uploads]
    logger.info("upload_complete mode=carousel count=%s", len(public_urls))

    account_id = os.environ.get("INSTAGRAM_ACCOUNT_ID")
    access_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN")

    publish_attempt_started = False
    boundary_skipped = False

    def before_publish(container_id: str, child_container_ids: tuple[str, ...]) -> None:
        nonlocal publish_attempt_started
        history_tracker.start_publication_attempt(
            content.publication_ids, container_id, child_container_ids,
            expected_publication_id=publication_id,
            **({"authorization": authorization} if authorization is not None
               and authorization.is_scheduled_feed else {}),
        )
        publish_attempt_started = True

    tagging = museum_tagging.tagging_for_publication(content.caption, content.artworks)
    try:
        # Exact order: editorial cover, then every selected Featured Work.
        carousel_id = instagram_poster.post_carousel_to_instagram_graph_api(
            media_urls=public_urls,
            caption=tagging.caption,
            account_id=account_id,
            access_token=access_token,
            before_publish=before_publish,
            alt_texts=content.slide_alt_texts(),
            **({"location_id": tagging.location_id} if tagging.location_id else {}),
        )
        if not publish_attempt_started:
            boundary_skipped = True
            history_tracker.mark_artworks_ambiguous(
                content.publication_ids, "publisher_skipped_durable_boundary",
                expected_publication_id=publication_id,
            )
            raise RuntimeError("Instagram publisher skipped the durable publication boundary")
        logger.info("publish_complete mode=carousel media_id=%s", carousel_id)
    except instagram_poster.InstagramPrePublishBoundaryError:
        history_tracker.mark_publication_not_published(
            content.publication_ids,
            "pre_publish_boundary_failure",
            authoritative=True,
            expected_publication_id=publication_id,
        )
        _cleanup_authoritatively_expired_media(
            publication_id,
            reason="pre_publish_boundary_failure",
        )
        raise
    except instagram_poster.InstagramPublishAmbiguousError:
        logger.error("Instagram carousel publish result is ambiguous; preserving duplicate locks.")
        try:
            history_tracker.mark_artworks_ambiguous(
                content.publication_ids, expected_publication_id=publication_id
            )
        except Exception:
            logger.exception("Failed to preserve ambiguous carousel reservations.")
            raise
        raise
    except instagram_poster.InstagramAPIError as error:
        if publish_attempt_started:
            history_tracker.mark_publication_not_published(
                content.publication_ids,
                f"definitive_media_publish_rejection:{type(error).__name__}",
                authoritative=True,
                expected_publication_id=publication_id,
            )
            _cleanup_authoritatively_expired_media(
                publication_id,
                reason="definitive_media_publish_rejection",
            )
        else:
            _release_before_media_publish(content.publication_ids, publication_id, error, authorization)
        raise
    except Exception as error:
        if publish_attempt_started:
            try:
                history_tracker.mark_artworks_ambiguous(
                    content.publication_ids,
                    f"unexpected_post_boundary_error:{type(error).__name__}",
                    expected_publication_id=publication_id,
                )
            except Exception:
                logger.exception("Failed to preserve uncertain carousel reservations.")
        elif not boundary_skipped:
            _release_before_media_publish(content.publication_ids, publication_id, error, authorization)
        raise

    try:
        history_tracker.record_publish_response(
            content.publication_ids, carousel_id,
            expected_publication_id=publication_id,
        )
    except Exception:
        logger.exception(
            "Failed to record Instagram carousel media ID before final history confirmation; "
            "the durable parent-container lock remains."
        )
    permalink = _get_published_instagram_permalink(carousel_id, access_token)
    finalization_kwargs = {"permalink": permalink} if permalink is not None else {}
    history_tracker.confirm_carousel_publication(
        None if content.is_composite_cover else content.publication_ids[0],
        content.featured_ids,
        carousel_id,
        publication_id=publication_id,
        **finalization_kwargs,
    )
    logger.info("history_confirmed mode=carousel count=%s", len(content.publication_ids))
    return publication_id


def _run_fresh_feed(args, mode, authorization):
    from src.feed_content_policy import resolve_content_mode
    runner = run_single_post if mode is ProductionMode.SINGLE else run_carousel_post
    if resolve_content_mode(getattr(args, 'content_mode', None)) != 'automatic':
        return runner(args) if args.dry_run else runner(args, authorization)
    from src.automatic_editorial import prepare_automatic_editorial
    from src.automatic_editorial_copy import require_editorial_provider
    require_editorial_provider()
    prepare = prepare_single_content if mode is ProductionMode.SINGLE else prepare_carousel_content
    preparation_args = argparse.Namespace(**vars(args))
    preparation_args.prepare_only = True
    preparation_args.automatic_editorial = True
    with tempfile.TemporaryDirectory(prefix='artfolio-automatic-editorial-') as directory:
        preparation_args.preparation_directory = Path(directory)
        acquired = prepare(preparation_args)
        content = prepare_automatic_editorial(acquired, Path(directory) / 'editorial')
        logger.info('automatic_editorial_prepared mode=%s sources=%s human_reviewed=false',
                    mode.value, len(content.publication_ids))
        return runner(args, authorization, prepared_content=content)


def run_feed_with_queue(args, mode: ProductionMode, authorization: ProductionAuthorization | None):
    """Optionally consume local content through the unchanged publication gates."""
    if mode not in {ProductionMode.SINGLE, ProductionMode.CAROUSEL}:
        raise ValueError("Resolve the next successful Feed format before claiming content")
    from src.feed_content_policy import resolve_content_mode
    resolve_content_mode(getattr(args, 'content_mode', None))
    directory = getattr(args, "prepared_queue", None)
    remote = getattr(args, "prepared_queue_r2", False) or os.environ.get("ARTFOLIO_FEED_QUEUE_ENABLED") == "true"
    if directory is not None and remote:
        raise ValueError("Select either a local or R2 prepared queue")
    if args.dry_run or (directory is None and not remote):
        return _run_fresh_feed(args, mode, authorization)
    if not isinstance(authorization, ProductionAuthorization):
        raise ValueError("Prepared content is not a production authorization")
    from src.feed_queue import PreparedFeedQueue
    if remote:
        from src.r2_feed_queue import R2PreparedFeedQueue
        from src.feed_queue_rights import revalidate_source_rights
        with tempfile.TemporaryDirectory(prefix="artfolio-feed-queue-") as workdir:
            return _consume_feed_queue(args, mode, authorization,
                                       R2PreparedFeedQueue(workdir), revalidate_source_rights)
    return _consume_feed_queue(args, mode, authorization, PreparedFeedQueue(directory))


def _consume_feed_queue(args, mode, authorization, queue, rights_revalidator=None):
    runner = run_single_post if mode is ProductionMode.SINGLE else run_carousel_post
    from src.feed_content_policy import is_automatic_editorial_content, resolve_content_mode
    content_mode = resolve_content_mode(getattr(args, 'content_mode', None))
    now = datetime.now(timezone.utc)
    claim = queue.claim(mode.value, protected_ids=history_tracker.get_posted_ids(),
                        owner=authorization.key, now=now, rights_revalidator=rights_revalidator,
                        **({'content_filter': is_automatic_editorial_content} if content_mode != 'legacy' else {}))
    if claim is None:
        logger.info("prepared_queue_empty mode=%s fallback=fresh_acquisition", mode.value)
        return _run_fresh_feed(args, mode, authorization)
    try:
        content = claim.content
        if datetime.now(timezone.utc) >= claim.expires_at:
            raise RuntimeError("Prepared package expired during revalidation")
        if mode is ProductionMode.CAROUSEL:
            metadata = dict(content.publication_metadata)
            preceding = _preceding_post_distance_minutes(now)
            metadata.pop("preceding_post_distance_minutes", None)
            metadata.pop("previous_post_spacing_bucket", None)
            if preceding is not None:
                metadata["preceding_post_distance_minutes"] = preceding
            metadata["publish_slot"] = _canonical_publish_slot(now)
            content = replace(content, publication_metadata=metadata)
        publication_id = runner(args, authorization, prepared_content=content)
        confirmed = any(pub["id"] == publication_id and pub["type"] == mode.value
                        and tuple(pub["artwork_ids"]) == content.publication_ids
                        for pub in history_tracker.get_recent_publications())
        if not confirmed:
            raise RuntimeError("Prepared package has no matching confirmed publication")
    except BaseException:
        try:
            queue.finish(claim.package_id, owner=authorization.key, successful=False,
                         **_unpublished_reason(claim.content.publication_ids))
        except Exception:
            logger.exception("prepared_queue_outcome_uncertain package_claim_retained=true")
        raise
    queue.finish(claim.package_id, owner=authorization.key, successful=True)
    return publication_id


@dataclass(frozen=True)
class ScheduledPublishOutcome:
    """Result of one scheduled 4x/day carousel publish invocation."""

    status: str
    package_id: str | None = None
    publication_id: str | None = None
    media_id: str | None = None
    archive_dir: Path | None = None
    approval_status: str | None = None
    preflight_errors: tuple[str, ...] = ()
    error: str | None = None


def _default_archive_root() -> Path:
    configured = os.environ.get("ARTFOLIO_ARCHIVE_DIR", "").strip()
    return Path(configured) if configured else Path(config.DATA_DIR) / "archive"


def _default_publish_status_path() -> Path:
    configured = os.environ.get("ARTFOLIO_PUBLISH_STATUS_PATH", "").strip()
    return Path(configured) if configured else Path(config.DATA_DIR) / "publish_status.json"


def _publish_carousel_with_idempotent_retry(
    content: PreparedFeedContent,
    *,
    authorization: ProductionAuthorization | None,
    max_retries: int = instagram_poster.MAX_TRANSIENT_RETRIES,
) -> tuple[str, str, str | None]:
    """Publish a preflight-approved carousel with idempotent checks and at most 2 transient retries."""
    raw_metadata = content.publication_metadata or {}
    reservation_metadata = (
        raw_metadata if "selection_model_version" in raw_metadata else None
    )
    publication_id = history_tracker.reserve_carousel(
        None if content.is_composite_cover else dict(content.artworks[0]),
        [dict(art) for art in (content.artworks if content.is_composite_cover else content.artworks[1:])],
        theme_id=content.theme_id,
        theme_family=content.theme_family,
        carousel_format=content.carousel_format,
        publication_metadata=reservation_metadata,
        authorization=authorization,
    )
    logger.info("reservation_complete mode=carousel count=%s", len(content.publication_ids))

    media_uploads: list[r2_media.TempMediaUpload] = []
    try:
        for path in content.media_paths:
            media_uploads.append(image_processor.upload_temp_media(path, publication_id))
    except Exception:
        _handle_pre_meta_staging_failure(content.publication_ids, publication_id, media_uploads)
        raise
    public_urls = [upload.public_url for upload in media_uploads]
    logger.info("upload_complete mode=carousel count=%s", len(public_urls))

    account_id = os.environ.get("INSTAGRAM_ACCOUNT_ID")
    access_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN")

    max_attempts = max(1, max_retries + 1)
    carousel_id: str | None = None
    # Museum tagging (off by default): the same caption and location on every attempt.
    tagging = museum_tagging.tagging_for_publication(content.caption, content.artworks)

    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            # Idempotent guard: allow retrying under our own PENDING reservation, but never
            # retry if any artwork transitioned to PUBLISHED/PUBLISHING/AMBIGUOUS or another lock.
            if history_tracker.has_conflicting_publication_state(
                content.publication_ids,
                expected_publication_id=publication_id,
            ):
                raise RuntimeError(
                    "Idempotent publish guard blocked retry: artwork already published, publishing, ambiguous, or locked by another publication"
                )
            instagram_poster._backoff(attempt - 1)

        publish_attempt_started = False
        boundary_skipped = False

        def before_publish(container_id: str, child_container_ids: tuple[str, ...]) -> None:
            nonlocal publish_attempt_started
            history_tracker.start_publication_attempt(
                content.publication_ids,
                container_id,
                child_container_ids,
                expected_publication_id=publication_id,
                **(
                    {"authorization": authorization}
                    if authorization is not None and authorization.is_scheduled_feed
                    else {}
                ),
            )
            publish_attempt_started = True

        try:
            carousel_id = instagram_poster.post_carousel_to_instagram_graph_api(
                media_urls=public_urls,
                caption=tagging.caption,
                account_id=account_id,
                access_token=access_token,
                before_publish=before_publish,
                alt_texts=content.slide_alt_texts(),
                **({"location_id": tagging.location_id} if tagging.location_id else {}),
            )
            if not publish_attempt_started:
                boundary_skipped = True
                history_tracker.mark_artworks_ambiguous(
                    content.publication_ids,
                    "publisher_skipped_durable_boundary",
                    expected_publication_id=publication_id,
                )
                raise RuntimeError("Instagram publisher skipped the durable publication boundary")
            logger.info("publish_complete mode=carousel media_id=%s attempt=%s", carousel_id, attempt)
            break
        except instagram_poster.InstagramTransientError as error:
            if publish_attempt_started:
                history_tracker.mark_artworks_ambiguous(
                    content.publication_ids,
                    f"transient_post_boundary_error:{type(error).__name__}",
                    expected_publication_id=publication_id,
                )
                raise
            already_exhausted = getattr(error, "retries_exhausted", False)
            if not already_exhausted and attempt < max_attempts:
                logger.warning(
                    "scheduled_carousel_transient_retry attempt=%s/%s error=%s",
                    attempt + 1,
                    max_attempts,
                    type(error).__name__,
                )
                continue
            history_tracker.mark_publication_not_published(
                content.publication_ids,
                f"transient_retries_exhausted:{type(error).__name__}",
                authoritative=True,
                expected_publication_id=publication_id,
            )
            _cleanup_authoritatively_expired_media(
                publication_id,
                reason="transient_retries_exhausted",
            )
            raise
        except instagram_poster.InstagramPrePublishBoundaryError:
            history_tracker.mark_publication_not_published(
                content.publication_ids,
                "pre_publish_boundary_failure",
                authoritative=True,
                expected_publication_id=publication_id,
            )
            _cleanup_authoritatively_expired_media(
                publication_id,
                reason="pre_publish_boundary_failure",
            )
            raise
        except instagram_poster.InstagramPublishAmbiguousError:
            logger.error("Instagram carousel publish result is ambiguous; preserving duplicate locks.")
            history_tracker.mark_artworks_ambiguous(
                content.publication_ids,
                expected_publication_id=publication_id,
            )
            raise
        except instagram_poster.InstagramAPIError as error:
            if publish_attempt_started:
                history_tracker.mark_publication_not_published(
                    content.publication_ids,
                    f"definitive_media_publish_rejection:{type(error).__name__}",
                    authoritative=True,
                    expected_publication_id=publication_id,
                )
                _cleanup_authoritatively_expired_media(
                    publication_id,
                    reason="definitive_media_publish_rejection",
                )
            else:
                _release_before_media_publish(content.publication_ids, publication_id, error, authorization)
            raise
        except Exception as error:
            if publish_attempt_started:
                history_tracker.mark_artworks_ambiguous(
                    content.publication_ids,
                    f"unexpected_post_boundary_error:{type(error).__name__}",
                    expected_publication_id=publication_id,
                )
            elif not boundary_skipped:
                _release_before_media_publish(content.publication_ids, publication_id, error, authorization)
            raise

    assert carousel_id is not None
    try:
        history_tracker.record_publish_response(
            content.publication_ids,
            carousel_id,
            expected_publication_id=publication_id,
        )
    except Exception:
        logger.exception(
            "Failed to record Instagram carousel media ID before final history confirmation; "
            "the durable parent-container lock remains."
        )
    permalink = _get_published_instagram_permalink(carousel_id, access_token)
    finalization_kwargs = {"permalink": permalink} if permalink is not None else {}
    history_tracker.confirm_carousel_publication(
        None if content.is_composite_cover else content.publication_ids[0],
        content.featured_ids,
        carousel_id,
        publication_id=publication_id,
        **finalization_kwargs,
    )
    logger.info("history_confirmed mode=carousel count=%s", len(content.publication_ids))
    return publication_id, carousel_id, permalink


def run_scheduled_carousel_publish(
    *,
    queue,
    authorization: ProductionAuthorization | None,
    archive_root: Path | None = None,
    status_path: Path | None = None,
    rights_revalidator=None,
    now: datetime | None = None,
) -> ScheduledPublishOutcome:
    """Execute one 4x/day scheduled carousel publish: claim -> preflight -> retry-bounded publish -> archive."""
    from src.feed_queue import NOT_PUBLISHED_REASON

    timestamp = now or datetime.now(timezone.utc)
    resolved_archive_root = Path(archive_root) if archive_root is not None else _default_archive_root()
    resolved_status_path = Path(status_path) if status_path is not None else _default_publish_status_path()
    owner = authorization.key if authorization is not None else "scheduled"

    protected_ids = history_tracker.get_posted_ids()
    claim = queue.claim_approved_or_fallback(
        protected_ids=protected_ids,
        owner=owner,
        now=timestamp,
        rights_revalidator=rights_revalidator,
    )
    if claim is None:
        logger.info("scheduled_carousel_queue_empty approved=0 safe_fallback=0 action=wait")
        record_carousel_publish_status(
            resolved_status_path,
            status=PUBLISH_STATUS_WAITING,
            now=timestamp,
        )
        return ScheduledPublishOutcome(status=PUBLISH_STATUS_WAITING)

    content = claim.content
    if timestamp >= claim.expires_at:
        queue.finish(claim.package_id, owner=owner, successful=False, reason="expired")
        record_carousel_publish_status(
            resolved_status_path,
            status=PUBLISH_STATUS_ERROR,
            package_id=claim.package_id,
            approval_status=claim.approval_status,
            error="package_expired",
            now=timestamp,
        )
        return ScheduledPublishOutcome(
            status=PUBLISH_STATUS_ERROR,
            package_id=claim.package_id,
            approval_status=claim.approval_status,
            error="package_expired",
        )

    if content.is_composite_cover:
        preflight = run_carousel_preflight(
            slide_paths=[Path(p) for p in content.media_paths],
            caption=content.caption,
            artworks=content.artworks,
            published_ids=protected_ids,
            info_slide_count=len(content.info_slides),
        )
    else:
        preflight = run_carousel_preflight(
            slide_paths=[Path(p) for p in content.media_paths],
            caption=content.caption,
            artworks=content.artworks[1:],
            published_ids=protected_ids,
            cover_artwork=content.artworks[0],
            info_slide_count=len(content.info_slides),
        )
    if not preflight.passed:
        logger.error(
            "scheduled_carousel_preflight_failed package_id=%s errors=%s",
            claim.package_id,
            ";".join(preflight.errors),
        )
        queue.finish(claim.package_id, owner=owner, successful=False, reason=NOT_PUBLISHED_REASON)
        record_carousel_publish_status(
            resolved_status_path,
            status=PUBLISH_STATUS_ERROR,
            package_id=claim.package_id,
            approval_status=claim.approval_status,
            error=f"preflight_failed:{';'.join(preflight.errors)}",
            now=timestamp,
        )
        return ScheduledPublishOutcome(
            status=PUBLISH_STATUS_ERROR,
            package_id=claim.package_id,
            approval_status=claim.approval_status,
            preflight_errors=preflight.errors,
            error="preflight_failed",
        )

    metadata = dict(content.publication_metadata)
    preceding = _preceding_post_distance_minutes(timestamp)
    metadata.pop("preceding_post_distance_minutes", None)
    metadata.pop("previous_post_spacing_bucket", None)
    if preceding is not None:
        metadata["preceding_post_distance_minutes"] = preceding
    metadata["publish_slot"] = _canonical_publish_slot(timestamp)
    enriched_content = replace(content, publication_metadata=metadata)

    try:
        publication_id, media_id, permalink = _publish_carousel_with_idempotent_retry(
            enriched_content,
            authorization=authorization,
        )
        confirmed = any(
            pub["id"] == publication_id
            and pub["type"] == "carousel"
            and tuple(pub["artwork_ids"]) == enriched_content.publication_ids
            for pub in history_tracker.get_recent_publications()
        )
        if not confirmed:
            raise RuntimeError("Scheduled carousel publication has no matching confirmed record")
    except Exception as error:
        logger.exception(
            "scheduled_carousel_publish_failed package_id=%s error=%s",
            claim.package_id,
            type(error).__name__,
        )
        try:
            queue.finish(claim.package_id, owner=owner, successful=False,
                         **_unpublished_reason(enriched_content.publication_ids))
        except Exception:
            logger.exception("prepared_queue_outcome_uncertain package_claim_retained=true")
        record_carousel_publish_status(
            resolved_status_path,
            status=PUBLISH_STATUS_ERROR,
            package_id=claim.package_id,
            approval_status=claim.approval_status,
            error=f"{type(error).__name__}: {error}",
            now=timestamp,
        )
        return ScheduledPublishOutcome(
            status=PUBLISH_STATUS_ERROR,
            package_id=claim.package_id,
            approval_status=claim.approval_status,
            error=f"{type(error).__name__}: {error}",
        )

    # Finalize queue claim immediately after confirmed publication so an archive
    # I/O error can never leave an already-published package stuck as CLAIMED. The post is live
    # and confirmed by now: if this write fails, the autopilot settles the claim from history.
    try:
        queue.finish(claim.package_id, owner=owner, successful=True)
    except Exception:
        logger.exception("prepared_queue_finish_failed publication_confirmed=true package_id=%s", claim.package_id)

    # Source comment (off by default, src/first_comment.py): after the claim is final, never fatal.
    first_comment_record = first_comment.post_first_comment(
        media_id,
        enriched_content.artworks,
        composite_cover=enriched_content.is_composite_cover,
        access_token=os.environ.get("INSTAGRAM_ACCESS_TOKEN"),
    )

    archive_metadata = {
        "first_comment": first_comment_record,
        "package_id": claim.package_id,
        "publication_id": publication_id,
        "instagram_media_id": media_id,
        "permalink": permalink,
        "caption": enriched_content.caption,
        "theme_id": enriched_content.theme_id,
        "approval_status": claim.approval_status,
        "status": PUBLISH_STATUS_PUBLISHED,
        "cover_mode": "composite" if enriched_content.is_composite_cover else "single_artwork",
        "cover_artwork": None if enriched_content.is_composite_cover else dict(enriched_content.artworks[0]),
        "artworks": (
            [dict(art) for art in enriched_content.artworks]
            if enriched_content.is_composite_cover
            else [dict(art) for art in enriched_content.artworks[1:]]
        ),
    }
    archive_dir: Path | None = None
    archive_error_msg: str | None = None
    try:
        archive_dir = archive_published_carousel(
            package_id=claim.package_id,
            published_at=timestamp,
            slide_paths=[Path(p) for p in enriched_content.media_paths],
            metadata=archive_metadata,
            archive_root=resolved_archive_root,
        )
    except Exception as archive_error:
        archive_error_msg = f"archive_failed:{type(archive_error).__name__}: {archive_error}"
        logger.exception(
            "scheduled_carousel_archive_failed package_id=%s publication_id=%s media_id=%s error=%s",
            claim.package_id,
            publication_id,
            media_id,
            type(archive_error).__name__,
        )

    record_carousel_publish_status(
        resolved_status_path,
        status=PUBLISH_STATUS_PUBLISHED,
        package_id=claim.package_id,
        publication_id=publication_id,
        media_id=media_id,
        archive_dir=archive_dir,
        approval_status=claim.approval_status,
        error=archive_error_msg,
        now=timestamp,
    )
    return ScheduledPublishOutcome(
        status=PUBLISH_STATUS_PUBLISHED,
        package_id=claim.package_id,
        publication_id=publication_id,
        media_id=media_id,
        archive_dir=archive_dir,
        approval_status=claim.approval_status,
        error=archive_error_msg,
    )


# Waits before another try to record an attempt's outcome (R2 timeouts pass within seconds).
OUTCOME_RETRY_SECONDS = (5, 20)


def _record_schedule_outcome(authorization, *, interrupted: str | None) -> bool:
    """Close this run's attempt; an unrecorded outcome keeps the Feed locked until an operator acts.

    Each try reads the state again, so a write that landed although its answer was lost shows up
    as already recorded. Nothing here can publish.
    """
    for attempt in range(len(OUTCOME_RETRY_SECONDS) + 1):
        if attempt:
            time.sleep(OUTCOME_RETRY_SECONDS[attempt - 1])
        try:
            feed_schedule.FeedScheduleManager().record_outcome(authorization, interrupted=interrupted)
            return True
        except feed_schedule.FeedScheduleError as error:
            if attempt and str(error) == "SCHEDULE_OUTCOME_ALREADY_RECORDED":
                return True
            logger.exception("schedule_outcome_refused attempt_lock_retained")
            return False  # a rule refused it: trying again changes nothing
        except Exception:
            logger.exception("schedule_outcome_persistence_failed try=%s", attempt + 1)
    logger.error("schedule_outcome_persistence_failed attempt_lock_retained")
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Instagram Art Museum Automation Bot")
    parser.add_argument('--content-mode', choices=('automatic', 'legacy'),
                        help='Default: automatic editorial generation; legacy skips editorial rendering')
    parser.add_argument("--dry-run", action="store_true", help="Run bot locally without posting to Instagram")
    parser.add_argument("--prepared-queue", type=Path, help="Optional local prepared Feed queue; all publication gates still apply")
    parser.add_argument("--prepared-queue-r2", action="store_true", help="Consume the private R2 prepared queue with fresh rights checks")
    parser.add_argument(
        "--mode",
        choices=[mode.value for mode in ProductionMode],
        default=ProductionMode.CAROUSEL.value,
        help="Publish a carousel, one artwork, or alternate formats from successful Feed history",
    )
    parser.add_argument(
        "--publish-scheduled",
        action="store_true",
        help="Run the 4x/day scheduled carousel publisher (approved -> safe_fallback, preflight, max-2 retry, archive)",
    )
    parser.add_argument(
        "--validate-production-config",
        action="store_true",
        help="Validate required production environment variables and exit",
    )
    parser.add_argument(
        "--preflight-feed", "--preflight-carousel", dest="preflight_carousel",
        action="store_true",
        help="Read-only production Feed readiness check and exit",
    )
    parser.add_argument(
        "--reconcile-publications",
        action="store_true",
        help="Reconcile existing publication lifecycle state without creating or publishing media",
    )
    parser.add_argument(
        "--preview-publication-reconciliation",
        action="store_true",
        help="List unresolved live units from durable state without Meta or R2 writes",
    )
    parser.add_argument(
        "--recover-publication-id",
        help="Explicit unresolved publication ID to recover after Graph identity verification",
    )
    parser.add_argument(
        "--recover-media-id",
        help="Explicit Instagram media ID that must match the Graph identity response",
    )
    args = parser.parse_args(argv)

    existing_artifacts: set[Path] | None = None
    authorization: ProductionAuthorization | None = None
    admitted_schedule = False
    schedule_interrupted: str | None = None
    result = 1
    try:
        if args.validate_production_config:
            optional_status = validate_production_configuration()
            logger.info(
                "validation_complete config_only=true optional_integrations=%s",
                ",".join(
                    f"{name}:{status}"
                    for name, status in sorted(optional_status.items())
                ),
            )
            return 0

        if args.preflight_carousel:
            optional_status = validate_carousel_production_preflight()
            logger.info(
                "preflight_complete mode=feed optional_integrations=%s",
                ",".join(
                    f"{name}:{status}"
                    for name, status in sorted(optional_status.items())
                ),
            )
            return 0

        if args.preview_publication_reconciliation:
            from src import publication_state
            store = publication_state.PublicationStateStore()
            state, _ = store.load_safety()
            store.load_receipts()
            feed = sum(
                item.get("status") in {"PUBLISHING", "AMBIGUOUS"}
                for item in state.active_publication_state.posted_artworks
            )
            reel = sum(
                item.get("status") in {"PUBLISHING", "AMBIGUOUS"}
                for item in state.active_publication_state.reel_reservations
            )
            logger.info(
                "reconciliation_preview feed_locked_artworks=%s reel_locked_units=%s pending_receipts=%s",
                feed, reel, len(state.active_publication_state.receipt_sync_pending),
            )
            return 0

        recovery_requested = (
            args.recover_publication_id is not None
            or args.recover_media_id is not None
        )
        if recovery_requested:
            if args.dry_run or args.reconcile_publications:
                raise ValueError(
                    "operator media-ID recovery cannot be combined with --dry-run or --reconcile-publications"
                )
            if not args.recover_publication_id or not args.recover_media_id:
                raise ValueError(
                    "operator media-ID recovery requires both --recover-publication-id and --recover-media-id"
                )
            validate_reconciliation_configuration()
            result = publication_reconciliation.recover_publication_media_id(
                publication_id=args.recover_publication_id,
                media_id=args.recover_media_id,
                access_token=os.environ.get("INSTAGRAM_ACCESS_TOKEN", ""),
            )
            logger.info(
                "operator_media_id_recovery_complete publication_id=%s result=%s evidence=%s",
                result.publication_id,
                result.outcome.value,
                result.evidence,
            )
            return 0

        if args.reconcile_publications:
            if args.dry_run:
                raise ValueError("--reconcile-publications cannot be combined with --dry-run")
            validate_reconciliation_configuration()
            summary = publication_reconciliation.reconcile_publications(
                access_token=os.environ.get("INSTAGRAM_ACCESS_TOKEN", ""),
                limit=publication_reconciliation.MANUAL_RECONCILIATION_LIMIT,
                max_age=None,
            )
            logger.info(
                "reconciliation_complete manual=true inspected=%s published=%s "
                "not_published=%s ambiguous=%s errors=%s cleanup_inspected=%s "
                "cleanup_deleted=%s cleanup_failures=%s",
                summary.inspected,
                summary.confirmed_published,
                summary.confirmed_not_published,
                summary.still_ambiguous,
                summary.errors,
                getattr(summary, "cleanup_inspected", 0),
                getattr(summary, "cleanup_deleted", 0),
                getattr(summary, "cleanup_failures", 0),
            )
            return 1 if (
                summary.errors or getattr(summary, "cleanup_failures", 0)
            ) else 0

        if args.publish_scheduled:
            if args.dry_run:
                raise ValueError("--publish-scheduled cannot be combined with --dry-run")
            mode = ProductionMode.CAROUSEL
        else:
            mode = _resolve_production_mode(args)
        if not args.dry_run:
            logger.info("production_start mode=%s", mode.value)
            optional_status = validate_carousel_production_preflight()
            authorization = load_workflow_authorization()
            if isinstance(authorization, ProductionAuthorization) and authorization.is_scheduled_feed:
                permit_id = feed_schedule.FeedScheduleManager().admit(authorization)
                if permit_id is None:
                    logger.info("production_skipped reason=continuous_feed_cooldown schedule_enabled=true")
                    return 0
                admitted_schedule = True
            logger.info(
                "validation_complete config_only=false optional_integrations=%s",
                ",".join(
                    f"{name}:{status}"
                    for name, status in sorted(optional_status.items())
                ),
            )
            existing_artifacts = _snapshot_generated_artifacts()

        if args.dry_run:
            logger.info("[DRY-RUN MODE] Skipping publication reconciliation.")
        else:
            summary = publication_reconciliation.reconcile_publications(
                access_token=os.environ.get("INSTAGRAM_ACCESS_TOKEN", ""),
            )
            logger.info(
                "reconciliation_complete manual=false inspected=%s published=%s "
                "not_published=%s ambiguous=%s errors=%s cleanup_inspected=%s "
                "cleanup_deleted=%s cleanup_failures=%s",
                summary.inspected,
                summary.confirmed_published,
                summary.confirmed_not_published,
                summary.still_ambiguous,
                summary.errors,
                getattr(summary, "cleanup_inspected", 0),
                getattr(summary, "cleanup_deleted", 0),
                getattr(summary, "cleanup_failures", 0),
            )
            if summary.errors or getattr(summary, "cleanup_failures", 0):
                raise RuntimeError(
                    "STOP_AUTOMATED_PRODUCTION: reconciliation or cleanup incomplete"
                )

        if args.publish_scheduled:
            from src.feed_queue import PreparedFeedQueue
            from src.feed_queue_rights import revalidate_source_rights
            from src.r2_feed_queue import R2PreparedFeedQueue

            if args.prepared_queue is not None:
                outcome = run_scheduled_carousel_publish(
                    queue=PreparedFeedQueue(args.prepared_queue),
                    authorization=authorization,
                )
            else:
                with tempfile.TemporaryDirectory(prefix="artfolio-feed-queue-") as workdir:
                    outcome = run_scheduled_carousel_publish(
                        queue=R2PreparedFeedQueue(workdir),
                        authorization=authorization,
                        rights_revalidator=revalidate_source_rights,
                    )
            if outcome.status == PUBLISH_STATUS_ERROR:
                logger.error(
                    "scheduled_carousel_publish_error package_id=%s error=%s",
                    outcome.package_id,
                    outcome.error,
                )
                result = 1
            else:
                logger.info(
                    "production_success mode=carousel status=%s package_id=%s",
                    outcome.status,
                    outcome.package_id,
                )
                result = 0
        else:
            # Resolve auto again after reconciliation so an older confirmed outcome
            # cannot leave format selection based on a stale publication projection.
            if not args.dry_run and args.mode == ProductionMode.AUTO.value:
                mode = _resolve_production_mode(args)
            logger.info("production_format_selected mode=%s", mode.value)
            run_feed_with_queue(args, mode, authorization)

            if not args.dry_run:
                logger.info("production_success mode=%s", mode.value)
            result = 0
    except (KeyboardInterrupt, SystemExit) as error:
        schedule_interrupted = "CANCELLED"
        logger.error("production_interrupted error=%s", type(error).__name__)
        result = 1
    except Exception as error:
        logger.exception("production_failure error=%s", type(error).__name__)
        result = 1
    finally:
        if admitted_schedule:
            if not _record_schedule_outcome(authorization, interrupted=schedule_interrupted):
                result = 1
        if existing_artifacts is not None:
            _cleanup_new_generated_artifacts(existing_artifacts)

    return result

if __name__ == "__main__":
    sys.exit(main())
