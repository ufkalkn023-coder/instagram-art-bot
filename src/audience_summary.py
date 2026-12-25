"""What the audience did with recent posts, for the daily and weekly reports (owner decision 2026-12-18).

Until now the reports counted production (queue, gate, library) but never reach or saves, so a
decision like four posts a day could not be judged. This reads the stored Insights windows
(``src/feed_analytics.py``) and summarises the posts published in the last ``days`` days at one
target age, by default the 24-hour window, so that every post is compared at the same age.
Read-only: no collection and no API call.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from typing import Any

from src.feed_analytics import build_feed_analytics_report
from src.insights_storage import parse_aware_timestamp

TARGET_AGE_HOURS = 24
# Owner decision 2026-12-18: one week at one post a day, one week at four (ops/experiments/).
# Closed on 2026-12-23: the Feed stays at one a day.
CADENCE_EXPERIMENT = Path(__file__).resolve().parents[1] / "ops" / "experiments" / "cadence_2026_12.json"


def _title(row: Mapping[str, Any]) -> str:
    """The post's theme when history has one; else its time and Instagram link (history rows of
    the autonomous Feed carry no theme), else its id."""
    from src.feed_daily_report import publication_title

    title = publication_title(row)
    if title == str(row.get("id") or "") and row.get("permalink"):
        return f"[{str(row.get('posted_at') or '')[:16].replace('T', ' ')} UTC]({row['permalink']})"
    return title


def _measured_posts(publications: Sequence[Mapping[str, Any]], snapshots: Sequence[Mapping[str, Any]], *,
                    now: datetime, start: datetime, end: datetime, target_age_hours: int) -> tuple[list[dict], int]:
    """Posts published in [start, end) with a comparable ``target_age_hours`` window, and how many were published."""
    report = build_feed_analytics_report({"publications": list(publications)}, list(snapshots), now=now)
    by_id = {str(p.get("id")): p for p in publications if isinstance(p, Mapping)}
    posts = []
    for row in report["windows"]:
        posted = parse_aware_timestamp(row["posted_at"])
        if (row["target_age_hours"] != target_age_hours or not row["comparable"] or posted is None
                or not start <= posted < end or "reach" not in row["metrics"]):
            continue
        metrics = row["metrics"]
        posts.append({"publication_id": row["publication_id"], "posted_at": row["posted_at"],
                      "title": _title(by_id.get(row["publication_id"], {})), "reach": int(metrics["reach"]),
                      "saves": int(metrics.get("saved") or 0), "shares": int(metrics.get("shares") or 0),
                      "follows": int(metrics.get("follows") or 0)})
    published = sum(1 for p in publications if isinstance(p, Mapping)
                    and (at := parse_aware_timestamp(p.get("posted_at"))) is not None and start <= at < end)
    return posts, published


def audience_summary(publications: Sequence[Mapping[str, Any]], snapshots: Sequence[Mapping[str, Any]], *,
                     now: datetime, days: int = 7, target_age_hours: int = TARGET_AGE_HOURS,
                     limit: int = 3) -> dict[str, Any]:
    """Posts of the last ``days`` days measured at ``target_age_hours``: means, best and worst by reach."""
    posts, published = _measured_posts(publications, snapshots, now=now, start=now - timedelta(days=days),
                                       end=now, target_age_hours=target_age_hours)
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


def cadence_comparison(publications: Sequence[Mapping[str, Any]], snapshots: Sequence[Mapping[str, Any]], *,
                       now: datetime, experiment: Mapping[str, Any] | None = None,
                       target_age_hours: int = TARGET_AGE_HOURS) -> dict[str, Any] | None:
    """Each arm of the cadence experiment: posts, mean reach/saves at the same age, reach per day.

    None when there is no experiment, it has not started or the owner closed it. An arm still running is marked so;
    nothing here picks a winner, the owner reads the numbers.
    """
    if experiment is None:
        if not CADENCE_EXPERIMENT.is_file():
            return None
        experiment = json.loads(CADENCE_EXPERIMENT.read_text(encoding="utf-8"))
    if experiment.get("closed"):  # the owner decided: no comparison line and no reminder to switch arms
        return None
    arms = []
    active = next((arm for arm in experiment.get("arms") or ()
                   if (s := parse_aware_timestamp(arm["start"])) is not None
                   and (e := parse_aware_timestamp(arm["end"])) is not None and s <= now < e), None)
    for arm in experiment.get("arms") or ():
        start, end = parse_aware_timestamp(arm["start"]), parse_aware_timestamp(arm["end"])
        if start is None or end is None or start >= now:
            continue
        posts, published = _measured_posts(publications, snapshots, now=now, start=start, end=min(end, now),
                                           target_age_hours=target_age_hours)
        days = max((min(end, now) - start).total_seconds() / 86400, 1e-9)
        arms.append({"name": arm["name"], "posts_per_day": arm.get("posts_per_day"), "running": now < end,
                     "published": published, "measured": len(posts),
                     "reach_mean": round(mean(p["reach"] for p in posts), 1) if posts else None,
                     "saves_mean": round(mean(p["saves"] for p in posts), 2) if posts else None,
                     "follows": sum(p["follows"] for p in posts),
                     "reach_per_day": round(sum(p["reach"] for p in posts) / days, 1) if posts else None})
    return ({"name": experiment.get("name"), "target_age_hours": target_age_hours, "arms": arms,
             "active_arm": active.get("name") if active else None,
             "active_cadence": active.get("cadence") if active else None} if arms else None)


def cadence_mismatch(comparison: Mapping[str, Any] | None, schedule_cadence: str | None) -> str | None:
    """A problem line when the Feed schedule is not on the running arm's cadence (the switch
    between arms is an operator step, so the daily report is what reminds the owner)."""
    if not comparison or not comparison.get("active_cadence") or not schedule_cadence:
        return None
    if schedule_cadence == comparison["active_cadence"]:
        return None
    return (f"Sıklık denemesi şu an '{comparison['active_arm']}' kolunda ({comparison['active_cadence']}), "
            f"yayın takvimi {schedule_cadence}; geçiş için Claude'a söyleyin "
            "(scripts/manage_feed_schedule.py enable-continuous).")


def cadence_line(comparison: Mapping[str, Any] | None) -> str | None:
    """One Turkish line per report: each arm's numbers so far."""
    if not comparison:
        return None
    parts = []
    for arm in comparison["arms"]:
        label = arm["name"] + (" (sürüyor)" if arm["running"] else "")
        if not arm["measured"]:
            parts.append(f"{label}: {arm['published']} gönderi, ölçüm yok")
            continue
        parts.append(f"{label}: {arm['measured']}/{arm['published']} gönderi, erişim ort. {arm['reach_mean']:g}, "
                     f"kaydetme {arm['saves_mean']:g}, takip {arm['follows']}, günlük erişim {arm['reach_per_day']:g}")
    return f"- Sıklık denemesi ({comparison['target_age_hours']}. saat): " + "; ".join(parts) + "."


# Cover experiment (src/cover_experiment.py, owner decision 2026-12-18): the queue's
# publication_metadata carries the arm. History rows and queue entries have different ids,
# so a publication is matched to its queue entry by its set of artwork ids.
COVER_EXPERIMENT_START = "2026-12-18T12:00:00Z"


def cover_arms_by_publication(publications: Sequence[Mapping[str, Any]],
                              queue_packages: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    arms_by_works: dict[frozenset, str] = {}
    for package in queue_packages:
        content = package.get("content")
        if isinstance(content, str):
            content = json.loads(content)
        if not isinstance(content, Mapping):
            continue
        arm = ((content.get("publication_metadata") or {}).get("cover_experiment") or {}).get("arm")
        works = frozenset(str(a.get("id")) for a in content.get("artworks") or () if isinstance(a, Mapping))
        if arm and works:
            arms_by_works[works] = str(arm)
    return {str(p.get("id")): arms_by_works[works] for p in publications if isinstance(p, Mapping)
            and (works := frozenset(str(i) for i in p.get("artwork_ids") or ())) in arms_by_works}


def cover_comparison(publications: Sequence[Mapping[str, Any]], snapshots: Sequence[Mapping[str, Any]],
                     arms: Mapping[str, str], *, now: datetime, since: str = COVER_EXPERIMENT_START,
                     target_age_hours: int = TARGET_AGE_HOURS) -> dict[str, Any] | None:
    """Per arm: posts published since the experiment began, mean reach and saves at the same age."""
    start = parse_aware_timestamp(since)
    if not arms or start is None or now <= start:
        return None
    posts, _ = _measured_posts(publications, snapshots, now=now, start=start, end=now,
                               target_age_hours=target_age_hours)
    rows = []
    for arm in sorted(set(arms.values())):
        mine = [p for p in posts if arms.get(p["publication_id"]) == arm]
        rows.append({"arm": arm, "published": sum(1 for a in arms.values() if a == arm), "measured": len(mine),
                     "reach_mean": round(mean(p["reach"] for p in mine), 1) if mine else None,
                     "saves_mean": round(mean(p["saves"] for p in mine), 2) if mine else None})
    return {"target_age_hours": target_age_hours, "arms": rows}


def cover_line(comparison: Mapping[str, Any] | None) -> str | None:
    if not comparison:
        return None
    parts = [f"{row['arm']}: {row['measured']}/{row['published']} gönderi"
             + (f", erişim ort. {row['reach_mean']:g}, kaydetme {row['saves_mean']:g}" if row["measured"] else "")
             for row in comparison["arms"]]
    return f"- Kapak denemesi ({comparison['target_age_hours']}. saat): " + "; ".join(parts) + "."
