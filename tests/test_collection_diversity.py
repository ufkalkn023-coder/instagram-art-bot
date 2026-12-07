"""Tests for cumulative, library-aware 4-axis diversity quotas in src/library_collection.py."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from scripts.build_artwork_library import UPSERT_SQL, init_db, normalize_and_rebuild_fts
from src import artwork_enrichment as ae
from src import library_collection as lc
from src.library_collectors import Candidate, PageResult


def _existing(cid: str, title: str, **extra) -> dict:
    museum, oid = cid.split("_", 1)
    row = {
        "canonical_id": cid, "museum_code": museum, "source_object_id": oid, "museum_name": museum.upper(),
        "museum_record_url": f"https://example.org/{oid}", "title": title, "artist_name": "Jan Steen",
        "creation_date": "1660", "artistic_technique_json": '["oil on canvas"]', "subjects_json": '["Painting"]',
        "culture": "Dutch", "movement_style": None, "style_or_period": None, "classification": "Painting",
        "cultural_origin": "Dutch", "origin_place": "Netherlands", "image_url": "https://example.org/i.jpg",
        "image_width": 2000, "image_height": 1500, "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain", "image_license": "CC0-1.0",
    }
    row.update(extra)
    return row


def _cand(
    oid: str,
    *,
    museum: str = "cleveland",
    title: str | None = None,
    type_hint: str = "Drawing | pen and ink",
    creation_date: str = "1850",
    culture: str = "French",
    origin_place: str = "France",
    **extra,
) -> Candidate:
    row = {
        "canonical_id": f"{museum}_{oid}", "museum_code": museum, "source_object_id": oid,
        "museum_name": museum.upper(), "museum_record_url": f"https://example.org/{museum}/{oid}",
        "title": title or f"Work {museum} {oid}", "artist_name": f"Artist {oid}",
        "creation_date": creation_date, "artistic_technique_json": '["ink on paper"]',
        "subjects_json": '["study", "landscape"]', "culture": culture, "movement_style": "",
        "style_or_period": "", "classification": type_hint.split("|")[0].strip(),
        "cultural_origin": culture, "origin_place": origin_place,
        "image_url": f"https://img.example.org/{museum}/{oid}.jpg",
        "image_width": 2400, "image_height": 1800, "rights_state": "verified_open_usable",
        "work_copyright_status": "public_domain", "image_license": "CC0-1.0",
    }
    row.update(extra)
    return Candidate(row=row, raw={"id": oid}, raw_ref=f"https://example.org/api/{oid}", type_hint=type_hint)


def _paged_fetcher(by_segment: dict[str, list[Candidate]]):
    """Stateful-cursor mock fetcher that slices candidates by requested page_size."""
    calls: list[tuple[str, int, int]] = []

    def fetch(client, cursor, *, segment, page_size):
        offset = int(cursor.get("offset") or 0)
        calls.append((segment, offset, page_size))
        items = by_segment.get(segment, [])
        batch = items[offset : offset + page_size]
        nxt = offset + len(batch)
        return PageResult(batch, {"offset": nxt}, exhausted=nxt >= len(items), scanned=len(batch))

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


@pytest.fixture()
def empty_lib(tmp_path: Path) -> Path:
    path = tmp_path / "empty_lib.sqlite3"
    conn = init_db(path)
    ae.ensure_schema(conn)
    normalize_and_rebuild_fts(conn)
    conn.close()
    return path


@pytest.mark.parametrize(
    "century,expected",
    [
        (None, "unknown"),
        (10, "pre_15c"),
        (14, "pre_15c"),
        (15, "15c_16c"),
        (16, "15c_16c"),
        (17, "17c_18c"),
        (18, "17c_18c"),
        (19, "19c"),
        (20, "20c_plus"),
        (21, "20c_plus"),
    ],
)
def test_century_bucket_mapping(century: int | None, expected: str) -> None:
    assert lc.century_bucket(century) == expected


def test_no_page_overshoot_within_single_run(empty_lib: Path) -> None:
    """A large page must never overshoot source_cap, type_cap, or target."""
    # Fetcher ignores page_size and returns 25 valid items in one page (simulating coarse API pages).
    def huge_page(client, cursor, *, segment, page_size):
        if cursor.get("done"):
            return PageResult([], {"done": True}, exhausted=True, scanned=0)
        cands = [_cand(str(i), museum="smk", creation_date=str(1400 + (i % 6) * 100),
                       culture=["Japanese", "Indian", "Egyptian", "Nigerian", "American"][i % 5],
                       origin_place="") for i in range(25)]
        return PageResult(cands, {"done": True}, exhausted=True, scanned=25)

    conn = lc.open_library(empty_lib)
    streams = (lc.Stream("smk", "Drawing", 100, "drawing"),)
    cfg = lc.CollectConfig(target=20, max_source_share=0.35, max_type_share=1.0,
                           max_century_share=1.0, max_region_share=1.0)
    stats = lc.collect(conn, cfg, fetchers={"smk": huge_page}, streams=streams)
    # 20 * 0.35 = 7 exact cap; never 25, and the 18 blocked candidates are deferred without loss.
    assert stats["accepted"] == 7
    assert stats["deferred:museum:smk"] == 18
    assert conn.execute("SELECT COUNT(*) FROM collection_items").fetchone()[0] == 7
    assert conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0] == 18
    conn.close()


def test_cumulative_source_quota_enforced_across_runs(empty_lib: Path) -> None:
    """Across consecutive runs, a single museum cannot exceed cumulative max_source_share."""
    conn = lc.open_library(empty_lib)
    dates = ["1350", "1520", "1750", "1860", "1920"]
    cultures = ["Japanese", "Indian", "Egyptian", "Nigerian", "American"]
    types = ["Drawing | ink", "Print | etching", "Sculpture | bronze", "Photograph | albumen"]

    def make_pool(museum: str, n: int) -> list[Candidate]:
        return [
            _cand(
                f"{i}",
                museum=museum,
                type_hint=types[i % len(types)],
                creation_date=dates[i % len(dates)],
                culture=cultures[i % len(cultures)],
                origin_place="",
            )
            for i in range(n)
        ]

    fetchers = {
        "smk": _paged_fetcher({"all": make_pool("smk", 60)}),
        "met": _paged_fetcher({"all": make_pool("met", 60)}),
        "aic": _paged_fetcher({"all": make_pool("aic", 60)}),
        "rijksmuseum": _paged_fetcher({"all": make_pool("rijksmuseum", 60)}),
    }
    streams = (
        lc.Stream("smk", "all", 20),
        lc.Stream("met", "all", 20),
        lc.Stream("aic", "all", 20),
        lc.Stream("rijksmuseum", "all", 20),
    )

    # Run 1: SMK only (simulating a past skewed run that pushed SMK to 100% of first 20 items).
    cfg_skewed = lc.CollectConfig(
        target=20, sources=("smk",), max_source_share=1.0, max_type_share=1.0,
        max_century_share=1.0, max_region_share=1.0,
    )
    r1 = lc.collect(conn, cfg_skewed, fetchers=fetchers, streams=streams)
    assert r1["accepted"] == 20

    # Run 2: target=20 across all 4 sources with cumulative 35% cap.
    # Post-run total = 40 -> 35% cap = 14; SMK already has 20, so SMK MUST get 0 in Run 2!
    cfg_bal = lc.CollectConfig(target=20, max_source_share=0.35, max_type_share=0.40,
                               max_century_share=0.35, max_region_share=0.45)
    r2 = lc.collect(conn, cfg_bal, fetchers=fetchers, streams=streams)
    assert r2["accepted"] == 20
    assert r2["by_source"].get("smk", {}).get("accepted", 0) == 0

    # Run 3: target=40 -> post-run total = 80 -> 35% cap = 28 -> SMK can add at most 8 (28 - 20).
    r3 = lc.collect(conn, lc.CollectConfig(target=40, max_source_share=0.35, max_type_share=0.40,
                                           max_century_share=0.35, max_region_share=0.45),
                    fetchers=fetchers, streams=streams)
    assert r3["accepted"] == 40
    totals = dict(conn.execute("SELECT museum_code, COUNT(*) FROM collection_items GROUP BY 1").fetchall())
    assert sum(totals.values()) == 80
    for museum, count in totals.items():
        assert count <= int(80 * 0.35), f"{museum} exceeded 35% cumulative cap: {count}/80"
    conn.close()


def test_library_overrepresentation_throttles_dominant_type(tmp_path: Path) -> None:
    """When pre-existing library is 80% paintings, new paintings are throttled to the floor share."""
    path = tmp_path / "painting_heavy.sqlite3"
    conn = init_db(path)
    seed = [_existing(f"wikidata_{i}", f"Painting {i}", classification="Painting") for i in range(80)]
    seed += [_existing(f"nga_{i}", f"Print {i}", classification="Print", artistic_technique_json='["etching"]')
             for i in range(20)]
    with conn:
        conn.executemany(UPSERT_SQL, seed)
    ae.ensure_schema(conn)
    normalize_and_rebuild_fts(conn)
    conn.close()

    conn = lc.open_library(path)
    dates = ["1350", "1520", "1750", "1860", "1920"]
    cultures = ["Japanese", "Indian", "Egyptian", "Nigerian", "American"]
    paintings = [
        _cand(f"p{i}", museum="met", type_hint="Painting | oil on canvas",
              creation_date=dates[i % 5], culture=cultures[i % 5], origin_place="")
        for i in range(20)
    ]
    sculptures = [
        _cand(f"s{i}", museum="cleveland", type_hint="Sculpture | bronze",
              creation_date=dates[i % 5], culture=cultures[i % 5], origin_place="")
        for i in range(20)
    ]
    prints = [
        _cand(f"pr{i}", museum="aic", type_hint="Print | woodblock",
              creation_date=dates[i % 5], culture=cultures[i % 5], origin_place="")
        for i in range(20)
    ]
    fetchers = {
        "met": _paged_fetcher({"11": paintings}),
        "cleveland": _paged_fetcher({"Sculpture": sculptures}),
        "aic": _paged_fetcher({"all": prints}),
    }
    streams = (
        lc.Stream("met", "11", 10, "painting"),
        lc.Stream("cleveland", "Sculpture", 10, "sculpture"),
        lc.Stream("aic", "all", 10),
    )

    # With overrepresented_floor_share=0.10 and target=20, painting cap = int(20 * 0.10) = 2.
    cfg = lc.CollectConfig(
        target=20, max_source_share=0.50, max_type_share=0.40,
        max_century_share=0.40, max_region_share=0.45,
        overrepresented_floor_share=0.10,
    )
    stats = lc.collect(conn, cfg, fetchers=fetchers, streams=streams)
    assert stats["by_type"].get("painting", 0) <= 2
    assert stats["by_type"].get("sculpture", 0) >= 6
    assert stats["by_type"].get("print", 0) >= 6

    # Strict mode (overrepresented_floor_share=0.0) gives painting cap = 0.
    plan_strict = lc.plan_quotas(
        conn,
        lc.CollectConfig(target=20, max_type_share=0.40, overrepresented_floor_share=0.0),
    )
    assert plan_strict["caps"]["art_type"]["painting"] == 0
    conn.close()


def test_four_axis_century_and_region_quotas(empty_lib: Path) -> None:
    """Century bucket and region caps are enforced per candidate on mixed streams."""
    conn = lc.open_library(empty_lib)
    # Build a pool heavily skewed toward 19c Europe, plus diverse works behind them.
    pool: list[Candidate] = []
    for i in range(15):
        pool.append(_cand(f"eu19_{i}", museum="aic", type_hint="Print | etching",
                          creation_date="1880", culture="French", origin_place="France"))
    diverse_specs = [
        ("1350", "Japanese", "Photograph | albumen"),
        ("1550", "Indian", "Miniature | opaque watercolor"),
        ("1720", "Persian", "Drawing | ink"),
        ("1910", "American", "Sculpture | bronze"),
        ("1380", "Nigerian", "Sculpture | terracotta"),
        ("1580", "Mexican", "Painting | oil on panel"),
    ]
    for i in range(24):
        dt, cult, hint = diverse_specs[i % len(diverse_specs)]
        pool.append(_cand(f"div_{i}", museum="aic", type_hint=hint,
                          creation_date=dt, culture=cult, origin_place=""))

    cfg = lc.CollectConfig(
        target=20, max_source_share=1.0, max_type_share=0.40,
        max_century_share=0.30, max_region_share=0.35,
    )
    stats = lc.collect(
        conn, cfg,
        fetchers={"aic": _paged_fetcher({"all": pool})},
        streams=(lc.Stream("aic", "all", 20),),
    )
    assert stats["accepted"] == 20
    # 19c cap = int(20 * 0.30) = 6; europe cap = int(20 * 0.35) = 7.
    assert stats["by_century"].get("19c", 0) <= 6
    assert stats["by_region"].get("europe", 0) <= 7
    assert stats.get("deferred:century_bucket:19c", 0) > 0
    conn.close()


def test_deficit_priority_schedules_underrepresented_streams_first(tmp_path: Path) -> None:
    """Streams for underrepresented museums/types/regions are fetched ahead of saturated ones."""
    path = tmp_path / "skewed.sqlite3"
    conn = init_db(path)
    # Pre-seed 40 SMK drawings and 40 Cleveland drawings.
    seed = [_existing(f"smk_{i}", f"SMK Drawing {i}", classification="Drawing", artistic_technique_json='["ink"]')
            for i in range(40)]
    seed += [_existing(f"cleveland_{i}", f"CMA Drawing {i}", classification="Drawing", artistic_technique_json='["ink"]')
             for i in range(40)]
    with conn:
        conn.executemany(UPSERT_SQL, seed)
    ae.ensure_schema(conn)
    normalize_and_rebuild_fts(conn)
    conn.close()

    conn = lc.open_library(path)
    fetch_order: list[str] = []

    def track(source: str, type_hint: str, culture: str):
        def fetch(client, cursor, *, segment, page_size):
            fetch_order.append(f"{source}:{segment}")
            idx = int(cursor.get("i") or 0)
            cand = _cand(f"{segment}_{idx}", museum=source, type_hint=type_hint,
                         creation_date="1650", culture=culture, origin_place="")
            return PageResult([cand], {"i": idx + 1}, exhausted=idx >= 0, scanned=1)
        return fetch

    streams = (
        lc.Stream("smk", "Drawing", 10, "drawing"),
        lc.Stream("cleveland", "Drawing", 10, "drawing"),
        lc.Stream("cleveland", "Sculpture", 10, "sculpture"),
        lc.Stream("met", "6", 10, None, "east_asia"),
    )
    fetchers = {
        "smk": track("smk", "Drawing | ink", "Danish"),
        "cleveland": track("cleveland", "Sculpture | bronze", "Japanese"),
        "met": track("met", "Print | woodblock", "Japanese"),
    }
    cfg = lc.CollectConfig(target=3, max_source_share=1.0, max_type_share=1.0,
                           max_century_share=1.0, max_region_share=1.0)
    lc.collect(conn, cfg, fetchers=fetchers, streams=streams)
    # Underrepresented met:6 and cleveland:Sculpture must be picked before saturated smk:Drawing / cleveland:Drawing.
    assert set(fetch_order[:2]) == {"met:6", "cleveland:Sculpture"}
    conn.close()


def test_saturated_stream_retires_early(empty_lib: Path) -> None:
    """A stream returning only quota-skipped items retires after max_saturated_pages."""
    conn = lc.open_library(empty_lib)
    # 50 identical 19c European prints; 19c cap is int(20 * 0.25) = 5.
    pool = [_cand(str(i), museum="smk", type_hint="Print | etching",
                  creation_date="1890", culture="Danish", origin_place="Denmark") for i in range(50)]
    fetcher = _paged_fetcher({"Print": pool})
    cfg = lc.CollectConfig(
        target=20, max_source_share=1.0, max_type_share=1.0,
        max_century_share=0.25, max_region_share=1.0, max_saturated_pages=2,
    )
    stats = lc.collect(
        conn, cfg,
        fetchers={"smk": fetcher},
        streams=(lc.Stream("smk", "Print", 10, "print"),),
    )
    assert stats["accepted"] == 5
    # Page 0 accepts 5 and skips 5; pages 1 and 2 accept 0 and skip 10 each -> stream retires (3 calls, not 5!).
    assert len(fetcher.calls) == 3
    assert stats["streams_quota_saturated"] == 1
    conn.close()


def test_quality_gates_unchanged_for_underrepresented_buckets(empty_lib: Path) -> None:
    """Quality gates (rights, resolution, scope, photo year, score) are never lowered for rare buckets."""
    conn = lc.open_library(empty_lib)
    bad = [
        _cand("b1", museum="met", type_hint="Sculpture | bronze", culture="Nigerian", creation_date="1300",
              image_license="In Copyright"),
        _cand("b2", museum="met", type_hint="Sculpture | bronze", culture="Nigerian", creation_date="1300",
              image_width=300, image_height=400),
        _cand("b3", museum="met", type_hint="Ceramics | porcelain vase", culture="Japanese", creation_date="1300"),
        _cand("b4", museum="met", type_hint="Photograph | gelatin silver", culture="Australian", creation_date="1975"),
        _cand("b5", museum="met", type_hint="Sculpture | bronze", culture="Nigerian", creation_date="1300",
              image_url=""),
    ]
    good = _cand("g1", museum="met", type_hint="Sculpture | bronze", culture="Nigerian", creation_date="1300")
    cfg = lc.CollectConfig(target=10, max_source_share=1.0, max_type_share=1.0,
                           max_century_share=1.0, max_region_share=1.0)
    stats = lc.collect(
        conn, cfg,
        fetchers={"met": _paged_fetcher({"5": bad + [good]})},
        streams=(lc.Stream("met", "5", 10, None, "sub_saharan_africa"),),
    )
    assert stats["accepted"] == 1
    assert stats["rejected:rights_unverified"] == 1
    assert stats["rejected:low_resolution"] == 1
    assert stats["rejected:out_of_scope"] == 1
    assert stats["rejected:photo_not_historical"] == 1
    assert stats["rejected:no_image"] == 1
    conn.close()


def test_plan_quotas_readonly_and_preserves_baseline(tmp_path: Path) -> None:
    """plan_quotas runs on a read-only connection and collect leaves pre-existing rows untouched."""
    path = tmp_path / "base.sqlite3"
    conn = init_db(path)
    with conn:
        conn.executemany(UPSERT_SQL, [_existing("cleveland_1", "Kitchen"), _existing("met_9", "Harbor")])
    ae.ensure_schema(conn)
    normalize_and_rebuild_fts(conn)
    conn.close()

    ro = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    plan = lc.plan_quotas(ro, lc.CollectConfig(target=100))
    ro.close()
    assert plan["library_total_start"] == 2
    assert plan["collected_total_start"] == 0
    # 1 pre-existing Met row -> int(102 * 0.35) - 1 = 34; 0 pre-existing AIC rows -> 35.
    assert plan["caps"]["museum"]["met"] == 34
    assert plan["caps"]["museum"]["aic"] == 35
    assert plan["caps"]["art_type"]["sculpture"] == 40

    conn = lc.open_library(path)
    before = lc.baseline_digest(conn)
    lc.collect(
        conn,
        lc.CollectConfig(target=5),
        fetchers={"met": _paged_fetcher({"5": [_cand("99", museum="met", type_hint="Sculpture | bronze",
                                                     culture="Japanese", creation_date="1350")]})},
        streams=(lc.Stream("met", "5", 10, None, "east_asia"),),
    )
    assert lc.baseline_digest(conn) == before
    conn.close()


def test_deferred_candidates_reappear_in_later_run_without_loss_or_duplicates(empty_lib: Path) -> None:
    """Candidates blocked by target or quotas are saved in collection_deferred and drained first later."""
    conn = lc.open_library(empty_lib)
    # Single exhausted page of 10 diverse SMK works + 4 19c European SMK works.
    dates = ["1350", "1520", "1750", "1920", "1550", "1720"]
    cultures = ["Japanese", "Indian", "Egyptian", "Nigerian", "American", "Mexican"]
    page_items = [
        _cand(
            f"d{i}",
            museum="smk",
            type_hint="Print | etching",
            creation_date=dates[i % len(dates)],
            culture=cultures[i % len(cultures)],
            origin_place="",
        )
        for i in range(6)
    ] + [
        _cand(f"eu{i}", museum="smk", type_hint="Print | etching", creation_date="1880", culture="French", origin_place="France")
        for i in range(4)
    ]
    calls: list[int] = []

    def one_shot_fetch(client, cursor, *, segment, page_size):
        calls.append(1)
        if cursor.get("done"):
            return PageResult([], {"done": True}, exhausted=True, scanned=0)
        return PageResult(page_items, {"done": True}, exhausted=True, scanned=len(page_items))

    streams = (lc.Stream("smk", "Print", 100, "print"),)
    # Run 1: target=4, source cap=100%, century cap=25% (1 item per bucket) -> accepts <=4, defers the rest.
    r1 = lc.collect(
        conn,
        lc.CollectConfig(target=4, max_source_share=1.0, max_type_share=1.0, max_century_share=0.25, max_region_share=1.0),
        fetchers={"smk": one_shot_fetch},
        streams=streams,
    )
    assert r1["accepted"] == 4
    assert r1["deferred"] == 6
    assert conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0] == 6
    # Stream is already exhausted on cursor, so a later run MUST recover the 6 blocked works from collection_deferred!
    assert conn.execute("SELECT status FROM collection_source_state WHERE stream='smk:Print'").fetchone()[0] == "exhausted"

    # Run 2: uncapped target=10 -> drains all 6 deferred works with ZERO additional network fetches.
    r2 = lc.collect(
        conn,
        lc.CollectConfig(target=10, max_source_share=1.0, max_type_share=1.0),
        fetchers={"smk": one_shot_fetch},
        streams=streams,
    )
    assert calls == [1]  # no second fetch needed
    assert r2["accepted"] == 6 and r2["deferred_drained"] == 6
    assert conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0] == 0
    collected_ids = {r[0] for r in conn.execute("SELECT canonical_id FROM collection_items")}
    assert collected_ids == {c.row["canonical_id"] for c in page_items}
    # FTS sees drained rows immediately.
    assert conn.execute("SELECT COUNT(*) FROM artworks_fts WHERE canonical_id='smk_eu3'").fetchone()[0] == 1

    # Run 3: even if cursor is reset and the exact same page is replayed, nothing is duplicated or re-deferred.
    conn.execute("UPDATE collection_source_state SET cursor_json='{}', status='active'")
    conn.commit()
    r3 = lc.collect(
        conn,
        lc.CollectConfig(target=10, max_source_share=1.0, max_type_share=1.0),
        fetchers={"smk": one_shot_fetch},
        streams=streams,
    )
    assert r3.get("accepted", 0) == 0 and r3["duplicates"] == 10
    assert conn.execute("SELECT COUNT(*) FROM collection_items").fetchone()[0] == 10
    assert conn.execute("SELECT COUNT(*) FROM collection_deferred").fetchone()[0] == 0
    conn.close()


def test_fetch_aic_fixed_limit_offset_and_legacy_page_cursor() -> None:
    """fetch_aic keeps a fixed API limit, slices by absolute offset (even page_size=1), and reads legacy {'page': n}."""
    from src.library_collectors import AIC_API_PAGE_SIZE, fetch_aic

    catalog = [
        {
            "id": 1000 + i,
            "title": f"Work {i}",
            "artist_title": "Artist",
            "date_display": "1880",
            "medium_display": "oil on canvas",
            "place_of_origin": "France",
            "classification_title": "painting",
            "artwork_type_title": "Painting",
            "is_public_domain": True,
            "image_id": f"img-{i}",
            "thumbnail": {"width": 2000, "height": 1500},
        }
        for i in range(125)
    ]

    class FakeAIC:
        def __init__(self) -> None:
            self.calls: list[tuple[int, int]] = []

        def get_json(self, url, *, params=None, headers=None, timeout=45.0):
            page, limit = int(params["page"]), int(params["limit"])
            self.calls.append((page, limit))
            start = (page - 1) * limit
            return {
                "data": catalog[start : start + limit],
                "config": {"iiif_url": "https://www.artic.edu/iiif/2"},
                "pagination": {"total": len(catalog), "limit": limit, "total_pages": (len(catalog) + limit - 1) // limit},
            }

    client = FakeAIC()
    cursor: dict = {}
    seen: list[str] = []
    # Walk the whole 125-item catalog using wildly varying page sizes (1, 3, 7, 90, 50).
    for size in (1, 3, 7, 90, 50):
        res = fetch_aic(client, cursor, segment="all", page_size=size)  # type: ignore[arg-type]
        seen.extend(c.row["source_object_id"] for c in res.candidates)
        cursor = res.next_cursor
        if res.exhausted:
            break
    # Note: crossing the 100-item API page boundary stops at offset=100, then final call drains 100..124.
    while not res.exhausted:
        res = fetch_aic(client, cursor, segment="all", page_size=50)  # type: ignore[arg-type]
        seen.extend(c.row["source_object_id"] for c in res.candidates)
        cursor = res.next_cursor

    assert all(limit == AIC_API_PAGE_SIZE for _, limit in client.calls)
    assert seen == [str(1000 + i) for i in range(125)]

    # Backward compatibility: legacy {"page": 2} cursor translates to offset=100 (API page=2, limit=100).
    legacy_client = FakeAIC()
    legacy_res = fetch_aic(legacy_client, {"page": 2, "total_pages": 2}, segment="all", page_size=5)  # type: ignore[arg-type]
    assert legacy_client.calls == [(2, AIC_API_PAGE_SIZE)]
    assert [c.row["source_object_id"] for c in legacy_res.candidates] == [str(1100 + i) for i in range(5)]
    assert legacy_res.next_cursor["offset"] == 105


@pytest.mark.parametrize(
    "artist,culture,origin,expected_flag",
    [
        ("Unknown", "unknown", "", True),
        ("Unknown Artist", "Unknown", "n/a", True),
        ("Ubekendt", "N/A", "-", True),
        ("Ubekendt italiensk", "", "unknown", True),
        ("Anonymous", "none", "?", True),
        ("Unknown Artist", "Japanese", "", False),
        ("Katsushika Hokusai", "unknown", "", False),
    ],
)
def test_classify_candidate_placeholder_artist_and_culture(
    artist: str, culture: str, origin: str, expected_flag: bool
) -> None:
    cand = _cand(
        "p1",
        museum="smk",
        artist_name=artist,
        culture=culture,
        cultural_origin=culture,
        origin_place=origin,
    )
    decision = lc.classify_candidate(cand)
    assert ("no_artist_or_culture" in decision.reasons) is expected_flag
    if expected_flag:
        assert decision.quality_class == "needs_verification"
