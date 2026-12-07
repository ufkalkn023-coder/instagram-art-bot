"""AGY 4 QA tests for incremental library collection engine behaviour.

Covers:
  (a) Re-running collect never duplicates already-collected or pre-existing works (including dedup_key).
  (b) Interrupted runs (mid-stream exception, mid-page transaction rollback, stop file via Job)
      resume from saved stream state without loss or duplication.
  (c) Pre-collection rows and already-verified rows are never modified by collect, verify, or merge
      (verified with baseline_digest / compare_baseline and explicit row snapshots).
  (d) Regression test exposing a real pagination/resume bug in AIC variable page_size handling.

All tests run strictly on isolated temporary copies with mocked collectors/probes (zero network).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from scripts.build_artwork_library import UPSERT_SQL, init_db, normalize_and_rebuild_fts
from scripts import collect_artwork_library as cli
from src import artwork_enrichment as ae
from src import library_collection as lc
from src.library_collectors import Candidate, PageResult, fetch_aic


AGY4_DB_COPY = Path(
    "/Users/ufuk/Developer/instagram-art-bot-push/data/knowledge_engine_v1_4_1/staging/agy_run1/agy4/library.sqlite3"
)


def _preexisting_row(cid: str, title: str, artist: str = "Jan Steen", **extra: Any) -> dict[str, Any]:
    museum, oid = cid.split("_", 1)
    row = {
        "canonical_id": cid,
        "museum_code": museum,
        "source_object_id": oid,
        "museum_name": museum.upper(),
        "museum_record_url": f"https://example.org/{oid}",
        "title": title,
        "artist_name": artist,
        "creation_date": "1660",
        "artistic_technique_json": '["oil on canvas"]',
        "subjects_json": '["Painting"]',
        "culture": "Dutch",
        "movement_style": "Baroque",
        "style_or_period": "17th century",
        "classification": "Painting",
        "cultural_origin": "Dutch",
        "origin_place": "Netherlands",
        "image_url": f"https://example.org/{oid}.jpg",
        "image_width": 2000,
        "image_height": 1500,
        "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain",
        "image_license": "CC0-1.0",
    }
    row.update(extra)
    return row


def _cand(
    oid: str,
    *,
    title: str = "View of Delft",
    artist_name: str = "Anna Ancher",
    museum: str = "cleveland",
    type_hint: str = "Painting | oil on canvas",
    width: int | None = 2400,
    height: int | None = 1800,
    canonical_id: str | None = None,
    **extra: Any,
) -> Candidate:
    cid = canonical_id or f"{museum}_{oid}"
    base = {
        "canonical_id": cid,
        "museum_code": museum,
        "source_object_id": oid,
        "museum_name": f"{museum.upper()} Museum",
        "museum_record_url": f"https://example.org/{museum}/{oid}",
        "title": title,
        "artist_name": artist_name,
        "creation_date": "1890",
        "artistic_technique_json": '["oil on canvas"]',
        "subjects_json": '["harbor", "boats"]',
        "culture": "Danish",
        "movement_style": "",
        "style_or_period": "",
        "classification": "Painting",
        "cultural_origin": "Danish",
        "origin_place": "Denmark",
        "image_url": f"https://img.example.org/{museum}/{oid}.jpg",
        "image_width": width,
        "image_height": height,
        "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain",
        "image_license": "CC0-1.0",
    }
    base.update(extra)
    return Candidate(
        row=base,
        raw={"id": oid, "title": title},
        raw_ref=f"https://api.example.org/{museum}/{oid}",
        type_hint=type_hint,
    )


def _pages(pages: dict[int, list[Candidate]]):
    calls: list[int] = []

    def fetch(client, cursor, *, segment, page_size):
        n = int(cursor.get("page") or 0)
        calls.append(n)
        cands = pages.get(n, [])
        return PageResult(cands, {"page": n + 1}, exhausted=n + 1 >= len(pages), scanned=len(cands))

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


def _verified_snapshot(conn: sqlite3.Connection) -> dict[str, str]:
    """Hash every already-verified collected row across normalized_artworks and collection_items."""
    out: dict[str, str] = {}
    verified_ids = [
        r[0]
        for r in conn.execute(
            "SELECT canonical_id FROM collection_items WHERE verify_status IS NOT NULL ORDER BY canonical_id"
        )
    ]
    for cid in verified_ids:
        h = hashlib.sha256()
        for table in ("normalized_artworks", "collection_items"):
            row = conn.execute(f"SELECT * FROM {table} WHERE canonical_id=?", (cid,)).fetchone()
            h.update(json.dumps(row, ensure_ascii=False, default=str).encode())
        out[cid] = h.hexdigest()
    return out


@pytest.fixture()
def seeded_db(tmp_path: Path) -> Path:
    path = tmp_path / "prod.sqlite3"
    conn = init_db(path)
    with conn:
        conn.executemany(
            UPSERT_SQL,
            [
                _preexisting_row("cleveland_1", "Kitchen Scene", "Jan Steen"),
                _preexisting_row("met_9", "Harbor at Dusk", "Claude Monet"),
                _preexisting_row("aic_42", "Moonlit Path", "Caspar David Friedrich"),
            ],
        )
    ae.ensure_schema(conn)
    with conn:
        ae.replace_facts(
            conn,
            "cleveland_1",
            "museum:cleveland",
            [ae.official("subject", "kitchen"), ae.official("description", "Domestic interior.")],
            source_ref="https://example.org/1",
        )
        ae.upsert_identifier(
            conn,
            "cleveland_1",
            "accession_number",
            "1915.1",
            source="museum:cleveland",
            match_method="museum_record",
            confidence="high",
            status="source_asserted",
        )
        ae.store_raw(conn, "cleveland_1", "museum:cleveland", status="ok", payload={"id": 1}, source_ref="x")
        conn.execute(
            "INSERT OR IGNORE INTO vocabulary_terms (scheme, term_id, label_en, retrieved_at, payload_json) "
            "VALUES ('iconclass', '41C', 'nutrition', '2026-12-07T00:00:00Z', '{}')"
        )
    normalize_and_rebuild_fts(conn)
    conn.close()
    return path


STREAM = (lc.Stream("cleveland", "Painting", 10, "painting"),)
CONFIG = lc.CollectConfig(target=100, max_source_share=1.0, max_type_share=1.0)


# ----------------------------------------------------------------------------- (a) Deduplication & dedup_key


def test_rerun_collect_no_duplicates_for_preexisting_collected_and_dedup_key(seeded_db: Path) -> None:
    """Re-running collect never duplicates pre-existing or collected works and flags dedup_key collisions."""
    page0 = [
        _cand("10", title="Skagen Beach", artist_name="Anna Ancher"),
        # Intra-page exact duplicate canonical_id
        _cand("10", title="Skagen Beach Duplicate", artist_name="Anna Ancher"),
        # Exact pre-existing canonical_id
        _cand("1", title="Kitchen Scene Overwrite Attempt", artist_name="Wrong Artist"),
        # Different canonical_id but same (museum_code, source_object_id) as pre-existing cleveland_1
        _cand("1", canonical_id="cleveland_alias_1", title="Alias Attempt", artist_name="Other Artist"),
        # Cross-museum dedup_key match against pre-existing met_9 ("Claude Monet", "Harbor at Dusk")
        _cand("11", title="Harbor at Dusk!", artist_name="claude monet"),
        # Same-museum different object_id dedup_key match against newly inserted cleveland_10
        _cand("12", title="skagen beach", artist_name="Anna Ancher"),
    ]
    conn = lc.open_library(seeded_db)
    stats1 = lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: page0})}, streams=STREAM)
    assert stats1["accepted"] == 3  # cleveland_10, cleveland_11 (possible_match), cleveland_12 (possible_match)
    assert stats1["duplicates"] == 3  # intra-page 10, pre-existing 1, alias of (cleveland, 1)

    # Verify dedup_key collisions were routed to needs_verification with possible_match:<id>
    items = dict(conn.execute("SELECT canonical_id, quality_class FROM collection_items").fetchall())
    reasons = {
        cid: json.loads(r)
        for cid, r in conn.execute("SELECT canonical_id, reasons_json FROM collection_items").fetchall()
    }
    assert items["cleveland_10"] == "research_ready"
    assert items["cleveland_11"] == "needs_verification"
    assert "possible_match:met_9" in reasons["cleveland_11"]
    assert items["cleveland_12"] == "needs_verification"
    assert "possible_match:cleveland_10" in reasons["cleveland_12"]

    # Re-run 1: with saved exhausted cursor -> zero fetches, zero new rows
    fetch_again = _pages({0: page0})
    stats2 = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch_again}, streams=STREAM)
    assert fetch_again.calls == []
    assert stats2.get("accepted", 0) == 0

    # Re-run 2: reset cursor to '{}' and replay the exact same page -> all 6 skipped as duplicates
    conn.execute("UPDATE collection_source_state SET cursor_json='{}', status='active'")
    conn.commit()
    stats3 = lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: page0})}, streams=STREAM)
    assert stats3.get("accepted", 0) == 0
    assert stats3["duplicates"] == 6
    assert conn.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0] == 6  # 3 pre-existing + 3 new
    assert conn.execute("SELECT COUNT(*) FROM collection_items").fetchone()[0] == 3
    # Pre-existing cleveland_1 metadata was never overwritten
    assert conn.execute("SELECT artist_name, title FROM normalized_artworks WHERE canonical_id='cleveland_1'").fetchone() == (
        "Jan Steen",
        "Kitchen Scene",
    )
    conn.close()


# ----------------------------------------------------------------------------- (b) Interrupted runs & resume


def test_mid_stream_exception_resumes_from_saved_cursor_without_loss_or_duplication(seeded_db: Path) -> None:
    """An uncaught exception mid-stream leaves prior pages committed and resumes at the failed page."""
    all_pages = {
        0: [_cand("100", title="Dawn Over Dunes"), _cand("101", title="Boats at Anchor")],
        1: [_cand("102", title="Winter Courtyard"), _cand("103", title="Quiet Harbor")],
        2: [_cand("104", title="Evening Meadow")],
    }
    calls: list[int] = []
    should_crash = {"on_page_1": True}

    def flaky_fetch(client, cursor, *, segment, page_size):
        n = int(cursor.get("page") or 0)
        calls.append(n)
        if n == 1 and should_crash["on_page_1"]:
            should_crash["on_page_1"] = False
            raise RuntimeError("simulated mid-stream crash before page 1 completes")
        cands = all_pages.get(n, [])
        return PageResult(cands, {"page": n + 1}, exhausted=n + 1 >= len(all_pages), scanned=len(cands))

    conn = lc.open_library(seeded_db)
    with pytest.raises(RuntimeError, match="simulated mid-stream crash"):
        lc.collect(conn, CONFIG, fetchers={"cleveland": flaky_fetch}, streams=STREAM)

    # Page 0 is durably committed; cursor sits at page 1; crashed run is still 'running'
    saved_ids = [r[0] for r in conn.execute("SELECT canonical_id FROM collection_items ORDER BY 1")]
    assert saved_ids == ["cleveland_100", "cleveland_101"]
    cursor_after_crash = json.loads(
        conn.execute("SELECT cursor_json FROM collection_source_state WHERE stream='cleveland:Painting'").fetchone()[0]
    )
    assert cursor_after_crash == {"page": 1}
    assert conn.execute("SELECT status FROM collection_runs").fetchone()[0] == "running"

    # Resume: crashed run becomes 'interrupted', page 0 is NOT refetched, pages 1 & 2 complete cleanly
    stats = lc.collect(conn, CONFIG, fetchers={"cleveland": flaky_fetch}, streams=STREAM)
    assert calls == [0, 1, 1, 2]
    assert stats["status"] == "completed" and stats["accepted"] == 3 and stats.get("duplicates", 0) == 0
    final_ids = [r[0] for r in conn.execute("SELECT canonical_id FROM collection_items ORDER BY 1")]
    assert final_ids == [f"cleveland_{i}" for i in range(100, 105)]
    run_statuses = [r[0] for r in conn.execute("SELECT status FROM collection_runs ORDER BY started_at")]
    assert run_statuses == ["interrupted", "completed"]
    conn.close()


def test_mid_page_write_exception_rolls_back_atomically_and_resumes(seeded_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An exception mid-page rolls back that page's partial inserts and leaves cursor at that page."""
    all_pages = {
        0: [_cand("200", title="First Work"), _cand("201", title="Second Work")],
        1: [_cand("202", title="Third Work"), _cand("203", title="Fourth Work")],
    }
    real_write = lc.write_candidate
    tripped = {"done": False}

    def fail_on_203(conn, cand, decision, *, stream, run_id):
        if cand.row["canonical_id"] == "cleveland_203" and not tripped["done"]:
            tripped["done"] = True
            raise sqlite3.OperationalError("simulated disk hiccup mid-page")
        return real_write(conn, cand, decision, stream=stream, run_id=run_id)

    monkeypatch.setattr(lc, "write_candidate", fail_on_203)
    conn = lc.open_library(seeded_db)
    fetch = _pages(all_pages)
    with pytest.raises(sqlite3.OperationalError, match="simulated disk hiccup"):
        lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)

    # Page 0 persisted; cleveland_202 from page 1 was rolled back atomically with cursor still at page 1
    assert [r[0] for r in conn.execute("SELECT canonical_id FROM collection_items ORDER BY 1")] == [
        "cleveland_200",
        "cleveland_201",
    ]
    assert json.loads(conn.execute("SELECT cursor_json FROM collection_source_state").fetchone()[0]) == {"page": 1}

    # Resume finishes page 1 with zero loss and zero duplication
    stats = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    assert fetch.calls == [0, 1, 1]
    assert stats["accepted"] == 2 and stats.get("duplicates", 0) == 0
    assert [r[0] for r in conn.execute("SELECT canonical_id FROM collection_items ORDER BY 1")] == [
        "cleveland_200",
        "cleveland_201",
        "cleveland_202",
        "cleveland_203",
    ]
    conn.close()


def test_stop_file_mid_stream_pauses_job_and_resumes_cleanly(seeded_db: Path, tmp_path: Path) -> None:
    """Creating collection.STOP mid-stream stops after the current page; resume finishes without loss/duplication."""
    control_dir = tmp_path / "control"
    control_dir.mkdir()
    all_pages = {
        0: [_cand("300", title="Page Zero A"), _cand("301", title="Page Zero B")],
        1: [_cand("302", title="Page One A")],
        2: [_cand("303", title="Page Two A")],
    }
    calls: list[int] = []

    def stop_after_page0(client, cursor, *, segment, page_size):
        n = int(cursor.get("page") or 0)
        calls.append(n)
        cands = all_pages.get(n, [])
        if n == 0:
            # Simulate operator running `collect_artwork_library.py stop` while page 0 is running
            (control_dir / lc.STOP_FILENAME).write_text("stop-now", encoding="utf-8")
        return PageResult(cands, {"page": n + 1}, exhausted=n + 1 >= len(all_pages), scanned=len(cands))

    conn = lc.open_library(seeded_db)
    with cli.Job(control_dir) as job:
        stats1 = lc.collect(conn, CONFIG, fetchers={"cleveland": stop_after_page0}, streams=STREAM,
                            should_stop=job.should_stop)
    assert stats1["status"] == "stopped" and stats1["accepted"] == 2
    assert calls == [0]
    assert not (control_dir / lc.LOCK_FILENAME).exists()
    assert (control_dir / lc.STOP_FILENAME).exists()

    # Starting a new Job while stop file exists is refused until cleared
    with pytest.raises(SystemExit, match="stop requested"):
        with cli.Job(control_dir):
            pass

    # Clear stop file (equivalent to `resume`) and continue from saved cursor
    (control_dir / lc.STOP_FILENAME).unlink()
    with cli.Job(control_dir) as job:
        stats2 = lc.collect(conn, CONFIG, fetchers={"cleveland": stop_after_page0}, streams=STREAM,
                            should_stop=job.should_stop)
    assert stats2["status"] == "completed" and stats2["accepted"] == 2 and stats2.get("duplicates", 0) == 0
    assert calls == [0, 1, 2]
    assert [r[0] for r in conn.execute("SELECT canonical_id FROM collection_items ORDER BY 1")] == [
        "cleveland_300",
        "cleveland_301",
        "cleveland_302",
        "cleveland_303",
    ]
    conn.close()


# ----------------------------------------------------------------------------- (c) Immutability of existing & verified rows


def test_collect_verify_merge_never_modify_preexisting_or_verified_rows(seeded_db: Path, tmp_path: Path) -> None:
    """Pre-collection rows and already-verified rows remain bit-for-bit unchanged across collect, verify, and merge."""
    # First establish an already-collected + verified row in production
    prod = lc.open_library(seeded_db)
    lc.collect(
        prod,
        CONFIG,
        fetchers={"cleveland": _pages({0: [_cand("400", title="Verified Masterpiece")]})},
        streams=STREAM,
    )
    lc.verify(
        prod,
        limit=10,
        with_wikidata=False,
        probe=lambda url: {"ok": True, "reason": "ok", "bytes": 100, "width": 2400, "height": 1800},
        sleep=lambda s: None,
    )
    assert prod.execute("SELECT verify_status FROM collection_items WHERE canonical_id='cleveland_400'").fetchone()[0] == "publish_ready"
    before_baseline = lc.baseline_digest(prod)
    before_verified = _verified_snapshot(prod)
    prod.close()

    # Work on an isolated staging copy: collect new rows + duplicate/collision attempts, verify new rows
    staging_path = tmp_path / "staging.sqlite3"
    lc.backup_database(seeded_db, staging_path)
    st = lc.open_library(staging_path)
    st.execute("UPDATE collection_source_state SET status='active'")
    st.commit()
    lc.collect(
        st,
        CONFIG,
        fetchers={
            "cleveland": _pages(
                {
                    1: [
                        _cand("401", title="New Unverified Work"),
                        _cand("1", title="Attempted Preexisting Mutation", artist_name="Intruder"),
                        _cand("400", title="Attempted Verified Mutation", artist_name="Intruder"),
                        _cand("402", title="Moonlit Path", artist_name="Caspar David Friedrich"),  # dedup_key match to aic_42
                    ]
                }
            )
        },
        streams=STREAM,
    )
    probe_calls: list[str] = []

    def fake_probe(url: str) -> dict[str, Any]:
        probe_calls.append(url)
        return {"ok": True, "reason": "ok", "bytes": 120, "width": 2000, "height": 1600}

    lc.verify(st, limit=20, with_wikidata=False, probe=fake_probe, sleep=lambda s: None)
    # Already-verified cleveland_400 must never be re-probed
    assert "https://img.example.org/cleveland/400.jpg" not in probe_calls
    after_staging_baseline = lc.baseline_digest(st)
    assert lc.compare_baseline(before_baseline, after_staging_baseline) == []
    assert _verified_snapshot(st)["cleveland_400"] == before_verified["cleveland_400"]
    st.close()

    # Merge staging into production and check baseline_digest + verified snapshot + vocabulary
    prod = lc.open_library(seeded_db)
    counts = lc.merge_into(prod, staging_path)
    assert counts["normalized_artworks"] == 2  # cleveland_401 and cleveland_402
    assert counts["collection_items"] == 2
    after_prod_baseline = lc.baseline_digest(prod)
    assert lc.compare_baseline(before_baseline, after_prod_baseline) == []
    assert _verified_snapshot(prod)["cleveland_400"] == before_verified["cleveland_400"]
    # Second merge is a no-op and preserves baseline
    counts2 = lc.merge_into(prod, staging_path)
    assert counts2["normalized_artworks"] == 0
    assert lc.compare_baseline(before_baseline, lc.baseline_digest(prod)) == []
    prod.close()


@pytest.mark.skipif(not AGY4_DB_COPY.is_file(), reason="AGY 4 staging DB copy not present")
def test_real_51206_copy_existing_and_verified_rows_unchanged(tmp_path: Path) -> None:
    """On a temp copy of the 52,234-row library, collect/verify/merge never touch the 51,206 pre-collection or 145 verified rows."""
    prod_copy = tmp_path / "prod_copy.sqlite3"
    staging_copy = tmp_path / "staging_copy.sqlite3"
    lc.backup_database(AGY4_DB_COPY, prod_copy)
    lc.backup_database(prod_copy, staging_copy)

    pconn = sqlite3.connect(f"file:{prod_copy}?mode=ro", uri=True)
    before_baseline = lc.baseline_digest(pconn)
    before_verified = _verified_snapshot(pconn)
    pconn.close()

    assert before_baseline["normalized_artworks"]["rows"] == 51206
    assert len(before_verified) == 145

    # Run mocked collect + verify on staging_copy using an isolated test stream
    sconn = lc.open_library(staging_copy)
    test_stream = (lc.Stream("cleveland", "QA_Mock", 10, "painting"),)
    lc.collect(
        sconn,
        lc.CollectConfig(target=5, max_source_share=1.0, max_type_share=1.0),
        fetchers={
            "cleveland": _pages(
                {
                    0: [
                        _cand("99999001", title="QA Synthetic Study I"),
                        _cand("99999002", title="QA Synthetic Study II"),
                    ]
                }
            )
        },
        streams=test_stream,
    )
    lc.verify(
        sconn,
        limit=5,
        with_wikidata=False,
        probe=lambda url: {"ok": True, "reason": "ok", "bytes": 50, "width": 2000, "height": 1500},
        sleep=lambda s: None,
    )
    assert lc.compare_baseline(before_baseline, lc.baseline_digest(sconn)) == []
    after_staging_verified = _verified_snapshot(sconn)
    for cid, digest in before_verified.items():
        assert after_staging_verified[cid] == digest
    sconn.close()

    # Merge staging_copy into prod_copy and prove zero modification to all 51,206 + 145 rows
    pconn_rw = lc.open_library(prod_copy)
    counts = lc.merge_into(pconn_rw, staging_copy)
    assert counts["normalized_artworks"] == 2
    assert lc.compare_baseline(before_baseline, lc.baseline_digest(pconn_rw)) == []
    after_prod_verified = _verified_snapshot(pconn_rw)
    assert set(before_verified).issubset(set(after_prod_verified))
    for cid, digest in before_verified.items():
        assert after_prod_verified[cid] == digest
    pconn_rw.close()


# ----------------------------------------------------------------------------- (d) Real engine bug exposed (failing test)


@pytest.mark.xfail(reason="fixed on agy/collection-diversity", strict=False)
def test_bug_aic_resume_with_varying_page_size_skips_records(seeded_db: Path) -> None:
    """REAL ENGINE BUG: collect() varies page_size (room*2) while fetch_aic() paginates by 1-based page number.

    When Run 1 uses a small target (e.g. target=5 -> page_size=10, page=1 returns items 0..9, cursor={'page': 2})
    and Run 2 resumes with a larger target (e.g. target=30 -> page_size=60, page=2), AIC's page-number API
    returns items 60..119, silently skipping items 10..59 forever.
    """
    catalog = [
        {
            "id": 90000 + i,
            "title": f"AIC Study Number {i}",
            "artist_title": "Claude Monet",
            "date_display": "1885",
            "medium_display": "Oil on canvas",
            "place_of_origin": "France",
            "style_titles": ["Impressionism"],
            "classification_title": "painting",
            "artwork_type_title": "Painting",
            "department_title": "Painting and Sculpture of Europe",
            "subject_titles": ["landscapes"],
            "is_public_domain": True,
            "image_id": f"img-{i}",
            "thumbnail": {"width": 2400, "height": 1800},
        }
        for i in range(1, 31)
    ]

    class FakeAICClient:
        def __init__(self) -> None:
            self.requests = 0
            self.bytes = 0
            self.calls: list[tuple[int, int]] = []

        def get_json(self, url: str, *, params=None, headers=None, timeout: float = 45.0) -> dict[str, Any]:
            self.requests += 1
            page = int(params["page"])
            limit = int(params["limit"])
            self.calls.append((page, limit))
            start = (page - 1) * limit
            batch = catalog[start : start + limit]
            total_pages = (len(catalog) + limit - 1) // limit
            return {
                "data": batch,
                "config": {"iiif_url": "https://www.artic.edu/iiif/2"},
                "pagination": {"total": len(catalog), "limit": limit, "current_page": page, "total_pages": total_pages},
            }

    client = FakeAICClient()
    aic_stream = (lc.Stream("aic", "all", 100),)
    conn = lc.open_library(seeded_db)

    # Run 1: small target=5 -> collect() shrinks page_size to max(5, min(100, 5*2)) = 10 -> fetches page=1, limit=10
    lc.collect(
        conn,
        lc.CollectConfig(target=5, max_source_share=1.0, max_type_share=1.0),
        client=client,  # type: ignore[arg-type]
        fetchers={"aic": fetch_aic},
        streams=aic_stream,
    )
    # Run 2: larger target=30 -> collect() computes page_size=60 -> fetches page=2, limit=60 -> SKIPS items 11..30!
    lc.collect(
        conn,
        lc.CollectConfig(target=30, max_source_share=1.0, max_type_share=1.0),
        client=client,  # type: ignore[arg-type]
        fetchers={"aic": fetch_aic},
        streams=aic_stream,
    )

    collected = sorted(
        int(r[0].split("_", 1)[1])
        for r in conn.execute("SELECT canonical_id FROM collection_items WHERE museum_code='aic'")
    )
    conn.close()
    expected = [90000 + i for i in range(1, 31)]
    assert collected == expected, (
        f"AIC pagination skipped records due to varying page_size across pages/runs: "
        f"calls={client.calls}, collected={len(collected)}/30"
    )


@pytest.mark.xfail(reason="fixed on agy/collection-diversity", strict=False)
def test_bug_unknown_culture_placeholder_bypasses_no_artist_or_culture_gate() -> None:
    """REAL ENGINE BUG: culture='unknown' is truthy and bypasses no_artist_or_culture (seen on smk_KKSgb15902)."""
    cand = _cand(
        "99001",
        museum="smk",
        artist_name="Unknown",
        culture="unknown",
        cultural_origin="unknown",
        origin_place="",
    )
    decision = lc.classify_candidate(cand)
    assert decision.quality_class == "needs_verification" and "no_artist_or_culture" in decision.reasons


def test_smk_secondary_production_attribution_when_primary_is_placeholder() -> None:
    """normalize_smk falls back to the first real creator in production[] and preserves ATTRIBUTION_ROLES."""
    from src.library_collectors import normalize_smk

    base = {
        "object_number": "KKSgb15902",
        "public_domain": True,
        "image_iiif_id": "https://iiif.smk.dk/x",
        "titles": [{"title": "Skovlandskab med et knækket træ", "language": "dansk"}],
        "artist": ["Ubekendt"],
        "production_date": [{"start": "1800-01-01", "end": "1899-12-31", "period": "1800-1899"}],
        "object_names": [{"name": "Drawing"}],
        "techniques": ["Black chalk and white colour"],
        "rights": "https://creativecommons.org/publicdomain/mark/1.0/",
    }

    # Case 1: Ubekendt KKS primary + "copy after" in production[1] (smk_KKSgb15902)
    copy_after = {
        **base,
        "production": [
            {"creator": "Ubekendt KKS", "creator_surname": "Ubekendt KKS", "creator_nationality": "Unknown"},
            {
                "creator": "Ruisdael, Jacob Isaacksz. van",
                "creator_forename": "Jacob Isaacksz. van",
                "creator_surname": "Ruisdael",
                "creator_role": "copy after",
                "creator_nationality": "Dutch",
            },
        ],
    }
    cand = normalize_smk(copy_after)
    assert cand is not None
    assert cand.row["artist_name"] == "Copy after Jacob Isaacksz. van Ruisdael"

    # Case 2: "Unknown" primary + printer skipped + "workshop of" kept
    workshop = {
        **base,
        "artist": ["Unknown"],
        "production": [
            {"creator": "Unknown", "creator_surname": "Unknown"},
            {"creator": "Rihel, Theodosius", "creator_forename": "Theodosius", "creator_surname": "Rihel", "creator_role": "printer"},
            {"creator": "Rembrandt van Rijn", "creator_forename": "Rembrandt", "creator_surname": "van Rijn", "creator_role": "workshop of"},
        ],
    }
    cand2 = normalize_smk(workshop)
    assert cand2 is not None
    assert cand2.row["artist_name"] == "Workshop of Rembrandt van Rijn"

    # Case 3: Historical rejected attribution ("earlier ascribed to") is NOT promoted to current artist
    earlier = {
        **base,
        "production": [
            {"creator": "Ubekendt italiensk", "creator_surname": "Ubekendt italiensk", "creator_nationality": "Italian"},
            {"creator": "Lauri, Filippo", "creator_forename": "Filippo", "creator_surname": "Lauri", "creator_role": "earlier ascribed to"},
        ],
    }
    cand3 = normalize_smk(earlier)
    assert cand3 is not None
    assert cand3.row["artist_name"] == "Unknown Artist"
