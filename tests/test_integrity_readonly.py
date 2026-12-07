"""Tests for read-only integrity checks, AIC cursor migration, and merged engine integration."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from scripts import collect_artwork_library as cli
from scripts.build_artwork_library import UPSERT_SQL, init_db, normalize_and_rebuild_fts
from src import artwork_enrichment as ae
from src import library_collection as lc
from src.library_collectors import (
    AIC_API_PAGE_SIZE,
    Candidate,
    PageResult,
    fetch_aic,
    normalize_aic,
    normalize_cleveland,
    normalize_smk,
)

AGY3_DB_COPY = Path(
    "/Users/ufuk/Developer/instagram-art-bot-push/data/knowledge_engine_v1_4_1/staging/agy_run2/agy3/library.sqlite3"
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _existing(cid: str, title: str, artist: str = "Jan Steen", **extra: Any) -> dict[str, Any]:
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


def _make_base_db(path: Path, *, with_collection_schema: bool = False) -> Path:
    conn = init_db(path)
    with conn:
        conn.executemany(
            UPSERT_SQL,
            [
                _existing("cleveland_1", "Kitchen Scene", "Jan Steen"),
                _existing("met_9", "Harbor at Dusk", "Claude Monet"),
                _existing("aic_42", "Moonlit Path", "Caspar David Friedrich"),
            ],
        )
    ae.ensure_schema(conn)
    with conn:
        ae.replace_facts(
            conn,
            "cleveland_1",
            "museum:cleveland",
            [ae.official("subject", "kitchen")],
            source_ref="https://example.org/1",
        )
        conn.execute(
            "INSERT OR IGNORE INTO vocabulary_terms (scheme, term_id, label_en, retrieved_at, payload_json) "
            "VALUES ('iconclass', '41C', 'nutrition', '2026-12-07T00:00:00Z', '{}')"
        )
    normalize_and_rebuild_fts(conn)
    if with_collection_schema:
        lc.ensure_schema(conn)
        conn.commit()
    conn.close()
    return path


# ----------------------------------------------------------------------------- Task A: Read-only integrity


def test_integrity_preserves_baseline_and_target_sha256(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Running integrity never mutates baseline or checked DB hashes, even when baseline lacks collection tables."""
    baseline = _make_base_db(tmp_path / "baseline #1.sqlite3", with_collection_schema=False)
    staging = tmp_path / "staging copy.sqlite3"
    lc.backup_database(baseline, staging)

    base_hash_before = _sha256(baseline)
    staging_hash_before = _sha256(staging)

    # Lock baseline permissions at the OS level to prove zero write attempts happen.
    os.chmod(baseline, 0o444)
    try:
        rc = cli.main(["integrity", "--baseline", str(baseline), "--db", str(staging)])
    finally:
        os.chmod(baseline, 0o644)

    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is True
    assert out["problems"] == []
    assert _sha256(baseline) == base_hash_before
    assert _sha256(staging) == staging_hash_before
    for suffix in ("-journal", "-wal", "-shm"):
        assert not Path(f"{baseline}{suffix}").exists()
        assert not Path(f"{staging}{suffix}").exists()

    # Baseline schema was never touched by ensure_schema.
    ro = lc.open_readonly(baseline)
    try:
        assert ro.execute("SELECT 1 FROM sqlite_master WHERE name='collection_items'").fetchone() is None
        assert ro.execute("SELECT 1 FROM sqlite_master WHERE name='collection_deferred'").fetchone() is None
    finally:
        ro.close()


def test_integrity_detects_real_mutations_without_touching_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """integrity still detects mutations to pre-existing rows, facts, vocabulary, and FTS."""
    baseline = _make_base_db(tmp_path / "baseline.sqlite3", with_collection_schema=True)
    base_hash = _sha256(baseline)

    # 1. Pre-existing normalized_artworks row modified
    mut_row = tmp_path / "mut_row.sqlite3"
    lc.backup_database(baseline, mut_row)
    conn = sqlite3.connect(mut_row)
    with conn:
        conn.execute("UPDATE normalized_artworks SET title='Tampered Title' WHERE canonical_id='cleveland_1'")
    conn.close()
    rc = cli.main(["integrity", "--baseline", str(baseline), "--db", str(mut_row)])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 2 and rep["ok"] is False
    assert any("normalized_artworks" in p for p in rep["problems"])
    assert _sha256(baseline) == base_hash

    # 2. Pre-existing artwork_facts modified
    mut_fact = tmp_path / "mut_fact.sqlite3"
    lc.backup_database(baseline, mut_fact)
    conn = sqlite3.connect(mut_fact)
    with conn:
        conn.execute("UPDATE artwork_facts SET value='tampered' WHERE canonical_id='cleveland_1'")
    conn.close()
    rep2 = lc.check_integrity(baseline, mut_fact)
    assert rep2["ok"] is False and any("artwork_facts" in p for p in rep2["problems"])

    # 3. Existing vocabulary term modified
    mut_vocab = tmp_path / "mut_vocab.sqlite3"
    lc.backup_database(baseline, mut_vocab)
    conn = sqlite3.connect(mut_vocab)
    with conn:
        conn.execute("UPDATE vocabulary_terms SET label_en='altered' WHERE term_id='41C'")
    conn.close()
    rep3 = lc.check_integrity(baseline, mut_vocab)
    assert rep3["ok"] is False and any("vocabulary_terms" in p for p in rep3["problems"])

    # 4. Missing FTS row
    mut_fts = tmp_path / "mut_fts.sqlite3"
    lc.backup_database(baseline, mut_fts)
    conn = sqlite3.connect(mut_fts)
    with conn:
        conn.execute("DELETE FROM artworks_fts WHERE canonical_id='met_9'")
    conn.close()
    rep4 = lc.check_integrity(baseline, mut_fts)
    assert rep4["ok"] is False and any("search index" in p for p in rep4["problems"])
    assert _sha256(baseline) == base_hash


def test_open_readonly_rejects_writes_and_backup_and_status_preserve_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """open_readonly enforces query_only, and backup_database/status leave read-only sources untouched."""
    src = _make_base_db(tmp_path / "prod.sqlite3", with_collection_schema=False)
    src_hash = _sha256(src)
    os.chmod(src, 0o444)
    try:
        ro = lc.open_readonly(src)
        try:
            with pytest.raises(sqlite3.OperationalError):
                ro.execute("CREATE TABLE should_fail (x INT)")
            with pytest.raises(sqlite3.OperationalError):
                ro.execute("UPDATE normalized_artworks SET title='x' WHERE canonical_id='cleveland_1'")
        finally:
            ro.close()

        copy_path = tmp_path / "copied.sqlite3"
        lc.backup_database(src, copy_path)
        assert copy_path.is_file()

        rc = cli.main(["status", "--db", str(src)])
        assert rc == 0
        status_out = json.loads(capsys.readouterr().out)
        assert status_out["library_total"] == 3
    finally:
        os.chmod(src, 0o644)

    assert _sha256(src) == src_hash


# ----------------------------------------------------------------------------- Task B: AIC cursor migration


def test_migrate_aic_cursor_dry_run_apply_idempotent_and_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI migrate-aic-cursor is dry-run by default, writes a diff CSV, applies once, and is idempotent."""
    db_path = _make_base_db(tmp_path / "aic_mig.sqlite3", with_collection_schema=True)
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute(
            "INSERT INTO collection_source_state "
            "(stream, source, segment, cursor_json, status, scanned, accepted, requests, updated_at) "
            "VALUES ('aic:all', 'aic', 'all', ?, 'active', 528, 28, 7, '2026-12-07T19:19:31Z')",
            (json.dumps({"page": 8, "total_pages": 2152}),),
        )
    conn.close()

    before_hash = _sha256(db_path)
    diff_dry = tmp_path / "diff_dry.csv"
    rc = cli.main(["migrate-aic-cursor", "--db", str(db_path), "--offset", "42", "--diff-csv", str(diff_dry)])
    out_dry = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out_dry["action"] == "dry_run" and out_dry["changed"] is True and out_dry["applied"] is False
    assert out_dry["old_cursor"] == {"page": 8, "total_pages": 2152}
    assert out_dry["new_cursor"] == {"offset": 42, "limit": AIC_API_PAGE_SIZE}
    # Dry-run opened strictly read-only: file hash unchanged!
    assert _sha256(db_path) == before_hash
    with diff_dry.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1 and rows[0]["action"] == "dry_run" and rows[0]["applied"] == "False"

    # Apply migration
    diff_apply = tmp_path / "diff_apply.csv"
    rc2 = cli.main(
        ["migrate-aic-cursor", "--db", str(db_path), "--offset", "42", "--diff-csv", str(diff_apply), "--apply"]
    )
    out_apply = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert out_apply["action"] == "migrated" and out_apply["changed"] is True and out_apply["applied"] is True
    ro = lc.open_readonly(db_path)
    try:
        stored = ro.execute(
            "SELECT cursor_json, scanned, accepted, requests FROM collection_source_state WHERE stream='aic:all'"
        ).fetchone()
    finally:
        ro.close()
    assert json.loads(stored[0]) == {"offset": 42, "limit": AIC_API_PAGE_SIZE}
    assert stored[1:] == (528, 28, 7)

    # Idempotent second run with same offset
    rc3 = cli.main(["migrate-aic-cursor", "--db", str(db_path), "--offset", "42", "--apply"])
    out_noop = json.loads(capsys.readouterr().out)
    assert rc3 == 0 and out_noop["action"] == "noop_already_migrated" and out_noop["changed"] is False

    # Never clobbers an already-migrated offset cursor with a different offset
    rc4 = cli.main(["migrate-aic-cursor", "--db", str(db_path), "--offset", "0", "--apply"])
    out_skip = json.loads(capsys.readouterr().out)
    assert rc4 == 0 and out_skip["action"] == "skipped_non_legacy" and out_skip["changed"] is False

    # Validation checks
    ro = lc.open_readonly(db_path)
    try:
        with pytest.raises(ValueError):
            lc.migrate_aic_cursor(ro, offset=-1)
        with pytest.raises(ValueError):
            lc.migrate_aic_cursor(ro, offset=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            lc.migrate_aic_cursor(ro, offset=0, stream="smk:Painting")
    finally:
        ro.close()


def test_aic_legacy_cursor_resume_skips_zero_records_with_fake_client(tmp_path: Path) -> None:
    """Reproduce production's 7 legacy variable-limit pages; resuming (with or without migration) skips 0 records."""
    catalog_size = 750
    catalog = [
        {
            "id": 50000 + i,
            "title": f"AIC Catalog Work {i}",
            "artist_title": f"Artist {i}",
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
        for i in range(catalog_size)
    ]

    class FakeAICClient:
        def __init__(self) -> None:
            self.requests = 0
            self.bytes = 0
            self.calls: list[tuple[int, int]] = []

        def get_json(self, url: str, *, params: dict[str, Any] | None = None, headers=None, timeout: float = 45.0):
            self.requests += 1
            if "params" in params:  # current fetch_aic: keyset search, id ascending
                query = json.loads(params["params"])
                after_id = next(f["range"]["id"]["gt"] for f in query["query"]["bool"]["filter"] if "range" in f)
                limit = int(query["limit"])
                self.calls.append((after_id, limit))
                matching = [i for i in catalog if i["id"] > after_id]
                return {"data": matching[:limit], "config": {"iiif_url": "https://www.artic.edu/iiif/2"},
                        "pagination": {"total": len(matching), "limit": limit}}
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

    def legacy_fetch_aic(client: FakeAICClient, cursor: dict[str, Any], *, segment: str, page_size: int) -> PageResult:
        """Exact pre-fix AIC page-number fetcher that varied API limit across runs."""
        page = int(cursor.get("page") or 1)
        payload = client.get_json("https://api.artic.edu/api/v1/artworks", params={"page": page, "limit": page_size})
        batch = payload["data"]
        cands = [c for c in (normalize_aic(i) for i in batch) if c]
        total_pages = int(payload["pagination"]["total_pages"])
        return PageResult(cands, {"page": page + 1, "total_pages": total_pages}, page >= total_pages, len(batch))

    # Build a DB that underwent the exact 7 legacy requests seen in production:
    # limits [42, 100, 100, 100, 100, 24, 62] -> leaves cursor {"page": 8, "total_pages": 13},
    # scanned = 528, with gaps at offsets 42..99 and 500..749!
    base_db = _make_base_db(tmp_path / "legacy_aic.sqlite3", with_collection_schema=True)
    conn = lc.open_library(base_db)
    legacy_client = FakeAICClient()
    cursor: dict[str, Any] = {}
    for legacy_limit in (42, 100, 100, 100, 100, 24, 62):
        res = legacy_fetch_aic(legacy_client, cursor, segment="all", page_size=legacy_limit)
        with conn:
            for cand in res.candidates:
                dec = lc.classify_candidate(cand)
                if dec.accepted:
                    dedup_key = lc._make_dedup_key(cand.row["artist_name"], cand.row["title"])
                    kind, _ = lc._duplicate_reason(conn, cand.row, dedup_key)
                    if kind != "duplicate":
                        lc.write_candidate(conn, cand, dec, stream="aic:all", run_id="legacy")
            cursor = res.next_cursor
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO collection_source_state "
            "(stream, source, segment, cursor_json, status, scanned, accepted, requests, updated_at) "
            "VALUES ('aic:all', 'aic', 'all', ?, 'active', 528, 442, 7, '2026-12-07T19:19:31Z')",
            (json.dumps(cursor),),
        )
    conn.close()
    assert cursor["page"] == 8

    # Without any migration the keyset fetcher restarts a legacy {"page": 8} cursor from the
    # beginning, so the legacy gaps 42..99 and 500..749 are recovered (rescans are deduplicated).
    unmigrated_db = tmp_path / "unmigrated.sqlite3"
    lc.backup_database(base_db, unmigrated_db)
    uconn = lc.open_library(unmigrated_db)
    uclient = FakeAICClient()
    lc.collect(
        uconn,
        lc.CollectConfig(target=1000, max_source_share=1.0, max_type_share=1.0),
        client=uclient,  # type: ignore[arg-type]
        fetchers={"aic": fetch_aic},
        streams=(lc.Stream("aic", "all", 100),),
    )
    unmigrated_ids = {
        int(r[0].split("_", 1)[1])
        for r in uconn.execute("SELECT canonical_id FROM collection_items WHERE museum_code='aic'")
    }
    uconn.close()
    assert unmigrated_ids == {50000 + i for i in range(catalog_size)}

    # Now migrate BOTH verified offset=42 (static first unscanned) and offset=0 (live-drift safe reset),
    # resume with varying targets, and prove 100% of 750 records collected with zero skips and zero duplicates.
    for verified_offset in (42, 0):
        mig_db = tmp_path / f"migrated_{verified_offset}.sqlite3"
        lc.backup_database(base_db, mig_db)
        mconn = lc.open_library(mig_db)
        res_mig = lc.migrate_aic_cursor(mconn, offset=verified_offset, apply=True)
        assert res_mig["action"] == "migrated"
        assert res_mig["new_cursor"] == {"offset": verified_offset, "limit": AIC_API_PAGE_SIZE}

        client = FakeAICClient()
        aic_stream = (lc.Stream("aic", "all", 100),)
        for target in (7, 19, 1000):
            lc.collect(
                mconn,
                lc.CollectConfig(
                    target=target,
                    budgets={"aic": lc.SourceBudget(500, 1000)},
                    max_source_share=1.0,
                    max_type_share=1.0,
                ),
                client=client,  # type: ignore[arg-type]
                fetchers={"aic": fetch_aic},
                streams=aic_stream,
            )
        collected = sorted(
            int(r[0].split("_", 1)[1])
            for r in mconn.execute("SELECT canonical_id FROM collection_items WHERE museum_code='aic'")
        )
        mconn.close()
        assert collected == [50000 + i for i in range(catalog_size)]


# ----------------------------------------------------------------------------- Task C: Merged engine end-to-end


def _build_three_museum_candidates() -> tuple[dict[str, list[Candidate]], dict[str, int]]:
    """Build 42 realistic candidates across 3 museums exercising SMK fallback, placeholder gate, and diversity."""
    dates = ["1350", "1520", "1740", "1885", "1920"]
    cultures = [
        ("Japanese", "Japan"),
        ("Indian", "India"),
        ("Persian", "Iran"),
        ("Nigerian", "Nigeria"),
        ("American", "United States"),
        ("French", "France"),
    ]
    smk_cands: list[Candidate] = []
    # 1. SMK fallback: primary Ubekendt KKS + copy after
    c = normalize_smk(
        {
            "object_number": "ITSMK01",
            "public_domain": True,
            "image_iiif_id": "https://iiif.smk.dk/it1",
            "titles": [{"title": "Forest Landscape", "language": "english"}],
            "artist": ["Ubekendt"],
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
            "production_date": [{"start": "1710-01-01", "end": "1750-12-31", "period": "1710-1750"}],
            "object_names": [{"name": "Drawing"}],
            "techniques": ["Black chalk"],
            "rights": "https://creativecommons.org/publicdomain/zero/1.0/",
            "image_width": 2400,
            "image_height": 1800,
        }
    )
    assert c is not None
    smk_cands.append(c)

    # 2. SMK fallback: primary Unknown + printer skipped + workshop of kept
    c = normalize_smk(
        {
            "object_number": "ITSMK02",
            "public_domain": True,
            "image_iiif_id": "https://iiif.smk.dk/it2",
            "titles": [{"title": "Workshop Study", "language": "english"}],
            "artist": ["Unknown"],
            "production": [
                {"creator": "Unknown", "creator_surname": "Unknown"},
                {"creator": "Printer Name", "creator_role": "printer"},
                {
                    "creator": "Rembrandt van Rijn",
                    "creator_forename": "Rembrandt",
                    "creator_surname": "van Rijn",
                    "creator_role": "workshop of",
                    "creator_nationality": "Dutch",
                },
            ],
            "production_date": [{"start": "1650-01-01", "end": "1660-12-31", "period": "1650-1660"}],
            "object_names": [{"name": "Print"}],
            "techniques": ["Etching"],
            "rights": "https://creativecommons.org/publicdomain/zero/1.0/",
            "image_width": 2200,
            "image_height": 1600,
        }
    )
    assert c is not None
    smk_cands.append(c)

    # 3. SMK placeholder gate: Ubekendt + unknown nationality + earlier ascribed to -> Unknown Artist + no_artist_or_culture
    c = normalize_smk(
        {
            "object_number": "ITSMK03",
            "public_domain": True,
            "image_iiif_id": "https://iiif.smk.dk/it3",
            "titles": [{"title": "Anonymous Sketch", "language": "english"}],
            "artist": ["Ubekendt"],
            "production": [
                {"creator": "Ubekendt", "creator_surname": "Ubekendt", "creator_nationality": "unknown"},
                {"creator": "Lauri, Filippo", "creator_role": "earlier ascribed to"},
            ],
            "production_date": [{"start": "1720-01-01", "end": "1740-12-31", "period": "1720-1740"}],
            "object_names": [{"name": "Drawing"}],
            "techniques": ["Pen and ink"],
            "rights": "https://creativecommons.org/publicdomain/zero/1.0/",
            "image_width": 2000,
            "image_height": 1500,
        }
    )
    assert c is not None
    smk_cands.append(c)

    # 4..14: 11 more diverse SMK items
    for i in range(4, 15):
        cult, _ = cultures[i % len(cultures)]
        dt = dates[i % len(dates)]
        obj_name, tech = [("Drawing", "Ink"), ("Print", "Woodcut"), ("Sculpture", "Bronze")][i % 3]
        c = normalize_smk(
            {
                "object_number": f"ITSMK{i:02d}",
                "public_domain": True,
                "image_iiif_id": f"https://iiif.smk.dk/it{i}",
                "titles": [{"title": f"SMK Integration Work {i}", "language": "english"}],
                "artist": [f"SMK Artist {i}"],
                "production": [
                    {
                        "creator": f"SMK Artist {i}",
                        "creator_forename": "SMK",
                        "creator_surname": f"Artist {i}",
                        "creator_role": "artist",
                        "creator_nationality": cult,
                    }
                ],
                "production_date": [{"start": f"{dt}-01-01", "end": f"{dt}-12-31", "period": dt}],
                "object_names": [{"name": obj_name}],
                "techniques": [tech],
                "rights": "https://creativecommons.org/publicdomain/zero/1.0/",
                "image_width": 2400,
                "image_height": 1800,
            }
        )
        assert c is not None
        smk_cands.append(c)

    # 14 AIC candidates (including one with Unknown Artist + valid culture Japanese, and one with Unknown + unknown)
    aic_cands: list[Candidate] = []
    for i in range(1, 15):
        cult, place = cultures[i % len(cultures)]
        dt = dates[i % len(dates)]
        atype, med = [("Print", "Woodblock print"), ("Drawing", "Graphite on paper"), ("Sculpture", "Terracotta"), ("Photograph", "Albumen print")][i % 4]
        artist_title = f"AIC Artist {i}"
        if i == 1:
            artist_title = ""  # Unknown Artist with valid place_of_origin -> must NOT trigger no_artist_or_culture
            place = "Japan"
        elif i == 2:
            artist_title = "Unknown"  # placeholder artist + placeholder place -> MUST trigger no_artist_or_culture
            place = "unknown"
        c = normalize_aic(
            {
                "id": 880000 + i,
                "title": f"AIC Integration Study {i}",
                "artist_title": artist_title,
                "date_display": dt,
                "medium_display": med,
                "place_of_origin": place,
                "style_titles": ["Study"],
                "classification_title": atype.lower(),
                "artwork_type_title": atype,
                "department_title": "Prints and Drawings",
                "subject_titles": ["landscape"],
                "is_public_domain": True,
                "image_id": f"it-aic-{i}",
                "thumbnail": {"width": 2500, "height": 1900},
            }
        )
        assert c is not None
        aic_cands.append(c)

    # 14 Cleveland candidates across diverse types, centuries, regions
    cma_cands: list[Candidate] = []
    for i in range(1, 15):
        cult, place = cultures[i % len(cultures)]
        dt = dates[i % len(dates)]
        ctype, tech = [("Sculpture", "Bronze"), ("Print", "Etching"), ("Drawing", "Chalk on paper"), ("Miniature", "Opaque watercolor")][i % 4]
        c = normalize_cleveland(
            {
                "id": 990000 + i,
                "share_license_status": "CC0",
                "title": f"CMA Integration Piece {i}",
                "type": ctype,
                "technique": tech,
                "creation_date": dt,
                "url": f"https://www.clevelandart.org/art/{990000 + i}",
                "creators": [{"description": f"CMA Artist {i} ({cult})"}],
                "culture": [cult],
                "find_spot": place,
                "department": "Art of the World",
                "images": {"web": {"url": f"https://openaccess-cdn.clevelandart.org/it{i}.jpg", "width": 2400, "height": 1800}},
            }
        )
        assert c is not None
        cma_cands.append(c)

    pools = {"smk": smk_cands, "aic": aic_cands, "cleveland": cma_cands}
    meta = {"total": len(smk_cands) + len(aic_cands) + len(cma_cands)}
    return pools, meta


def _run_merged_engine_scenario(base_db: Path, work_db: Path) -> None:
    """Shared end-to-end assertion suite run on both fixture DB and real 52,234-row staging copy."""
    pools, meta = _build_three_museum_candidates()
    assert meta["total"] == 42

    base_hash = _sha256(base_db)
    ro_before = lc.open_readonly(base_db)
    try:
        before_baseline = lc.baseline_digest(ro_before)
        prior_collected = {
            r[0]: r
            for r in ro_before.execute(
                "SELECT canonical_id, art_type, quality_class, verify_status FROM collection_items"
            ).fetchall()
        } if ro_before.execute("SELECT 1 FROM sqlite_master WHERE name='collection_items'").fetchone() else {}
    finally:
        ro_before.close()

    def make_fetcher(items: list[Candidate]):
        def fetch(client, cursor, *, segment, page_size):
            off = int(cursor.get("offset") or 0)
            # Return chunks of 10 regardless of smaller room to exercise per-candidate quota deferring.
            batch = items[off : off + max(page_size, 10)]
            nxt = off + len(batch)
            return PageResult(batch, {"offset": nxt}, exhausted=nxt >= len(items), scanned=len(batch))

        return fetch

    fetchers = {m: make_fetcher(cands) for m, cands in pools.items()}
    streams = (
        lc.Stream("smk", "IT_Mock", 10),
        lc.Stream("aic", "IT_Mock", 10),
        lc.Stream("cleveland", "IT_Mock", 10),
    )
    expected_ids = {c.row["canonical_id"] for cands in pools.values() for c in cands}

    conn = lc.open_library(work_db)
    try:
        # Run 1: Tight quotas + target=15 -> enforces caps and defers blocked candidates into collection_deferred.
        r1 = lc.collect(
            conn,
            lc.CollectConfig(
                target=15,
                max_source_share=0.35,
                max_type_share=0.40,
                max_century_share=0.35,
                max_region_share=0.45,
                cumulative_quotas=False,
            ),
            fetchers=fetchers,
            streams=streams,
        )
        assert r1["accepted"] <= 15 and r1["accepted"] > 0
        assert r1.get("deferred", 0) > 0
        deferred_after_r1 = conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0]
        assert deferred_after_r1 == r1["deferred"]

        # Run 2: Relaxed quotas, target=60 -> drains every deferred candidate and completes all 3 streams.
        r2 = lc.collect(
            conn,
            lc.CollectConfig(
                target=60,
                max_source_share=1.0,
                max_type_share=1.0,
                cumulative_quotas=False,
            ),
            fetchers=fetchers,
            streams=streams,
        )
        assert r2["deferred_drained"] == deferred_after_r1
        assert conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0] == 0
        assert r1["accepted"] + r2["accepted"] == 42

        # Verify nothing lost and nothing duplicated.
        marks = ",".join("?" * len(expected_ids))
        got_items = {
            r[0]: (r[1], json.loads(r[2]))
            for r in conn.execute(
                f"SELECT canonical_id, quality_class, reasons_json FROM collection_items WHERE canonical_id IN ({marks})",
                tuple(expected_ids),
            ).fetchall()
        }
        assert set(got_items) == expected_ids
        got_lib = conn.execute(
            f"SELECT COUNT(*) FROM normalized_artworks WHERE canonical_id IN ({marks})",
            tuple(expected_ids),
        ).fetchone()[0]
        assert got_lib == 42
        got_fts = conn.execute(
            f"SELECT COUNT(*) FROM artworks_fts WHERE canonical_id IN ({marks})",
            tuple(expected_ids),
        ).fetchone()[0]
        assert got_fts == 42

        # Verify SMK fallback results persisted cleanly.
        artists = dict(
            conn.execute(
                "SELECT canonical_id, artist_name FROM normalized_artworks "
                "WHERE canonical_id IN ('smk_ITSMK01', 'smk_ITSMK02', 'smk_ITSMK03', 'aic_880001', 'aic_880002')"
            ).fetchall()
        )
        assert artists["smk_ITSMK01"] == "Copy after Jacob Isaacksz. van Ruisdael"
        assert artists["smk_ITSMK02"] == "Workshop of Rembrandt van Rijn"
        assert artists["smk_ITSMK03"] == "Unknown Artist"
        assert artists["aic_880001"] == "Unknown Artist"
        assert artists["aic_880002"] == "Unknown"

        # Verify placeholder gate: placeholder artist + placeholder culture flagged; valid culture passes.
        assert got_items["smk_ITSMK03"][0] == "needs_verification"
        assert "no_artist_or_culture" in got_items["smk_ITSMK03"][1]
        assert got_items["aic_880002"][0] == "needs_verification"
        assert "no_artist_or_culture" in got_items["aic_880002"][1]
        assert "no_artist_or_culture" not in got_items["aic_880001"][1]

        # Run 3: Replay all 3 streams from offset 0 -> zero accepted, 42 duplicates, zero deferred.
        conn.execute(
            "UPDATE collection_source_state SET cursor_json='{}', status='active' "
            "WHERE stream IN ('smk:IT_Mock', 'aic:IT_Mock', 'cleveland:IT_Mock')"
        )
        conn.commit()
        r3 = lc.collect(
            conn,
            lc.CollectConfig(target=60, max_source_share=1.0, max_type_share=1.0, cumulative_quotas=False),
            fetchers=fetchers,
            streams=streams,
        )
        assert r3.get("accepted", 0) == 0
        assert r3["duplicates"] == 42
        assert conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0] == 0

        # Prior collection_items untouched.
        if prior_collected:
            after_prior = {
                r[0]: r
                for r in conn.execute(
                    "SELECT canonical_id, art_type, quality_class, verify_status FROM collection_items "
                    "WHERE canonical_id NOT IN (" + marks + ")",
                    tuple(expected_ids),
                ).fetchall()
            }
            assert after_prior == prior_collected
    finally:
        conn.close()

    # Read-only integrity check proves pre-existing rows untouched and baseline file hash unchanged.
    report = lc.check_integrity(base_db, work_db)
    assert report["ok"] is True, report["problems"]
    assert lc.compare_baseline(before_baseline, report["checked"]) == []
    assert _sha256(base_db) == base_hash


def test_merged_engine_end_to_end_three_museums_fixture(tmp_path: Path) -> None:
    """End-to-end merged engine check across 3 museums (42 candidates) on a seeded fixture DB."""
    base_db = _make_base_db(tmp_path / "base.sqlite3", with_collection_schema=True)
    work_db = tmp_path / "work.sqlite3"
    lc.backup_database(base_db, work_db)
    _run_merged_engine_scenario(base_db, work_db)


@pytest.mark.skipif(not AGY3_DB_COPY.is_file(), reason="AGY 3 staging DB copy not present")
def test_merged_engine_end_to_end_on_staging_copy(tmp_path: Path) -> None:
    """End-to-end merged engine check on a temp copy of the real 52,234-row staging library."""
    base_db = tmp_path / "staging_base.sqlite3"
    work_db = tmp_path / "staging_work.sqlite3"
    lc.backup_database(AGY3_DB_COPY, base_db)
    lc.backup_database(base_db, work_db)
    _run_merged_engine_scenario(base_db, work_db)
