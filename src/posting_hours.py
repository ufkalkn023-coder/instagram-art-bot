"""Publish inside each six-hour window at the hour most followers are online (#262, 2026-12-15).

The publication safety layer still decides *whether* a window may publish (permits, spacing,
one post per window). This module only adds a short hold *inside* an open six_hourly_utc17
window: when the archived ``online_followers`` profile shows a busier hour later in the
window, the readiness step waits for that hour instead of publishing at the first tick.

- Only with enough data: at least ``MIN_DAYS`` archived days (Meta sends no hourly values
  below 100 followers, so today nothing is held).
- The preferred hour is never later than ``LATEST_START_OFFSET`` hours into the window, so
  at least two more hourly ticks remain after it; a dropped tick cannot cost the window.
- Any failure to read or parse the profile means no hold: publishing behaves as before.
- Off by default: ``ARTFOLIO_POSTING_HOURS=true`` (repo variable) turns it on.

Why off: a held post completes more than an hour after its slot, so the safety layer no
longer anchors the next window to the slot (``feed_cadence.nominal_success``) and spaces it
from the completion instead (completion + 6 h). Each hold then moves the next earliest
post a little later, and after a few posts a window can be missed. Turning this on needs
that anchor to accept a completion at the preferred hour, which changes publication spacing
and needs the owner's approval. Until the account has 100 followers Meta sends no hourly
data and nothing would be held anyway.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

from src.feed_cadence import SIX_HOURLY
from src.follower_activity import hour_profile

POSTING_HOURS_ENV = "ARTFOLIO_POSTING_HOURS"
MIN_DAYS = 7
WINDOW_HOURS = 6
LATEST_START_OFFSET = 3  # hours after the window's first hour; leaves 2+ ticks after it
HOLD_STATUS = "WAITING_PREFERRED_HOUR"

logger = logging.getLogger(__name__)


def posting_hours_enabled(environ: Mapping[str, str] | None = None) -> bool:
    value = (environ if environ is not None else os.environ).get(POSTING_HOURS_ENV, "")
    return value.strip().lower() == "true"


def preferred_hour(profile: Iterable[Mapping[str, Any]], window_start_hour: int) -> int | None:
    """The busiest UTC hour among the window's first ``LATEST_START_OFFSET + 1`` hours."""
    candidates = [(window_start_hour + offset) % 24 for offset in range(LATEST_START_OFFSET + 1)]
    averages = {int(row["hour"]): float(row["average"]) for row in profile
                if int(row.get("days") or 0) >= MIN_DAYS}
    if not all(hour in averages for hour in candidates):
        return None
    best = max(averages[h] for h in candidates)
    if best <= averages[candidates[0]]:
        return None  # the window's first hour is already the busiest: publish at once
    return next(h for h in candidates if averages[h] == best)


def hold_decision(status: Mapping[str, Any], cadence: str, days: Iterable[Mapping[str, Any]],
                  now: datetime) -> dict[str, Any] | None:
    """A WAITING_PREFERRED_HOUR status to use instead of READY, or None to publish now."""
    if not status.get("ready") or cadence != SIX_HOURLY:
        return None
    now = now.astimezone(timezone.utc)
    window_start_hour = now.hour - now.hour % WINDOW_HOURS
    target = preferred_hour(hour_profile(days, "UTC", 30), window_start_hour)
    if target is None or now.hour >= target:
        return None
    target_at = now.replace(hour=target, minute=17, second=0, microsecond=0)
    held = dict(status)
    held.update(ready=False, status=HOLD_STATUS, reason="BUSIER_FOLLOWER_HOUR_LATER_IN_WINDOW",
                next_check_at=target_at.isoformat().replace("+00:00", "Z"), preferred_hour_utc=target)
    return held


def apply_posting_hours(status: Mapping[str, Any], cadence: str, *, now: datetime,
                        load_days: Callable[[], Iterable[Mapping[str, Any]]],
                        environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """``status`` itself, or the held status. Never raises: an unreadable profile publishes."""
    if not status.get("ready") or cadence != SIX_HOURLY or not posting_hours_enabled(environ):
        return dict(status)
    try:
        held = hold_decision(status, cadence, list(load_days()), now)
    except Exception as error:  # the hold is an optimisation; never block a window on it
        logger.warning("posting_hours_unavailable error=%s: %s", type(error).__name__, error)
        return dict(status)
    return held if held is not None else dict(status)
