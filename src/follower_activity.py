"""When the account's followers are online: Meta's ``online_followers`` account metric.

Meta returns one value per day: a map of 24 hours to the number of followers online in that
hour, for about the last 30 days, and only for accounts with at least 100 followers. Each
day's hours are counted from the start of the day that ends at ``end_time`` (Meta reports
Pacific days, so ``end_time`` falls at 07:00 or 08:00 UTC). This module turns those days into
UTC hours, keeps a rolling archive, and ranks hours in a chosen time zone so posting slots
can follow real follower activity. Read-only: nothing here posts or changes the account.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 1
ARCHIVE_DAYS = 120
FETCH_INTERVAL = timedelta(hours=20)
DEFAULT_TIMEZONE = "Europe/Istanbul"


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    if len(text) >= 5 and text[-5] in "+-" and text[-3] != ":":  # Meta writes +0000
        text = text[:-2] + ":" + text[-2:]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_online_followers(payload: Any) -> list[dict[str, Any]]:
    """Days from a Graph API ``/insights?metric=online_followers`` response.

    Each day becomes ``{"end_time": ISO-UTC, "hours_utc": {"0".."23": count}}``. Days with no
    hourly values (Meta sends ``{}`` below 100 followers) are dropped.
    """
    days: list[dict[str, Any]] = []
    data = payload.get("data") if isinstance(payload, Mapping) else None
    for metric in data if isinstance(data, list) else []:
        if not isinstance(metric, Mapping) or metric.get("name") != "online_followers":
            continue
        for entry in metric.get("values") or []:
            if not isinstance(entry, Mapping):
                continue
            end = _parse_time(entry.get("end_time"))
            value = entry.get("value")
            if end is None or not isinstance(value, Mapping) or not value:
                continue
            start = end - timedelta(days=1)
            hours: dict[str, int] = {}
            for key, count in value.items():
                try:
                    hour = int(key)
                except (TypeError, ValueError):
                    continue
                if not 0 <= hour <= 23 or isinstance(count, bool) or not isinstance(count, (int, float)) or count < 0:
                    continue
                hours[str((start + timedelta(hours=hour)).hour)] = int(count)
            if hours:
                days.append({"end_time": _iso(end), "hours_utc": hours})
    return days


def empty_archive() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "fetched_at": None, "days": []}


def validate_archive(data: Any) -> dict[str, Any]:
    if not isinstance(data, Mapping) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Malformed follower activity archive")
    if data.get("fetched_at") is not None and _parse_time(data.get("fetched_at")) is None:
        raise ValueError("Malformed follower activity fetch time")
    days = data.get("days")
    if not isinstance(days, list):
        raise ValueError("Malformed follower activity days")
    for day in days:
        hours = day.get("hours_utc") if isinstance(day, Mapping) else None
        if _parse_time(day.get("end_time") if isinstance(day, Mapping) else None) is None or not isinstance(hours, Mapping):
            raise ValueError("Malformed follower activity day")
        for key, count in hours.items():
            if not (str(key).isdigit() and 0 <= int(key) <= 23) or isinstance(count, bool) or not isinstance(count, int):
                raise ValueError("Malformed follower activity hour")
    return dict(data)


def merge_days(archive: Mapping[str, Any], new_days: Iterable[Mapping[str, Any]], fetched_at: datetime,
               keep_days: int = ARCHIVE_DAYS) -> dict[str, Any]:
    """Archive plus new days: a newer report of the same day wins; the oldest days age out."""
    by_end = {d["end_time"]: dict(d) for d in archive.get("days") or []}
    for day in new_days:
        by_end[day["end_time"]] = dict(day)
    ordered = sorted(by_end.values(), key=lambda d: d["end_time"])[-keep_days:]
    return {"schema_version": SCHEMA_VERSION, "fetched_at": _iso(fetched_at), "days": ordered}


def fetch_due(archive: Mapping[str, Any], now: datetime, interval: timedelta = FETCH_INTERVAL) -> bool:
    last = _parse_time(archive.get("fetched_at"))
    return last is None or now - last >= interval


def hour_profile(days: Iterable[Mapping[str, Any]], tz: str = DEFAULT_TIMEZONE,
                 last_days: int | None = 30) -> list[dict[str, Any]]:
    """Average followers online per local hour, busiest first.

    The local hour of each UTC hour is taken on that day, so daylight saving shifts are
    handled. Returns ``[{"hour": 21, "average": 84.3, "days": 30}, ...]``.
    """
    zone = ZoneInfo(tz)
    rows = sorted(days, key=lambda d: d["end_time"])
    if last_days:
        rows = rows[-last_days:]
    totals: dict[int, list[int]] = {}
    for day in rows:
        start = _parse_time(day["end_time"]) - timedelta(days=1)
        for key, count in day["hours_utc"].items():
            utc_hour = int(key)
            offset = (utc_hour - start.hour) % 24
            moment = start + timedelta(hours=offset)
            totals.setdefault(moment.astimezone(zone).hour, []).append(int(count))
    profile = [{"hour": h, "average": round(sum(v) / len(v), 1), "days": len(v)} for h, v in totals.items()]
    return sorted(profile, key=lambda r: (-r["average"], r["hour"]))


def best_slots(profile: list[Mapping[str, Any]], count: int, min_gap_hours: int = 4) -> list[int]:
    """The ``count`` busiest local hours that are at least ``min_gap_hours`` apart (circular)."""
    chosen: list[int] = []
    for row in profile:
        hour = int(row["hour"])
        if all(min((hour - c) % 24, (c - hour) % 24) >= min_gap_hours for c in chosen):
            chosen.append(hour)
        if len(chosen) == count:
            break
    return sorted(chosen)


def format_profile(profile: list[Mapping[str, Any]], tz: str = DEFAULT_TIMEZONE) -> str:
    if not profile:
        return "No follower activity yet (Meta returns it only for accounts with at least 100 followers)."
    peak = max(r["average"] for r in profile) or 1
    lines = [f"Followers online by hour ({tz}), average of the last {max(r['days'] for r in profile)} days:"]
    for row in sorted(profile, key=lambda r: r["hour"]):
        bar = "#" * round(30 * row["average"] / peak)
        lines.append(f"{row['hour']:02d}:00  {row['average']:>8.1f}  {bar}")
    for n in (3, 4):
        lines.append(f"Best {n} slots, at least 4 h apart: "
                     + ", ".join(f"{h:02d}:00" for h in best_slots(profile, n)))
    return "\n".join(lines)


def collect(storage: Any, client: Any, now: datetime, *, force: bool = False) -> dict[str, Any]:
    """Fetch and archive follower activity at most once per ``FETCH_INTERVAL``.

    Returns a summary for the collector log. ``no_data`` means Meta sent no hourly values
    (fewer than 100 followers); the fetch time is still recorded so the next try is a day later.
    """
    archive, etag = storage.load_follower_activity()
    if not force and not fetch_due(archive, now):
        return {"status": "not_due", "days": len(archive.get("days") or []), "api_calls": 0}
    response = client.fetch_online_followers()
    known = {d["end_time"] for d in archive.get("days") or []}
    merged = merge_days(archive, response.days, now)
    storage.write_follower_activity(merged, etag)
    return {
        "status": "fetched" if response.days else "no_data",
        "days": len(merged["days"]),
        "new_days": sum(1 for d in response.days if d["end_time"] not in known),
        "api_calls": response.api_calls,
    }
