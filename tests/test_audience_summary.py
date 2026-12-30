"""Reach and saves in the daily and weekly reports (owner decision 2026-12-18)."""
import json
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


def test_cadence_comparison_reports_each_arm_and_marks_the_running_one():
    from src.audience_summary import cadence_comparison, cadence_line

    pubs, snaps = _week()
    experiment = {"name": "t", "arms": [
        {"name": "1/gün", "posts_per_day": 1, "start": (NOW - timedelta(days=3)).isoformat(),
         "end": (NOW - timedelta(hours=60)).isoformat()},
        {"name": "4/gün", "posts_per_day": 4, "start": (NOW - timedelta(hours=60)).isoformat(),
         "end": (NOW + timedelta(days=4)).isoformat()},
        {"name": "later", "start": (NOW + timedelta(days=5)).isoformat(), "end": (NOW + timedelta(days=9)).isoformat()}]}
    result = cadence_comparison(pubs, snaps, now=NOW, experiment=experiment)
    first, second = result["arms"]
    assert [a["name"] for a in result["arms"]] == ["1/gün", "4/gün"]  # the future arm is left out
    assert (first["published"], first["measured"], first["running"]) == (1, 1, False)  # the 66 h old post
    assert (second["published"], second["running"]) == (3, True) and second["reach_mean"] == 166.7
    line = cadence_line(result)
    assert line.startswith("- Sıklık denemesi (24. saat): 1/gün: 1/1 gönderi") and "4/gün (sürüyor)" in line


def test_no_experiment_before_it_starts():
    from src.audience_summary import cadence_comparison, cadence_line

    future = {"arms": [{"name": "x", "start": (NOW + timedelta(days=1)).isoformat(),
                        "end": (NOW + timedelta(days=2)).isoformat()}]}
    assert cadence_comparison([], [], now=NOW, experiment=future) is None and cadence_line(None) is None


def test_daily_report_flags_a_schedule_that_is_not_on_the_running_arm():
    from src.audience_summary import cadence_comparison

    experiment = {"arms": [
        {"name": "1/gün", "cadence": "daily_once_utc1717", "start": (NOW - timedelta(days=8)).isoformat(),
         "end": (NOW - timedelta(days=1)).isoformat()},
        {"name": "4/gün", "cadence": "six_hourly_utc17", "start": (NOW - timedelta(days=1)).isoformat(),
         "end": (NOW + timedelta(days=6)).isoformat()}]}
    cadence = cadence_comparison([], [], now=NOW, experiment=experiment)
    stale = build_daily_report(now=NOW, history=[], stock={}, production=None, brake=None,
                               schedule={"status": "READY", "cadence": "daily_once_utc1717"}, cadence=cadence)
    assert any("'4/gün' kolunda (six_hourly_utc17)" in p for p in stale["problems"])
    switched = build_daily_report(now=NOW, history=[], stock={}, production=None, brake=None,
                                  schedule={"status": "READY", "cadence": "six_hourly_utc17"}, cadence=cadence)
    assert not any("Sıklık denemesi" in p for p in switched["problems"])


def test_a_closed_experiment_reports_nothing_and_asks_for_no_switch():
    from src.audience_summary import CADENCE_EXPERIMENT, cadence_comparison

    stored = json.loads(CADENCE_EXPERIMENT.read_text(encoding="utf-8"))
    second = datetime.fromisoformat(stored["arms"][1]["start"].replace("Z", "+00:00")) + timedelta(days=1)
    assert cadence_comparison([], [], now=second) is None  # the stored experiment is closed
    running = cadence_comparison([], [], now=second, experiment={k: v for k, v in stored.items() if k != "closed"})
    assert running["active_cadence"] == "six_hourly_utc17"  # without the decision the report would ask for it


def test_cover_arms_are_matched_by_artwork_set_and_compared():
    from src.audience_summary import cover_arms_by_publication, cover_comparison, cover_line

    pubs, snaps = _week()
    queue = [{"id": f"q-{i}", "content": {"artworks": [{"id": f"aic_{i}"}, {"id": f"met_{i}"}],
                                          "publication_metadata": {"cover_experiment": {"arm": arm}}}}
             for i, arm in ((0, "v2"), (1, "control"), (2, "v2"))]
    queue.append({"id": "q-x", "content": json.dumps({"artworks": [{"id": "other"}]})})
    arms = cover_arms_by_publication(pubs, queue)
    assert arms == {"p-0": "v2", "p-1": "control", "p-2": "v2"}
    result = cover_comparison(pubs, snaps, arms, now=NOW, since=(NOW - timedelta(days=7)).isoformat())
    by_arm = {row["arm"]: row for row in result["arms"]}
    assert by_arm["v2"]["measured"] == 2 and by_arm["v2"]["reach_mean"] == 210.0  # 120 and 300
    assert by_arm["control"]["reach_mean"] == 80.0
    assert cover_line(result).startswith("- Kapak denemesi (24. saat): control: 1/1 gönderi")
    assert cover_comparison(pubs, snaps, {}, now=NOW) is None
