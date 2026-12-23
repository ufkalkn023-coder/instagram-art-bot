"""Story metrics: read on every hourly Story run, because Meta drops them after about 24 hours.

Each live Story, planned or posted by hand, has one object under ``stories/insights/`` in the
private state bucket. A run replaces it with a newer reading and never with an empty one, so what
stays after the Story expires is its last reading. Publishing knows nothing about this module, and
the records that guard against posting twice (``stories/results/``) are only read here.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import mean
from typing import Any

from src.instagram_insights import InstagramInsightsError, InstagramInsightsNotEnoughViewersError
from src.instagram_stories import StoryError
from src.story_highlights import HighlightRecords, _plain, published_at, report_day
from src.story_schedule import StoryStore

logger = logging.getLogger(__name__)

INSIGHTS_PREFIX = "stories/insights"
LIFETIME = timedelta(hours=24)
FINAL_AGE_HOURS = 22  # a last reading earlier than this is not close to the Story's result


@dataclass(frozen=True)
class Collection:
    live: int
    stored: int
    failed: int
    listed: bool  # False when Meta refused the Story list and only planned Stories were read


def _key(published: datetime, media_id: str) -> str:
    return f"{INSIGHTS_PREFIX}/{published.astimezone(timezone.utc):%Y%m%dT%H%MZ}-{media_id}.json"


def _measure(store: StoryStore, client: Any, media_id: str, published: datetime, permalink: str | None,
             now: datetime) -> None:
    try:
        metrics = client.fetch_story_insights(media_id)
        state = "measured" if metrics else "no_data"
    except InstagramInsightsNotEnoughViewersError:
        metrics, state = {}, "too_few_viewers"
    key = _key(published, media_id)
    before = json.loads(store.read(key) or b"{}").get("metrics") or {}
    if before and not metrics:
        return
    store.write(key, json.dumps({
        "schema_version": 1, "media_id": media_id, "published_at": published.isoformat(), "permalink": permalink,
        "captured_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "age_hours": round((now - published).total_seconds() / 3600, 1),
        "state": state, "metrics": {**before, **metrics},
    }).encode())


def _posted(store: StoryStore, since: datetime) -> list[dict[str, Any]]:
    """Publication records with a media id; an attempt settled by hand may have none."""
    return [row for row in HighlightRecords(store).published(since) if row.get("media_id")]


def collect(store: StoryStore, client: Any, now: datetime) -> Collection:
    """Read every live Story once. One Story's failure leaves its last reading and the others alone."""
    try:
        stories = [(item.id, datetime.fromisoformat(item.timestamp.replace("Z", "+00:00")), item.permalink)
                   for item in client.discover_live_stories().media]
        listed = True
    except InstagramInsightsError as error:
        logger.warning("The live Story list could not be read (%s); reading the planned Stories", type(error).__name__)
        stories = [(row["media_id"], published_at(row), None) for row in _posted(store, now - LIFETIME)]
        listed = False
    failed = 0
    for media_id, published, permalink in stories:
        try:
            _measure(store, client, media_id, published, permalink, now)
        except (InstagramInsightsError, StoryError, ValueError) as error:
            failed += 1
            logger.warning("Story %s could not be measured (%s)", media_id[-6:], type(error).__name__)
    return Collection(len(stories), len(stories) - failed, failed, listed)


def stored(store: StoryStore, since: datetime) -> list[dict[str, Any]]:
    """Stored readings of the Stories published at or after ``since``, oldest first."""
    first = _key(since, "")
    return [json.loads(store.read(key) or b"{}") for key in store.keys(f"{INSIGHTS_PREFIX}/") if key >= first]


# --- report ------------------------------------------------------------------------------------

def _line(label: str, day: Sequence[Mapping[str, Any]], now: datetime) -> str:
    live = any(now - story["at"] < LIFETIME for story in day)
    with_numbers = [story for story in day if story.get("metrics")]
    notes, numbers = [], []
    for name, metric in (("erişim", "reach"), ("görüntülenme", "views")):
        values = [story["metrics"][metric] for story in with_numbers if metric in story["metrics"]]
        if values:
            numbers.append(f"{name} ort. {round(mean(values), 1):g}")
    for name, metric in (("profil ziyareti", "profile_visits"), ("takip", "follows")):
        values = [story["metrics"][metric] for story in with_numbers if metric in story["metrics"]]
        if values:
            numbers.append(f"{name} {sum(values):g}")
    if numbers:
        notes.append(", ".join(numbers))
    reached = [story for story in with_numbers if "reach" in story["metrics"]]
    if reached:
        best = max(reached, key=lambda story: story["metrics"]["reach"])
        name = _plain(best["title"]) if best.get("title") else (
            f"[Story]({best['permalink']})" if best.get("permalink") else "Story")
        notes.append(f"en çok erişen: {name} ({best['metrics']['reach']:g})")
    few = sum(story.get("state") == "too_few_viewers" for story in day)
    missing = len(day) - len(with_numbers) - few
    early = 0 if live else sum(story["age_hours"] < FINAL_AGE_HOURS for story in with_numbers)
    if few:
        notes.append(f"{few} Story'yi 5'ten az kişi gördü, Meta sayı vermiyor")
    if missing:
        notes.append(f"{missing} Story'nin ölçümü yok")
    if early:
        notes.append(f"{early} Story'nin son ölçümü {FINAL_AGE_HOURS}. saatten önce")
    return f"- Story, {label} ({len(day)} paylaşım, {'henüz yayında' if live else 'sonuç'}): {'; '.join(notes)}."


def report_lines(readings: Sequence[Mapping[str, Any]], posted: Sequence[Mapping[str, Any]],
                 titles: Mapping[str, str], now: datetime) -> list[str]:
    """One line for the last report day so far and one for the day before, whose 24 hours are over.

    ``posted`` are the publication records: a Story that was posted but never measured is counted
    and named, so a collector that stopped working shows up here.
    """
    stories: dict[str, dict[str, Any]] = {
        row["media_id"]: {"at": published_at(row), "title": titles.get(row["id"]) or row.get("title")}
        for row in posted if row.get("media_id")}
    for row in readings:
        stories.setdefault(row["media_id"], {}).update(
            at=datetime.fromisoformat(row["published_at"]), permalink=row.get("permalink"), metrics=row["metrics"],
            age_hours=row["age_hours"], state=row["state"])
    start, end = report_day(now)
    day = timedelta(days=1)
    lines = []
    for label, low, high in (("son 24 saat", start, end), ("önceki 24 saat", start - day, end - day)):
        found = [story for story in stories.values() if low <= story["at"] < high]
        if found:
            lines.append(_line(label, found, now))
    return lines


def daily_lines(now: datetime, store: StoryStore | None = None) -> list[str]:
    """The Story lines of the daily report, read from the private state."""
    store = store or StoryStore()
    since = report_day(now)[0] - timedelta(days=1)
    titles = {story.work_id: story.title for story in store.plan()}
    return report_lines(stored(store, since), _posted(store, since), titles, now)
