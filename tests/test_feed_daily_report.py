"""Daily Feed report and the publication half of the safety brake (2026-12-11)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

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


def test_workflow_runs_after_window_library_job_and_autopilot():
    # 05:00 UTC = 08:00 Istanbul: after the 17:17-23:17 UTC window, the nightly library job and
    # the 07:15 Istanbul (04:15 UTC) autopilot run.
    text = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "feed_daily_report.yml").read_text()
    assert 'cron: "0 5 * * *"' in text
    assert "issues: write" in text and "--apply-brake" in text
    assert "contents: read" in text and "contents: write" not in text


def test_mac_report_tick_runs_the_report_once_per_day():
    import yaml

    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github" / "workflows"
                               / "feed_daily_report.yml").read_text())
    assert workflow["on"]["repository_dispatch"] == {"types": ["daily-report-tick"]}
    checkout, first, *rest = workflow["jobs"]["report"]["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert first["id"] == "today" and first["if"] == "github.event_name != 'workflow_dispatch'"
    *work, notice = rest
    assert all("steps.today.outputs.posted != 'true'" in step["if"] for step in work)
    assert notice["if"] == "failure() && steps.send.outcome == 'failure'"
    # The skip check looks for the heading the renderer writes; keep the two in step.
    heading = render_daily_markdown(_report()).splitlines()[0]
    assert heading.startswith("## Artfolio günlük rapor · ")
    assert '--heading "## Artfolio günlük rapor · $(date -u +%F)"' in first["run"]


def test_library_line_shows_checked_added_and_remaining():
    text = render_daily_markdown(_report())  # a summary from before the "night" counts
    assert ("- Kütüphane: Feed'in kullanabileceği 7.650 eser hazır; son gece 11.800 eser kontrol edildi, "
            "2.350 eser eklendi; kalan 24.900.") in text
    assert text.rstrip().endswith("Bugün sorun yok.")


def test_library_line_counts_the_whole_night_and_says_why_nothing_was_collected():
    library = {"finished_at": "2026-12-18T05:30:00+00:00", "promote": {"checked": 10, "promoted": 2},
               "night": {"checked": 4010, "added": 1900}, "library": {"publish_ready": 51000, "remaining": 39000},
               "collect": {"status": "skipped_backlog", "accepted": 0, "waiting": 38975}}
    text = render_daily_markdown(_report(library=library))
    assert "4.010 eser kontrol edildi, 1.900 eser eklendi" in text
    assert "Denetim sırasında 38.975 eser var, bu yüzden yeni eser toplanmadı." in text
    library["collect"] = {"status": "completed", "accepted": 1500, "waiting": 100}
    assert "toplanmadı" not in render_daily_markdown(_report(library=library))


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


def test_a_day_github_never_ran_the_publish_step_does_not_count_toward_the_brake():
    first = update_publication_streak(None, published_today=False, today="2026-12-11")
    assert first["days_without_publication"] == 1
    missed = update_publication_streak(first, published_today=False, today="2026-12-12", attempted=False)
    assert missed["days_without_publication"] == 1 and missed["scheduler_missed_days"] == 1
    assert not publication_brake_needed(missed)
    unknown = update_publication_streak(missed, published_today=False, today="2026-12-13", attempted=None)
    assert publication_brake_needed(unknown)  # unreadable evidence still counts
    assert update_publication_streak(unknown, published_today=True, today="2026-12-14") == {
        "last_report_date": "2026-12-14", "days_without_publication": 0, "scheduler_missed_days": 0}


def _runs_api(steps_by_run):
    def get(path, params=None):
        if path.endswith("/runs"):
            return {"total_count": len(steps_by_run), "workflow_runs": [{"id": i} for i in steps_by_run]}
        run_id = int(path.split("/")[2])
        return {"jobs": [{"steps": steps_by_run[run_id]}]}
    return get


def test_publish_step_evidence_from_the_actions_api():
    from datetime import datetime, timezone

    from scripts import report_feed_daily as rfd

    since = datetime(2026, 12, 11, 5, tzinfo=timezone.utc)
    skipped = [{"name": rfd.PUBLISH_STEP, "conclusion": "skipped"}]
    ran = [{"name": rfd.PUBLISH_STEP, "conclusion": "failure"}]
    kw = {"token": "t", "repository": "o/r"}
    assert rfd.publish_step_ran_since(since, get=_runs_api({1: skipped}), **kw) is False
    assert rfd.publish_step_ran_since(since, get=_runs_api({}), **kw) is False
    assert rfd.publish_step_ran_since(since, get=_runs_api({1: skipped, 2: ran}), **kw) is True
    assert rfd.publish_step_ran_since(since, get=_runs_api({1: skipped}), token="", repository="o/r") is None

    def broken(path, params=None):
        raise OSError("api down")
    assert rfd.publish_step_ran_since(since, get=broken, **kw) is None


def test_publish_step_name_matches_the_feed_workflow():
    from scripts import report_feed_daily as rfd

    text = (Path(__file__).resolve().parents[1] / ".github/workflows/instagram_bot.yml").read_text()
    assert f"- name: {rfd.PUBLISH_STEP}" in text


def test_worker_ticks_are_counted_from_the_run_titles():
    from datetime import datetime, timezone

    from scripts import report_feed_daily as rfd

    since = datetime(2026, 12, 12, 5, tzinfo=timezone.utc)
    kw = {"token": "t", "repository": "o/r"}
    seen = {}

    def api(titles):
        def get(path, params=None):
            seen.update(params or {})
            return {"workflow_runs": [{"display_title": t} for t in titles]}
        return get

    worker = "Instagram Art Bot Scheduler via cloudflare-worker"
    assert rfd.worker_ticks_since(since, get=api([worker, "Instagram Art Bot Scheduler", worker]), **kw) == 2
    assert seen["event"] == "repository_dispatch" and seen["created"] == ">=2026-12-12T05:00:00Z"
    assert rfd.worker_ticks_since(since, get=api(["Instagram Art Bot Scheduler"]), **kw) == 0
    assert rfd.worker_ticks_since(since, get=api([worker]), token="", repository="o/r") is None

    def broken(path, params=None):
        raise OSError("api down")
    assert rfd.worker_ticks_since(since, get=broken, **kw) is None


# ------------------------------------------------------------------ Claude spec writer (2026-12-14)
def _writer(state="ok", at="2026-12-18T01:30:00+00:00", **run):
    return {"last_run_at": at, "runs": [{"started_at": at, "finished_at": at, "state": state, "topics_planned": 8,
                                         "promoted": ["a-01", "b-01", "c-01"],
                                         "review_rejected": [{"key": "d-01", "reasons": ["x"]}],
                                         "code_floor_rejected": [{"file": "e-01.json", "failures": ["y"]}], **run}]}


def test_spec_writer_line_counts_the_night():
    text = render_daily_markdown(_report(spec_writer=_writer()))
    assert "- Spec yazarı: 8 konu denendi, 3 spec onaylandı, 1 inceleme reddi, 1 kod kontrolü reddi." in text
    assert "Bugün sorun yok." in text


def test_spec_writer_owner_actions_and_silence_are_problems():
    login = _report(spec_writer=_writer(state="not_logged_in"))
    assert any("claude" in p and "oturum" in p for p in login["problems"])
    limit = _report(spec_writer=_writer(state="usage_limit"))
    assert any("limit" in p for p in limit["problems"])
    stale = _report(spec_writer=_writer(at="2026-12-15T01:30:00+00:00"))
    assert any("Spec yazarı 48 saattir" in p for p in stale["problems"])


def test_spec_writer_skip_and_absence():
    skipped = _writer(state="skipped_stock_ok", promoted=[], review_rejected=[], code_floor_rejected=[])
    assert "- Spec yazarı: stok yeterli, bu gece yazılmadı." in render_daily_markdown(_report(spec_writer=skipped))
    report = _report()  # never installed: no line, no problem
    assert "Spec yazarı" not in render_daily_markdown(report) and report["problems"] == []


def test_infra_failures_and_spec_skips_have_their_own_lines_and_leave_the_pass_rate():
    production = {"last_run_at": "2026-12-18T06:00:00+00:00", "runs": [
        {"started_at": "2026-12-18T06:00:00+00:00", "attempts": 5, "gate_failures": 1,
         "failure_reasons": {"production_error": 1}, "approved": [{"title": "X"}, {"title": "Y"}],
         "infra_failures": ["fragonard-01", "gauguin-01"], "spec_skips": ["cassatt-02"]}]}
    report = _report(production=production)
    text = render_daily_markdown(report)
    assert report["production"]["pass_rate"] == 0.667  # 2 of the 3 judged attempts
    assert "Altyapı: 2 deneme R2/ağ hatasıyla yarım kaldı; frene sayılmadı" in text
    assert "Atlanan spec (1, dosyası değişene kadar denenmez): cassatt-02." in text


def test_queue_sync_line_names_what_was_cleaned_and_stays_quiet_otherwise():
    def run(**sync):
        return {"last_run_at": "2026-12-18T06:00:00+00:00", "runs": [
            {"started_at": "2026-12-18T06:00:00+00:00", "attempts": 0, "gate_failures": 0, "approved": [],
             "queue_sync": sync}]}

    text = render_daily_markdown(_report(production=run(
        mirrored=2, released=["pkg-1", "pkg-2"], withdrawn_from_r2=["pkg-3"], approved_not_in_r2=["pkg-4"],
        dropped_in_r2=["pkg-5: protected_artwork"])))
    assert ("- Kuyruk eşitleme: R2'ye ulaşmamış 2 yerel kayıt temizlendi (pkg-1, pkg-2); "
            "reddedilmiş 1 paket yayın kuyruğundan çekildi (pkg-3); "
            "onaylı 1 paket yayın kuyruğunda yok (pkg-4); "
            "onaylı 1 paket yayımlanmadan elendi (pkg-5: protected_artwork).") in text
    assert "- Kuyruk eşitleme: yapılamadı (RuntimeError)" in render_daily_markdown(
        _report(production=run(error="RuntimeError")))
    assert "Kuyruk eşitleme" not in render_daily_markdown(_report(production=run(mirrored=3)))


def test_open_outcomes_and_a_stalled_autopilot_are_problems():
    stalled = {"last_run_at": "2026-12-18T06:00:00+00:00", "runs": [
        {"started_at": "2026-12-18T06:00:00+00:00", "action": "waiting_for_queue", "attempts": 0, "gate_failures": 0,
         "approved": [], "notes": ["queue not ready for additions: X"]}]}
    text = render_daily_markdown(_report(production=stalled, stock={"stock_days": 9, "ready_count": 9,
                                                                    "unsettled": ["pkg-1"]}))
    assert "yayın sonucu belirsiz 1 paket var (pkg-1)" in text
    assert "kuyruk durumunu okuyamadığı için üretim yapmadı: queue not ready for additions: X" in text
    assert "bugün yeni paket gerekmedi" not in text and "Bugün sorun yok" not in text


def _days_runs(*actions):
    return {"last_run_at": "2026-12-18T06:00:00+00:00", "runs": [
        {"started_at": f"2026-12-18T0{i}:00:00+00:00", "action": a, "attempts": 0, "gate_failures": 0,
         "approved": [], "notes": ["ReadTimeoutError"]} for i, a in enumerate(actions, start=4)]}


def test_idle_production_names_its_real_reason():
    def text(*actions):
        return render_daily_markdown(_report(production=_days_runs(*actions)))
    crashed = text("stock_ok", "crashed")
    assert "1 kez yarıda çöktü, son neden: ReadTimeoutError" in crashed and "Üretim: son çalışma yarıda çöktü." in crashed
    assert "yarıda çöktü" in text("crashed", "stock_ok") and "bugün yeni paket gerekmedi" in text("crashed", "stock_ok")
    assert "başka bir ağır iş kilidi tutuyordu" in text("busy", "busy")
    assert "ağır iş kilidi" not in text("busy", "stock_ok")
    assert "sırada hazır spec yok" in text("waiting_for_specs") and text("stock_ok").rstrip().endswith("Bugün sorun yok.")


@pytest.mark.parametrize("state", ["claude_error", "timeout", "crashed"])
def test_any_failed_spec_writer_run_is_a_problem(state):
    assert any(f"({state})" in p for p in _report(spec_writer=_writer(state=state))["problems"])
    assert _report(spec_writer=_writer(state="skipped_stock_ok"))["problems"] == []
