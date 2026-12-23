"""How much of the account's daily reach came from followers and how much from everybody else.

Meta splits account reach by ``follow_type`` and ``media_product_type`` (Account Insights reference,
checked 2026-12-23); it has no such split for a single post or Reel. The Insights collector keeps
one row per day in the private state bucket, not beside the older ``insights/`` objects: those lie in
the media bucket, which is served to Instagram over a public address. A day is Meta's own Pacific
day, 11:00 to 11:00 in Istanbul for most of the year, and is read again while Meta may still correct
it (up to 48 hours). Only returned values are stored: a missing one is never filled in.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from src.instagram_insights import InstagramInsightsError

SCHEMA_VERSION = 1
ARCHIVE_DAYS = 400
OBJECT_KEY = "insights/account/reach-split.json"
FETCH_INTERVAL = timedelta(hours=6)
META_DAY = ZoneInfo("America/Los_Angeles")
READ_DAYS = 3
SHOWN_DAYS = 4  # an older row is not news and would hide that Meta stopped answering


def empty_archive() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "days": []}


def _is_split(value: Any) -> bool:
    return isinstance(value, Mapping) and all(
        isinstance(number, int) and not isinstance(number, bool) for number in value.values())


def validate_archive(data: Any) -> dict[str, Any]:
    if not isinstance(data, Mapping) or data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("days"), list):
        raise ValueError("Reach split archive has an unknown schema")
    for row in data["days"]:
        if (not isinstance(row, Mapping) or not isinstance(row.get("date"), str) or not _is_split(row.get("by_follow_type"))
                or not isinstance(row.get("by_surface"), Mapping) or not all(map(_is_split, row["by_surface"].values()))):
            raise ValueError("Reach split archive row is malformed")
    return dict(data)


def load(store: Any) -> dict[str, Any]:
    """The archive from the private state bucket (a ``StoryStore``). A malformed one raises ValueError."""
    raw = store.read(OBJECT_KEY)
    return validate_archive(json.loads(raw)) if raw is not None else empty_archive()


def _fetch_due(archive: Mapping[str, Any], now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(archive["fetched_at"]) >= FETCH_INTERVAL
    except (KeyError, TypeError, ValueError):
        return True


def _read_day(client: Any, since: int, until: int) -> dict[str, Any] | None:
    follow = client.fetch_reach_by(("follow_type",), since, until)
    if not follow:
        return None
    surfaces: dict[str, dict[str, int]] = {}
    try:
        for (surface, kind), value in client.fetch_reach_by(("media_product_type", "follow_type"), since, until).items():
            surfaces.setdefault("REEL" if surface.startswith("REEL") else surface, {})[kind] = value  # REEL is also REELS
    except InstagramInsightsError:
        pass  # the account split is worth keeping alone; the client logged Meta's reason
    return {"by_follow_type": {kind: value for (kind,), value in follow.items()}, "by_surface": surfaces}


def collect(store: Any, client: Any, now: datetime) -> str:
    """Read the last whole days. Returns a status without any number, because the log is public."""
    archive = load(store)
    if not _fetch_due(archive, now):
        return "not_due"
    today = now.astimezone(META_DAY).date()
    days = {row["date"]: row for row in archive["days"]}
    status = "no_split"
    try:
        for back in range(READ_DAYS, 0, -1):
            date = today - timedelta(days=back)
            since, end = (int(datetime.combine(day, time(), META_DAY).timestamp()) for day in (date, date + timedelta(days=1)))
            split = _read_day(client, since, end - 1)
            if split:
                days[date.isoformat()] = {"date": date.isoformat(), **split}
                status = "ok"
    except InstagramInsightsError:
        status = "failed"
    store.write(OBJECT_KEY, json.dumps({
        "schema_version": SCHEMA_VERSION, "days": [days[date] for date in sorted(days)][-ARCHIVE_DAYS:], "status": status,
        "fetched_at": now.astimezone(timezone.utc).isoformat(timespec="seconds")}).encode())
    return status


def split_line(archive: Mapping[str, Any], now: datetime) -> str:
    """One Turkish line: the newest day Meta answered for, or why there is none."""
    from src.story_highlights import MONTHS_TR

    oldest = (now.astimezone(META_DAY).date() - timedelta(days=SHOWN_DAYS)).isoformat()
    row = next((row for row in reversed(archive["days"]) if row["date"] >= oldest), None)
    if row is None:
        reason = {"no_split": "Meta bu hesap için takipçi / takipçi olmayan ayrımını döndürmedi",
                  "failed": "Meta'dan okunamadı (neden: Insights Actions kaydı)"}.get(archive.get("status"), "henüz okunmadı")
        return f"- Erişim ayrımı: {reason}."
    follow = row["by_follow_type"]
    parts = []
    for kind, name in (("FOLLOWER", "takipçi"), ("NON_FOLLOWER", "takipçi olmayan")):
        parts.append(f"{name} {follow[kind]}" if kind in follow else f"{name} için değer yok")
    known = follow.get("FOLLOWER", 0) + follow.get("NON_FOLLOWER", 0)
    if known and {"FOLLOWER", "NON_FOLLOWER"} <= set(follow):
        parts[-1] += f" (%{round(100 * follow['NON_FOLLOWER'] / known)})"
    if follow.get("UNKNOWN"):
        parts.append(f"bilinmeyen {follow['UNKNOWN']}")
    reels = row["by_surface"].get("REEL", {}).get("NON_FOLLOWER")
    _, month, day = map(int, row["date"].split("-"))
    return (f"- Erişim ayrımı ({day} {MONTHS_TR[month - 1]}): {', '.join(parts)}"
            + (f"; Reels'te takipçi olmayan {reels}" if reels is not None else "") + ".")
