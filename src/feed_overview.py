"""Read-only Feed overview for the owner's Studio desktop app.

Joins the R2 queue order, the durable publication history, Instagram Insights
snapshots and the local Studio manifests into one JSON document: what is queued
and roughly when it goes out, what was published and how it did, and the
autopilot's stock and brake state. Nothing here writes to R2 or calls Meta.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.feed_cadence import SIX_HOURLY

SCHEMA_VERSION = 1
PUBLISHED_LIMIT = 60
METRIC_KEYS = ("reach", "views", "likes", "saved", "shares", "comments", "total_interactions")


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def _meta(package: Mapping[str, Any]) -> Mapping[str, Any]:
    content = package.get("content") if isinstance(package.get("content"), Mapping) else {}
    meta = content.get("publication_metadata") if isinstance(content, Mapping) else None
    return meta if isinstance(meta, Mapping) else {}


def _first_line(text: object) -> str:
    for line in str(text or "").splitlines():
        if line.strip():
            return line.strip()[:120]
    return ""


def _title(package: Mapping[str, Any] | None, studio: Mapping[str, Mapping[str, Any]]) -> tuple[str | None, str]:
    if not package:
        return None, ""
    meta = _meta(package)
    studio_id = meta.get("studio_package_id") if isinstance(meta.get("studio_package_id"), str) else None
    manifest = studio.get(studio_id or "")
    if manifest and manifest.get("title"):
        return studio_id, str(manifest["title"])
    theme = meta.get("carousel_theme")
    if isinstance(theme, str) and theme.strip():
        return studio_id, theme.strip()
    content = package.get("content") if isinstance(package.get("content"), Mapping) else {}
    return studio_id, _first_line(content.get("caption") if isinstance(content, Mapping) else "")


def _match_by_artworks(artwork_ids: object, studio: Mapping[str, Mapping[str, Any]]) -> str | None:
    """Studio package whose works best cover a published row's artwork ids (at least half of them)."""
    if not isinstance(artwork_ids, list) or not artwork_ids:
        return None
    wanted = {str(item) for item in artwork_ids}
    best_id, best_overlap = None, 0
    for package_id, manifest in studio.items():
        overlap = len(wanted & set(manifest.get("artwork_ids") or ()))
        if overlap > best_overlap or (overlap == best_overlap and overlap and manifest.get("status") == "approved"):
            best_id, best_overlap = package_id, overlap
    return best_id if best_overlap * 2 >= len(wanted) else None


def _best_metrics(snapshots: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Latest-window metrics per publication id (and media id), preferring the oldest age window."""
    best: dict[str, dict[str, Any]] = {}
    for snap in snapshots:
        metrics = snap.get("metrics")
        if not isinstance(metrics, Mapping) or not metrics:
            continue
        window = snap.get("target_age_hours")
        window = window if isinstance(window, (int, float)) else 0
        row = {"window_hours": window, "captured_at": snap.get("captured_at"),
               **{key: metrics[key] for key in METRIC_KEYS if isinstance(metrics.get(key), (int, float))}}
        for key in (snap.get("publication_id"), snap.get("media_id")):
            if isinstance(key, str) and key and (key not in best or window >= best[key]["window_hours"]):
                best[key] = row
    return best


# Feed ticks that can start a publication run: the Mac feed-tick at :25 and the Cloudflare
# Worker at :35 (GitHub's own cron drops most runs, so it is left out of the estimate).
TICK_MINUTES = (25, 35)
# A run finishes about eight minutes after its tick (observed 2026-12-12..17: :32-:43).
RUN_MINUTES = 8
WINDOW = timedelta(hours=6)


def _window_start(at: datetime) -> datetime:
    """Start of the six_hourly_utc17 window holding ``at`` (00:17, 06:17, 12:17, 18:17 UTC)."""
    slot = at.replace(hour=at.hour - at.hour % 6, minute=17, second=0, microsecond=0)
    return slot - WINDOW if at < slot else slot


def _next_tick(at: datetime) -> datetime:
    hour = at.replace(minute=0, second=0, microsecond=0)
    for offset in (0, 1):
        for minute in TICK_MINUTES:
            tick = hour + timedelta(hours=offset, minutes=minute)
            if tick >= at:
                return tick
    raise AssertionError("unreachable")


def _six_hourly_slots(start: datetime, count: int) -> list[datetime]:
    """Estimated completions under six_hourly_utc17 (``feed_cadence.eligibility_deadline``).

    A post that completes within an hour of its window start keeps the next post on the next
    window start; a later one pushes the next post to its completion plus six hours.
    """
    slots: list[datetime] = []
    eligible = start
    for _ in range(count):
        done = _next_tick(eligible) + timedelta(minutes=RUN_MINUTES)
        slots.append(done)
        window = _window_start(done)
        eligible = window + WINDOW if done < window + timedelta(hours=1) else done + WINDOW
    return slots


def _next_slots(schedule: Mapping[str, Any], now: datetime, count: int) -> list[datetime]:
    """Estimated publication times, starting at the scheduler's next attempt.

    Four a day under six_hourly_utc17; one a day under the older daily cadences.
    """
    start = max(_parse(schedule.get("next_attempt_at")) or now, now)
    if schedule.get("cadence") == SIX_HOURLY:
        return _six_hourly_slots(start, count)
    return [start + timedelta(days=offset) for offset in range(count)]


def build_overview(
    *,
    now: datetime,
    queue_packages: Sequence[Mapping[str, Any]],
    history: Sequence[Mapping[str, Any]],
    stock: Mapping[str, Any] | None,
    schedule: Mapping[str, Any] | None,
    brake: Mapping[str, Any] | None,
    production: Mapping[str, Any] | None,
    snapshots: Sequence[Mapping[str, Any]],
    studio: Mapping[str, Mapping[str, Any]],
    local_cover: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Pure join of already-loaded inputs; see the module docstring."""
    schedule = schedule or {}
    local_cover = local_cover or {}
    by_queue_id = {str(item.get("id")): item for item in queue_packages if item.get("id")}
    metrics = _best_metrics(snapshots)

    ready = [item for item in queue_packages if item.get("state") == "READY"]
    carousels = [item for item in ready
                 if (item.get("content") or {}).get("publication_format") == "carousel"
                 and _meta(item).get("approval_status") == "approved"]
    slots = _next_slots(schedule, now, len(carousels))
    queue: list[dict[str, Any]] = []
    for index, item in enumerate(carousels):
        studio_id, title = _title(item, studio)
        queue.append({"position": index + 1, "queue_id": item.get("id"), "studio_package_id": studio_id,
                      "title": title, "estimated_at": _iso(slots[index]), "created_at": item.get("created_at"),
                      "cover": (studio.get(studio_id or "") or {}).get("cover") or local_cover.get(str(item.get("id")))})
    fallback = [{"queue_id": item.get("id"), "format": (item.get("content") or {}).get("publication_format"),
                 "title": _title(item, studio)[1]} for item in ready if item not in carousels]

    rows = sorted((row for row in history if isinstance(row, Mapping)),
                  key=lambda row: str(row.get("posted_at") or ""), reverse=True)[:PUBLISHED_LIMIT]
    published: list[dict[str, Any]] = []
    for row in rows:
        queue_id = str(row.get("id") or "")
        studio_id, title = _title(by_queue_id.get(queue_id), studio)
        if not studio_id:
            studio_id = _match_by_artworks(row.get("artwork_ids"), studio)
            title = (studio.get(studio_id or "") or {}).get("title") or title
        published.append({
            "publication_id": queue_id or None, "posted_at": row.get("posted_at"), "permalink": row.get("permalink"),
            "media_id": row.get("media_id"), "type": row.get("type") or row.get("content_type"),
            "studio_package_id": studio_id, "title": title or None,
            "cover": (studio.get(studio_id or "") or {}).get("cover") or local_cover.get(queue_id),
            "metrics": metrics.get(queue_id) or metrics.get(str(row.get("media_id") or "")),
        })

    runs = (production or {}).get("runs") if isinstance(production, Mapping) else None
    last_run = runs[-1] if isinstance(runs, list) and runs and isinstance(runs[-1], Mapping) else None
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _iso(now),
        "schedule": {key: schedule.get(key) for key in
                     ("status", "next_attempt_at", "last_successful_feed_at", "last_successful_feed_id",
                      "cadence", "post_interval_hours")},
        "stock": {"stock_days": (stock or {}).get("stock_days"), "ready_count": (stock or {}).get("ready_count")},
        "brake": {"engaged": bool((brake or {}).get("engaged")), "reason": (brake or {}).get("reason"),
                  "engaged_at": (brake or {}).get("engaged_at")},
        "autopilot": None if last_run is None else {
            "started_at": last_run.get("started_at"), "action": last_run.get("action"),
            "attempts": last_run.get("attempts"), "gate_failures": last_run.get("gate_failures"),
            "failure_reasons": last_run.get("failure_reasons") or {},
            "approved": [str(a.get("title") or "") for a in last_run.get("approved") or [] if isinstance(a, Mapping)],
        },
        "queue": queue,
        "fallback": fallback,
        "published": published,
    }


def studio_index(packages_dir: Path) -> dict[str, dict[str, Any]]:
    """Title and cover path for every local Studio package (read-only)."""
    import json

    index: dict[str, dict[str, Any]] = {}
    if not packages_dir.is_dir():
        return index
    for child in packages_dir.iterdir():
        try:
            manifest = json.loads((child / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict):
            continue
        slides = manifest.get("slides") if isinstance(manifest.get("slides"), list) else []
        cover = child / "slides" / str(slides[0]) if slides else None
        artworks = manifest.get("artworks") if isinstance(manifest.get("artworks"), list) else []
        index[child.name] = {
            "title": manifest.get("theme_title") or (manifest.get("copy_bundle") or {}).get("cover_headline") or "",
            "cover": str(cover) if cover and cover.is_file() else None,
            "artwork_ids": sorted({str(a.get("canonical_id")) for a in artworks
                                   if isinstance(a, dict) and a.get("canonical_id")}),
            "status": manifest.get("status"),
        }
    return index


def local_queue_covers(queue_dir: Path) -> dict[str, str]:
    """First image of every locally mirrored queue package, keyed by queue id."""
    covers: dict[str, str] = {}
    if queue_dir.is_dir():
        for child in queue_dir.iterdir():
            image = child / "media-0.jpg"
            if image.is_file():
                covers[child.name] = str(image)
    return covers
