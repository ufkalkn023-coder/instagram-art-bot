"""Durable history loading, conditional uploads, and production authorization checks."""

import copy
import json
import os
from datetime import datetime
import boto3
from botocore.exceptions import BotoCoreError, ClientError
from typing import Any, Callable, Dict, Iterable, Sequence, Tuple
from src.models import (
    normalize_artwork_id,
)
from src import r2_media, publication_state
from src.production_authorization import ProductionAuthorization, ProductionAuthorizationError
from src.history.common import (
    ConcurrentWriteError,
    CorruptedHistoryError,
    HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
    HISTORY_OBJECT_KEY,
    R2_CLIENT_CONFIG,
    STAGING_MEDIA_CLEANUP_QUEUE_KEY,
    _MutationResult,
    _publication_key,
    logger,
)
from src.history.validation import (
    _validated_staging_media_cleanup_queue,
)


def _validated_etag(value: Any) -> str:
    """Return an opaque, strong S3 ETag without changing its quoted form."""
    if not isinstance(value, str) or len(value) < 3:
        raise RuntimeError("R2 history response is missing a valid ETag")
    if not (value.startswith('"') and value.endswith('"')):
        raise RuntimeError("R2 history response returned a malformed ETag")
    if any(character in value for character in ("\r", "\n")):
        raise RuntimeError("R2 history response returned a malformed ETag")
    return value


def _is_precondition_failed(error: ClientError) -> bool:
    response = error.response
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in {"PreconditionFailed", "412"} or status == 412


def _is_missing_object(error: ClientError) -> bool:
    response = error.response
    code = str(response.get("Error", {}).get("Code", ""))
    return code == "NoSuchKey"

def _get_s3_client():
    account_id = os.environ.get("CLOUDFLARE_R2_ACCOUNT_ID", "").strip()
    access_key = os.environ.get("CLOUDFLARE_R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("CLOUDFLARE_R2_SECRET_ACCESS_KEY", "").strip()
    
    if not all([account_id, access_key, secret_key]):
        raise ValueError("Missing CLOUDFLARE_R2 credentials in environment!")
        
    endpoint_url = f"https://{account_id}.r2.cloudflarestorage.com"
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=R2_CLIENT_CONFIG,
    )

def _get_bucket_name() -> str:
    bucket = os.environ.get("CLOUDFLARE_R2_BUCKET_NAME", "").strip()
    if not bucket:
        raise ValueError("Missing CLOUDFLARE_R2_BUCKET_NAME")
    return bucket

def load_history_with_etag() -> Tuple[Dict[str, Any], str | None]:
    """Load strict v2 state, or empty local history without R2 credentials."""
    if any(os.environ.get(name, "").strip() for name in publication_state.STATE_VARIABLES[1:]):
        state, etag = publication_state.PublicationStateStore().load_safety()
        return publication_state.history_view(state), etag
    if any(os.environ.get(name, "").strip() for name in (
        "CLOUDFLARE_R2_ACCOUNT_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID",
        "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "CLOUDFLARE_R2_BUCKET_NAME",
    )):
        raise publication_state.StateValidationError(
            "Durable-state configuration is required; legacy history is migration input only"
        )
    return {"posted_artworks": []}, None


def load_legacy_history_for_migration() -> Tuple[Dict[str, Any], str]:
    """Read the old object explicitly for offline migration; never a live fallback."""
    if any(not os.environ.get(name, "").strip() for name in (
        "CLOUDFLARE_R2_ACCOUNT_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID",
        "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "CLOUDFLARE_R2_BUCKET_NAME",
    )):
        raise publication_state.StateValidationError("Legacy migration read needs explicit R2 configuration")
    try:
        bucket = _get_bucket_name()
        s3 = _get_s3_client()
        logger.info(f"Downloading {HISTORY_OBJECT_KEY} from R2...")
        
        response = s3.get_object(Bucket=bucket, Key=HISTORY_OBJECT_KEY)
        content = response['Body'].read().decode('utf-8')
        # Preserve the exact quoted value returned by S3/R2. ETags are opaque
        # validators, not content MD5 values.
        etag = _validated_etag(response.get("ETag"))
        
        try:
            data = json.loads(content)
            return data, etag
        except json.JSONDecodeError as e:
            logger.error(f"Malformed history JSON in R2: {e}")
            raise CorruptedHistoryError("Corrupted history.json in R2") from e
            
    except ValueError as e:
        raise publication_state.StateValidationError("Legacy migration R2 configuration is invalid") from e
    except ClientError as e:
        if _is_missing_object(e):
            diagnostic = r2_media.r2_failure_context(
                "GetObject", bucket, HISTORY_OBJECT_KEY, e
            )
            logger.error("Legacy R2 migration source is missing %s", diagnostic)
            raise RuntimeError(
                f"Legacy R2 {HISTORY_OBJECT_KEY} is missing; migration cannot assume empty history. {diagnostic}"
            ) from None
        diagnostic = r2_media.r2_failure_context(
            "GetObject", bucket, HISTORY_OBJECT_KEY, e
        )
        logger.error("%s", diagnostic)
        raise RuntimeError(diagnostic) from None
    except BotoCoreError as e:
        diagnostic = r2_media.r2_failure_context(
            "GetObject", bucket, HISTORY_OBJECT_KEY, e
        )
        logger.error("%s", diagnostic)
        raise RuntimeError(diagnostic) from None
    except CorruptedHistoryError:
        raise
    except Exception as e:
        logger.error("Unexpected error reading history file error=%s. Failing closed.", type(e).__name__)
        raise

def _upload_history(history: Dict[str, Any], etag: str | None = None):
    """Write history with create-if-absent or exact-ETag CAS semantics."""
    if "_safety_state" in history:
        if etag is None:
            raise publication_state.StateValidationError(
                "Normal production may not create missing safety state"
            )
        try:
            publication_state.PublicationStateStore().update_safety(
                publication_state.state_from_history(history), etag
            )
        except publication_state.StateConflictError as error:
            raise ConcurrentWriteError("Conditional publication safety state write failed") from error
        return
    if any(os.environ.get(name, "").strip() for name in publication_state.STATE_VARIABLES[1:]):
        raise publication_state.StateValidationError("Versioned safety state is missing")
    raise publication_state.StateValidationError(
        "Legacy history writes are disabled; use a validated v2 safety state"
    )


def _enqueue_staging_media_cleanup(
    history: Dict[str, Any],
    publication_id: str,
    records: Sequence[Dict[str, Any]],
    *,
    eligible_at: str,
    reason: str,
) -> bool:
    """Durably queue only an explicit, application-owned publication ID."""
    if (
        not r2_media.is_valid_publication_id(publication_id)
        or not records
        or any(record.get("publication_id") != publication_id for record in records)
    ):
        logger.warning(
            "staging_media_cleanup_not_queued publication_id=%s "
            "reason=legacy_or_malformed_ownership",
            publication_id,
        )
        return False
    queue = _validated_staging_media_cleanup_queue(history)
    if any(entry["publication_id"] == publication_id for entry in queue):
        return False
    history.setdefault(STAGING_MEDIA_CLEANUP_QUEUE_KEY, []).append(
        {
            "publication_id": publication_id,
            "eligible_at": eligible_at,
            "reason": reason,
        }
    )
    return True


def _publication_records(
    history: Dict[str, Any], artwork_ids: Iterable[str]
) -> tuple[str, list[Dict[str, Any]]]:
    canonical_ids = {normalize_artwork_id(artwork_id) for artwork_id in artwork_ids}
    if not canonical_ids:
        raise ValueError("Publication lifecycle update requires at least one artwork ID")

    matching = [
        item
        for item in history.get("posted_artworks", [])
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and normalize_artwork_id(item["id"]) in canonical_ids
    ]
    found_ids = {normalize_artwork_id(item["id"]) for item in matching}
    missing = canonical_ids.difference(found_ids)
    if missing:
        raise RuntimeError("Missing publication reservation(s): " + ", ".join(sorted(missing)))

    keys = {_publication_key(item) for item in matching}
    if len(keys) != 1:
        raise RuntimeError("Artwork IDs do not identify exactly one publication unit")
    publication_key = next(iter(keys))
    grouped = [
        item
        for item in history.get("posted_artworks", [])
        if isinstance(item, dict) and _publication_key(item) == publication_key
    ]
    grouped_ids = {
        normalize_artwork_id(item["id"])
        for item in grouped
        if isinstance(item.get("id"), str)
    }
    if grouped_ids != canonical_ids:
        raise RuntimeError(
            "Publication lifecycle update must include the whole publication unit"
        )
    return publication_key, grouped


def _restore_history_snapshot_in_place(
    history: Dict[str, Any], snapshot: Dict[str, Any]
) -> None:
    """Restore values and any externally-held artwork record references."""
    current_records = history.get("posted_artworks")
    snapshot_records = snapshot.get("posted_artworks")
    if isinstance(current_records, list) and isinstance(snapshot_records, list):
        for current, original in zip(current_records, snapshot_records):
            if isinstance(current, dict) and isinstance(original, dict):
                current.clear()
                current.update(copy.deepcopy(original))
    history.clear()
    history.update(copy.deepcopy(snapshot))


def _conditional_publication_update(
    artwork_ids: Iterable[str],
    mutation: Callable[[str, list[Dict[str, Any]]], tuple[_MutationResult, bool]],
    *,
    history_mutation: Callable[
        [Dict[str, Any], str, list[Dict[str, Any]]], None
    ]
    | None = None,
    expected_publication_id: str | None = None,
    before_mutation: Callable[[Dict[str, Any], str, list[Dict[str, Any]]], None] | None = None,
) -> _MutationResult:
    """Reload and re-evaluate bounded lifecycle writes after an ETag conflict."""
    canonical_ids = tuple(normalize_artwork_id(value) for value in artwork_ids)
    for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
        history, etag = load_history_with_etag()
        original_history = copy.deepcopy(history)
        publication_id, records = _publication_records(history, canonical_ids)
        if "_safety_state" in history and not expected_publication_id:
            raise publication_state.StateValidationError(
                "Live publication mutation requires its reservation ID"
            )
        if expected_publication_id is not None and publication_id != expected_publication_id:
            raise RuntimeError("Publication reservation was replaced")
        try:
            if before_mutation is not None:
                before_mutation(history, publication_id, records)
            result, changed = mutation(publication_id, records)
            if changed and history_mutation is not None:
                history_mutation(history, publication_id, records)
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        if not changed:
            return result
        try:
            _upload_history(history, etag)
        except ConcurrentWriteError:
            _restore_history_snapshot_in_place(history, original_history)
            if attempt == HISTORY_CONDITIONAL_WRITE_ATTEMPTS:
                raise
            logger.warning(
                "publication_history_conflict publication_id=%s retry=%s/%s",
                publication_id,
                attempt + 1,
                HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
            )
            continue
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        return result
    raise AssertionError("unreachable")


def _require_production_authorization(
    history: Dict[str, Any],
    authorization: ProductionAuthorization | None,
    now: datetime,
) -> None:
    """Check current state and authorization on the exact reservation snapshot."""
    if "_safety_state" not in history:
        if authorization is not None:
            raise ProductionAuthorizationError("PRODUCTION_AUTHORIZATION_INVALID")
        return
    if authorization is None:
        raise ProductionAuthorizationError("PRODUCTION_AUTHORIZATION_INVALID")
    authorization.require_fresh(now)
    from src.production_config import require_clear_publication_state
    safety = publication_state.validate_safety_state(history["_safety_state"])
    if any(item["key"] == authorization.key or item["run_id"] == authorization.run_id
           for item in history["consumed_authorizations"]):
        raise ProductionAuthorizationError("PRODUCTION_AUTHORIZATION_ALREADY_CONSUMED")
    receipts, _ = publication_state.PublicationStateStore().load_receipts()
    if authorization.is_scheduled_feed:
        from src.feed_schedule import require_owner, require_cooldown
        require_owner(safety, authorization, status="ADMITTED", now=now)
        require_cooldown(safety, receipts, now)
    require_clear_publication_state(
        safety, receipts,
        owned_feed_ids=r2_media.list_owned_publication_ids(),
        owned_reel_ids=r2_media.list_owned_publication_ids(reel=True),
        now=now,
    )
