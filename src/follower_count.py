"""Daily follower and media counts of the account (owner decision 2026-12-18).

The reports showed reach per post but not whether the account grows. The Insights collector
now reads ``followers_count`` and ``media_count`` (one read-only Graph API GET, at most once
per ``FETCH_INTERVAL``) and keeps one row per UTC day in R2 ``insights/account/followers-count.json``.
The daily report shows today's count and the change over seven days.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

SCHEMA_VERSION = 1
ARCHIVE_DAYS = 400
FETCH_INTERVAL = timedelta(hours=20)
OBJECT_KEY = "insights/account/followers-count.json"


def empty_archive() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "days": []}


def validate_archive(data: Any) -> dict[str, Any]:
    if not isinstance(data, Mapping) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Follower count archive has an unknown schema")
    days = data.get("days")
    if not isinstance(days, list):
        raise ValueError("Follower count archive days must be a list")
    for row in days:
        if (not isinstance(row, Mapping) or not isinstance(row.get("date"), str)
                or not isinstance(row.get("followers_count"), int) or isinstance(row.get("followers_count"), bool)):
            raise ValueError("Follower count archive row is malformed")
    return {"schema_version": SCHEMA_VERSION, "days": [dict(r) for r in days],
            **({"fetched_at": data["fetched_at"]} if isinstance(data.get("fetched_at"), str) else {})}


def fetch_due(archive: Mapping[str, Any], now: datetime, interval: timedelta = FETCH_INTERVAL) -> bool:
    last = archive.get("fetched_at")
    if not isinstance(last, str):
        return True
    try:
        fetched = datetime.fromisoformat(last.replace("Z", "+00:00"))
    except ValueError:
        return True
    return now - fetched >= interval


def merge_count(archive: Mapping[str, Any], *, followers: int, media: int | None, now: datetime) -> dict[str, Any]:
    """One row per UTC day; a second read the same day replaces that day's row."""
    today = now.astimezone(timezone.utc).date().isoformat()
    days = [dict(r) for r in archive.get("days") or () if r.get("date") != today]
    days.append({"date": today, "followers_count": int(followers),
                 **({"media_count": int(media)} if isinstance(media, int) else {})})
    days.sort(key=lambda r: r["date"])
    return {"schema_version": SCHEMA_VERSION, "days": days[-ARCHIVE_DAYS:],
            "fetched_at": now.astimezone(timezone.utc).isoformat(timespec="seconds")}


def collect(storage: Any, client: Any, now: datetime, *, force: bool = False) -> dict[str, Any]:
    archive, etag = storage.load_follower_count()
    if not force and not fetch_due(archive, now):
        return {"status": "not_due", "days": len(archive.get("days") or []), "api_calls": 0}
    counts = client.fetch_account_counts()
    merged = merge_count(archive, followers=counts["followers_count"], media=counts.get("media_count"), now=now)
    storage.write_follower_count(merged, etag)
    return {"status": "fetched", "followers": counts["followers_count"], "days": len(merged["days"]), "api_calls": 1}


def follower_summary(archive: Mapping[str, Any] | None, *, now: datetime, days: int = 7) -> dict[str, Any] | None:
    rows: Sequence[Mapping[str, Any]] = (archive or {}).get("days") or ()
    if not rows:
        return None
    latest = rows[-1]
    cutoff = (now.astimezone(timezone.utc).date() - timedelta(days=days)).isoformat()
    earlier = [r for r in rows if r["date"] <= cutoff]
    base = earlier[-1] if earlier else rows[0]
    return {"date": latest["date"], "followers": latest["followers_count"], "media": latest.get("media_count"),
            "change": latest["followers_count"] - base["followers_count"], "since": base["date"]}


def follower_line(summary: Mapping[str, Any] | None) -> str | None:
    if not summary:
        return None
    change = summary["change"]
    sign = "+" if change > 0 else ""
    media = f", Instagram'daki gönderi sayısı {summary['media']}" if summary.get("media") is not None else ""
    return (f"- Takipçi: {summary['followers']} ({summary['since']} gününden beri {sign}{change}){media}.")
