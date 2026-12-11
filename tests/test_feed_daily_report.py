"""Daily Feed report and the publication half of the safety brake (2026-12-11)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.feed_daily_report import (
    build_daily_report,
    publication_brake_needed,
    publication_title,
    render_daily_markdown,
    update_publication_streak,
)

NOW = datetime(2026, 12, 18, 23, 40, tzinfo=timezone.utc)


def _report(**overrides):
    inputs = {
        "now": NOW,
        "history": [{"id": "p1", "posted_at": "2026-12-18T18:02:00Z", "carousel_theme": "A song that left Rome",
                     "permalink": "https://www.instagram.com/p/ABC/"},
                    {"id": "p0", "posted_at": "2026-12-16T18:02:00Z", "carousel_theme": "Old"}],
        "stock": {"stock_days": 9, "ready_count": 9},
        "production": {"last_run_at": "2026-12-18T06:00:00+00:00", "runs": [
            {"started_at": "2026-12-18T06:00:00+00:00", "attempts": 3, "gate_failures": 1,
             "failure_reasons": {"rights": 1}, "approved": [{"title": "X"}, {"title": "Y"}]}]},
        "brake": {"engaged": False},
        "schedule": {"status": "WAITING_WINDOW"},
        "library": {"finished_at": "2026-12-18T05:30:00+00:00", "promote": {"checked": 11800, "promoted": 2350},
                    "library": {"publish_ready": 7650, "remaining": 24900}, "topics_now_ready": []},
    }
    inputs.update(overrides)
    return build_daily_report(**inputs)


def test_clean_day_lists_post_stock_gate_and_no_problem():
    report = _report()
    text = render_daily_markdown(report)
    assert [p["title"] for p in report["published"]] == ["A song that left Rome"]
    assert "https://www.instagram.com/p/ABC/" in text
    assert "9 günlük onaylı stok" in text
    assert "kalite kapısından 1 paket düştü" in text and "hak/lisans 1" in text
    assert text.rstrip().endswith("Bugün sorun yok.")


def test_no_publication_silent_production_and_low_stock_are_problems():
    report = _report(history=[], stock={"stock_days": 2, "ready_count": 2},
                     production={"last_run_at": (NOW - timedelta(hours=49)).isoformat(), "runs": []})
    text = render_daily_markdown(report)
    assert "Son 24 saatte yayın yok" in text and "48 saattir" in text and "2 günlük stok" in text
    assert "Bugün sorun yok" not in text


def test_engaged_brake_is_reported_with_release_steps():
    text = render_daily_markdown(_report(brake={"engaged": True, "reason": "GATE_FAILED_CONSECUTIVELY",
                                                "detail": "3 packages in a row failed the gate"}))
    assert "Güvenlik freni devrede" in text and "release-brake" in text


def test_title_falls_back_to_caption_then_id():
    assert publication_title({"caption": "Silk sheen and ruffs. More text."}) == "Silk sheen and ruffs"
    assert publication_title({"id": "pub-9"}) == "pub-9"


def test_streak_counts_once_per_day_and_brakes_after_two_days():
    first = update_publication_streak(None, published_today=False, today="2026-12-17")
    assert first["days_without_publication"] == 1 and not publication_brake_needed(first)
    same_day = update_publication_streak(first, published_today=False, today="2026-12-17")
    assert same_day == first  # a manual re-run does not double count
    second = update_publication_streak(first, published_today=False, today="2026-12-18")
    assert publication_brake_needed(second)
    assert update_publication_streak(second, published_today=True, today="2026-12-19")["days_without_publication"] == 0


def test_workflow_runs_after_window_library_job_and_autopilot_with_issue_permission():
    # 05:00 UTC = 08:00 Istanbul: after the 17:17-23:17 UTC window, the nightly library job and
    # the 07:15 Istanbul (04:15 UTC) autopilot run.
    text = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "feed_daily_report.yml").read_text()
    assert 'cron: "0 5 * * *"' in text
    assert "issues: write" in text and "--apply-brake" in text
    assert "contents: read" in text and "contents: write" not in text


def test_library_line_shows_checked_promoted_and_remaining():
    text = render_daily_markdown(_report())
    assert ("- Kütüphane: 7.650 publish_ready; son gece 11.800 eser kontrol edildi, 2.350 terfi etti; "
            "kalan 24.900.") in text
    assert text.rstrip().endswith("Bugün sorun yok.")


def test_library_line_names_topics_that_reached_min_works():
    library = {"finished_at": "2026-12-18T05:30:00+00:00", "promote": {"checked": 10, "promoted": 2},
               "library": {"publish_ready": 5, "remaining": 0}, "topics_now_ready": ["goya-prints", "vermeer"]}
    assert "Yeterli esere ulaşan konu (2): goya-prints, vermeer." in render_daily_markdown(_report(library=library))


def test_silent_library_job_is_a_problem():
    stale = {"finished_at": (NOW - timedelta(hours=49)).isoformat(), "promote": {}, "library": {}}
    report = _report(library=stale)
    assert any("Kütüphane gece görevi 48 saattir" in p for p in report["problems"])


def test_missing_library_summary_is_a_problem_but_not_called_silent():
    # No summary at all (job never ran, or its R2 write failed) is not "silent for 48 h".
    report = _report(library=None)
    problems = [p for p in report["problems"] if "Kütüphane" in p]
    assert len(problems) == 1
    assert "hiç özet" in problems[0] and "48 saattir" not in problems[0]
    assert "gece görevinden özet yok" in render_daily_markdown(_report(library=None))
