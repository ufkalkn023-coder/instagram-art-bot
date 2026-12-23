"""Validation of retained theme_feasibility.json snapshots.

The theme picker that wrote these observations is gone; the Feed dashboard still reads old
snapshots (``scripts/report_feed_dashboard.py --feasibility``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = 1
MAX_OBSERVATIONS_PER_THEME = 12
MAX_TRACKED_THEMES = 256


class ThemeFeasibilityStorageError(RuntimeError):
    """Feasibility telemetry could not be safely read or written."""


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _non_negative_int(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _valid_string_list(value: object) -> bool:
    return isinstance(value, list) and len(value) <= 64 and all(
        isinstance(item, str) and 0 < len(item) <= 80 for item in value
    )


def _validate_observation(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ThemeFeasibilityStorageError("Malformed feasibility observation")
    required_strings = ("theme_id", "pool_status", "outcome_category", "evidence_mode")
    if any(
        not isinstance(value.get(field), str) or not value[field] or len(value[field]) > 120
        for field in required_strings
    ):
        raise ThemeFeasibilityStorageError("Malformed feasibility observation identity")
    if _parse_timestamp(value.get("attempted_at")) is None:
        raise ThemeFeasibilityStorageError("Malformed feasibility observation timestamp")
    if not isinstance(value.get("success"), bool):
        raise ThemeFeasibilityStorageError("Malformed feasibility observation outcome")
    numeric_fields = (
        "qualified_count",
        "absolute_minimum",
        "preferred_target",
        "raw_count",
        "unique_count",
        "rights_qualified_count",
        "quality_qualified_count",
        "relevance_qualified_count",
        "queries_attempted",
    )
    if any(not _non_negative_int(value.get(field)) for field in numeric_fields):
        raise ThemeFeasibilityStorageError("Malformed feasibility observation counts")
    if value["absolute_minimum"] < 1 or value["preferred_target"] < 1:
        raise ThemeFeasibilityStorageError("Malformed feasibility observation thresholds")
    for field in ("active_sources", "unavailable_sources", "disabled_sources"):
        if not _valid_string_list(value.get(field)):
            raise ThemeFeasibilityStorageError("Malformed feasibility source context")
    failure_reason = value.get("failure_reason")
    if failure_reason is not None and (
        not isinstance(failure_reason, str) or len(failure_reason) > 120
    ):
        raise ThemeFeasibilityStorageError("Malformed feasibility failure reason")
    failures = value.get("adapter_failures")
    if not isinstance(failures, list) or len(failures) > 100:
        raise ThemeFeasibilityStorageError("Malformed adapter failure evidence")
    safe_failure_fields = {
        "source", "http_status", "operation", "category", "retryable", "disabled_for_run"
    }
    for failure in failures:
        if not isinstance(failure, dict) or not set(failure) <= safe_failure_fields:
            raise ThemeFeasibilityStorageError("Malformed adapter failure evidence")
    return value


def validate_state(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
        raise ThemeFeasibilityStorageError("Malformed theme feasibility object")
    themes = value.get("themes")
    if not isinstance(themes, dict) or len(themes) > MAX_TRACKED_THEMES:
        raise ThemeFeasibilityStorageError("Malformed theme feasibility themes")
    for theme_id, observations in themes.items():
        if not isinstance(theme_id, str) or not theme_id or len(theme_id) > 120:
            raise ThemeFeasibilityStorageError("Malformed theme feasibility theme id")
        if not isinstance(observations, list) or len(observations) > MAX_OBSERVATIONS_PER_THEME:
            raise ThemeFeasibilityStorageError("Unbounded theme feasibility observations")
        for observation in observations:
            validated = _validate_observation(observation)
            if validated["theme_id"] != theme_id:
                raise ThemeFeasibilityStorageError("Mismatched feasibility theme id")
    return value
