"""Fixture tests for AIC id-ascending keyset pagination in fetch_aic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.build_artwork_library import init_db
from src import artwork_enrichment as ae
from src import library_collection as lc
from src.library_collectors import AIC_API_PAGE_SIZE, AIC_SEARCH_URL, fetch_aic


def _aic_item(oid: int, *, public_domain: bool = True) -> dict[str, Any]:
    return {
        "id": oid,
        "title": f"AIC Work {oid}",
        "artist_title": "Claude Monet",
        "date_display": "1888",
        "medium_display": "Oil on canvas",
        "place_of_origin": "France",
        "style_titles": ["Impressionism"],
        "classification_title": "painting",
        "artwork_type_title": "Painting",
        "department_title": "Painting and Sculpture of Europe",
        "subject_titles": ["landscapes"],
        "is_public_domain": public_domain,
        "image_id": f"img-{oid}",
        "thumbnail": {"width": 2400, "height": 1800},
    }


class _FakeSearchClient:
    def __init__(self, items: list[dict[str, Any]], *, include_total: bool = True) -> None:
        self.items = list(items)
        self.include_total = include_total
        self.requests = 0
        self.bytes = 0
        self.calls: list[tuple[str, int, int, dict[str, Any]]] = []

    def get_json(self, url: str, *, params=None, headers=None, timeout: float = 45.0) -> dict[str, Any]:
        self.requests += 1
        query = json.loads(params["params"])
        filters = query["query"]["bool"]["filter"]
        after_id = next(f["range"]["id"]["gt"] for f in filters if "range" in f)
        limit = int(query["limit"])
        self.calls.append((url, after_id, limit, query))
        matching = sorted(
            (i for i in self.items if i.get("is_public_domain") is True and int(i["id"]) > after_id),
            key=lambda i: int(i["id"]),
        )
        batch = matching[:limit]
        pagination = {"limit": limit}
        if self.include_total:
            pagination["total"] = len(matching)
        return {
            "data": batch,
            "config": {"iiif_url": "https://www.artic.edu/iiif/2"},
            "pagination": pagination,
        }


def test_fetch_aic_keyset_query_and_varying_page_sizes() -> None:
    # Non-contiguous IDs plus non-PD records; should walk only PD items sorted by id ASC.
    items = [_aic_item(10), _aic_item(15, public_domain=False), _aic_item(20), _aic_item(35), _aic_item(50), _aic_item(99)]
    client = _FakeSearchClient(items)

    p1 = fetch_aic(client, {}, segment="all", page_size=2)  # type: ignore[arg-type]
    assert [c.row["source_object_id"] for c in p1.candidates] == ["10", "20"]
    assert p1.next_cursor == {"after_id": 20, "remaining": 3}
    assert not p1.exhausted
    url, after_id, limit, query = client.calls[0]
    assert url == AIC_SEARCH_URL
    assert after_id == 0
    assert limit == 2
    assert query["sort"] == [{"id": {"order": "asc"}}]
    assert {"term": {"is_public_domain": True}} in query["query"]["bool"]["filter"]

    # Varying page size (1) then larger (200 capped to AIC_API_PAGE_SIZE=100)
    p2 = fetch_aic(client, p1.next_cursor, segment="all", page_size=1)  # type: ignore[arg-type]
    assert [c.row["source_object_id"] for c in p2.candidates] == ["35"]
    assert p2.next_cursor == {"after_id": 35, "remaining": 2}
    assert not p2.exhausted

    p3 = fetch_aic(client, p2.next_cursor, segment="all", page_size=200)  # type: ignore[arg-type]
    assert client.calls[2][2] == AIC_API_PAGE_SIZE
    assert [c.row["source_object_id"] for c in p3.candidates] == ["50", "99"]
    assert p3.exhausted


def test_fetch_aic_does_not_prematurely_exhaust_when_pagination_total_missing() -> None:
    items = [_aic_item(i) for i in (1, 2, 3, 4, 5)]
    client = _FakeSearchClient(items, include_total=False)
    p1 = fetch_aic(client, {}, segment="all", page_size=3)  # type: ignore[arg-type]
    assert [c.row["source_object_id"] for c in p1.candidates] == ["1", "2", "3"]
    assert not p1.exhausted

    p2 = fetch_aic(client, p1.next_cursor, segment="all", page_size=3)  # type: ignore[arg-type]
    assert [c.row["source_object_id"] for c in p2.candidates] == ["4", "5"]
    assert p2.exhausted


def test_fetch_aic_legacy_cursors_restart_keyset_and_dedup_prevents_duplicates(tmp_path: Path) -> None:
    db_path = tmp_path / "aic_legacy.sqlite3"
    conn = init_db(db_path)
    ae.ensure_schema(conn)
    conn.close()

    items = [_aic_item(100 + i) for i in range(1, 11)]
    client = _FakeSearchClient(items)
    conn = lc.open_library(db_path)
    stream = (lc.Stream("aic", "all", 100),)
    cfg = lc.CollectConfig(target=10, max_source_share=1.0, max_type_share=1.0)

    # Initial collect captures ids 101..105 (target=5)
    stats1 = lc.collect(
        conn,
        lc.CollectConfig(target=5, max_source_share=1.0, max_type_share=1.0),
        client=client,  # type: ignore[arg-type]
        fetchers={"aic": fetch_aic},
        streams=stream,
    )
    assert stats1["accepted"] == 5

    # Simulate legacy cursor left in DB ({"page": 8, "total_pages": 2152} or {"offset": 42, "limit": 100})
    for legacy_cursor in ({"page": 8, "total_pages": 2152}, {"offset": 42, "limit": 100}):
        conn.execute(
            "UPDATE collection_source_state SET cursor_json=?, status='active' WHERE stream='aic:all'",
            (json.dumps(legacy_cursor),),
        )
        conn.commit()
        stats2 = lc.collect(
            conn,
            cfg,
            client=client,  # type: ignore[arg-type]
            fetchers={"aic": fetch_aic},
            streams=stream,
        )
        # No skips and no duplicate rows inserted
        assert stats2.get("duplicates", 0) >= 5
        collected_ids = sorted(
            int(r[0].split("_", 1)[1])
            for r in conn.execute("SELECT canonical_id FROM collection_items WHERE museum_code='aic'")
        )
        assert collected_ids == [100 + i for i in range(1, 11)]

    conn.close()


def test_fetch_aic_keyset_immune_to_live_catalog_additions() -> None:
    items = [_aic_item(10), _aic_item(20), _aic_item(30)]
    client = _FakeSearchClient(items)

    p1 = fetch_aic(client, {}, segment="all", page_size=2)  # type: ignore[arg-type]
    assert [c.row["source_object_id"] for c in p1.candidates] == ["10", "20"]

    # Simulate live AIC catalog update: new record id=999 added and item 10 updated mid-run.
    # Offset-based updated_at DESC paging would shift and repeat/skip; keyset id > 20 sees 30 and 999 cleanly.
    client.items.append(_aic_item(999))
    p2 = fetch_aic(client, p1.next_cursor, segment="all", page_size=2)  # type: ignore[arg-type]
    assert [c.row["source_object_id"] for c in p2.candidates] == ["30", "999"]
    assert p2.exhausted
