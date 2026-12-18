"""Reach and saves in the daily and weekly reports (owner decision 2026-12-18)."""
from datetime import datetime, timedelta, timezone

from src.audience_summary import audience_line, audience_summary, audience_table
from src.feed_daily_report import build_daily_report, render_daily_markdown

NOW = datetime(2026, 12, 18, 5, tzinfo=timezone.utc)


def _pub(index, age_hours, theme):
    return {"id": f"p-{index}", "media_id": f"m-{index}", "type": "carousel",
            "artwork_ids": [f"aic_{index}", f"met_{index}"], "carousel_theme": theme,
            "posted_at": (NOW - timedelta(hours=age_hours)).isoformat()}


def _snap(pub, reach, saved, target=24):
    captured = datetime.fromisoformat(pub["posted_at"]) + timedelta(hours=target)
    return {"publication_id": pub["id"], "media_id": pub["media_id"], "target_age_hours": target,
            "captured_at": captured.isoformat(), "metrics": {"reach": reach, "saved": saved, "shares": 1}}


def _week():
    pubs = [_pub(i, 30 + i * 12, f"Theme {i}") for i in range(5)] + [_pub(9, 10 * 24, "Old")]
    reach = [120, 80, 300, 40, 150]
    snaps = [_snap(p, r, s) for p, r, s in zip(pubs, reach, [3, 1, 9, 0, 2])] + [_snap(pubs[-1], 999, 99)]
    return pubs, snaps


def test_week_summary_compares_posts_at_the_same_age_and_ranks_by_reach():
    pubs, snaps = _week()
    summary = audience_summary(pubs, snaps, now=NOW)
    assert summary["published"] == 5 and summary["measured"] == 5  # the 10-day-old post is out
    assert summary["reach_mean"] == 138.0 and summary["saves_mean"] == 3.0
    assert summary["save_rate"] == round(15 / 690, 4)
    assert [p["title"] for p in summary["best"]] == ["Theme 2", "Theme 4", "Theme 0"]
    assert [p["title"] for p in summary["worst"]] == ["Theme 3", "Theme 1", "Theme 0"]


def test_daily_line_and_weekly_table():
    pubs, snaps = _week()
    summary = audience_summary(pubs, snaps, now=NOW)
    line = audience_line(summary)
    assert line.startswith("- İzleyici (son 7 gün, 24. saat, 5/5 gönderi): ortalama erişim 138, kaydetme 3")
    assert line.endswith("en çok erişen: Theme 2 (300).")
    table = "\n".join(audience_table(summary))
    assert "| En iyi | Theme 2 | 300 | 9 | 1 | 0 |" in table and "| En kötü | Theme 3 | 40 | 0 | 1 | 0 |" in table


def test_no_measurement_yet_is_said_plainly_and_missing_insights_leave_no_line():
    pubs = [_pub(0, 5, "Fresh")]
    assert audience_line(audience_summary(pubs, [], now=NOW)) == \
        "- İzleyici: son 7 günde 1 gönderi, 24. saat ölçümü olan yok."
    assert audience_line(None) is None
    assert "Bu hafta karşılaştırılabilir ölçüm yok." in "\n".join(audience_table(None))


def test_daily_report_carries_the_audience_line():
    pubs, snaps = _week()
    report = build_daily_report(now=NOW, history=pubs, stock={"stock_days": 9, "ready_count": 36},
                                production=None, brake=None, schedule={"status": "READY"},
                                audience=audience_summary(pubs, snaps, now=NOW))
    assert "- İzleyici (son 7 gün" in render_daily_markdown(report)


def test_post_without_theme_shows_its_time_and_link():
    pub = {**_pub(0, 30, ""), "permalink": "https://www.instagram.com/p/X/"}
    summary = audience_summary([pub], [_snap(pub, 10, 0)], now=NOW)
    assert summary["best"][0]["title"] == "[2026-12-16 23:00 UTC](https://www.instagram.com/p/X/)"
