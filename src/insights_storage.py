"""Separate, ETag-protected R2 storage for Instagram Insights snapshots."""

import json
import logging
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import boto3
from botocore.exceptions import ClientError
from src.insights_snapshot import (
    SNAPSHOT_COMPLETION_STATUSES,
    inferred_snapshot_status,
    learning_snapshot_components,
)

logger = logging.getLogger(__name__)

HISTORY_OBJECT_KEY = "posted_history.json"
ASSOCIATION_OBJECT_KEY = "insights/media-associations.json"
# Account-level follower activity (src/follower_activity.py); outside the snapshot partitions.
FOLLOWER_ACTIVITY_OBJECT_KEY = "insights/account/online-followers.json"
SNAPSHOT_SCHEMA_VERSION = 1
ASSOCIATION_SCHEMA_VERSION = 1
SNAPSHOT_SLOTS = {1, 6, 24, 72, 168}
# A Reel read from the account itself, with no local record: its artwork is unknown.
ACCOUNT_MATCH_METHOD = "account_media"
MATCH_METHODS = {"caption_exact", "caption_normalized", "title_artist_timestamp", "manual", "bot_publication",
                 ACCOUNT_MATCH_METHOD}
SNAPSHOT_PARTITION_PATTERN = re.compile(r"^insights/\d{4}-\d{2}\.json$")


class InsightsStorageError(Exception):
    """Analytics storage could not be safely read or written."""


class InsightsConcurrencyError(InsightsStorageError):
    """An R2 conditional write lost a concurrent update."""


@dataclass(frozen=True)
class SnapshotLoadDiagnostics:
    partitions_loaded: int = 0
    valid_snapshots: int = 0
    invalid_snapshots: int = 0


def parse_aware_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        timestamp = value
    elif isinstance(value, str) and value:
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return None
    return timestamp.astimezone(timezone.utc)


def utc_timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def partition_key(posted_at: Any) -> str:
    """Keep every publication's slots in the UTC month in which it was posted."""
    timestamp = parse_aware_timestamp(posted_at)
    if timestamp is None:
        raise InsightsStorageError("Publication posted_at must be an aware timestamp")
    return f"insights/{timestamp:%Y-%m}.json"


def _get_r2_client():
    account_id = os.environ.get("CLOUDFLARE_R2_ACCOUNT_ID", "").strip()
    access_key = os.environ.get("CLOUDFLARE_R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("CLOUDFLARE_R2_SECRET_ACCESS_KEY", "").strip()
    if not all((account_id, access_key, secret_key)):
        raise InsightsStorageError("Missing CLOUDFLARE_R2 credentials")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )


def _get_bucket_name() -> str:
    bucket = os.environ.get("CLOUDFLARE_R2_BUCKET_NAME", "").strip()
    if not bucket:
        raise InsightsStorageError("Missing CLOUDFLARE_R2_BUCKET_NAME")
    return bucket


def _is_valid_snapshot(snapshot: Any) -> bool:
    if not isinstance(snapshot, dict):
        return False
    if (
        not isinstance(snapshot.get("publication_id"), str)
        or not snapshot["publication_id"].strip()
    ):
        return False
    if not isinstance(snapshot.get("media_id"), str) or not snapshot["media_id"].strip():
        return False
    target = snapshot.get("target_age_hours")
    if isinstance(target, bool) or target not in SNAPSHOT_SLOTS:
        return False
    if parse_aware_timestamp(snapshot.get("captured_at")) is None:
        return False
    actual_age = snapshot.get("age_seconds", snapshot.get("actual_age_hours"))
    if (
        isinstance(actual_age, bool)
        or not isinstance(actual_age, (int, float))
        or not math.isfinite(actual_age)
        or actual_age < 0
    ):
        return False
    metrics = snapshot.get("metrics")
    completion_status = snapshot.get("completion_status")
    if completion_status is not None and completion_status not in SNAPSHOT_COMPLETION_STATUSES:
        return False
    if not isinstance(metrics, dict):
        return False
    if not metrics and completion_status != "permanently_unavailable":
        return False
    if any(
        not isinstance(key, str)
        or not key.strip()
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        for key, value in metrics.items()
    ):
        return False
    learning_usable = learning_snapshot_components(metrics) is not None
    if completion_status == "learning_complete" and not learning_usable:
        return False
    if completion_status in {"partial", "permanently_unavailable"} and learning_usable:
        return False
    if completion_status == "permanently_unavailable" and not snapshot.get(
        "failure_category"
    ):
        return False
    derived = snapshot.get("derived_metrics", {})
    if not isinstance(derived, dict) or any(
        not isinstance(key, str)
        or not key.strip()
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        for key, value in derived.items()
    ):
        return False
    missing_metrics = snapshot.get("missing_metrics")
    if not isinstance(missing_metrics, list) or any(
        not isinstance(metric, str) or not metric.strip() for metric in missing_metrics
    ):
        return False
    for field_name in ("requested_metrics", "returned_metrics", "diagnostics"):
        values = snapshot.get(field_name)
        if values is not None and (
            not isinstance(values, list)
            or any(not isinstance(value, str) or not value.strip() for value in values)
        ):
            return False
    failure_category = snapshot.get("failure_category")
    if failure_category is not None and (
        not isinstance(failure_category, str) or not failure_category.strip()
    ):
        return False
    api_version = snapshot.get("api_version")
    return isinstance(api_version, str) and bool(api_version.strip())


def _is_valid_association(association: Any) -> bool:
    if not isinstance(association, dict):
        return False
    required = ["reel_id", "instagram_media_id"]
    if association.get("match_method") != ACCOUNT_MATCH_METHOD or "canonical_artwork_id" in association:
        required.append("canonical_artwork_id")
    if "title" in association:
        required.append("title")
    for key in required:
        if not isinstance(association.get(key), str) or not association[key].strip():
            return False
    if parse_aware_timestamp(association.get("published_at")) is None:
        return False
    if parse_aware_timestamp(association.get("matched_at")) is None:
        return False
    if association.get("match_method") not in MATCH_METHODS:
        return False
    permalink = association.get("permalink")
    return permalink is None or (isinstance(permalink, str) and permalink.startswith("https://"))


def _validated_associations_object(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("schema_version") != ASSOCIATION_SCHEMA_VERSION:
        raise InsightsStorageError("Malformed media associations object")
    if "media_checked_at" in data and parse_aware_timestamp(data["media_checked_at"]) is None:
        raise InsightsStorageError("Malformed media associations check time")
    associations = data.get("associations")
    if not isinstance(associations, list):
        raise InsightsStorageError("Malformed media associations")
    seen_reels: set[str] = set()
    seen_media: set[str] = set()
    for association in associations:
        if not _is_valid_association(association):
            raise InsightsStorageError("Malformed media association")
        if association["reel_id"] in seen_reels or association["instagram_media_id"] in seen_media:
            raise InsightsStorageError("Duplicate media association")
        seen_reels.add(association["reel_id"])
        seen_media.add(association["instagram_media_id"])
    return data


def _validated_analytics_object(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise InsightsStorageError("Malformed analytics object")
    snapshots = data.get("snapshots")
    if not isinstance(snapshots, list):
        raise InsightsStorageError("Malformed analytics snapshots")
    seen_media_slots: dict[tuple[str, int], str] = {}
    seen_publication_slots: dict[tuple[str, int], str] = {}
    seen_versions: set[tuple[str, str, int, str]] = set()
    for snapshot in snapshots:
        if not _is_valid_snapshot(snapshot):
            raise InsightsStorageError("Malformed analytics snapshot")
        target = snapshot["target_age_hours"]
        media_slot = (snapshot["media_id"], target)
        publication_slot = (snapshot["publication_id"], target)
        if seen_media_slots.get(media_slot, snapshot["publication_id"]) != snapshot["publication_id"]:
            raise InsightsStorageError("Conflicting analytics snapshot identity")
        if seen_publication_slots.get(publication_slot, snapshot["media_id"]) != snapshot["media_id"]:
            raise InsightsStorageError("Conflicting analytics snapshot identity")
        version = (
            snapshot["publication_id"],
            snapshot["media_id"],
            target,
            snapshot["captured_at"],
        )
        if version in seen_versions:
            raise InsightsStorageError("Duplicate analytics snapshot version")
        seen_media_slots[media_slot] = snapshot["publication_id"]
        seen_publication_slots[publication_slot] = snapshot["media_id"]
        seen_versions.add(version)
    return data


class InsightsStorage:
    def __init__(self, s3_client=None, bucket_name: str | None = None):
        self._injected_storage = s3_client is not None or bucket_name is not None
        self._s3 = s3_client if s3_client is not None else _get_r2_client()
        self._bucket = bucket_name if bucket_name is not None else _get_bucket_name()
        self.last_snapshot_load_diagnostics = SnapshotLoadDiagnostics()

    def load_history(self) -> dict[str, Any]:
        from src import publication_state
        if os.environ.get("CLOUDFLARE_STATE_R2_BUCKET_NAME", "").strip():
            state_store = publication_state.PublicationStateStore()
            state, _ = state_store.load_safety()
            state_store.load_receipts()
            return publication_state.history_view(state)
        if not self._injected_storage:
            raise InsightsStorageError(
                "Durable-state configuration is required to read publication history"
            )
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=HISTORY_OBJECT_KEY)
            data = json.loads(response["Body"].read().decode("utf-8"))
        except ClientError as exc:
            raise InsightsStorageError("Unable to read posted history from R2") from exc
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InsightsStorageError("Posted history is unreadable or malformed") from exc
        if not isinstance(data, dict):
            raise InsightsStorageError("Posted history is malformed")
        return data

    def load_partition(self, posted_at: Any) -> tuple[str, dict[str, Any], str | None]:
        key = partition_key(posted_at)
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return key, {"schema_version": SNAPSHOT_SCHEMA_VERSION, "snapshots": []}, None
            raise InsightsStorageError("Unable to read analytics partition from R2") from exc
        try:
            data = _validated_analytics_object(json.loads(response["Body"].read().decode("utf-8")))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InsightsStorageError("Analytics partition is unreadable or malformed") from exc
        return key, data, response.get("ETag", "").strip('"')

    def load_all_snapshots(self) -> list[dict[str, Any]]:
        """Read every monthly partition for rebuildable engagement learning.

        Malformed individual snapshots are ignored while valid peers are kept. A
        malformed partition or unavailable listing still raises here so callers
        can explicitly degrade to cold-start selection.
        """
        keys: list[str] = []
        continuation: str | None = None
        while True:
            request: dict[str, Any] = {
                "Bucket": self._bucket,
                "Prefix": "insights/",
                "MaxKeys": 1000,
            }
            if continuation:
                request["ContinuationToken"] = continuation
            try:
                response = self._s3.list_objects_v2(**request)
            except ClientError as exc:
                raise InsightsStorageError(
                    "Unable to list analytics partitions from R2"
                ) from exc
            contents = response.get("Contents", [])
            if not isinstance(contents, list):
                raise InsightsStorageError("Analytics partition listing is malformed")
            for item in contents:
                key = item.get("Key") if isinstance(item, dict) else None
                if isinstance(key, str) and SNAPSHOT_PARTITION_PATTERN.fullmatch(key):
                    keys.append(key)
            if not response.get("IsTruncated"):
                break
            continuation = response.get("NextContinuationToken")
            if not isinstance(continuation, str) or not continuation:
                raise InsightsStorageError("Analytics partition listing is incomplete")

        snapshots: list[dict[str, Any]] = []
        invalid_snapshots = 0
        partitions_loaded = 0
        for key in sorted(set(keys)):
            try:
                response = self._s3.get_object(Bucket=self._bucket, Key=key)
                payload = json.loads(response["Body"].read().decode("utf-8"))
            except ClientError as exc:
                raise InsightsStorageError(
                    f"Unable to read analytics partition {key}"
                ) from exc
            except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise InsightsStorageError(
                    f"Analytics partition {key} is unreadable or malformed"
                ) from exc
            if (
                not isinstance(payload, dict)
                or payload.get("schema_version") != SNAPSHOT_SCHEMA_VERSION
            ):
                raise InsightsStorageError(f"Analytics partition {key} is malformed")
            partition_snapshots = payload.get("snapshots")
            if not isinstance(partition_snapshots, list):
                raise InsightsStorageError(f"Analytics partition {key} is malformed")
            partitions_loaded += 1
            seen_media_slots: dict[tuple[str, int], str] = {}
            seen_publication_slots: dict[tuple[str, int], str] = {}
            seen_versions: set[tuple[str, str, int, str]] = set()
            for snapshot in partition_snapshots:
                if not _is_valid_snapshot(snapshot):
                    invalid_snapshots += 1
                    continue
                target = snapshot["target_age_hours"]
                media_slot = (snapshot["media_id"], target)
                publication_slot = (snapshot["publication_id"], target)
                version = (
                    snapshot["publication_id"],
                    snapshot["media_id"],
                    target,
                    snapshot["captured_at"],
                )
                if (
                    seen_media_slots.get(media_slot, snapshot["publication_id"])
                    != snapshot["publication_id"]
                    or seen_publication_slots.get(publication_slot, snapshot["media_id"])
                    != snapshot["media_id"]
                    or version in seen_versions
                ):
                    invalid_snapshots += 1
                    continue
                seen_media_slots[media_slot] = snapshot["publication_id"]
                seen_publication_slots[publication_slot] = snapshot["media_id"]
                seen_versions.add(version)
                snapshots.append(snapshot)
        self.last_snapshot_load_diagnostics = SnapshotLoadDiagnostics(
            partitions_loaded=partitions_loaded,
            valid_snapshots=len(snapshots),
            invalid_snapshots=invalid_snapshots,
        )
        if invalid_snapshots:
            logger.warning(
                "Skipped %d malformed analytics snapshots across %d partitions",
                invalid_snapshots,
                partitions_loaded,
            )
        return snapshots

    def load_associations(self) -> tuple[dict[str, Any], str | None]:
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=ASSOCIATION_OBJECT_KEY)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return {"schema_version": ASSOCIATION_SCHEMA_VERSION, "associations": []}, None
            raise InsightsStorageError("Unable to read media associations from R2") from exc
        try:
            data = _validated_associations_object(json.loads(response["Body"].read().decode("utf-8")))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InsightsStorageError("Media associations are unreadable or malformed") from exc
        return data, response.get("ETag", "").strip('"')

    def load_follower_activity(self) -> tuple[dict[str, Any], str | None]:
        from src.follower_activity import empty_archive, validate_archive

        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=FOLLOWER_ACTIVITY_OBJECT_KEY)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return empty_archive(), None
            raise InsightsStorageError("Unable to read follower activity from R2") from exc
        try:
            data = validate_archive(json.loads(response["Body"].read().decode("utf-8")))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise InsightsStorageError("Follower activity is unreadable or malformed") from exc
        return data, response.get("ETag", "").strip('"')

    def load_follower_count(self) -> tuple[dict[str, Any], str | None]:
        from src.follower_count import OBJECT_KEY, empty_archive, validate_archive

        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=OBJECT_KEY)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return empty_archive(), None
            raise InsightsStorageError("Unable to read follower counts from R2") from exc
        try:
            data = validate_archive(json.loads(response["Body"].read().decode("utf-8")))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise InsightsStorageError("Follower counts are unreadable or malformed") from exc
        return data, response.get("ETag", "").strip('"')

    def write_follower_count(self, data: dict[str, Any], etag: str | None) -> None:
        from src.follower_count import OBJECT_KEY, validate_archive

        try:
            validated = validate_archive(data)
        except ValueError as exc:
            raise InsightsStorageError(str(exc)) from exc
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket, "Key": OBJECT_KEY,
            "Body": (json.dumps(validated, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8"),
            "ContentType": "application/json",
            **({"IfMatch": etag} if etag else {"IfNoneMatch": "*"}),
        }
        try:
            self._s3.put_object(**kwargs)
        except ClientError as exc:
            raise InsightsStorageError("Unable to write follower counts to R2") from exc

    def load_reach_split(self) -> tuple[dict[str, Any], str | None]:
        from src.reach_split import OBJECT_KEY, empty_archive, validate_archive

        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=OBJECT_KEY)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return empty_archive(), None
            raise InsightsStorageError("Unable to read the reach split from R2") from exc
        try:
            data = validate_archive(json.loads(response["Body"].read().decode("utf-8")))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise InsightsStorageError("Reach split is unreadable or malformed") from exc
        return data, response.get("ETag", "").strip('"')

    def write_reach_split(self, data: dict[str, Any], etag: str | None) -> None:
        from src.reach_split import OBJECT_KEY, validate_archive

        try:
            validated = validate_archive(data)
        except ValueError as exc:
            raise InsightsStorageError(str(exc)) from exc
        try:
            self._s3.put_object(
                Bucket=self._bucket, Key=OBJECT_KEY,
                Body=(json.dumps(validated, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8"),
                ContentType="application/json", **({"IfMatch": etag} if etag else {"IfNoneMatch": "*"}))
        except ClientError as exc:
            raise InsightsStorageError("Unable to write the reach split to R2") from exc

    def write_follower_activity(self, data: dict[str, Any], etag: str | None) -> None:
        from src.follower_activity import validate_archive

        try:
            validated = validate_archive(data)
        except ValueError as exc:
            raise InsightsStorageError(str(exc)) from exc
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": FOLLOWER_ACTIVITY_OBJECT_KEY,
            "Body": (json.dumps(validated, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8"),
            "ContentType": "application/json",
        }
        if etag:
            kwargs["IfMatch"] = etag
        else:
            kwargs["IfNoneMatch"] = "*"
        try:
            self._s3.put_object(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"PreconditionFailed", "412"}:
                raise InsightsConcurrencyError("Follower activity conditional write conflict") from exc
            raise InsightsStorageError("Unable to write follower activity to R2") from exc

    def write_associations(self, data: dict[str, Any], etag: str | None) -> None:
        validated = _validated_associations_object(data)
        ordered = {
            "schema_version": ASSOCIATION_SCHEMA_VERSION,
            "associations": sorted(validated["associations"], key=lambda item: item["reel_id"]),
            **({"media_checked_at": validated["media_checked_at"]} if "media_checked_at" in validated else {}),
        }
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": ASSOCIATION_OBJECT_KEY,
            "Body": (json.dumps(ordered, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            "ContentType": "application/json",
        }
        if etag:
            kwargs["IfMatch"] = etag
        else:
            kwargs["IfNoneMatch"] = "*"
        try:
            self._s3.put_object(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"PreconditionFailed", "412"}:
                raise InsightsConcurrencyError("Media association conditional write conflict") from exc
            raise InsightsStorageError("Unable to write media associations to R2") from exc

    def append_snapshots(
        self,
        key: str,
        data: dict[str, Any],
        etag: str | None,
        snapshots: list[dict[str, Any]],
    ) -> None:
        """Append one or more immutable attempts with a single conditional write."""
        _validated_analytics_object(data)
        if not snapshots:
            return
        combined = list(data["snapshots"])
        for snapshot in snapshots:
            if not _is_valid_snapshot(snapshot):
                raise InsightsStorageError("Attempted to store malformed analytics snapshot")
            target = snapshot["target_age_hours"]
            same_media_slot = [
                existing
                for existing in combined
                if existing["media_id"] == snapshot["media_id"]
                and existing["target_age_hours"] == target
            ]
            same_publication_slot = [
                existing
                for existing in combined
                if existing["publication_id"] == snapshot["publication_id"]
                and existing["target_age_hours"] == target
            ]
            if any(
                existing["publication_id"] != snapshot["publication_id"]
                for existing in same_media_slot
            ) or any(
                existing["media_id"] != snapshot["media_id"]
                for existing in same_publication_slot
            ):
                raise InsightsStorageError("Conflicting analytics snapshot identity")
            same_pair_slot = [
                existing
                for existing in same_media_slot
                if existing["publication_id"] == snapshot["publication_id"]
            ]
            if any(
                existing["captured_at"] == snapshot["captured_at"]
                for existing in same_pair_slot
            ):
                raise InsightsStorageError("Analytics snapshot slot already exists at captured_at")
            if any(
                inferred_snapshot_status(existing)
                in {"learning_complete", "permanently_unavailable"}
                for existing in same_pair_slot
            ):
                raise InsightsStorageError("Analytics snapshot slot already complete")
            combined.append(snapshot)

        _validated_analytics_object(
            {"schema_version": SNAPSHOT_SCHEMA_VERSION, "snapshots": combined}
        )
        payload = {"schema_version": SNAPSHOT_SCHEMA_VERSION, "snapshots": combined}
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": key,
            "Body": (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            "ContentType": "application/json",
        }
        if etag:
            kwargs["IfMatch"] = etag
        else:
            kwargs["IfNoneMatch"] = "*"
        try:
            self._s3.put_object(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"PreconditionFailed", "412"}:
                raise InsightsConcurrencyError("Analytics conditional write conflict") from exc
            raise InsightsStorageError("Unable to write analytics partition to R2") from exc

    def append_snapshot(
        self,
        key: str,
        data: dict[str, Any],
        etag: str | None,
        snapshot: dict[str, Any],
    ) -> None:
        self.append_snapshots(key, data, etag, [snapshot])
