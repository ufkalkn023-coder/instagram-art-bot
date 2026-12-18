"""What the audience did with recent posts, for the daily and weekly reports (owner decision 2026-12-18).

Until now the reports counted production (queue, gate, library) but never reach or saves, so a
decision like four posts a day could not be judged. This reads the stored Insights windows
(``src/feed_analytics.py``) and summarises the posts published in the last ``days`` days at one
target age, by default the 24-hour window, so that every post is compared at the same age.
Read-only: no collection and no API call.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from statistics import mean
from typing import Any

from src.feed_analytics import build_feed_analytics_report
from src.insights_storage import parse_aware_timestamp

TARGET_AGE_HOURS = 24


def _title(row: Mapping[str, Any]) -> str:
    """The post's theme when history has one; else its time and Instagram link (history rows of
    the autonomous Feed carry no theme), else its id."""
    from src.feed_daily_report import publication_title

    title = publication_title(row)
    if title == str(row.get("id") or "") and row.get("permalink"):
        return f"[{str(row.get('posted_at') or '')[:16].replace('T', ' ')} UTC]({row['permalink']})"
    return title


def audience_summary(publications: Sequence[Mapping[str, Any]], snapshots: Sequence[Mapping[str, Any]], *,
                     now: datetime, days: int = 7, target_age_hours: int = TARGET_AGE_HOURS,
                     limit: int = 3) -> dict[str, Any]:
    """Posts of the last ``days`` days measured at ``target_age_hours``: means, best and worst by reach."""
    report = build_feed_analytics_report({"publications": list(publications)}, list(snapshots), now=now)
    start = now - timedelta(days=days)
    by_id = {str(p.get("id")): p for p in publications if isinstance(p, Mapping)}
    posts = []
    for row in report["windows"]:
        posted = parse_aware_timestamp(row["posted_at"])
        if (row["target_age_hours"] != target_age_hours or not row["comparable"] or posted is None
                or not start <= posted < now or "reach" not in row["metrics"]):
            continue
        metrics = row["metrics"]
        reach = int(metrics["reach"])
        saves = int(metrics.get("saved") or 0)
        posts.append({"publication_id": row["publication_id"], "posted_at": row["posted_at"],
                      "title": _title(by_id.get(row["publication_id"], {})), "reach": reach, "saves": saves,
                      "shares": int(metrics.get("shares") or 0), "follows": int(metrics.get("follows") or 0)})
    published = sum(1 for p in publications if isinstance(p, Mapping)
                    and (at := parse_aware_timestamp(p.get("posted_at"))) is not None and start <= at < now)
    ranked = sorted(posts, key=lambda p: (-p["reach"], p["posted_at"]))
    total_reach = sum(p["reach"] for p in posts)
    return {
        "days": days, "target_age_hours": target_age_hours,
        "published": published, "measured": len(posts),
        "reach_mean": round(mean(p["reach"] for p in posts), 1) if posts else None,
        "saves_mean": round(mean(p["saves"] for p in posts), 2) if posts else None,
        "save_rate": round(sum(p["saves"] for p in posts) / total_reach, 4) if total_reach else None,
        "follows": sum(p["follows"] for p in posts),
        "best": ranked[:limit],
        "worst": list(reversed(ranked[-limit:])) if len(ranked) > limit else [],
    }


def audience_line(summary: Mapping[str, Any] | None) -> str | None:
    """One Turkish line for the daily report, or None when there is nothing to say."""
    if not summary:
        return None
    if not summary.get("measured"):
        return (f"- İzleyici: son {summary['days']} günde {summary.get('published', 0)} gönderi, "
                f"{summary['target_age_hours']}. saat ölçümü olan yok.")
    best = summary["best"][0]
    rate = summary.get("save_rate")
    return (f"- İzleyici (son {summary['days']} gün, {summary['target_age_hours']}. saat, "
            f"{summary['measured']}/{summary['published']} gönderi): ortalama erişim {summary['reach_mean']:g}, "
            f"kaydetme {summary['saves_mean']:g}" + (f" (oran %{rate * 100:.1f})" if rate is not None else "")
            + f", takip {summary['follows']}; en çok erişen: {best['title']} ({best['reach']}).")


def audience_table(summary: Mapping[str, Any] | None) -> list[str]:
    """Best and worst posts by reach as Markdown lines for the weekly report."""
    if not summary or not summary.get("measured"):
        return ["## En iyi ve en kötü gönderiler", "", "Bu hafta karşılaştırılabilir ölçüm yok."]
    lines = ["## En iyi ve en kötü gönderiler", "",
             f"{summary['target_age_hours']}. saat ölçümü, {summary['measured']} gönderi; "
             f"ortalama erişim {summary['reach_mean']:g}, kaydetme {summary['saves_mean']:g}.", "",
             "| | Gönderi | Erişim | Kaydetme | Paylaşım | Takip |", "|---|---|---|---|---|---|"]
    for label, rows in (("En iyi", summary["best"]), ("En kötü", summary["worst"])):
        for row in rows:
            title = str(row["title"]).replace("|", "/")
            lines.append(f"| {label} | {title} | {row['reach']} | {row['saves']} | {row['shares']} | {row['follows']} |")
    return lines
