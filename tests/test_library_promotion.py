"""research_only -> publish_ready promotion line (no network: probes are stubbed)."""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import urlsplit

import pytest

from src import artwork_enrichment as ae
from src import library_collection as lc
from src import library_promotion as lp


@pytest.fixture()
def conn(tmp_path):
    c = lc.open_library(tmp_path / "lib.sqlite3")
    lp.ensure_promotion_schema(c)
    yield c
    c.close()


def _add(conn, cid, *, museum="nga", tier="research_only", url=None, w=None, h=None, score=85.0,
         licence="CC0-1.0", rights="verified_open_usable", artist="Jan Steen", title=None, cls="Painting",
         date="1660", record=None):
    title = title or f"Work {cid}"
    conn.execute(
        "INSERT INTO normalized_artworks (artistic_technique_json, subjects_json, work_copyright_status, canonical_id, source_object_id, museum_name, museum_code, title, artist_name, creation_date, classification, "
        "image_url, image_width, image_height, image_license, rights_state, curator_score, archive_tier, dedup_key) "
        "VALUES ('[]','[]','public_domain',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, cid, museum, museum, title, artist, date, cls, url or f"https://api.nga.gov/iiif/{cid}/full/full/0/default.jpg",
         w, h, licence, rights, score, tier, f"{artist.lower()}::{title.lower()}"),
    )
    if museum in ("aic", "cleveland", "met"):  # their record says whether the museum limits the attribution
        ae.store_raw(conn, cid, f"museum:{museum}", status="ok", payload=record or {"artist_display": artist, "artistPrefix": "", "creators": []})
    conn.commit()


def _ok(w=2000, h=1600):
    return lambda url: {"ok": True, "reason": "ok", "width": w, "height": h, "bytes": 1000}


def _tier(conn, cid):
    return conn.execute("SELECT archive_tier FROM normalized_artworks WHERE canonical_id=?", (cid,)).fetchone()[0]


def _log(conn, cid):
    row = conn.execute("SELECT verdict, reasons_json FROM library_promotion_log WHERE canonical_id=?", (cid,)).fetchone()
    return (row[0], json.loads(row[1])) if row else None


def test_promotes_row_that_meets_every_rule(conn):
    _add(conn, "nga_1")
    out = lp.promote(conn, phases=("museums",), limit=10, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 1
    assert _tier(conn, "nga_1") == "publish_ready"
    assert _log(conn, "nga_1") == ("promoted", [])
    w, h, status = conn.execute("SELECT image_width, image_height, image_verified_status FROM normalized_artworks "
                                "WHERE canonical_id='nga_1'").fetchone()
    assert (w, h, status) == (2000, 1600, "verified_ok")


def test_low_resolution_is_rejected_and_not_rechecked(conn):
    _add(conn, "nga_1")
    out = lp.promote(conn, phases=("museums",), limit=10, probe=_ok(900, 1200), sleep=lambda s: None)
    assert out["promoted"] == 0 and out["reject_reasons"] == {"below_1080px": 1}
    assert _tier(conn, "nga_1") == "research_only"
    calls = []
    lp.promote(conn, phases=("museums",), limit=10, probe=lambda u: calls.append(u) or _ok()(u), sleep=lambda s: None)
    assert calls == []


def test_extreme_aspect_is_rejected(conn):
    _add(conn, "nga_1")
    out = lp.promote(conn, phases=("museums",), limit=10, probe=_ok(5000, 1100), sleep=lambda s: None)
    assert out["reject_reasons"] == {"aspect_out_of_range": 1}


def test_dead_image_moves_to_broken_tier(conn):
    _add(conn, "nga_1")
    lp.promote(conn, phases=("museums",), limit=10, sleep=lambda s: None,
               probe=lambda u: {"ok": False, "reason": "http_404", "status": 404, "transient": False})
    assert _tier(conn, "nga_1") == "broken_image"
    assert _log(conn, "nga_1")[0] == "broken_image"


def test_transient_and_refused_hosts_are_retried_later(conn):
    _add(conn, "nga_1")
    _add(conn, "nga_2")
    out = lp.promote(conn, phases=("museums",), limit=10, sleep=lambda s: None,
                     probe=lambda u: {"ok": False, "reason": "http_429", "status": 429, "transient": True})
    assert out["checked"] == 0
    assert out["stats"]["skipped_refused_host"] == 1   # stops at the first refusal
    assert _log(conn, "nga_1") is None and _tier(conn, "nga_1") == "research_only"


def _refusing(bad, calls):
    def probe(url):
        cid = url.split("/iiif/")[1].split("/")[0]
        calls.append(cid)
        return {"ok": False, "reason": "http_403", "status": 403, "transient": False} if cid in bad else _ok()(url)
    return probe


def test_a_forbidden_work_does_not_stop_its_museum_and_waits_at_the_back(conn):
    for i, score in enumerate((99, 95, 90)):
        _add(conn, f"nga_{i}", score=score)
    calls = []
    out = lp.promote(conn, phases=("museums",), limit=10, probe=_refusing({"nga_0"}, calls), sleep=lambda s: None)
    assert calls == ["nga_0", "nga_1", "nga_2"] and out["promoted"] == 2
    assert out["stats"]["forbidden_works:api.nga.gov"] == 1 and "skipped_refused_host" not in out["stats"]
    assert _log(conn, "nga_0") is None
    # Next night the best score no longer puts it first, and an image still promotes it.
    for i in (3, 4, 5):
        _add(conn, f"nga_{i}", score=61)
    _add(conn, "walters_1", museum="walters", score=61, url="https://art.thewalters.org/walters_1.jpg")
    assert [r["canonical_id"] for r in lp.select_candidates(conn, "museums", 10)] == [
        "nga_3", "walters_1", "nga_4", "nga_5", "nga_0"]
    assert _log(conn, "nga_0") is None
    conn.execute("DELETE FROM normalized_artworks WHERE canonical_id = 'walters_1'")
    assert lp.promote(conn, phases=("museums",), limit=10, probe=_ok(), sleep=lambda s: None)["promoted"] == 4


def test_refused_weak_topic_works_never_block_the_rest_of_their_museum(conn):
    """Ten works that always answer 403 at the end of weak_topics would drop the host every night."""
    bad = {f"nga_goya_{i:02d}" for i in range(12)}
    for i in range(24):  # every second one is refused, so the first night never sees ten in a row
        _add(conn, f"nga_goya_{i // 2:02d}" if i % 2 else f"nga_good_{i:02d}", artist="Francisco Goya", score=99 - i)
    for night in (1, 2, 3):
        fresh = {f"nga_n{night}_{i}" for i in range(5)}
        for cid in fresh:
            _add(conn, cid, score=61)
        calls = []
        lp.promote(conn, limit=100, probe=_refusing(bad, calls), sleep=lambda s: None)
        assert fresh <= set(calls)
        if night > 1:
            assert set(calls[:5]) == fresh and len(calls) == len(set(calls))


def test_works_refused_longest_ago_are_asked_first(conn):
    for cid, when in (("nga_1", "2026-12-20"), ("nga_2", "2026-12-18"), ("nga_3", "2026-12-19")):
        _add(conn, cid, score=90)
        _lq(conn, f"x_{cid}", w=500, h=600, score=50)
        for item in (cid, f"x_{cid}"):
            lc.record_failure(conn, "promote:nga", item, "promote", "http_403")
            conn.execute("UPDATE collection_failures SET last_at = ? WHERE item_ref = ?", (when, item))
    order = ["nga_2", "nga_3", "nga_1"]
    assert [r["canonical_id"] for r in lp.select_candidates(conn, "museums", 10)] == order
    assert [r["canonical_id"] for r in lp.resolution_only_excluded(conn, 10)] == [f"x_{c}" for c in order]


def test_ten_forbidden_works_in_a_row_stop_the_host_for_every_phase(conn):
    works = {f"nga_{i:02d}" for i in range(15)}
    for cid in works:
        _add(conn, cid, artist="Francisco Goya")
    calls = []
    out = lp.promote(conn, phases=("weak_topics", "museums"), limit=50, probe=_refusing(works, calls),
                     sleep=lambda s: None)
    assert len(calls) == lc.HOST_403_LIMIT and out["checked"] == 0
    assert out["stats"]["host_refused:api.nga.gov"] == 1
    assert conn.execute("SELECT COUNT(*) FROM library_promotion_log").fetchone()[0] == 0


def test_duplicate_of_publish_ready_is_rejected(conn):
    _add(conn, "nga_1", tier="publish_ready", title="The Feast")
    _add(conn, "cleveland_9", museum="cleveland", title="The Feast",
         url="https://openaccess-cdn.clevelandart.org/9/9_full.jpg")
    out = lp.promote(conn, phases=("museums",), limit=10, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 0
    assert _log(conn, "cleveland_9") == ("rejected", ["duplicate_of:nga_1"])


def test_duplicates_within_one_run_promote_once(conn):
    _add(conn, "nga_1", title="Twin")
    _add(conn, "cleveland_1", museum="cleveland", title="Twin", url="https://openaccess-cdn.clevelandart.org/1.jpg")
    out = lp.promote(conn, phases=("museums",), limit=10, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 1 and out["reject_reasons"] == {"duplicate_of": 1}


@pytest.mark.parametrize("museum", ["vam", "mauritshuis", "wellcome"])
def test_excluded_sources_are_never_selected(conn, museum):
    _add(conn, f"{museum}_1", museum=museum)
    assert lp.select_candidates(conn, "museums", 10) == []
    assert lp.select_candidates(conn, "weak_topics", 10) == []


def test_non_open_licence_is_never_selected(conn):
    _add(conn, "nga_1", licence="CC-BY-NC-4.0")
    _add(conn, "nga_2", rights="needs_review")
    assert lp.select_candidates(conn, "museums", 10) == []


def test_unlisted_host_is_skipped_without_request(conn):
    _add(conn, "nga_1", url="https://evil.example.com/x.jpg")
    calls = []
    out = lp.promote(conn, phases=("museums",), limit=10, probe=lambda u: calls.append(u) or _ok()(u),
                     sleep=lambda s: None)
    assert calls == [] and out["stats"]["skipped_host_not_allowlisted"] == 1


def test_real_probe_refuses_hosts_outside_the_phase_allowlist(monkeypatch):
    monkeypatch.setattr(lc, "_resolve_host", lambda host: ["93.184.216.34"])
    hosts = lp.allowed_hosts("museums")
    assert lp._domain_match("1.api.artsmia.org", hosts)
    assert lp._domain_match("cdn.staedelmuseum.de", hosts)
    assert not lp._domain_match("commons.wikimedia.org", hosts)
    assert lp._domain_match("upload.wikimedia.org", lp.allowed_hosts("wikidata"))


def test_weak_topics_come_first(conn):
    _add(conn, "nga_1", score=99, artist="Jan Steen")
    _add(conn, "nga_2", score=70, artist="Francisco de Goya")
    rows = lp.select_candidates(conn, "weak_topics", 10)
    assert [r["canonical_id"] for r in rows] == ["nga_2"]
    out = lp.promote(conn, phases=("weak_topics",), limit=10, probe=_ok(), sleep=lambda s: None)
    assert out["promoted_by_museum"] == {"nga": 1} and _tier(conn, "nga_2") == "publish_ready"
    assert _tier(conn, "nga_1") == "research_only"


def test_no_type_quota_at_promotion_every_quality_work_enters(conn):
    # Owner decision 2026-12-11: shares bound publishing (src/publish_diversity.py), not the library.
    for i in range(20):
        _add(conn, f"smk_p{i}", museum="smk", tier="publish_ready")
    for i in range(30):
        _add(conn, f"nga_{i}", url=f"https://api.nga.gov/iiif/{i}.jpg")
    out = lp.promote(conn, phases=("museums",), limit=30, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 30
    assert not any(k.startswith("quota_deferred") for k in out["stats"])


def test_no_museum_quota_at_promotion(conn):
    for i in range(10):
        _add(conn, f"nga_p{i}", tier="publish_ready", cls="Drawing")
    _add(conn, "nga_new", cls="Print")
    out = lp.promote(conn, phases=("museums",), limit=1, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 1 and _tier(conn, "nga_new") == "publish_ready"


def test_wikidata_needs_attribution_and_date(conn):
    _add(conn, "wd_1", museum="wikidata", artist="Unknown artist", date="",
         url="https://commons.wikimedia.org/wiki/Special:FilePath/x.jpg")
    out = lp.promote(conn, phases=("wikidata",), limit=5, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 0
    # A stubbed probe carries no Commons licence: the wikidata phase fails closed on it too.
    assert set(_log(conn, "wd_1")[1]) == {"attribution_missing", "date_missing", "commons_licence:unchecked"}


def test_wikidata_not_in_default_phases(conn):
    _add(conn, "wd_1", museum="wikidata", artist="Francisco de Goya",
         url="https://commons.wikimedia.org/wiki/Special:FilePath/x.jpg")
    out = lp.promote(conn, limit=5, probe=_ok(), sleep=lambda s: None)
    assert out["checked"] == 0


def _lq(conn, cid, **kw):
    kw.setdefault("museum", "cleveland")
    kw.setdefault("url", f"https://openaccess-cdn.clevelandart.org/{cid}.jpg")
    _add(conn, cid, tier="low_quality_excluded", **kw)
    conn.execute("UPDATE normalized_artworks SET museum_record_url='https://x', subjects_json=? WHERE canonical_id=?",
                 (json.dumps(["landscape", "river", "boats", "evening light", "harbour"]), cid))
    conn.commit()


def test_remeasure_picks_rows_held_back_only_by_size(conn):
    _lq(conn, "ok_meta", w=500, h=600, score=50)            # good metadata, tiny stored image
    _lq(conn, "bad_meta", w=500, h=600, score=20, artist="Unknown artist", title="x", date="")
    ids = [r["canonical_id"] for r in lp.resolution_only_excluded(conn, 10)]
    assert ids == ["ok_meta"]


def test_remeasure_recovers_with_real_measurement_and_rescores(conn):
    _lq(conn, "c1", w=500, h=600, score=50)
    out = lp.remeasure_excluded(conn, probe=_ok(3000, 2400), sleep=lambda s: None)
    assert out == {"image_requests": 1, "recovered": 1}
    tier, score, w = conn.execute("SELECT archive_tier, curator_score, image_width FROM normalized_artworks "
                                  "WHERE canonical_id='c1'").fetchone()
    assert tier == "research_only" and score >= lc.QUALITY_FLOOR and w == 3000


def test_remeasure_stops_at_ten_forbidden_works_in_a_row(conn):
    for i in range(14):
        _lq(conn, f"c{i:02d}", w=500, h=600, score=50)
    out = lp.remeasure_excluded(conn, sleep=lambda s: None, probe=lambda u: {
        "ok": False, "reason": "http_403", "status": 403, "transient": False})
    assert out == {"image_requests": 10, "probe_failed:http_403": 10, "skipped_host": 4}


def test_remeasure_reads_past_a_forbidden_work_and_asks_it_last_next_time(conn):
    for i, score in enumerate((55, 52, 50)):
        _lq(conn, f"c{i}", w=500, h=600, score=score)
    calls = []

    def probe(url):
        calls.append(url)
        return {"ok": False, "reason": "http_403", "status": 403, "transient": False} if len(calls) == 1 else _ok(800, 900)(url)

    out = lp.remeasure_excluded(conn, probe=probe, sleep=lambda s: None)
    assert out == {"image_requests": 3, "probe_failed:http_403": 1, "still_excluded": 2}
    _lq(conn, "c3", w=500, h=600, score=45)
    assert [r["canonical_id"] for r in lp.resolution_only_excluded(conn, 10)] == ["c3", "c0"]


def test_remeasure_keeps_still_small_images_excluded(conn):
    _lq(conn, "c1", w=500, h=600, score=50)
    out = lp.remeasure_excluded(conn, probe=_ok(800, 900), sleep=lambda s: None)
    assert out["still_excluded"] == 1 and _tier(conn, "c1") == "low_quality_excluded"
    assert lp.remeasure_excluded(conn, probe=_ok(), sleep=lambda s: None) == {}


def test_daily_line(conn):
    _add(conn, "nga_1")
    lp.promote(conn, phases=("museums",), limit=10, probe=_ok(), sleep=lambda s: None)
    day = conn.execute("SELECT substr(checked_at, 1, 10) FROM library_promotion_log").fetchone()[0]
    assert lp.daily_library_line(conn, day) == "Library: 1 publish_ready, 1 added, 0 left to check"


def _item(conn, cid, *, museum="nga", status=None, at=None):
    conn.execute("INSERT INTO collection_items (canonical_id, museum_code, stream, run_id, art_type, quality_class, "
                 "collected_at, verify_status, verified_at) VALUES (?, ?, 's', 'r0', 'painting', 'research_ready', "
                 "'2026-12-11', ?, ?)", (cid, museum, status, at))
    conn.commit()


def test_a_work_marked_for_a_person_is_not_promoted_or_left_to_check(conn):
    for cid, status in (("nga_1", "needs_verification"), ("nga_2", "research_only")):
        _add(conn, cid)
        _item(conn, cid, status=status, at="2026-12-20T00:00:00Z")
    assert [r["canonical_id"] for r in lp.select_candidates(conn, "museums", 10)] == ["nga_2"]
    assert lp.library_status(conn)["remaining"] == 1


def test_excluded_sources_take_no_promotion_place(conn):
    _add(conn, "met_1", museum="met", artist="Francisco Goya")
    _add(conn, "aic_1", museum="aic", artist="Francisco Goya")
    assert {r["canonical_id"] for r in lp.select_candidates(conn, "weak_topics", 10)} == {"met_1", "aic_1"}
    out = lp.promote(conn, phases=("weak_topics",), limit=10, probe=_ok(), sleep=lambda s: None, exclude_sources={"met"})
    assert out["promoted_by_museum"] == {"aic": 1} and _tier(conn, "met_1") == "research_only"


def test_report_counts_leave_out_works_the_feed_cannot_use(conn):
    _add(conn, "met_1", museum="met", tier="publish_ready")
    _item(conn, "met_1", museum="met", status="publish_ready", at="2026-12-20T01:00:00Z")
    _add(conn, "met_2", museum="met")
    _add(conn, "nga_1", tier="publish_ready")
    _item(conn, "nga_1", status="publish_ready", at="2026-12-20T01:00:00Z")
    _add(conn, "nga_2")
    _item(conn, "nga_2", status="research_only", at="2026-12-20T01:00:00Z")
    lp.promote(conn, phases=("museums",), limit=10, probe=_ok(900, 1200), sleep=lambda s: None)  # judges nga_2 again
    _add(conn, "nga_3", tier="publish_ready")
    _item(conn, "nga_3", status="publish_ready", at="2026-12-19T01:00:00Z")  # the night before
    status = lp.library_status(conn, exclude_sources={"met"})
    assert (status["publish_ready"], status["remaining"]) == (2, 0)
    assert lp.library_status(conn)["publish_ready"] == 3
    assert lp.checked_since(conn, "2026-12-20T00:00:00Z", exclude_sources={"met"}) == {"checked": 2, "added": 1}


def test_library_status_counts_rejected_rows_as_checked_not_remaining(conn):
    _add(conn, "nga_1")
    assert lp.library_status(conn)["remaining"] == 1
    lp.promote(conn, phases=("museums",), limit=10, probe=_ok(900, 1200), sleep=lambda s: None)
    _add(conn, "nga_2")
    status = lp.library_status(conn)
    assert status == {"publish_ready": 0, "research_only": 2, "remaining": 1, "checked_total": 1}


def test_rows_awaiting_collection_verify_are_left_to_that_line(conn):
    _add(conn, "nga_1")
    conn.execute("INSERT INTO collection_items (canonical_id, museum_code, stream, run_id, art_type, quality_class, collected_at) "
                 "VALUES ('nga_1', 'nga', 'nga:all', 'r0', 'painting', 'research_ready', '2026-12-11')")
    conn.commit()
    assert lp.select_candidates(conn, "museums", 10) == []


def test_cli_promote_and_nightly_share_the_lock_and_back_up(tmp_path, monkeypatch, capsys):
    from scripts import collect_artwork_library as cli

    db = tmp_path / "lib.sqlite3"
    lc.open_library(db).close()
    monkeypatch.setattr(cli, "BACKUP_DIR", tmp_path / "backups")
    assert cli.main(["--control-dir", str(tmp_path), "promote", "--db", str(db), "--limit", "0", "--backup"]) == 0
    assert json.loads(capsys.readouterr().out)["checked"] == 0

    calls = []
    monkeypatch.setattr(lc, "collect", lambda conn, config, should_stop: calls.append(("collect", config.sources))
                        or {"status": "completed", "accepted": 0})
    monkeypatch.setattr(lc, "verify", lambda conn, **kw: calls.append(("verify", kw["with_wikidata"]))
                        or {"status": "completed", "verified": 0})
    monkeypatch.setattr(lp, "promote", lambda conn, **kw: calls.append(("promote", kw["phases"])) or {"promoted": 0})
    monkeypatch.setattr(lp, "remeasure_excluded", lambda conn, **kw: calls.append(("remeasure", kw["limit"])) or {})
    assert cli.main(["--control-dir", str(tmp_path), "nightly", "--db", str(db)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [c[0] for c in calls] == ["collect", "verify", "promote", "remeasure"]
    assert calls[0][1] == ("aic", "mia", "nga", "walters") and calls[1][1] is False
    assert out["report_line"].startswith("Library: 0 publish_ready")
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 2
    assert not (tmp_path / lc.LOCK_FILENAME).exists()


def test_cli_refuses_to_run_beside_another_job(tmp_path):
    import os
    from scripts import collect_artwork_library as cli

    (tmp_path / lc.LOCK_FILENAME).write_text(str(os.getpid()))
    with pytest.raises(SystemExit):
        cli.main(["--control-dir", str(tmp_path), "promote", "--db", str(tmp_path / "x.sqlite3")])


def test_rejected_rows_are_left_untouched(conn):
    # build_artwork_library promotes official verified_ok rows and deletes <600 px rows on rebuild.
    _add(conn, "nga_1")
    lp.promote(conn, phases=("museums",), limit=10, probe=_ok(900, 1200), sleep=lambda s: None)
    status, w = conn.execute("SELECT image_verified_status, image_width FROM normalized_artworks "
                             "WHERE canonical_id='nga_1'").fetchone()
    assert status != "verified_ok" and w is None
    assert conn.execute("SELECT measured_width FROM library_promotion_log").fetchone()[0] == 900


def _transient(reason="net_ConnectTimeout"):
    return {"ok": False, "reason": reason, "status": None, "transient": True, "bytes": 0}


def test_stats_count_requests_and_failures_per_host(conn):
    for i in range(3):
        _add(conn, f"nga_s{i}")
    flaky = iter([_transient()])
    out = lp.promote(conn, phases=("museums",), limit=10, sleep=lambda s: None,
                     probe=lambda u: next(flaky, None) or _ok()(u))
    s = out["stats"]
    assert s["host:api.nga.gov:requests"] == 3
    assert s["host:api.nga.gov:transient"] == 1
    assert s["transient:net_ConnectTimeout"] == 1
    assert isinstance(s["host:api.nga.gov:ms"], int)


def test_host_breaker_pauses_failing_host(conn):
    for i in range(8):
        _add(conn, f"nga_slow{i}", url=f"https://api.nga.gov/iiif/slow{i}/full/full/0/default.jpg")
    for i in range(2):
        _add(conn, f"cleveland_fast{i}", museum="cleveland",
             url=f"https://openaccess-cdn.clevelandart.org/fast{i}/full.jpg")
    calls = []

    def probe(u):
        calls.append(u)
        return _transient("net_ReadTimeout") if "api.nga.gov" in u else _ok()(u)

    out = lp.promote(conn, phases=("museums",), limit=20, sleep=lambda s: None, probe=probe, max_host_failures=5)
    assert sum("api.nga.gov" in u for u in calls) == 5
    assert out["stats"]["host_paused:api.nga.gov"] == 1
    assert out["stats"]["skipped_paused_host"] == 3
    assert out["promoted"] == 2
    assert _log(conn, "nga_slow7") is None   # paused rows stay for a later run


def test_success_resets_host_failure_count(conn):
    for i in range(10):
        _add(conn, f"nga_alt{i}", url=f"https://api.nga.gov/iiif/alt{i}/full/full/0/default.jpg")
    n = iter(range(100))
    out = lp.promote(conn, phases=("museums",), limit=20, sleep=lambda s: None, max_host_failures=2,
                     probe=lambda u: _transient() if next(n) % 2 == 0 else _ok()(u))
    assert "host_paused:api.nga.gov" not in out["stats"]
    assert out["stats"]["host:api.nga.gov:requests"] == 10


def test_probe_timeout_reaches_probe_image(monkeypatch):
    seen = {}
    monkeypatch.setattr(lc, "probe_image", lambda url, **kw: seen.update(kw) or {"ok": True})
    lp._probe_with_hosts("https://api.nga.gov/x.jpg", ("api.nga.gov",), None, timeout=(5.0, 10.0))
    assert seen["timeout"] == (5.0, 10.0)


_HOSTS = {"nga": "https://api.nga.gov/iiif/{}/full/full/0/default.jpg",
          "cleveland": "https://openaccess-cdn.clevelandart.org/{}/full.jpg",
          "walters": "https://art.thewalters.org/images/art/{}.jpg"}


def _seed_three_hosts(conn, n):
    for museum, url in _HOSTS.items():
        for i in range(n):
            cid = f"{museum}_{i}"
            _add(conn, cid, museum=museum, url=url.format(cid), title=f"{museum} work {i}")


def test_concurrency_overlaps_hosts(conn):
    """Each host's first probe waits until all three hosts have one in flight at the same time."""
    _seed_three_hosts(conn, 4)
    every_host_in_flight = threading.Barrier(len(_HOSTS), timeout=10)
    started, lock = set(), threading.Lock()

    def probe(u):
        host = urlsplit(u).netloc
        with lock:
            first = host not in started
            started.add(host)
        if first:
            every_host_in_flight.wait()  # breaks when hosts are probed one after another
        return _ok()(u)

    out = lp.promote(conn, phases=("museums",), limit=50, sleep=lambda s: None, probe=probe, concurrency=3)
    assert out["checked"] == 12
    assert len(started) == 3 and not every_host_in_flight.broken


def _deterministic_probe(u):
    h = sum(map(ord, u)) % 4
    return [_ok(), _ok(900, 1200), _ok(5000, 1100), _ok(1500, 1800)][h](u)


def test_concurrent_and_serial_give_same_verdicts(tmp_path):
    verdicts = []
    for c in (1, 4):
        conn = lc.open_library(tmp_path / f"lib{c}.sqlite3")
        lp.ensure_promotion_schema(conn)
        _seed_three_hosts(conn, 5)
        lp.promote(conn, phases=("museums",), limit=50, sleep=lambda s: None, probe=_deterministic_probe,
                   concurrency=c)
        verdicts.append(dict(conn.execute("SELECT canonical_id, verdict FROM library_promotion_log")))
        conn.close()
    assert verdicts[0] == verdicts[1] and len(verdicts[0]) == 15


def test_concurrent_duplicates_promote_once(conn):
    _add(conn, "nga_d", url=_HOSTS["nga"].format("d"), title="Same Work")
    _add(conn, "cleveland_d", museum="cleveland", url=_HOSTS["cleveland"].format("d"), title="Same Work")
    out = lp.promote(conn, phases=("museums",), limit=10, sleep=lambda s: None, probe=_ok(), concurrency=2)
    assert out["promoted"] == 1
    assert sorted(_tier(conn, c) for c in ("nga_d", "cleveland_d")) == ["publish_ready", "research_only"]


def test_stop_mid_run_leaves_unprobed_rows_for_later(conn):
    for i in range(10):
        _add(conn, f"nga_x{i}", url=_HOSTS["nga"].format(f"x{i}"))
    calls = []

    def probe(u):
        calls.append(u)
        time.sleep(0.02)
        return _ok()(u)

    out = lp.promote(conn, phases=("museums",), limit=20, sleep=lambda s: None, probe=probe, concurrency=2,
                     should_stop=lambda: len(calls) >= 3)
    logged = conn.execute("SELECT COUNT(*) FROM library_promotion_log").fetchone()[0]
    assert out["status"] == "stopped"
    assert logged == out["checked"] == len(calls) < 10


def test_cli_promote_passes_concurrency(tmp_path, monkeypatch, capsys):
    from scripts import collect_artwork_library as cli

    db = tmp_path / "lib.sqlite3"
    lc.open_library(db).close()
    seen = {}
    monkeypatch.setattr(lp, "promote", lambda conn, **kw: seen.update(kw) or {"checked": 0})
    assert cli.main(["--control-dir", str(tmp_path), "promote", "--db", str(db), "--concurrency", "2"]) == 0
    assert seen["concurrency"] == 2


def test_limit_reached_with_rows_left_does_not_hang(conn):
    import faulthandler

    for i in range(6):
        _add(conn, f"nga_l{i}", url=_HOSTS["nga"].format(f"l{i}"))
    faulthandler.dump_traceback_later(10, exit=True)  # a hang kills the test run instead of blocking it
    try:
        out = lp.promote(conn, phases=("museums",), limit=2, probe=_ok(), sleep=lambda s: None, concurrency=2)
    finally:
        faulthandler.cancel_dump_traceback_later()
    assert out["checked"] == 2


# ----------------------------------------------------------------------------- Wikidata: Commons API sizes

def _wd_url(name, width=1600):
    from urllib.parse import quote
    return f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(name)}?width={width}"


def _add_wd(conn, cid, name, museum_name="wikidata"):
    _add(conn, cid, museum="wikidata", url=_wd_url(name), licence="PDM-1.0", artist="Francisco de Zurbarán",
         title=f"Still Life {cid}", date="1633")
    if museum_name != "wikidata":
        conn.execute("UPDATE normalized_artworks SET museum_name=? WHERE canonical_id=?", (museum_name, cid))
        conn.commit()


def _meta(licence="pd", short="Public domain", copyrighted="False", **extra):
    fields = {"License": licence, "LicenseShortName": short, "Copyrighted": copyrighted, **extra}
    return {"extmetadata": {k: {"value": v} for k, v in fields.items()}}


def _commons(w, h, mime="image/jpeg", **meta):
    """A Commons answer for one file: size, MIME type and (by default) a public-domain licence."""
    return lp.commons_result(w, h, mime, _meta(**meta))


def test_commons_title_from_filepath_url():
    assert lp.commons_title(_wd_url("Retrato de niña, by José Claudio Antolinez.jpg")) == \
        "File:Retrato de niña, by José Claudio Antolinez.jpg"
    assert lp.commons_title("https://api.nga.gov/iiif/x/full/full/0/default.jpg") is None


def test_wikidata_phase_judges_commons_sizes_without_downloading_images(conn, monkeypatch):
    monkeypatch.setattr(lc, "probe_image", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no image request")))
    _add_wd(conn, "wikidata_Q1", "Big Portrait.jpg")      # 2415 x 3048 -> thumb 1600 x 2019: promoted
    _add_wd(conn, "wikidata_Q2", "Wide Panorama.jpg")     # 2200 x 1000: too small even at its full size
    _add_wd(conn, "wikidata_Q3", "Gone.jpg")              # missing on Commons
    sizes = {"File:Big Portrait.jpg": (2415, 3048, "image/jpeg"), "File:Wide Panorama.jpg": (2200, 1000, "image/jpeg")}
    asked = []

    def lookup(titles):
        asked.append(list(titles))
        return {t: _commons(*sizes[t]) if t in sizes else lp.commons_result(None, None, None)
                for t in titles}

    out = lp.promote(conn, phases=("wikidata",), limit=10, sleep=lambda s: None, commons_lookup=lookup)
    assert len(asked) == 1 and sorted(asked[0]) == ["File:Big Portrait.jpg", "File:Gone.jpg", "File:Wide Panorama.jpg"]
    assert _tier(conn, "wikidata_Q1") == "publish_ready"
    assert _log(conn, "wikidata_Q2")[1] == ["below_1080px"]
    assert _tier(conn, "wikidata_Q3") == "broken_image"
    assert out["stats"].get("image_requests", 0) == 3 and out["stats"]["commons_api_titles"] == 3


def test_commons_sizes_stop_on_429_and_leave_rows_for_later():
    class Resp:
        status_code = 429
        def json(self): return {}

    class Session:
        calls = 0
        def get(self, *a, **k):
            Session.calls += 1
            return Resp()

    res = lp.commons_image_sizes([f"File:{i}.jpg" for i in range(120)], session=Session(), sleep=lambda s: None)
    assert Session.calls == 1
    assert all(r["status"] == 429 and not r["ok"] for r in res.values()) and len(res) == 120


def test_commons_sizes_batches_of_50_and_follows_normalized_titles():
    class Resp:
        status_code = 200
        def __init__(self, titles): self.titles = titles
        def json(self):
            pages = [{"title": t.replace("_", " "), "imageinfo": [{"width": 3000, "height": 2000, "mime": "image/jpeg"}]}
                     for t in self.titles]
            norm = [{"from": t, "to": t.replace("_", " ")} for t in self.titles if "_" in t]
            return {"query": {"pages": pages, "normalized": norm}}

    class Session:
        batches = []
        def get(self, url, params=None, **k):
            titles = params["titles"].split("|")
            Session.batches.append(len(titles))
            return Resp(titles)

    titles = [f"File:Work_{i}.jpg" for i in range(120)]
    res = lp.commons_image_sizes(titles, session=Session(), sleep=lambda s: None)
    assert Session.batches == [50, 50, 20]
    assert res["File:Work_7.jpg"]["ok"] and res["File:Work_7.jpg"]["width"] == 3000


def test_wikidata_phase_asks_commons_only_for_the_rows_it_can_check(conn):
    for i in range(10):
        _add_wd(conn, f"wikidata_Q9{i}", f"Painting {i}.jpg")
    asked = []

    def lookup(titles):
        asked.extend(titles)
        return {t: _commons(3000, 4000) for t in titles}

    out = lp.promote(conn, phases=("wikidata",), limit=3, sleep=lambda s: None, commons_lookup=lookup)
    assert out["checked"] == 3 and len(asked) == 3



# ----------------------------------------------------------------------------- Wikidata: landscape images at 2560

def _image_url(conn, cid):
    return conn.execute("SELECT image_url FROM normalized_artworks WHERE canonical_id=?", (cid,)).fetchone()[0]


def _promote_wd(conn, sizes):
    return lp.promote(conn, phases=("wikidata",), limit=20, sleep=lambda s: None,
                      commons_lookup=lambda ts: {t: _commons(*sizes[t]) for t in ts})


def test_landscape_painting_is_requested_at_2560(conn):
    _add_wd(conn, "wikidata_L1", "Harbour.jpg")
    _promote_wd(conn, {"File:Harbour.jpg": (4000, 2000, "image/jpeg")})
    assert _tier(conn, "wikidata_L1") == "publish_ready"
    assert _image_url(conn, "wikidata_L1").endswith("?width=2560")
    assert conn.execute("SELECT image_width, image_height FROM normalized_artworks WHERE canonical_id='wikidata_L1'"
                        ).fetchone() == (2560, 1280)


def test_small_or_very_wide_landscapes_still_fail(conn):
    _add_wd(conn, "wikidata_L2", "Small View.jpg")
    _add_wd(conn, "wikidata_L3", "Long Panorama.jpg")
    _promote_wd(conn, {"File:Small View.jpg": (2000, 1000, "image/jpeg"),
                       "File:Long Panorama.jpg": (6000, 2000, "image/jpeg")})
    assert _log(conn, "wikidata_L2")[1] == ["below_1080px"] and _log(conn, "wikidata_L3")[1] == ["below_1080px"]
    assert _image_url(conn, "wikidata_L2").endswith("?width=1600")


def test_portrait_paintings_keep_the_1600_request(conn):
    _add_wd(conn, "wikidata_P1", "Portrait.jpg")
    _promote_wd(conn, {"File:Portrait.jpg": (3000, 4000, "image/jpeg")})
    assert _tier(conn, "wikidata_P1") == "publish_ready" and _image_url(conn, "wikidata_P1").endswith("?width=1600")


def test_requeue_forgets_only_landscape_size_rejects_of_the_wikidata_phase(conn):
    rows = [("wikidata_R1", "wikidata", "rejected", ["below_1080px"], 1600, 800),      # landscape: requeued
            ("wikidata_R2", "wikidata", "rejected", ["below_1080px"], 800, 1000),      # portrait: kept
            ("wikidata_R3", "wikidata", "rejected", ["below_1080px", "date_missing"], 1600, 800),  # kept
            ("wikidata_R4", "wikidata", "promoted", [], 1600, 1200),                   # kept
            ("nga_R5", "museums", "rejected", ["below_1080px"], 1600, 800)]            # other phase: kept
    for cid, phase, verdict, reasons, w, h in rows:
        conn.execute("INSERT INTO library_promotion_log VALUES (?,?,?,?,?,?,?)",
                     (cid, phase, verdict, json.dumps(reasons), w, h, "2026-12-13T17:00:00Z"))
    conn.commit()
    assert lp.requeue_landscape_commons_rejects(conn) == 1
    left = {r[0] for r in conn.execute("SELECT canonical_id FROM library_promotion_log")}
    assert left == {"wikidata_R2", "wikidata_R3", "wikidata_R4", "nga_R5"}


def test_cli_promote_requeue_flag(tmp_path, monkeypatch, capsys):
    from scripts import collect_artwork_library as cli

    db = tmp_path / "lib.sqlite3"
    lc.open_library(db).close()
    calls = []
    monkeypatch.setattr(lp, "requeue_landscape_commons_rejects", lambda conn: calls.append(1) or 7)
    monkeypatch.setattr(lp, "promote", lambda conn, **kw: {"checked": 0})
    assert cli.main(["--control-dir", str(tmp_path), "promote", "--db", str(db), "--requeue-landscape"]) == 0
    assert calls == [1] and json.loads(capsys.readouterr().out)["requeued_landscape"] == 7


def _collected(conn, cid, quality="research_ready"):
    conn.execute("INSERT INTO collection_items (canonical_id, museum_code, stream, run_id, art_type, quality_class, collected_at) "
                 "VALUES (?, 'wikidata', 'wikidata:wdqs', 'r0', 'painting', ?, '2026-12-14')", (cid, quality))
    conn.commit()


def test_collected_wikidata_paintings_go_to_the_wikidata_phase_not_verify(conn):
    _add_wd(conn, "wikidata_C1", "Collected Portrait.jpg")
    _collected(conn, "wikidata_C1")
    _add_wd(conn, "wikidata_C2", "Unsure Portrait.jpg")
    _collected(conn, "wikidata_C2", quality="needs_verification")
    assert [r["canonical_id"] for r in lp.select_candidates(conn, "wikidata", 10)] == ["wikidata_C1"]
    assert [r["canonical_id"] for r in lc.select_for_verification(conn, 10)] == ["wikidata_C2"]
    _promote_wd(conn, {"File:Collected Portrait.jpg": (3000, 4000, "image/jpeg")})
    assert _tier(conn, "wikidata_C1") == "publish_ready"
    status, reasons, short = conn.execute("SELECT verify_status, verify_reasons_json, verified_short_edge "
                                          "FROM collection_items WHERE canonical_id='wikidata_C1'").fetchone()
    assert (status, json.loads(reasons), short) == ("publish_ready", [], 1600)


def test_collected_wikidata_reject_is_recorded_on_the_collection_item(conn):
    _add_wd(conn, "wikidata_C3", "Tiny.jpg")
    _collected(conn, "wikidata_C3")
    _promote_wd(conn, {"File:Tiny.jpg": (800, 600, "image/jpeg")})
    status, reasons = conn.execute("SELECT verify_status, verify_reasons_json FROM collection_items "
                                   "WHERE canonical_id='wikidata_C3'").fetchone()
    assert status == "research_only" and json.loads(reasons) == ["below_1080px"]


def test_parallel_probes_do_not_share_their_host_lists(monkeypatch):
    """2026-12-19: workers swapped one module global, so a probe could run under another row's hosts."""
    import threading

    both_inside = threading.Barrier(2, timeout=5)
    seen = {}

    def probe(url, *, hosts, **_):
        both_inside.wait()
        seen[url] = (hosts, lc.IMAGE_HOST_ALLOWLIST)
        return {"ok": True}

    monkeypatch.setattr(lc, "probe_image", probe)
    before = lc.IMAGE_HOST_ALLOWLIST
    workers = [threading.Thread(target=lp._probe_with_hosts, args=(name, (name,), None)) for name in ("a", "b")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert seen == {"a": (("a",), before), "b": (("b",), before)} and lc.IMAGE_HOST_ALLOWLIST is before
