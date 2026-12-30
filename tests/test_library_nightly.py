"""Nightly library job: runtime budget, coverage overlay, summary for the daily report."""
import json
from pathlib import Path

import pytest

from scripts import collect_artwork_library as library_cli
from scripts import library_nightly
from scripts import refresh_library_coverage as coverage_cli
from src import library_collection as lc
from src import library_promotion as lp
from src.library_coverage import apply_coverage_overlay

ROOT = Path(__file__).resolve().parents[1]


def test_promotion_gets_the_night_minus_spent_time_and_tail_reserve():
    assert library_cli.nightly_promote_runtime(14400, 1800, 1800) == 10800
    assert library_cli.nightly_promote_runtime(14400, 14000, 1800) == 0.0


def _stub_steps(monkeypatch, calls):
    monkeypatch.setattr(lc, "collect", lambda conn, config, should_stop: {"status": "completed", "accepted": 3})
    monkeypatch.setattr(lc, "verify", lambda conn, **kw: {"status": "completed", "verified": 0})
    monkeypatch.setattr(lp, "promote", lambda conn, **kw: calls.append(kw) or {"checked": 5, "promoted": 2})
    monkeypatch.setattr(lp, "remeasure_excluded", lambda conn, **kw: {"recovered": 1})


def test_nightly_promotes_museums_before_wikidata_within_budget_and_writes_summary(tmp_path, monkeypatch, capsys):
    db = tmp_path / "lib.sqlite3"
    lc.open_library(db).close()
    monkeypatch.setattr(library_cli, "BACKUP_DIR", tmp_path / "backups")
    calls = []
    _stub_steps(monkeypatch, calls)
    out_path = tmp_path / "state" / "raw.json"
    assert library_cli.main(["--control-dir", str(tmp_path), "nightly", "--db", str(db), "--total-runtime", "600",
                             "--tail-reserve", "60", "--summary-out", str(out_path)]) == 0
    capsys.readouterr()
    (kw,) = calls
    assert kw["phases"] == ("weak_topics", "museums", "wikidata")
    assert 0 < kw["max_runtime_s"] <= 540
    summary = json.loads(out_path.read_text())
    assert summary["promote"] == {"checked": 5, "promoted": 2}
    assert summary["library"]["publish_ready"] == 0 and "remaining" in summary["library"]


def test_nightly_skips_promotion_when_the_budget_is_spent(tmp_path, monkeypatch, capsys):
    db = tmp_path / "lib.sqlite3"
    lc.open_library(db).close()
    monkeypatch.setattr(library_cli, "BACKUP_DIR", tmp_path / "backups")
    calls = []
    _stub_steps(monkeypatch, calls)
    assert library_cli.main(["--control-dir", str(tmp_path), "nightly", "--db", str(db), "--total-runtime", "10",
                             "--tail-reserve", "60"]) == 0
    capsys.readouterr()
    assert calls == []


def test_collection_never_outruns_tonights_verify():
    target = library_cli.nightly_collect_target
    assert target(1500, 4000, 42975) == 0
    assert target(1500, 4000, 4000) == 0
    assert target(1500, 4000, 3000) == 1000  # shrinks as the backlog nears one night of verify
    assert target(1500, 4000, 0) == 1500


def _waiting(db, n, museum="nga"):
    conn = lc.open_library(db)
    for i in range(n):
        cid = f"{museum}_{i}"
        conn.execute(
            "INSERT INTO normalized_artworks (artistic_technique_json, subjects_json, work_copyright_status, canonical_id, "
            "source_object_id, museum_name, museum_code, title, artist_name, creation_date, image_url, image_license, "
            "rights_state, archive_tier) VALUES ('[]', '[]', 'public_domain', ?, ?, ?, ?, 'T', 'A', '1660', 'https://x', 'CC0-1.0', "
            "'verified_open_usable', 'research_only')", (cid, cid, museum, museum))
        conn.execute("INSERT INTO collection_items (canonical_id, museum_code, stream, run_id, art_type, quality_class, "
                     "collected_at) VALUES (?, ?, 's', 'r0', 'print', 'research_ready', '2026-12-11')", (cid, museum))
    conn.commit()
    conn.close()


def _nightly(tmp_path, monkeypatch, capsys, db, *extra):
    """Run the nightly command with stubbed steps; returns its summary and what each step was given."""
    seen = {}
    monkeypatch.setattr(library_cli, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(lc, "collect", lambda conn, config, should_stop: seen.update(collect=config, collect_stop=should_stop)
                        or {"status": "completed", "accepted": 1})
    monkeypatch.setattr(lc, "verify", lambda conn, **kw: seen.update(verify=kw) or {"status": "completed", "verified": 0})
    monkeypatch.setattr(lp, "promote", lambda conn, **kw: seen.update(promote=kw) or {"checked": 0, "promoted": 0})
    monkeypatch.setattr(lp, "remeasure_excluded", lambda conn, **kw: {})
    raw = tmp_path / "raw.json"
    assert library_cli.main(["--control-dir", str(tmp_path), "nightly", "--db", str(db), "--summary-out", str(raw),
                             *extra]) == 0
    capsys.readouterr()
    return json.loads(raw.read_text()), seen


def test_nightly_collects_only_once_the_verify_backlog_is_small(tmp_path, monkeypatch, capsys):
    db = tmp_path / "lib.sqlite3"
    _waiting(db, 5)
    _waiting(db, 9, museum="met")  # embargoed: never verified, so never a reason to stop collecting
    out, seen = _nightly(tmp_path, monkeypatch, capsys, db, "--verify-limit", "5")
    assert "collect" not in seen
    assert out["collect"] == {"status": "skipped_backlog", "accepted": 0, "scanned": 0, "waiting": 5}
    out, seen = _nightly(tmp_path, monkeypatch, capsys, db, "--verify-limit", "8", "--collect-target", "10")
    assert seen["collect"].target == 3 and out["collect"]["accepted"] == 1


def test_nightly_keeps_embargoed_museums_out_of_every_step(tmp_path, monkeypatch, capsys):
    from src import publication_state

    db = tmp_path / "lib.sqlite3"
    lc.open_library(db).close()
    monkeypatch.setattr(publication_state, "EMBARGOED_SOURCES", frozenset({"nga"}))  # read, not hard-coded
    _, seen = _nightly(tmp_path, monkeypatch, capsys, db)
    assert seen["collect"].sources == ("aic", "mia", "met", "walters")
    assert seen["verify"]["exclude_sources"] == seen["promote"]["exclude_sources"] == {"nga"}
    assert seen["verify"]["max_runtime_s"] == 7200


def test_a_night_ends_at_one_wall_clock_time_even_if_the_mac_slept(tmp_path, monkeypatch, capsys):
    db = tmp_path / "lib.sqlite3"
    lc.open_library(db).close()
    clock = [1_000_000.0]
    monkeypatch.setattr(library_cli.time, "time", lambda: clock[0])
    _, seen = _nightly(tmp_path, monkeypatch, capsys, db, "--total-runtime", "14400", "--tail-reserve", "1800")
    stops = [seen["collect_stop"], seen["verify"]["should_stop"], seen["promote"]["should_stop"]]
    clock[0] += 12599
    assert not any(stop() for stop in stops)
    clock[0] += 1
    assert all(stop() for stop in stops)
    # Asleep through the deadline during collect: the paced steps are skipped, the tail and the counts still run.
    clock[0], seen = 2_000_000.0, {}
    monkeypatch.setattr(lc, "collect", lambda conn, config, should_stop: clock.__setitem__(0, clock[0] + 20000)
                        or {"status": "stopped", "accepted": 0})
    monkeypatch.setattr(lc, "verify", lambda conn, **kw: seen.update(verify=kw) or {})
    monkeypatch.setattr(lp, "promote", lambda conn, **kw: seen.update(promote=kw) or {})
    monkeypatch.setattr(lp, "remeasure_excluded", lambda conn, **kw: seen.update(remeasure=kw) or {})
    raw = tmp_path / "late.json"
    assert library_cli.main(["--control-dir", str(tmp_path), "nightly", "--db", str(db), "--summary-out", str(raw)]) == 0
    capsys.readouterr()
    assert set(seen) == {"remeasure"} and json.loads(raw.read_text())["library"]["publish_ready"] == 0


def test_a_night_reaches_the_report_without_the_works_the_feed_cannot_use(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timezone

    from src.feed_daily_report import build_daily_report, render_daily_markdown

    db = tmp_path / "lib.sqlite3"
    _waiting(db, 4)
    _waiting(db, 3, museum="met")
    monkeypatch.setattr(library_cli, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(lc, "probe_image", lambda url, **kw: {"ok": True, "reason": "ok", "bytes": 1, "width": 2000,
                                                              "height": 1500})
    monkeypatch.setattr(lc, "DEFAULT_HOST_INTERVAL", 0.0)
    conn = lc.open_library(db)  # a Met work made publish_ready by hand during the night, for a Story
    conn.execute("UPDATE normalized_artworks SET archive_tier='publish_ready' WHERE canonical_id='met_0'")
    conn.execute("UPDATE collection_items SET verify_status='publish_ready', verified_at='2999-01-01T00:00:00Z' "
                 "WHERE canonical_id='met_0'")
    conn.commit()
    conn.close()
    raw = tmp_path / "raw.json"
    assert library_cli.main(["--control-dir", str(tmp_path), "nightly", "--db", str(db), "--summary-out", str(raw),
                             "--verify-limit", "3"]) == 0
    capsys.readouterr()
    now = datetime(2026, 12, 23, 5, 0, tzinfo=timezone.utc)
    document = library_nightly.report_document(json.loads(raw.read_text()), None, [], now.isoformat(), now.isoformat())
    assert document["night"] == {"checked": 3, "added": 3}
    assert (document["library"]["publish_ready"], document["library"]["remaining"]) == (3, 1)
    assert document["collect"] == {"status": "skipped_backlog", "accepted": 0, "scanned": 0, "waiting": 4}
    text = render_daily_markdown(build_daily_report(now=now, history=[], stock={}, production=None, brake=None,
                                                    schedule={}, library=json.loads(json.dumps(document))))
    assert ("- Kütüphane: Feed'in kullanabileceği 3 eser hazır; son gece 3 eser kontrol edildi, 3 eser eklendi; "
            "kalan 1. Denetim sırasında 4 eser var, bu yüzden yeni eser toplanmadı.") in text


def test_a_full_night_fits_the_four_hours():
    args = {}
    original = library_cli.cmd_nightly
    try:
        library_cli.cmd_nightly = lambda ns: args.update(vars(ns)) or 0
        library_cli.main(["nightly"])
    finally:
        library_cli.cmd_nightly = original
    # At the slower bulk pace (1.1 s a work) the limit ends well inside the step's own cap.
    assert args["verify_limit"] * 1.1 < args["verify_runtime"]
    # Verify at its cap, the NDL step and the tail still leave promotion an hour.
    assert library_cli.nightly_promote_runtime(args["total_runtime"], args["verify_runtime"] + 800,
                                               args["tail_reserve"]) >= 3600


def test_overlay_wins_only_when_newer():
    pool = [{"topic_id": "a", "verification_status": "needs_research", "library_coverage": 2,
             "library_coverage_checked_at": "2026-12-10T00:00:00+00:00"},
            {"topic_id": "b", "verification_status": "verified_ready", "library_coverage": 9,
             "library_coverage_checked_at": "2026-12-12T00:00:00+00:00"},
            {"topic_id": "c", "verification_status": "needs_research"}]
    overlay = {"a": {"verification_status": "verified_ready", "library_coverage": 7, "library_coverage_total": 8,
                     "library_coverage_checked_at": "2026-12-11T01:00:00+00:00"},
               "b": {"verification_status": "needs_research", "library_coverage": 1,
                     "library_coverage_checked_at": "2026-12-11T01:00:00+00:00"},
               "zzz": {"verification_status": "verified_ready"}}
    merged = {t["topic_id"]: t for t in apply_coverage_overlay(pool, overlay)}
    assert merged["a"]["verification_status"] == "verified_ready" and merged["a"]["library_coverage_total"] == 8
    assert merged["b"]["verification_status"] == "verified_ready"  # a newer manual measurement is kept
    assert merged["c"] == pool[2] and set(merged) == {"a", "b", "c"}
    assert apply_coverage_overlay(pool, None) == pool


def _pool_file(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps({"topics": [
        {"topic_id": "goya", "series_id": "s1", "verification_status": "needs_research",
         "selection_criteria": {"min_works": 4}},
        {"topic_id": "plain", "verification_status": "verified_ready"}]}))
    return pool


def test_refresh_overlay_promotes_needs_research_without_touching_the_pool(tmp_path, monkeypatch, capsys):
    pool = _pool_file(tmp_path)
    before = pool.read_text()
    monkeypatch.setattr(coverage_cli, "library_candidates_fn", lambda db: (lambda topic: [{}], 100))
    monkeypatch.setattr(coverage_cli, "count_coverage", lambda topic, candidates: (6, 8))
    overlay = tmp_path / "state" / "coverage.json"
    assert coverage_cli.main(["--pool", str(pool), "--library-db", str(tmp_path / "x"), "--overlay", str(overlay),
                              "--apply"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["promoted_to_verified_ready"] == ["goya"]
    assert pool.read_text() == before
    topics = json.loads(overlay.read_text())["topics"]
    assert set(topics) == {"goya"} and topics["goya"]["verification_status"] == "verified_ready"
    assert topics["goya"]["library_coverage"] == 6 and topics["goya"]["library_coverage_total"] == 8

    # Next night: already verified_ready through the overlay, so it is not announced again.
    assert coverage_cli.main(["--pool", str(pool), "--library-db", str(tmp_path / "x"), "--overlay", str(overlay),
                              "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["promoted_to_verified_ready"] == []


def test_autopilot_reads_the_pool_through_the_overlay(tmp_path, monkeypatch):
    from scripts import autopilot as autopilot_cli

    monkeypatch.setattr(autopilot_cli, "load_topic_pool",
                        lambda: [{"topic_id": "goya", "verification_status": "needs_research"}])
    overlay = tmp_path / "coverage.json"
    overlay.write_text(json.dumps({"topics": {"goya": {"verification_status": "verified_ready",
                                                        "library_coverage": 6, "library_coverage_total": 8,
                                                        "library_coverage_checked_at": "2026-12-11T01:00:00"}}}))
    assert autopilot_cli.load_rotation_pool(overlay)[0]["verification_status"] == "verified_ready"
    assert autopilot_cli.load_rotation_pool(tmp_path / "missing.json")[0]["verification_status"] == "needs_research"


def _args(tmp_path, **kw):
    import argparse

    base = dict(db=tmp_path / "lib.sqlite3", control_dir=tmp_path, total_runtime=600.0,
                overlay=tmp_path / "state" / "coverage.json", summary=tmp_path / "state" / "summary.json",
                skip_coverage=False)
    base.update(kw)
    return argparse.Namespace(**base)


def _fake_nightly(argv):
    out = Path(argv[argv.index("--summary-out") + 1])
    out.write_text(json.dumps({"promote": {"status": "completed", "checked": 40, "promoted": 9},
                               "collect": {"accepted": 3}, "library": {"publish_ready": 5310, "remaining": 38000}}))
    return 0


def test_wrapper_publishes_counts_and_ready_topics(tmp_path, monkeypatch):
    monkeypatch.setattr(library_cli, "main", _fake_nightly)

    seen = []

    def fake_coverage(argv):
        seen.append(argv)
        print("note from studio")
        print(json.dumps({"measured": 3, "verified_ready": 2, "needs_research": 1,
                          "promoted_to_verified_ready": ["goya"]}, indent=1))
        return 0

    monkeypatch.setattr(coverage_cli, "main", fake_coverage)
    sent = []
    document, code = library_nightly.run(_args(tmp_path), write_r2=sent.append)
    assert code == 0 and sent == [document]
    # the overlay is rewritten whole, so the nightly run must measure the whole pool
    assert "--all" in seen[0] and "--apply" in seen[0]
    assert document["promote"]["checked"] == 40 and document["promote"]["promoted"] == 9
    assert document["library"] == {"publish_ready": 5310, "remaining": 38000}
    assert document["topics_now_ready"] == ["goya"] and document["errors"] == []
    assert json.loads((tmp_path / "state" / "summary.json").read_text()) == document


def test_wrapper_reports_a_locked_library_and_an_r2_failure(tmp_path, monkeypatch):
    def locked(argv):
        raise SystemExit("another library job is running")

    def r2_down(document):
        raise ConnectionError("no network")

    monkeypatch.setattr(library_cli, "main", locked)
    document, code = library_nightly.run(_args(tmp_path, skip_coverage=True), write_r2=r2_down)
    assert code == 1
    assert document["errors"][0].startswith("nightly: SystemExit") and document["errors"][1].startswith("r2:")
    assert json.loads((tmp_path / "state" / "summary.json").read_text())["errors"] == document["errors"]


def test_launchd_template_runs_the_wrapper_at_night_at_normal_priority():
    import plistlib

    plist = plistlib.loads((ROOT / "ops" / "launchd" / "com.artfolio.library-nightly.plist").read_bytes())
    assert plist["ProgramArguments"][1] == "__REPO__/scripts/library_nightly.py"
    assert plist["ProgramArguments"][2:] == ["--total-runtime", "14400"]
    assert plist["StartCalendarInterval"] == {"Hour": 1, "Minute": 30}
    # Background priority made the coverage step several times slower (owner decision 2026-12-23).
    assert plist["ProcessType"] == "Standard"
    assert "LowPriorityIO" not in plist and "Nice" not in plist
    # 01:30 plus 4 hours ends before the 07:15 autopilot run.
    autopilot = plistlib.loads((ROOT / "ops" / "launchd" / "com.artfolio.autopilot.plist").read_bytes())
    first = min(t["Hour"] * 60 + t["Minute"] for t in autopilot["StartCalendarInterval"])
    assert 90 + 14400 / 60 + 30 < first


@pytest.mark.parametrize("path", ["data/autopilot/state/library_coverage.json",
                                  "data/autopilot/state/library_nightly.json"])
def test_nightly_outputs_are_git_ignored(path):
    import subprocess

    assert subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0


def test_report_document_carries_the_ndl_full_size_counts():
    doc = library_nightly.report_document({"ndl_full_size": {"upgraded": 168, "pending": 674}}, None, [], "a", "b")
    assert doc["ndl_full_size"] == {"upgraded": 168, "pending": 674}
    assert library_nightly.report_document({}, None, [], "a", "b")["ndl_full_size"] == {}
