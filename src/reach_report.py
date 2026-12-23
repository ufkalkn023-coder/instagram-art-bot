"""What Reels and Stories reached, for the daily report.

No report measured either of them, and the Reel list went unread for a month without a word. So
every part here is read on its own, a part that fails says so in its line, and an old Reel list is
reported as a problem.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from src import reach_split, story_insights
from src.insights_storage import InsightsStorage, parse_aware_timestamp
from src.story_highlights import _plain
from src.story_schedule import StoryStore

REEL_WINDOW = timedelta(hours=48)  # yesterday's Reel so far, and once more at its 24-hour measurement
MAX_REELS = 4
REEL_LIST_SILENT = timedelta(hours=24)
REEL_METRICS = (("erişim", "reach"), ("görüntülenme", "views"), ("ort. izleme", "ig_reels_avg_watch_time"),
                ("kaydetme", "saved"), ("paylaşım", "shares"), ("takip", "follows"))


def _reel_numbers(metrics: Mapping[str, Any]) -> list[str]:
    parts = []
    for name, metric in REEL_METRICS:
        value = metrics.get(metric)
        if value is None:
            continue
        if metric == "ig_reels_avg_watch_time":
            # Meta does not document the unit. A thousand or more can only be milliseconds.
            if value >= 1000:
                parts.append(f"{name} {value / 1000:.1f} sn")
        else:
            parts.append(f"{name} {value:g}")
    return parts


def reel_lines(document: Mapping[str, Any], snapshots: Sequence[Mapping[str, Any]], now: datetime) -> list[str]:
    """One line per Reel of the last 48 hours, newest first, with the age of its newest reading."""
    recent = [(at, row) for row in document["associations"]
              if (at := parse_aware_timestamp(row["published_at"])) is not None and now - REEL_WINDOW <= at <= now]
    recent.sort(key=lambda item: item[0], reverse=True)
    lines = []
    for _, row in recent[:MAX_REELS]:
        name = _plain(row.get("title") or "Reel").replace("(", " ").replace(")", " ")
        link = f"[{name}]({row['permalink']})" if row.get("permalink") else name
        readings = [item for item in snapshots if item.get("media_id") == row["instagram_media_id"] and item.get("metrics")]
        newest = max(readings, key=lambda item: item["captured_at"], default=None)
        numbers = _reel_numbers(newest["metrics"]) if newest else []
        lines.append(f"- Reel: {link}, " + (
            f"{newest['actual_age_hours']:.0f}. saatte {', '.join(numbers)}." if numbers else "henüz ölçüm yok."))
    if len(recent) > MAX_REELS:
        lines.append(f"- … ve {len(recent) - MAX_REELS} Reel daha.")
    return lines or ["- Reel: son 48 saatte paylaşılmadı."]


def reel_list_problem(document: Mapping[str, Any], now: datetime) -> str | None:
    checked = parse_aware_timestamp(document.get("media_checked_at"))
    if checked is not None and now - checked <= REEL_LIST_SILENT:
        return None
    since = "henüz hiç okunmadı" if checked is None else "24 saattir okunamadı"
    return f"Hesaptaki Reel listesi {since}; yeni Reels ölçülmüyor (Actions: Instagram Insights Collector)."


def reach_section(now: datetime, storage: Callable[[], Any] = InsightsStorage,
                  state: Callable[[], Any] = StoryStore) -> dict[str, list[str]]:
    """Report lines and problems. A part that cannot be read becomes one line, never an error."""
    lines: list[str] = []
    problems: list[str] = []

    def reels() -> list[str]:
        store = storage()
        document = store.load_associations()[0]
        problem = reel_list_problem(document, now)
        found = reel_lines(document, store.load_all_snapshots(), now)
        problems.extend([problem] if problem else [])
        return found

    for name, read in (("Reel ölçümleri", reels),
                       ("Story ölçümleri", lambda: story_insights.daily_lines(now, state())),
                       ("Erişim ayrımı", lambda: [reach_split.split_line(reach_split.load(state()), now)])):
        try:
            lines += read()
        except Exception as error:  # noqa: BLE001 - optional lines must never cost the report or the brake
            lines.append(f"- {name} okunamadı ({type(error).__name__}).")
    return {"lines": lines, "problems": problems}
