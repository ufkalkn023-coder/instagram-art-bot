"""Tests for incremental, additive library collection (src/library_collection.py)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.build_artwork_library import UPSERT_SQL, init_db, normalize_and_rebuild_fts
from src import artwork_enrichment as ae
from src import library_collection as lc
from src.library_collectors import (
    Candidate,
    PageResult,
    SourceBlocked,
    normalize_aic,
    normalize_cleveland,
    normalize_walters,
)


def _existing(cid: str, title: str, **extra) -> dict:
    museum, oid = cid.split("_", 1)
    row = {
        "canonical_id": cid, "museum_code": museum, "source_object_id": oid, "museum_name": museum.upper(),
        "museum_record_url": f"https://example.org/{oid}", "title": title, "artist_name": "Jan Steen",
        "creation_date": "1660", "artistic_technique_json": '["oil on canvas"]', "subjects_json": '["Painting"]',
        "culture": None, "movement_style": None, "style_or_period": None, "classification": "Painting",
        "cultural_origin": None, "origin_place": None, "image_url": "https://example.org/i.jpg",
        "image_width": None, "image_height": None, "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain", "image_license": "CC0-1.0",
    }
    row.update(extra)
    return row


@pytest.fixture(autouse=True)
def museum_is_not_asked(monkeypatch) -> None:
    """``verify`` asks Cleveland's live API for a maker's qualifier; here the stored record stands."""
    monkeypatch.setattr(lc, "cleveland_creators", lambda oid, **_: None)


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "lib.sqlite3"
    conn = init_db(path)
    with conn:
        conn.executemany(UPSERT_SQL, [_existing("cleveland_1", "Kitchen Scene"), _existing("met_9", "Harbor at Dusk")])
    ae.ensure_schema(conn)
    with conn:
        ae.replace_facts(conn, "cleveland_1", "museum:cleveland", [ae.official("subject", "kitchen")], source_ref="x")
    normalize_and_rebuild_fts(conn)
    conn.close()
    return path


def _cand(oid: str, *, title: str = "View of Delft", type_hint: str = "Painting | oil on canvas",
          museum: str = "cleveland", width: int | None = 2400, height: int | None = 1800, **row) -> Candidate:
    base = {
        "canonical_id": f"{museum}_{oid}", "museum_code": museum, "source_object_id": oid, "museum_name": "Museum",
        "museum_record_url": f"https://example.org/{oid}", "title": title, "artist_name": "Anna Ancher",
        "creation_date": "1890", "artistic_technique_json": '["oil on canvas"]', "subjects_json": '["harbor", "boats"]',
        "culture": "Danish", "movement_style": "", "style_or_period": "", "classification": "Painting",
        "cultural_origin": "Danish", "origin_place": "Denmark", "image_url": f"https://img.example.org/{oid}.jpg",
        "image_width": width, "image_height": height, "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain", "image_license": "CC0-1.0",
    }
    base.update(row)
    return Candidate(row=base, raw={"id": oid, "creators": []}, raw_ref=f"https://example.org/api/{oid}", type_hint=type_hint)


def _pages(pages: dict[int, list[Candidate]]):
    """Fake fetcher: cursor {'page': n}; page n returns pages[n]."""
    calls: list[int] = []

    def fetch(client, cursor, *, segment, page_size):
        n = int(cursor.get("page") or 0)
        calls.append(n)
        cands = pages.get(n, [])
        return PageResult(cands, {"page": n + 1}, exhausted=n + 1 >= len(pages), scanned=len(cands))

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


STREAM = (lc.Stream("cleveland", "Painting", 10, "painting"),)
CONFIG = lc.CollectConfig(
    target=100,
    max_source_share=1.0,
    max_type_share=1.0,
    max_century_share=1.0,
    max_region_share=1.0,
)


# ----------------------------------------------------------------------------- classification


@pytest.mark.parametrize("hint,expected", [
    ("Painting | oil on canvas", "painting"),
    ("Painting & Drawing | paintings | oil on panel", "painting"),
    ("Painting & Drawing | drawings (visual works) | ink", "drawing"),
    ("Print | Chiaroscuro woodcut", "print"),
    ("Photograph | photographic process | Gelatin silver print", "photograph"),
    ("Ceramics | vase | porcelain with enamels", None),
    ("Textile | | silk", None),
    ("Painting | | oil on porcelain", "painting"),
    ("Miniatures | leaf | opaque watercolor", "miniature"),
    ("Sculpture | statuette | bronze", "sculpture"),
    ("Arms & Armor | sword | steel", None),
    ("", None),
])
def test_classify_art_type(hint: str, expected: str | None) -> None:
    assert lc.classify_art_type(hint) == expected


def test_title_never_excludes_a_painting() -> None:
    assert lc.classify_candidate(_cand("1", title="Vase of Flowers")).accepted


def test_numeric_artist_is_never_published_as_a_name() -> None:
    cand = _cand("2", artist_name="2185")
    decision = lc.classify_candidate(cand)
    assert decision.accepted and decision.quality_class == "needs_verification"
    assert cand.row["artist_name"] == "Unknown Artist"
    assert "artist_id_unresolved" in decision.reasons


@pytest.mark.parametrize("change,reason", [
    ({"image_license": "In Copyright"}, "rejected:rights_unverified"),
    ({"image_url": ""}, "rejected:no_image"),
    ({"title": " "}, "rejected:missing_title"),
    ({"image_width": 400, "image_height": 900}, "rejected:low_resolution"),
])
def test_rejections(change: dict, reason: str) -> None:
    assert lc.classify_candidate(_cand("3", **change)).quality_class == reason


def test_modern_photographs_are_out_of_scope() -> None:
    cand = _cand("4", type_hint="Photograph | | gelatin silver print", creation_date="1972")
    assert lc.classify_candidate(cand).quality_class == "rejected:photo_not_historical"


@pytest.fixture()
def no_walters_creator_cache(monkeypatch, tmp_path: Path) -> None:
    """Pin the 'creator names not cached' path: these tests must not depend on whether
    scripts/fetch_bulk_open_data.sh has put walters_creators.csv in the local source cache."""
    import src.library_collectors as collectors

    monkeypatch.setattr(collectors, "WALTERS_CREATORS_CSV", tmp_path / "missing_walters_creators.csv")


def test_walters_numeric_creator_becomes_identifier(no_walters_creator_cache) -> None:
    cand = normalize_walters({"ObjectID": "61", "Images": "A.jpg|B.jpg", "Creators": "5547", "Title": "Temptation",
                              "Classification": "Painting & Drawing", "ObjectName": "drawings", "DateText": "1500"})
    assert cand is not None and cand.row["artist_name"] == "Unknown Artist"
    assert cand.identifiers == [("walters_creator_id", "5547", "creator name not in cached art.csv")]
    assert cand.row["image_url"].endswith("/A.jpg")


def test_source_normalizers_require_open_rights() -> None:
    assert normalize_cleveland({"id": 1, "share_license_status": "Copyrighted", "images": {}}) is None
    assert normalize_aic({"id": 5, "is_public_domain": False, "image_id": "x"}) is None
    ok = normalize_aic({"id": 5, "is_public_domain": True, "image_id": "abc", "title": "T",
                        "thumbnail": {"width": 3000, "height": 2000}, "artwork_type_title": "Painting"})
    assert ok.row["image_url"].endswith("/abc/full/1686,/0/default.jpg") and ok.row["image_width"] == 3000


# ----------------------------------------------------------------------------- line 1


def _digest(path: Path) -> dict:
    conn = sqlite3.connect(path)
    try:
        return lc.baseline_digest(conn)
    finally:
        conn.close()


def test_collect_is_additive_and_resumable(db: Path) -> None:
    before = _digest(db)
    fetch = _pages({0: [_cand("10"), _cand("11", title="Dunes")], 1: [_cand("12", title="Skagen Beach")]})
    conn = lc.open_library(db)
    stop_after_first = iter([False, True])
    stats = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM,
                       should_stop=lambda: next(stop_after_first, True))
    assert stats["status"] == "stopped" and stats["accepted"] == 2
    # Resume: continues at page 1, never refetches page 0, no duplicates.
    stats2 = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    assert fetch.calls == [0, 1] and stats2["accepted"] == 1
    rows = conn.execute("SELECT canonical_id, archive_tier, image_verified_status FROM normalized_artworks "
                        "WHERE canonical_id IN (SELECT canonical_id FROM collection_items) ORDER BY 1").fetchall()
    assert rows == [(f"cleveland_{i}", "research_only", "unverified") for i in (10, 11, 12)]
    state = conn.execute("SELECT status, cursor_json, accepted FROM collection_source_state").fetchone()
    assert state[0] == "exhausted" and json.loads(state[1]) == {"page": 2} and state[2] == 3
    # Search sees the new rows immediately.
    assert conn.execute("SELECT canonical_id FROM artworks_fts WHERE artworks_fts MATCH 'skagen'").fetchall() == [("cleveland_12",)]
    conn.close()
    assert _digest(db) == before


def test_rerun_from_reset_cursor_creates_no_duplicates(db: Path) -> None:
    fetch = _pages({0: [_cand("10"), _cand("1", title="Kitchen Scene")]})
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    conn.execute("UPDATE collection_source_state SET cursor_json='{}', status='active'")
    conn.commit()
    stats = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    assert stats.get("accepted", 0) == 0 and stats["duplicates"] == 2
    assert conn.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0] == 3
    # The pre-existing cleveland_1 was a duplicate, so it was not rewritten.
    assert conn.execute("SELECT artist_name FROM normalized_artworks WHERE canonical_id='cleveland_1'").fetchone()[0] == "Jan Steen"
    conn.close()


def test_same_title_other_museum_is_noted_and_not_merged(db: Path) -> None:
    fetch = _pages({0: [_cand("77", museum="cleveland", title="Harbor at Dusk", artist_name="Jan Steen")]})
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    qc, reasons = conn.execute("SELECT quality_class, reasons_json FROM collection_items").fetchone()
    assert qc == "research_ready" and "possible_match:met_9" in reasons  # nothing is missing; the key decides
    conn.close()


def test_refusal_pauses_stream_keeps_partial_progress(db: Path) -> None:
    def fetch(client, cursor, *, segment, page_size):
        err = SourceBlocked("HTTP_BLOCKED", 403)
        err.partial = PageResult([_cand("20")], {"page": 5}, False, 1)
        raise err

    conn = lc.open_library(db)
    stats = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    assert stats["accepted"] == 1 and stats["paused:HTTP_BLOCKED"] == 1
    status, until, cursor = conn.execute("SELECT status, paused_until, cursor_json FROM collection_source_state").fetchone()
    assert status == "paused" and until and json.loads(cursor) == {"page": 5}
    # A paused stream is skipped, not retried, on the next run.
    calls = []
    stats2 = lc.collect(conn, CONFIG, fetchers={"cleveland": lambda *a, **k: calls.append(1)}, streams=STREAM)
    assert calls == [] and stats2["streams_paused"] == 1
    conn.close()


def test_source_and_type_quotas_limit_concentration(db: Path) -> None:
    many = {0: [_cand(str(100 + i), title=f"Work {i}") for i in range(10)],
            1: [_cand(str(200 + i), title=f"Other {i}") for i in range(10)]}
    conn = lc.open_library(db)
    stats = lc.collect(
        conn,
        lc.CollectConfig(
            target=20,
            max_source_share=0.5,
            max_type_share=1.0,
            max_century_share=1.0,
            max_region_share=1.0,
        ),
        fetchers={"cleveland": _pages(many)},
        streams=STREAM,
    )
    assert stats["accepted"] == 10  # a page is finished, then the 50% source share stops the stream
    conn.close()


# ----------------------------------------------------------------------------- line 2


def test_verify_only_touches_collected_rows(db: Path) -> None:
    fetch = _pages({0: [_cand("30"), _cand("31", title="Small", width=None, height=None),
                        _cand("32", title="Gone"), _cand("33", title="Anon", artist_name="2185")]})
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    before = lc.baseline_digest(conn)
    results = {
        "https://img.example.org/30.jpg": {"ok": True, "reason": "ok", "bytes": 10, "width": 1686, "height": 1200},
        "https://img.example.org/31.jpg": {"ok": True, "reason": "ok", "bytes": 10, "width": 800, "height": 600},
        "https://img.example.org/32.jpg": {"ok": False, "reason": "http_404", "transient": False, "status": 404},
        "https://img.example.org/33.jpg": {"ok": True, "reason": "ok", "bytes": 10, "width": 3000, "height": 3000},
    }
    stats = lc.verify(conn, limit=10, with_wikidata=False, probe=results.__getitem__, sleep=lambda s: None)
    tiers = dict(conn.execute("SELECT canonical_id, archive_tier FROM normalized_artworks").fetchall())
    assert tiers["cleveland_30"] == "publish_ready"
    assert tiers["cleveland_31"] == "research_only"          # below the 1080 px carousel minimum
    assert tiers["cleveland_32"] == "broken_image"
    assert tiers["cleveland_33"] == "research_only"          # metadata needs verification first
    assert tiers["cleveland_1"] == "research_only" and tiers["met_9"] == "research_only"
    assert stats["verify:publish_ready"] == 1
    assert lc.baseline_digest(conn) == before
    conn.close()


def _verify(conn, answers: dict[str, int], *, limit: int = 100) -> tuple[list[str], dict]:
    """Run verify against a host that answers ``answers[id]`` (default 200); returns the ids in reading order."""
    seen: list[str] = []

    def probe(url: str) -> dict:
        oid = url.rsplit("/", 1)[-1].removesuffix(".jpg")
        seen.append(oid)
        status = answers.get(oid, 200)
        if status == 200:
            return {"ok": True, "reason": "ok", "bytes": 1, "width": 2000, "height": 1500}
        return {"ok": False, "reason": f"http_{status}", "transient": status == 429, "status": status}

    return seen, lc.verify(conn, limit=limit, with_wikidata=False, probe=probe, sleep=lambda s: None)


def _collected(db: Path, ids: list[str]):
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_cand(i, title=f"Work {i}") for i in ids]})},
               streams=STREAM)
    return conn


def test_a_forbidden_work_does_not_stop_its_museum_and_waits_at_the_back(db: Path) -> None:
    conn = _collected(db, ["40", "41", "42"])
    seen, stats = _verify(conn, {"40": 403})
    assert seen == ["40", "41", "42"]
    assert stats["verified"] == 2 and stats["forbidden_works:img.example.org"] == 1
    assert "skipped_refused_host" not in stats
    # Next night: the refused work is read after a work that was never tried, and an image still settles it.
    more = [_cand(i, title=f"Work {i}") for i in ("43", "44", "45")]
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: more})},
               streams=(lc.Stream("cleveland", "Drawing", 10, "painting"),))
    assert _verify(conn, {})[0] == ["43", "44", "45", "40"]
    assert lc.select_for_verification(conn, 10) == []
    conn.close()


def test_ten_forbidden_works_in_a_row_or_one_429_stop_the_host(db: Path) -> None:
    ids = [str(i) for i in range(40, 60)]
    conn = _collected(db, ids)
    seen, stats = _verify(conn, dict.fromkeys(ids, 403))
    assert len(seen) == lc.HOST_403_LIMIT and stats["skipped_refused_host"] == len(ids) - lc.HOST_403_LIMIT
    assert stats["host_refused:img.example.org"] == 1
    # Nobody is marked: every work is still waiting for its verdict.
    assert conn.execute("SELECT COUNT(*) FROM collection_items WHERE verify_status IS NULL").fetchone()[0] == len(ids)
    seen, stats = _verify(conn, dict.fromkeys(ids, 429))
    assert len(seen) == 1 and stats["host_refused:img.example.org"] == 1
    conn.close()


def test_the_403_count_starts_again_after_any_other_answer() -> None:
    refusals = lc.HostRefusals()
    forbidden = {"ok": False, "status": 403, "transient": False}
    for answer in ({"ok": True}, {"ok": False, "status": 404, "transient": False}):
        assert not any(refusals.refused("a", forbidden) for _ in range(lc.HOST_403_LIMIT - 1))
        assert not refusals.refused("a", answer)
    # A network error says nothing either way; another host has its own count.
    assert not any(refusals.refused("a", forbidden) for _ in range(lc.HOST_403_LIMIT - 1))
    assert not refusals.refused("a", {"ok": False, "transient": True}) and not refusals.refused("b", forbidden)
    assert refusals.refused("a", forbidden)
    # One refused Commons batch is a refusal of the host.
    assert refusals.refused("c", {"ok": False, "status": 403, "transient": True})


def test_verify_extracts_official_facts_from_collected_record(db: Path) -> None:
    cand = _cand("50")
    cand.official_payload = True
    cand.raw = {"id": 50, "description": "A quiet harbour at dusk.", "accession_number": "1915.50",
                "provenance": [{"description": "Bought in Paris"}], "citations": []}
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [cand]})}, streams=STREAM)
    lc.verify(conn, limit=5, with_wikidata=False, sleep=lambda s: None,
              probe=lambda url: {"ok": True, "reason": "ok", "bytes": 1, "width": 2000, "height": 1500})
    fields = sorted(r[0] for r in conn.execute("SELECT field FROM artwork_facts WHERE canonical_id='cleveland_50'"))
    assert fields == ["description", "provenance"]
    assert conn.execute("SELECT value FROM artwork_identifiers WHERE canonical_id='cleveland_50'").fetchone()[0] == "1915.50"
    conn.close()


# ----------------------------------------------------------------------------- merge


def test_merge_into_production_is_additive(db: Path, tmp_path: Path) -> None:
    staging = tmp_path / "staging.sqlite3"
    lc.backup_database(db, staging)
    conn = lc.open_library(staging)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_cand("60", title="Skagen Beach")]})}, streams=STREAM)
    conn.close()
    before = _digest(db)
    prod = lc.open_library(db)
    counts = lc.merge_into(prod, staging)
    assert counts["normalized_artworks"] == 1 and counts["collection_items"] == 1
    assert prod.execute("SELECT canonical_id FROM artworks_fts WHERE artworks_fts MATCH 'skagen'").fetchall() == [("cleveland_60",)]
    again = lc.merge_into(prod, staging)  # idempotent
    assert again["normalized_artworks"] == 0
    prod.close()
    assert _digest(db) == before


def test_met_uses_its_own_year_span_when_display_date_is_empty() -> None:
    from src.library_collectors import normalize_met

    cand = normalize_met({"objectID": 7, "isPublicDomain": True, "primaryImage": "https://images.example/a.jpg",
                          "title": "The Crucifixion", "objectDate": "", "objectBeginDate": 1390, "objectEndDate": 1400,
                          "classification": "Paintings"})
    assert cand.row["creation_date"] == "1390–1400"


# ----------------------------------------------------------------------------- audit fixes


@pytest.mark.parametrize("hint,expected", [
    ("painting; fan | watercolour on paper", None),                       # a fan is a decorative object
    (" | incunabula | woodcut, hand-coloured", None),                     # a printed book, not a print
    ("Drawing | pen and black ink and gray wash, white gouache", "drawing"),  # wash is not watercolor
    ("Print | | etching, plate", "print"),                                # "plate" names the print matrix
    ("Photograph | Albumen print from glass plate negative", "photograph"),  # medium never overrides it
    ("Wallpaper | | Grisaille on green ground", None),
    ("Print | Woodblock-printed book; ink and colors", None),          # a book, even if printed
])
def test_classify_art_type_audit_cases(hint: str, expected: str | None) -> None:
    assert lc.classify_art_type(hint) == expected


def test_walters_multiple_creator_ids_are_identifiers_not_names() -> None:
    cand = normalize_walters({"ObjectID": "1272", "Images": "A.jpg", "Creators": "4182|4523", "Title": "Leaf",
                              "Classification": "Manuscripts", "ObjectName": "leaf", "DateText": "1480"})
    assert cand.row["artist_name"] == "Unknown Artist"
    assert [i[1] for i in cand.identifiers] == ["4182", "4523"]
    assert lc.classify_candidate(_cand("5", artist_name="3275|15091")).quality_class == "needs_verification"


def _smk(**extra) -> dict:
    item = {"object_number": "KKS1897", "public_domain": True, "image_iiif_id": "https://iiif.smk.dk/x",
            "titles": [{"title": "Peasants", "language": "engelsk"}], "artist": ["Ostade, Isaack van"],
            "production": [{"creator": "Ostade, Isaack van", "creator_forename": "Isaack van",
                            "creator_surname": "Ostade", "creator_role": "copy after",
                            "creator_date_of_birth": "1621-06-02", "creator_date_of_death": "1649-10-16"}],
            "production_date": [{"start": "1700-01-01", "end": "1750-12-31", "period": "1700-1750"}],
            "object_names": [{"name": "drawing"}], "techniques": ["pen"],
            "rights": "https://creativecommons.org/publicdomain/zero/1.0/"}
    item.update(extra)
    return item


def test_smk_keeps_attribution_role() -> None:
    from src.library_collectors import normalize_smk
    cand = normalize_smk(_smk())
    assert cand.row["artist_name"] == "Copy after Isaack van Ostade"
    assert "date_is_artist_lifespan" not in cand.notes


def test_smk_unknown_placeholder_is_not_a_name() -> None:
    from src.library_collectors import normalize_smk
    cand = normalize_smk(_smk(artist=[], production=[{"creator": "Ubekendt italiensk", "creator_role": "artist"}]))
    assert cand.row["artist_name"] in {"Unknown", "Unknown Artist"}


def test_smk_lifespan_date_needs_verification_and_foreign_title_is_editorial_only() -> None:
    from src.library_collectors import normalize_smk
    lifespan = normalize_smk(_smk(production_date=[{"start": "1621-01-01", "end": "1649-12-31", "period": "1621-1649"}]))
    assert "date_is_artist_lifespan" in lifespan.notes
    danish = normalize_smk(_smk(titles=[{"title": "Bønder", "language": "dansk"}]))
    assert "editorial:title_not_english" in danish.notes
    danish.row.update(image_width=3000, image_height=2400)
    decision = lc.classify_candidate(Candidate(row=danish.row, raw={}, raw_ref="", type_hint="drawing | pen",
                                               notes=["editorial:title_not_english"]))
    assert decision.quality_class in {"research_ready", "rejected:low_quality"}  # the note alone never blocks


def test_rijksmuseum_signed_suffix_is_removed() -> None:
    from types import SimpleNamespace

    from src.library_collectors import normalize_rijks
    aw = SimpleNamespace(is_public_domain=True, image_url="https://i/x.jpg", license="", source_id="SK-C-1440",
                         artwork_url="https://r/x", title="Portrait", artist_name="Paulus Moreelse (signed by artist)",
                         creation_date="1625", medium="oil on panel", classification="painting",
                         geographic_origin="Utrecht", image_width=2000, image_height=2500)
    assert normalize_rijks(aw).row["artist_name"] == "Paulus Moreelse"
    aw.artist_name = "Hans Leu (I) (mentioned on object)"
    assert normalize_rijks(aw).row["artist_name"] == "Hans Leu (I)"  # generation marks stay


def test_reversed_year_range_needs_verification() -> None:
    decision = lc.classify_candidate(_cand("6", creation_date="1945/1902"))
    assert decision.quality_class == "needs_verification" and "date_inconsistent" in decision.reasons
    assert "date_inconsistent" not in lc.classify_candidate(_cand("7", creation_date="1880-1885")).reasons


def test_provenance_phrases_are_not_subjects() -> None:
    from src.library_collectors import subject_terms
    assert subject_terms(["Collected by Hugh Edwards", "landscapes", "Gift of the artist"]) == ["landscapes"]


@pytest.mark.parametrize("date", [
    "19th century", "late 15th/early 16th century", "mid\u201318th century", "19th\u201320th centuries", "early 17th-century",
    "early to mid nineteenth century", "3rd-1st century BCE ?", "c. 50 BCE", "25\u20131 BCE", "27 BCE\u201314 CE",
    "c. 75 CE", "A.D. 50\u201360 or 1st century A.D.", "late Edo", "Qianlong period", "1523\u20131028 BCE", "c. 1479\u20131425 BCE",
    "New Kingdom, Dynasty 18 (about 1550\u20131295 BCE)", "2000-1600 BCE (Old Syrian)", "300s BCE", "c. 1660",
])
def test_a_date_the_museum_states_is_enough(date: str) -> None:
    decision = lc.classify_candidate(_cand("6", creation_date=date))
    assert (decision.quality_class, decision.reasons) == ("research_ready", [])


@pytest.mark.parametrize("date", ["", None, "n.d.", "Unknown", "Date unknown", "no date", "undated", "?-?", "Unknown period",
                                  "20th century fake", "19th century imitation of 14th century style"])
def test_a_missing_date_still_waits_for_a_person(date: str | None) -> None:
    decision = lc.classify_candidate(_cand("6", creation_date=date))
    assert (decision.quality_class, decision.reasons) == ("needs_verification", ["date_missing"])


@pytest.mark.parametrize("date", ["1945/1902", "d. 1985 \u2013 1905", "1028\u20131523 BCE"])
def test_a_range_that_runs_the_wrong_way_still_waits_for_a_person(date: str) -> None:
    assert lc.classify_candidate(_cand("6", creation_date=date)).reasons == ["date_inconsistent"]


@pytest.mark.parametrize("date, gaps", [("late 19th century", []), ("20th century", ["photo_date_unknown"]),
                                        ("19th\u201320th century", ["photo_date_unknown"]),
                                        ("n.d.", ["photo_date_unknown", "date_missing"])])
def test_a_photograph_needs_a_date_that_proves_it_historical(date: str, gaps: list[str]) -> None:
    assert lc.date_gaps(date, "photograph") == gaps


_OK = {"ok": True, "reason": "ok", "bytes": 10, "width": 3000, "height": 2000}


def _verify_images(conn, probe=lambda url: _OK) -> dict:
    return lc.verify(conn, limit=10, with_wikidata=False, probe=probe, sleep=lambda s: None)


def _verdict(conn, cid: str) -> tuple:
    status, reasons, tier = conn.execute(
        "SELECT c.verify_status, c.verify_reasons_json, n.archive_tier FROM collection_items c "
        "JOIN normalized_artworks n USING (canonical_id) WHERE c.canonical_id=?", (cid,)).fetchone()
    return status, json.loads(reasons), tier


def test_verify_lets_one_of_two_twins_through_in_the_same_night(db: Path) -> None:
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_cand("50"), _cand("51")]})}, streams=STREAM)
    out = _verify_images(conn)
    assert out["verify:publish_ready"] == 1 and "verify:needs_verification" not in out
    assert _verdict(conn, "cleveland_50") == ("publish_ready", [], "publish_ready")
    assert _verdict(conn, "cleveland_51") == ("research_only", ["duplicate_of:cleveland_50"], "research_only")
    conn.close()


def test_the_second_twin_takes_the_place_when_the_first_fails(db: Path) -> None:
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_cand("50"), _cand("51")]})}, streams=STREAM)
    _verify_images(conn, probe=lambda url: {**_OK, "width": 900} if url.endswith("/50.jpg") else _OK)
    assert _verdict(conn, "cleveland_50")[:2] == ("research_only", ["below_1080px"])
    assert _verdict(conn, "cleveland_51")[0] == "publish_ready"
    conn.close()


def test_verify_and_promote_keep_out_the_twin_of_a_published_work(db: Path) -> None:
    from src import library_promotion as lp

    conn = lc.open_library(db)
    conn.execute("UPDATE normalized_artworks SET archive_tier='publish_ready' WHERE canonical_id='met_9'")
    twin = _cand("77", title="Harbor at Dusk", artist_name="Jan Steen", image_url="https://api.nga.gov/77.jpg")
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [twin]})}, streams=STREAM)
    _verify_images(conn)
    assert _verdict(conn, "cleveland_77") == ("research_only", ["duplicate_of:met_9"], "research_only")
    # Promotion looks at research_only works later the same night and must come to the same answer.
    out = lp.promote(conn, phases=("museums",), limit=10, probe=lambda url: _OK, sleep=lambda s: None)
    assert (out["checked"], out["promoted"], out["reject_reasons"]) == (1, 0, {"duplicate_of": 1})
    conn.close()


def test_verify_judges_the_date_of_the_backlog_under_the_current_rules(db: Path) -> None:
    conn = lc.open_library(db)
    cands = [_cand("50", title="A Relief", creation_date="c. 1479\u20131425 BCE"), _cand("51", title="An Icon", creation_date="n.d."),
             _cand("52", title="A Bust"), _cand("53", title="A Mask")]
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: cands})}, streams=STREAM)
    for cid, reasons in (("50", ["editorial:title_not_english", "date_inconsistent"]), ("51", ["date_missing"]),
                         ("52", ["date_missing", "no_artist_or_culture"]), ("53", [])):  # as older rules stored them
        conn.execute("UPDATE collection_items SET quality_class='needs_verification', reasons_json=? WHERE canonical_id=?",
                     (json.dumps(reasons), f"cleveland_{cid}"))
    conn.commit()
    _verify_images(conn)
    assert _verdict(conn, "cleveland_50") == ("publish_ready", [], "publish_ready")
    for cid in ("51", "52", "53"):
        assert _verdict(conn, f"cleveland_{cid}") == ("needs_verification", ["metadata_needs_verification"], "research_only")
    stored = dict((cid, (qc, json.loads(rs))) for cid, qc, rs in conn.execute(
        "SELECT canonical_id, quality_class, reasons_json FROM collection_items"))
    assert stored == {"cleveland_50": ("research_ready", ["editorial:title_not_english"]),
                      "cleveland_51": ("needs_verification", ["date_missing"]),
                      "cleveland_52": ("needs_verification", ["no_artist_or_culture"]),
                      "cleveland_53": ("needs_verification", ["marked_without_reason"])}
    conn.close()


def test_verify_never_changes_a_work_it_marked_before(db: Path) -> None:
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_cand("50", creation_date="19th century")]})}, streams=STREAM)
    conn.execute("UPDATE collection_items SET quality_class='needs_verification', verify_status='needs_verification', "
                 "reasons_json='[\"date_missing\"]'")
    conn.commit()
    before = conn.execute("SELECT * FROM collection_items").fetchall()
    assert _verify_images(conn)["selected"] == 0
    assert conn.execute("SELECT * FROM collection_items").fetchall() == before
    conn.close()


def test_verify_leaves_the_commons_licence_to_the_wikidata_phase(db: Path) -> None:
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_cand("50")]})}, streams=STREAM)
    conn.execute("UPDATE collection_items SET museum_code='wikidata', quality_class='needs_verification', "
                 "reasons_json='[\"possible_match:met_1\"]'")
    conn.commit()
    _verify_images(conn)
    assert _verdict(conn, "cleveland_50") == ("research_only", ["commons_licence_unchecked"], "research_only")
    conn.close()


def test_renormalize_rebuilds_only_collected_rows_from_raw(db: Path, no_walters_creator_cache) -> None:
    conn = lc.open_library(db)
    good = normalize_walters({"ObjectID": "61", "Images": "A.jpg", "Creators": "4182|4523", "Title": "Temptation",
                              "Classification": "Painting & Drawing", "ObjectName": "drawings", "DateText": "ca. 1500",
                              "Medium": "pen and brown ink on paper", "Culture": "Flemish", "Style": "Renaissance",
                              "Keywords": "saints;temptation;landscape",
                              "ResourceURL": "https://art.thewalters.org/detail/61"})
    assert lc.classify_candidate(good).accepted
    book = normalize_walters({"ObjectID": "1272", "Images": "B.jpg", "Creators": "", "Title": "Leaf",
                              "Classification": "", "ObjectName": "incunabula", "DateText": "1480"})
    for cand in (good, book):
        lc.write_candidate(conn, cand, lc.Decision(True, "research_ready", "watercolor", [], 0.9),
                           stream="walters:all", run_id="r0")
    # simulate rows written by the earlier, buggy normalizer and already verified
    conn.execute("UPDATE normalized_artworks SET artist_name='4182|4523', archive_tier='publish_ready' "
                 "WHERE canonical_id='walters_61'")
    conn.execute("UPDATE collection_items SET verify_status='publish_ready'")
    conn.commit()
    before = lc.baseline_digest(conn)  # includes the two collected rows; compare only pre-existing ones below
    stats = lc.renormalize(conn)
    assert stats["changed"] == 1 and stats["now_rejected"] == 1
    row = conn.execute("SELECT artist_name, archive_tier FROM normalized_artworks WHERE canonical_id='walters_61'").fetchone()
    assert row == ("Unknown Artist", "research_only")
    assert conn.execute("SELECT verify_status FROM collection_items WHERE canonical_id='walters_61'").fetchone()[0] is None
    assert conn.execute("SELECT archive_tier FROM normalized_artworks WHERE canonical_id='walters_1272'").fetchone()[0] \
        == "low_quality_excluded"
    for cid in ("cleveland_1", "met_9"):
        assert conn.execute("SELECT archive_tier FROM normalized_artworks WHERE canonical_id=?", (cid,)).fetchone()[0] \
            == "research_only"
    assert before.keys() == lc.baseline_digest(conn).keys()
    again = lc.renormalize(conn)
    assert again["changed"] == 0 and again["now_rejected"] == 0  # idempotent
    # an excluded row never re-enters line 2, so verify cannot overwrite its tier
    assert "walters_1272" not in {r["canonical_id"] for r in lc.select_for_verification(conn, 100)}
    conn.close()


def test_renormalize_keeps_verification_when_only_measured_size_differs(db: Path) -> None:
    fetch = _pages({0: [_cand("60", width=None, height=None)]})
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    # the fake fetcher stores {"id": oid} as raw; give it a real Cleveland record to rebuild from
    item = {"id": 60, "share_license_status": "CC0", "title": "View of Delft", "type": "Painting",
            "technique": "oil on canvas", "creation_date": "1890", "url": "https://example.org/60",
            "creators": [{"description": "Anna Ancher (Danish, 1859-1935)"}], "culture": ["Danish"],
            "images": {"web": {"url": "https://img.example.org/60.jpg"}}}
    conn.execute("UPDATE artwork_source_records SET payload_json=? WHERE canonical_id='cleveland_60'", (json.dumps(item),))
    conn.commit()
    lc.renormalize(conn)
    ok = {"ok": True, "reason": "ok", "bytes": 10, "width": 3000, "height": 2000}
    lc.verify(conn, limit=10, with_wikidata=False, probe=lambda url: ok, sleep=lambda s: None)
    status = conn.execute("SELECT verify_status FROM collection_items WHERE canonical_id='cleveland_60'").fetchone()[0]
    assert status is not None
    assert lc.renormalize(conn)["changed"] == 0
    assert conn.execute("SELECT verify_status FROM collection_items WHERE canonical_id='cleveland_60'").fetchone()[0] == status
    assert conn.execute("SELECT image_width FROM normalized_artworks WHERE canonical_id='cleveland_60'").fetchone()[0] == 3000
    conn.close()


def test_renormalize_reopens_one_of_two_published_twins(db: Path) -> None:
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_cand("70"), _cand("71")]})}, streams=STREAM)
    _verify_images(conn)
    assert lc.renormalize(conn)["twin_reverify"] == 0  # one of the pair is published, as the rule allows
    conn.execute("UPDATE collection_items SET verify_status='publish_ready'")  # an older verdict let both through
    conn.execute("UPDATE normalized_artworks SET archive_tier='publish_ready' WHERE canonical_id='cleveland_71'")
    conn.commit()
    assert lc.renormalize(conn)["twin_reverify"] == 1
    tiers = dict(conn.execute("SELECT canonical_id, archive_tier FROM normalized_artworks WHERE canonical_id LIKE 'cleveland_7%'"))
    assert tiers == {"cleveland_70": "research_only", "cleveland_71": "publish_ready"}
    _verify_images(conn)
    assert _verdict(conn, "cleveland_70")[:2] == ("research_only", ["duplicate_of:cleveland_71"])
    conn.close()


def test_normalizer_rows_fail_closed_without_explicit_rights() -> None:
    from src.library_collectors import _row
    row = _row(canonical_id="x_1", image_url="https://i/x.jpg", title="T")
    assert row["rights_state"] == "unverified" and row["image_license"] == ""
    assert lc.classify_candidate(Candidate(row=row, raw={}, raw_ref="", type_hint="Painting")).quality_class \
        == "rejected:rights_unverified"


def test_unrecognised_licence_uri_stays_fail_closed() -> None:
    from src.library_collectors import normalize_smk
    cand = normalize_smk(_smk(rights="https://example.org/some-other-terms"))
    assert "license_uri_unrecognised" in cand.notes
    assert cand.row["rights_state"] == "unverified"
    assert cand.row["image_license"] == ""
    assert cand.row["work_copyright_status"] == "unknown"


@pytest.mark.parametrize("url", ["http://img.example.org/a.jpg", "https://127.0.0.1/a.jpg",
                                 "https://10.0.0.5/a.jpg", "https://localhost/a.jpg", "file:///etc/passwd"])
def test_probe_refuses_non_https_and_local_targets(url: str) -> None:
    class NoNetwork:
        def get(self, *a, **k):
            raise AssertionError("must not reach the network")
    assert lc.probe_image(url, session=NoNetwork())["reason"] == "url_not_allowed"


def test_probe_checks_every_redirect_hop() -> None:
    class Redirect:
        status_code, headers = 302, {"location": "https://169.254.169.254/latest"}
        def close(self): pass
    class Session:
        def get(self, *a, **k): return Redirect()
    assert lc.probe_image("https://iiif.micr.io/a.jpg", session=Session(),
                          resolve=lambda h: ["93.184.216.34"])["reason"] == "url_not_allowed"


class _NoNetwork:
    def get(self, *a, **k):
        raise AssertionError("must not reach the network")


def test_probe_refuses_hosts_outside_the_museum_allowlist() -> None:
    for url in ("https://img.example.org/a.jpg", "https://evilsmk.dk/a.jpg", "https://smk.dk.evil.org/a.jpg"):
        assert lc.probe_image(url, session=_NoNetwork(), resolve=lambda h: ["93.184.216.34"])["reason"] \
            == "url_not_allowed"


@pytest.mark.parametrize("addresses", [["10.1.2.3"], ["93.184.216.34", "127.0.0.1"], ["169.254.169.254"],
                                       ["::1"], ["fd00::1"], []])
def test_probe_refuses_allowlisted_names_resolving_inward(addresses: list[str]) -> None:
    assert lc.probe_image("https://api.smk.dk/a.jpg", session=_NoNetwork(), resolve=lambda h: addresses)["reason"] \
        == "url_not_allowed"


def _no_dns(host: str) -> list[str]:
    raise OSError("no such host")


def test_a_failed_dns_lookup_is_transient_only_for_an_allowlisted_host() -> None:
    out = lc.probe_image("https://api.smk.dk/a.jpg", session=_NoNetwork(), resolve=_no_dns)
    assert (out["ok"], out["reason"], out["transient"]) == (False, "dns_lookup_failed", True)
    other = lc.probe_image("https://example.org/a.jpg", session=_NoNetwork(), resolve=_no_dns)
    assert (other["reason"], other["transient"]) == ("url_not_allowed", False)


def test_a_night_without_dns_writes_off_no_work(db: Path, monkeypatch) -> None:
    ids = [str(i) for i in range(40, 60)]
    conn = _collected(db, ids)
    monkeypatch.setattr(lc, "_resolve_host", _no_dns)
    monkeypatch.setattr(lc, "IMAGE_HOST_ALLOWLIST", ("example.org",))
    stats = lc.verify(conn, limit=100, with_wikidata=False, sleep=lambda s: None)
    assert stats["verified"] == 0 and stats["image_requests"] == lc.MAX_HOST_FAILURES
    assert lc.waiting_for_verification(conn) == len(ids)
    conn.close()


def test_probe_reaches_allowlisted_public_host() -> None:
    class Seen(Exception):
        pass
    class Session:
        def get(self, url, **k):
            raise Seen(url)
    with pytest.raises(Seen):
        lc.probe_image("https://images.metmuseum.org/a.jpg", session=Session(), resolve=lambda h: ["93.184.216.34"])


def test_publish_gate_uses_measured_size_over_source_claim(db: Path) -> None:
    fetch = _pages({0: [_cand("80", width=4000, height=3000)]})
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    small = {"ok": True, "reason": "ok", "bytes": 10, "width": 800, "height": 600}
    lc.verify(conn, limit=10, with_wikidata=False, probe=lambda url: small, sleep=lambda s: None)
    assert conn.execute("SELECT archive_tier FROM normalized_artworks WHERE canonical_id='cleveland_80'").fetchone()[0] \
        == "research_only"
    conn.close()


class _FakeMetClient:
    def __init__(self, payload):
        self.payload = payload
        self.urls: list[str] = []

    def get_json(self, url, params=None):
        self.urls.append(url)
        return self.payload


_DENIAL = {"objectID": 437986, "isPublicDomain": True, "primaryImage": "https://images.metmuseum.org/x.jpg",
           "title": "The Denial of Saint Peter", "artistDisplayName": "Caravaggio (Michelangelo Merisi)",
           "objectDate": "1610", "medium": "Oil on canvas", "classification": "Paintings",
           "objectName": "Painting", "department": "European Paintings",
           "objectURL": "https://www.metmuseum.org/art/collection/search/437986"}


def test_add_object_uses_the_collection_rules_and_is_additive(db: Path) -> None:
    before = _digest(db)
    conn = lc.open_library(db)
    client = _FakeMetClient(_DENIAL)
    result = lc.add_object(conn, "met", "437986", client=client)
    assert result["status"] == "added" and result["canonical_id"] == "met_437986"
    assert client.urls == ["https://collectionapi.metmuseum.org/public/collection/v1/objects/437986"]
    row = conn.execute("SELECT title, creation_date, rights_state, image_license FROM normalized_artworks "
                       "WHERE canonical_id='met_437986'").fetchone()
    assert row == ("The Denial of Saint Peter", "1610", "verified_open_usable", "CC0-1.0")
    stream = conn.execute("SELECT stream FROM collection_items WHERE canonical_id='met_437986'").fetchone()
    assert stream == ("single:met",)
    # Idempotent: a second call never writes or fetches again.
    assert lc.add_object(conn, "met", "437986", client=client)["status"] == "already_present"
    assert len(client.urls) == 1
    conn.close()
    assert _digest(db) == before  # pre-existing rows unchanged


@pytest.mark.parametrize("payload, status", [({**_DENIAL, "isPublicDomain": False}, "not_open_access"),
                                             ({**_DENIAL, "primaryImage": ""}, "not_open_access")])
def test_add_object_refuses_closed_records(db: Path, payload, status) -> None:
    conn = lc.open_library(db)
    assert lc.add_object(conn, "met", "437986", client=_FakeMetClient(payload))["status"] == status
    assert conn.execute("SELECT 1 FROM normalized_artworks WHERE canonical_id='met_437986'").fetchone() is None
    conn.close()


def test_add_object_rejects_unknown_source_and_bad_id(db: Path) -> None:
    conn = lc.open_library(db)
    with pytest.raises(ValueError):
        lc.add_object(conn, "vam", "1", client=_FakeMetClient(_DENIAL))
    with pytest.raises(ValueError):
        lc.add_object(conn, "met", "../1", client=_FakeMetClient(_DENIAL))
    conn.close()


def test_unavailable_stream_is_rechecked_once_its_source_returns(db: Path) -> None:
    # A local bulk file was missing on an earlier run, so the stream was marked unavailable.
    # Once the file is back, the next collect tries the stream again instead of skipping it forever.
    conn = lc.open_library(db)
    missing = {"on": True}
    pages = _pages({0: [_cand("70", title="River Landscape")]})

    def fetch(client, cursor, *, segment, page_size):
        if missing["on"]:
            raise lc.SourceUnavailable("local file missing: nga_objects.csv")
        return pages(client, cursor, segment=segment, page_size=page_size)

    stats = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    assert stats.get("accepted", 0) == 0
    assert conn.execute("SELECT status FROM collection_source_state").fetchone()[0] == "unavailable"
    missing["on"] = False
    stats = lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    assert stats.get("accepted", 0) == 1
    assert conn.execute("SELECT status FROM collection_source_state").fetchone()[0] != "unavailable"


def test_still_unavailable_stream_stays_skipped(db: Path) -> None:
    conn = lc.open_library(db)
    calls = []

    def fetch(client, cursor, *, segment, page_size):
        calls.append(page_size)
        raise lc.SourceUnavailable("SMITHSONIAN_API_KEY not set")

    lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    lc.collect(conn, CONFIG, fetchers={"cleveland": fetch}, streams=STREAM)
    assert conn.execute("SELECT status FROM collection_source_state").fetchone()[0] == "unavailable"
    assert all(size == 0 for size in calls[1:])  # later runs only probe, they never page


# ----------------------------------------------------------------------------- Cleveland bulk CSV

_CMA_HEADER = ["id", "accession_number", "share_license_status", "title", "creation_date", "culture", "technique",
               "type", "department", "url", "find_spot", "description", "did_you_know", "creators", "provenance",
               "exhibitions", "citations", "image_web", "image_print", "image_full"]


def _cma_csv(tmp_path: Path, rows: list[dict]) -> Path:
    import csv as _csv

    path = tmp_path / "cleveland_data.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = _csv.DictWriter(fh, fieldnames=_CMA_HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in _CMA_HEADER})
    return path


_FISHMARKET = {"id": "74228", "accession_number": "2020.113", "share_license_status": "CC0", "title": "Fishmarket",
               "creation_date": "1902", "culture": "France, 20th century", "technique": "oil on canvas",
               "type": "Painting", "department": "Modern European Painting and Sculpture",
               "url": "https://clevelandart.org/art/2020.113",
               "creators": "Camille Pissarro (French, 1830–1903), artist",
               "provenance": "Georges Petit, Paris; Wilhelm Hansen, Copenhagen",
               "exhibitions": "CURRENT: Keithley Collection **LEGACY: Inaugural Exposition of French Art (1915)",
               "image_web": "https://openaccess-cdn.clevelandart.org/2020.113/2020.113_web.jpg",
               "image_print": "https://openaccess-cdn.clevelandart.org/2020.113/2020.113_print.jpg",
               "image_full": "https://openaccess-cdn.clevelandart.org/2020.113/2020.113_full.tif"}


def test_cleveland_bulk_reads_cc0_rows_like_the_api(tmp_path: Path) -> None:
    from src.library_collectors import fetch_cleveland_bulk

    path = _cma_csv(tmp_path, [_FISHMARKET, {**_FISHMARKET, "id": "1", "share_license_status": "Copyrighted"}])
    page = fetch_cleveland_bulk(None, {}, segment="bulk", page_size=10, csv_path=path)
    assert page.scanned == 2 and page.exhausted and [c.row["canonical_id"] for c in page.candidates] == ["cleveland_74228"]
    row = page.candidates[0].row
    assert row["image_url"].endswith("_print.jpg") and row["artist_name"] == "Camille Pissarro"
    assert row["image_license"] == "CC0-1.0" and row["classification"] == "Painting"
    facts, ids = ae.extract_cleveland(page.candidates[0].raw)
    values = {(f.field, f.value) for f in facts if f}
    assert ("provenance", "Georges Petit, Paris; Wilhelm Hansen, Copenhagen") in values
    assert any(field == "exhibition_history" for field, _ in values)
    assert ("accession_number", "2020.113", "museum_record") in ids


def test_cleveland_bulk_pages_with_a_row_cursor(tmp_path: Path) -> None:
    from src.library_collectors import fetch_cleveland_bulk

    path = _cma_csv(tmp_path, [{**_FISHMARKET, "id": str(i)} for i in range(3)])
    first = fetch_cleveland_bulk(None, {}, segment="bulk", page_size=2, csv_path=path)
    second = fetch_cleveland_bulk(None, first.next_cursor, segment="bulk", page_size=2, csv_path=path)
    assert [c.row["source_object_id"] for c in first.candidates] == ["0", "1"] and not first.exhausted
    assert [c.row["source_object_id"] for c in second.candidates] == ["2"] and second.exhausted


def test_cleveland_bulk_missing_file_is_unavailable(tmp_path: Path) -> None:
    from src.library_collectors import fetch_cleveland_bulk

    with pytest.raises(lc.SourceUnavailable):
        fetch_cleveland_bulk(None, {}, segment="bulk", page_size=10, csv_path=tmp_path / "missing.csv")


def test_cleveland_bulk_stream_is_registered() -> None:
    from src.library_collectors import FETCHERS, fetch_cleveland_any

    assert FETCHERS["cleveland"] is fetch_cleveland_any
    assert any(s.source == "cleveland" and s.segment == "bulk" for s in lc.STREAMS)


def test_verification_takes_paintings_first_and_medals_last(db: Path) -> None:
    conn = lc.open_library(db)
    cands = [
        _cand("81", title="Plate from a Suite", type_hint="Print | etching", classification="Print"),
        _cand("82", title="Portrait Medal", type_hint="Sculpture | bronze", classification="Sculpture / Medal/Medallion"),
        _cand("83", title="Study of Hands", type_hint="Drawing | red chalk", classification="Drawing"),
        _cand("84", title="Harbor at Dusk", type_hint="Painting | oil on canvas", classification="Painting"),
    ]
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: cands})}, streams=STREAM)
    order = [r["canonical_id"] for r in lc.select_for_verification(conn, 10)]
    assert order == ["cleveland_84", "cleveland_83", "cleveland_81", "cleveland_82"]


def test_verification_round_robin_holds_within_a_tier(db: Path) -> None:
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [
        _cand("91", title="River View", type_hint="Painting | oil on canvas"),
        _cand("92", title="Mill Pond", type_hint="Painting | oil on canvas"),
    ]}), "met": _pages({0: [
        _cand("93", museum="met", title="Orchard", type_hint="Painting | oil on canvas"),
    ]})}, streams=(*STREAM, lc.Stream("met", "11", 10, "painting")))
    order = [r["canonical_id"] for r in lc.select_for_verification(conn, 2)]
    assert sorted(order) == ["cleveland_91", "met_93"]


def _painting(oid: str, museum: str = "cleveland") -> Candidate:
    return _cand(oid, museum=museum, title=f"Painting {oid}", type_hint="Painting | oil on canvas")


def test_excluded_sources_take_no_verification_place(db: Path) -> None:
    conn = lc.open_library(db)
    lc.collect(conn, CONFIG, fetchers={"cleveland": _pages({0: [_painting("91"), _painting("92")]}),
                                       "met": _pages({0: [_painting("93", "met")]})},
               streams=(*STREAM, lc.Stream("met", "11", 10, "painting")))
    assert lc.waiting_for_verification(conn) == 3  # a manual run still serves every museum
    assert lc.waiting_for_verification(conn, exclude_sources={"met"}) == 2
    seen: list[str] = []
    lc.verify(conn, limit=10, with_wikidata=False, exclude_sources={"met"}, sleep=lambda s: None,
              probe=lambda url: seen.append(url) or {"ok": True, "reason": "ok", "bytes": 1, "width": 2000, "height": 1500})
    assert len(seen) == 2
    assert [r["canonical_id"] for r in lc.select_for_verification(conn, 10)] == ["met_93"]
    conn.close()


def test_refused_works_are_not_a_backlog(db: Path) -> None:
    conn = _collected(db, ["40", "41"])
    _verify(conn, {"40": 403, "41": 429})
    # 41 got a rate limit, which says nothing about the work; 40 may be refused for good.
    assert lc.waiting_for_verification(conn) == 1
    assert len(lc.select_for_verification(conn, 10)) == 2
    conn.close()


def test_a_host_that_only_times_out_is_left_alone_for_the_run(db: Path) -> None:
    ids = [str(i) for i in range(40, 52)]
    conn = _collected(db, ids)
    seen: list[str] = []

    def probe(url: str) -> dict:
        seen.append(url)
        if len(seen) in (3, 4):  # an answer in between starts the count again
            return {"ok": True, "reason": "ok", "bytes": 1, "width": 2000, "height": 1500}
        return {"ok": False, "reason": "net_ConnectTimeout", "transient": True, "bytes": 0}

    stats = lc.verify(conn, limit=100, with_wikidata=False, probe=probe, sleep=lambda s: None)
    assert len(seen) == 4 + lc.MAX_HOST_FAILURES
    assert stats["host_paused:img.example.org"] == 1 and stats["skipped_paused_host"] == len(ids) - len(seen)
    assert lc.waiting_for_verification(conn) == len(ids) - 2
    conn.close()


def test_verify_stops_at_its_time_budget_and_keeps_the_rest_waiting(db: Path, monkeypatch) -> None:
    conn = _collected(db, ["40", "41", "42"])
    clock = [0.0]
    monkeypatch.setattr(lc.time, "perf_counter", lambda: clock[0])

    def probe(url: str) -> dict:
        clock[0] += 60
        return {"ok": True, "reason": "ok", "bytes": 1, "width": 2000, "height": 1500}

    stats = lc.verify(conn, limit=100, with_wikidata=False, probe=probe, sleep=lambda s: None, max_runtime_s=100)
    assert stats["status"] == "time_budget" and stats["verified"] == 2
    assert lc.waiting_for_verification(conn) == 1
    conn.close()


# ----------------------------------------------------------------------------- Wikidata paintings via QLever

def _wd_binding(qid="Q20172252", title="Aunt Rhoda", creator="Charles C. Ingham",
                img="Aunt%20Rhoda%20MET%20APS6875.jpg", countries=None):
    def lit(v):
        return {"type": "literal", "value": v}

    out = {"item": {"type": "uri", "value": f"http://www.wikidata.org/entity/{qid}"}, "itemLabel": lit(title),
           "creatorLabel": lit(creator),
           "img": {"type": "uri", "value": f"http://commons.wikimedia.org/wiki/Special:FilePath/{img}"}}
    if countries is not None:
        out["countries"] = lit(countries)
    return out


MET = "Q160236"


def _wd_painting(museum="Metropolitan Museum of Art", date="1844", **binding):
    from src.library_collectors import normalize_wikidata_painting
    from src.wikidata_claims import MuseumChoice

    return normalize_wikidata_painting(_wd_binding(**binding), MuseumChoice(MET, museum, "only"), date)


def _entity_answer(params, collections=(MET,)):
    """A Wikidata answer: every painting is in ``collections`` and dated 1844; a collection has only a label."""
    def link(qid):
        return {"rank": "normal", "mainsnak": {"datavalue": {"value": {"id": qid}}}}

    def entity(qid):
        if qid in collections:
            return {"id": qid, "labels": {"en": {"value": f"Museum {qid}"}}, "claims": {}}
        year = {"rank": "normal", "mainsnak": {"datavalue": {"value": {"time": "+1844-00-00T00:00:00Z", "precision": 9}}}}
        return {"id": qid, "claims": {"P195": [link(q) for q in collections], "P571": [year]}}

    return {"entities": {q: entity(q) for q in params["ids"].split("|")}}


def _commons_answer(params, licences=None):
    """A Commons API answer for the requested files; ``licences`` maps a file name to its extmetadata."""
    pages = []
    for title in params["titles"].split("|"):
        meta = (licences or {}).get(title.removeprefix("File:"), {"License": "pd", "LicenseShortName": "Public domain",
                                                                  "Copyrighted": "False"})
        pages.append({"title": title, "imageinfo": [{"extmetadata": {k: {"value": v} for k, v in meta.items()}}]})
    return {"query": {"pages": pages}}


def test_wikidata_painter_citizenship_gives_the_region() -> None:
    row = _wd_painting(countries="Ireland|United Kingdom of Great Britain and Ireland").row
    assert row["origin_place"] == "Ireland; United Kingdom of Great Britain and Ireland"
    values = lc.row_values(_wd_painting(countries="Ming dynasty"),
                           lc.Decision(True, "research_ready", "painting", [], 70.0))
    assert values["region"] == "east_asia"
    assert _wd_painting().row.get("origin_place", "") == ""


def test_wikidata_painting_row_matches_the_existing_wikidata_rows() -> None:
    cand = _wd_painting()
    row = cand.row
    assert row["canonical_id"] == "wikidata_Q20172252" and row["museum_code"] == "wikidata"
    assert row["museum_name"] == "Metropolitan Museum of Art" and row["artist_name"] == "Charles C. Ingham"
    assert row["title"] == "Aunt Rhoda" and row["creation_date"] == "1844" and row["classification"] == "Painting"
    assert row["image_url"] == ("https://commons.wikimedia.org/wiki/Special:FilePath/"
                                "Aunt%20Rhoda%20MET%20APS6875.jpg?width=1600")
    # The painter's death year is not a licence: rights stay fail-closed until the Commons file is read.
    assert (row["image_license"], row["rights_state"]) == ("", "unverified")
    assert row["museum_record_url"] == "https://www.wikidata.org/wiki/Q20172252"


def test_wikidata_museum_and_date_come_from_the_item_statements() -> None:
    from src.library_collectors import fetch_wikidata_qlever

    def page(collections):
        client = _WdqsClient([], {}, collections=collections)
        client.get_json = lambda url, _ask=client.get_json, **kw: (
            {"results": {"bindings": [_wd_binding()]}} if "query" in kw["params"] else _ask(url, **kw))
        return fetch_wikidata_qlever(client, {}, segment="qlever", page_size=5).candidates

    [cand] = page(("Q180788",))
    assert (cand.row["museum_name"], cand.row["creation_date"]) == ("National Gallery, London", "1844")
    assert json.loads(cand.row["subjects_json"]) == ["National Gallery, London"]
    assert cand.raw["museum"] == {"qid": "Q180788", "reason": "only", "others": []}
    # Two collections and nothing that says which one holds it: not collected, rather than guessed.
    assert page(("Q180788", "Q430682")) == []


def test_wikidata_page_is_read_again_when_the_items_are_refused() -> None:
    from src.library_collectors import SourceBlocked, fetch_wikidata_wdqs

    client = _WdqsClient(["Q190804"], {"Q190804": [1]})
    client.entity_answer = {"error": {"code": "maxlag"}}
    with pytest.raises(SourceBlocked):
        fetch_wikidata_wdqs(client, {}, segment="wdqs", page_size=2)


def test_unlabelled_wikidata_items_are_skipped() -> None:
    assert _wd_painting(title="Q123456") is None
    assert _wd_painting(creator="Q98765") is None


def test_wikidata_qlever_pages_by_offset() -> None:
    from src.library_collectors import fetch_wikidata_qlever

    class Client:
        def __init__(self): self.calls, self.wikidata_places = [], {}
        def get_json(self, url, *, params=None, headers=None, timeout=45.0):
            if "titles" in params:
                return _commons_answer(params)
            if "ids" in params:
                return _entity_answer(params)
            self.calls.append(params["query"])
            n = 2 if len(self.calls) == 1 else 1
            return {"results": {"bindings": [_wd_binding(qid=f"Q{len(self.calls)}{i}") for i in range(n)]}}

    client = Client()
    first = fetch_wikidata_qlever(client, {}, segment="qlever", page_size=2)
    second = fetch_wikidata_qlever(client, first.next_cursor, segment="qlever", page_size=2)
    assert first.next_cursor == {"offset": 2} and not first.exhausted and len(first.candidates) == 2
    assert second.exhausted and "OFFSET 2" in client.calls[1] and "LIMIT 2" in client.calls[1]
    probe = fetch_wikidata_qlever(client, {}, segment="qlever", page_size=0)
    assert probe.candidates == [] and len(client.calls) == 2   # an availability probe sends nothing


def test_wikidata_stream_runs_only_when_asked() -> None:
    from src.library_collectors import FETCHERS, HOST_INTERVALS, fetch_wikidata_any

    assert FETCHERS["wikidata"] is fetch_wikidata_any
    assert [s.segment for s in lc.STREAMS if s.source == "wikidata"] == ["wdqs"]
    assert "wikidata" not in lc.DEFAULT_BUDGETS   # needs an explicit --budgets entry
    assert HOST_INTERVALS["qlever.dev"] >= 20.0   # QLever answered 429 at one request per second
    assert HOST_INTERVALS["query.wikidata.org"] >= 30.0   # 429 after 9 collection pages at 10 s


class _WdqsClient:
    """Answers the collection list query, then per-collection pages from ``pages``."""

    def __init__(self, walked, pages, collections=(MET,)):
        self.collections, self.pages, self.calls, self.commons_calls = walked, pages, [], []
        self.wikidata_places, self.held_by, self.entity_answer = {}, collections, None

    def get_json(self, url, *, params=None, headers=None, timeout=45.0):
        if "titles" in params:   # the Commons licence lookup of a page's files
            self.commons_calls.append(params["titles"])
            return _commons_answer(params)
        if "ids" in params:   # the items' statements, then their collections
            return self.entity_answer or _entity_answer(params, self.held_by)
        query = params["query"]
        self.calls.append((url, query))
        if "HAVING" in query:
            return {"results": {"bindings": [
                {"museum": {"type": "uri", "value": f"http://www.wikidata.org/entity/{q}"}} for q in self.collections]}}
        qid = next(q for q in self.pages if f"wd:{q} " in query)
        n = self.pages[qid].pop(0)
        return {"results": {"bindings": [_wd_binding(qid=f"Q{len(self.calls)}{i}") for i in range(n)]}}


def test_wikidata_wdqs_walks_collection_by_collection() -> None:
    from src.library_collectors import WDQS_SPARQL, fetch_wikidata_wdqs

    client = _WdqsClient(["Q190804", "Q160236"], {"Q190804": [2, 1], "Q160236": [0]})
    first = fetch_wikidata_wdqs(client, {}, segment="wdqs", page_size=2)
    assert [url for url, _ in client.calls] == [WDQS_SPARQL, WDQS_SPARQL]   # list, then the first page
    assert len(first.candidates) == 2 and not first.exhausted
    assert first.next_cursor == {"collections": ["Q190804", "Q160236"], "index": 0, "offset": 2}
    second = fetch_wikidata_wdqs(client, first.next_cursor, segment="wdqs", page_size=2)
    assert "LIMIT 2" in client.calls[-1][1] and "OFFSET 2" in client.calls[-1][1]
    assert second.next_cursor == {"collections": ["Q190804", "Q160236"], "index": 1, "offset": 0}
    assert not second.exhausted   # the next collection is still to come
    third = fetch_wikidata_wdqs(client, second.next_cursor, segment="wdqs", page_size=2)
    assert third.exhausted and third.candidates == [] and len(client.calls) == 4


def test_wikidata_wdqs_probe_sends_nothing_and_qlever_still_dispatches() -> None:
    from src.library_collectors import fetch_wikidata_any

    client = _WdqsClient([], {})
    probe = fetch_wikidata_any(client, {}, segment="wdqs", page_size=0)
    assert probe.candidates == [] and not probe.exhausted and client.calls == []
    qlever = fetch_wikidata_any(client, {}, segment="qlever", page_size=0)
    assert qlever.candidates == [] and client.calls == []


def test_wikidata_wdqs_retries_a_passing_server_error() -> None:
    from src.library_collectors import SourceBlocked, fetch_wikidata_wdqs

    class Flaky(_WdqsClient):
        def __init__(self, failures):
            super().__init__(["Q190804"], {"Q190804": [1]})
            self.failures, self.slept = failures, []

        def _sleep(self, seconds):
            self.slept.append(seconds)

        def get_json(self, url, **kw):
            if "HAVING" not in kw["params"].get("query", "HAVING") and self.failures:
                self.failures.pop(0)
                self.calls.append((url, kw["params"]["query"]))
                raise SourceBlocked("API_ERROR", 502)
            return super().get_json(url, **kw)

    client = Flaky([502, 502])
    page = fetch_wikidata_wdqs(client, {}, segment="wdqs", page_size=2)
    assert len(page.candidates) == 1 and client.slept == [60.0, 60.0]
    import pytest
    with pytest.raises(SourceBlocked):
        fetch_wikidata_wdqs(Flaky([502, 502, 502]), {}, segment="wdqs", page_size=2)


def test_probe_hosts_apply_to_one_call_only():
    def ask(url, **kwargs):
        return lc.probe_image(url, session=_NoNetwork(), resolve=lambda h: ["93.184.216.34"], **kwargs)["reason"]

    before = lc.IMAGE_HOST_ALLOWLIST
    assert ask("https://api.smk.dk/a.jpg", hosts=("example.org",)) == "url_not_allowed"
    assert lc._host_allowed("img.example.org", lambda h: ["93.184.216.34"], ("example.org",))
    assert lc.IMAGE_HOST_ALLOWLIST is before
