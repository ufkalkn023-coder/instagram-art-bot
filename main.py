import argparse
import os
import sys
import logging
import tempfile
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence
from urllib.parse import urlsplit

import config
from src import (
    history_tracker,
    image_processor,
    instagram_poster,
    publication_reconciliation,
    r2_media,
)
from src.carousel_archive import archive_published_carousel
from src.carousel_preflight import run_carousel_preflight
from src.feed_operations import (
    PUBLISH_STATUS_ERROR,
    PUBLISH_STATUS_PUBLISHED,
    PUBLISH_STATUS_WAITING,
    record_carousel_publish_status,
)
from src.production_authorization import ProductionAuthorization, load_workflow_authorization
from src import feed_schedule, first_comment, museum_tagging
from src.feed_content import PreparedFeedContent
from src.production_config import (
    validate_carousel_production_preflight,
    validate_production_configuration,
    validate_reconciliation_configuration,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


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


def _release_after_rejection(artwork_ids: Sequence[str], publication_id: str, error: Exception) -> None:
    """Close a reservation whose ``media_publish`` call Meta definitively refused."""
    history_tracker.mark_publication_not_published(
        artwork_ids,
        f"definitive_media_publish_rejection:{type(error).__name__}",
        authoritative=True,
        expected_publication_id=publication_id,
    )
    _cleanup_authoritatively_expired_media(publication_id, reason="definitive_media_publish_rejection")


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
                refused = instagram_poster.is_publish_limit_refusal(error)
                logger.error("media_publish_rate_limited status=%s code=%s subcode=%s proven_not_published=%s",
                             error.status_code, error.error_code, error.error_subcode, refused)
                if refused:
                    _release_after_rejection(content.publication_ids, publication_id, error)
                else:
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
                _release_after_rejection(content.publication_ids, publication_id, error)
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
    # The rights check inside the claim can take minutes, so expiry needs the time after it.
    if (now or datetime.now(timezone.utc)) >= claim.expires_at:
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
    parser.add_argument("--prepared-queue", type=Path,
                        help="Local prepared Feed queue for --publish-scheduled (default: the private R2 queue); "
                             "all publication gates still apply")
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
    recovery_requested = (
        args.recover_publication_id is not None
        or args.recover_media_id is not None
    )
    if not (args.publish_scheduled or args.validate_production_config or args.preflight_carousel
            or args.reconcile_publications or args.preview_publication_reconciliation or recovery_requested):
        parser.error("choose an action; --publish-scheduled publishes the next approved carousel")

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

        if recovery_requested:
            if args.reconcile_publications:
                raise ValueError(
                    "operator media-ID recovery cannot be combined with --reconcile-publications"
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

        logger.info("production_start mode=carousel")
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
