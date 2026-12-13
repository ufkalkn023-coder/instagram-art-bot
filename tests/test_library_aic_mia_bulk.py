"""AIC and Mia bulk collectors: local JSON dumps -> library candidates (no network, no real cache files)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import library_collection as lc
from src import library_collectors as lcol


def _dump(root: Path, records: dict[str, dict], sub: str | None = None) -> Path:
    folder = root / sub if sub else root
    folder.mkdir(parents=True, exist_ok=True)
    for name, rec in records.items():
        (folder / f"{name}.json").write_text(json.dumps(rec), encoding="utf-8")
    return root


def _aic(oid: int, **kw) -> dict:
    rec = {"id": oid, "title": f"Work {oid}", "artist_title": "Mary Cassatt", "date_display": "1893",
           "medium_display": "Oil on canvas", "artwork_type_title": "Painting", "is_public_domain": True,
           "image_id": f"img-{oid}", "thumbnail": {"width": 3000, "height": 2400}}
    rec.update(kw)
    return rec


def _mia(oid: str, **kw) -> dict:
    rec = {"id": f"http://api.artsmia.org/objects/{oid}", "title": "Lake", "artist": "artist: Jane Doe",
           "dated": "1890", "classification": "Paintings", "object_name": "Painting", "medium": "Oil on canvas",
           "country": "France", "continent": "Europe", "image": "valid", "rights_type": "Public Domain",
           "restricted": 0, "image_width": 4000, "image_height": 3000}
    rec.update(kw)
    return rec


def test_aic_bulk_rows_match_the_api_normalizer(tmp_path):
    rec = _aic(7)
    root = _dump(tmp_path, {"7": rec})
    page = lcol.fetch_aic_bulk(None, {}, segment="bulk", page_size=10, root=root)
    assert [c.row for c in page.candidates] == [lcol.normalize_aic(rec).row]
    assert page.candidates[0].row["canonical_id"] == "aic_7"


def test_aic_bulk_skips_non_public_domain_and_imageless(tmp_path):
    root = _dump(tmp_path, {"1": _aic(1, is_public_domain=False), "2": _aic(2, image_id=None), "3": _aic(3)})
    page = lcol.fetch_aic_bulk(None, {}, segment="bulk", page_size=10, root=root)
    assert [c.row["canonical_id"] for c in page.candidates] == ["aic_3"]
    assert page.scanned == 3


def test_dump_pages_follow_numeric_order_and_resume(tmp_path):
    root = _dump(tmp_path, {str(i): _aic(i) for i in (10, 2, 1)})
    first = lcol.fetch_aic_bulk(None, {}, segment="bulk", page_size=2, root=root)
    assert [c.row["canonical_id"] for c in first.candidates] == ["aic_1", "aic_2"]
    assert first.next_cursor == {"index": 2, "total": 3} and not first.exhausted
    second = lcol.fetch_aic_bulk(None, first.next_cursor, segment="bulk", page_size=2, root=root)
    assert [c.row["canonical_id"] for c in second.candidates] == ["aic_10"] and second.exhausted


def test_missing_dump_is_source_unavailable(tmp_path):
    with pytest.raises(lcol.SourceUnavailable):
        lcol.fetch_aic_bulk(None, {}, segment="bulk", page_size=5, root=tmp_path / "nope")
    with pytest.raises(lcol.SourceUnavailable):
        lcol.fetch_mia_bulk(None, {}, segment="bulk", page_size=5, root=tmp_path / "nope")


def test_aic_api_segment_keeps_the_api_walk(monkeypatch):
    seen = []
    monkeypatch.setattr(lcol, "fetch_aic", lambda client, cursor, *, segment, page_size: seen.append(segment) or "api")
    assert lcol.FETCHERS["aic"](None, {"after_id": 5}, segment="all", page_size=5) == "api"
    assert seen == ["all"]


def test_mia_rights_and_image_rules(tmp_path):
    root = _dump(tmp_path, {
        "1": _mia("1"),
        "2": _mia("2", rights_type="In Copyright"),
        "3": _mia("3", image="invalid"),
        "4": _mia("4", restricted=1),
        "5": _mia("5", rights_type="No Copyright - United States"),
    }, sub="0")
    page = lcol.fetch_mia_bulk(None, {}, segment="bulk", page_size=10, root=root)
    assert sorted(c.row["canonical_id"] for c in page.candidates) == ["mia_1", "mia_5"]
    row = page.candidates[0].row
    assert row["image_url"] == "https://1.api.artsmia.org/full/1.jpg"
    assert row["rights_state"] == "verified_open_usable" and row["image_license"] == "CC0-1.0"
    assert (row["image_width"], row["image_height"]) == (4000, 3000)


@pytest.mark.parametrize("raw, expected", [
    ("artist: Frederick G. Smith; artist: Formerly attributed to Dante Gabriel Rossetti", ("Frederick G. Smith", True)),
    ("artist: Formerly attributed to Dante Gabriel Rossetti", ("Unknown Artist", False)),
    ("publisher: Ackermann; artist: Thomas Rowlandson", ("Thomas Rowlandson", True)),
    ("Katsushika Hokusai", ("Katsushika Hokusai", True)),
    ("", ("Unknown Artist", False)),
])
def test_mia_artist_never_writes_a_former_attribution(raw, expected):
    assert lcol.mia_artist(raw) == expected


def test_unresolved_mia_artist_is_flagged_for_verification(tmp_path):
    cand = lcol.normalize_mia(_mia("9", artist="artist: Formerly attributed to Rossetti"))
    assert cand.row["artist_name"] == "Unknown Artist"
    assert "artist_needs_verification" in cand.notes


def test_streams_budgets_and_image_hosts():
    ids = {s.stream_id for s in lc.STREAMS}
    assert {"aic:all", "aic:bulk", "mia:bulk"} <= ids
    assert lc.DEFAULT_BUDGETS["mia"].max_requests == 0
    assert "mia" in lcol.FETCHERS
    assert lc._host_allowed("1.api.artsmia.org", resolve=lambda h: ["93.184.216.34"])
    assert not lc._host_allowed("artsmia.org.evil.example", resolve=lambda h: ["93.184.216.34"])


# ----------------------------------------------------------------------------- Met bulk ids + API detail

MET_COLS = ["Object ID", "Is Public Domain", "Classification", "Title"]


def _met_csv(path: Path, rows: list[dict]) -> Path:
    import csv
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=MET_COLS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return path


class _FakeClient:
    def __init__(self, details: dict[int, object]):
        self.details, self.calls = details, []

    def get_json(self, url, **_):
        oid = int(url.rstrip("/").rsplit("/", 1)[-1])
        self.calls.append(oid)
        value = self.details[oid]
        if isinstance(value, Exception):
            raise value
        return value


def _met_detail(oid: int, **kw) -> dict:
    d = {"objectID": oid, "isPublicDomain": True, "primaryImage": f"https://images.metmuseum.org/{oid}.jpg",
         "title": "T", "artistDisplayName": "A", "objectDate": "1700", "classification": "Paintings"}
    d.update(kw)
    return d


def test_met_bulk_ids_are_public_domain_paintings_drawings_prints_in_order(tmp_path):
    path = _met_csv(tmp_path / "met.csv", [
        {"Object ID": "5", "Is Public Domain": "True", "Classification": "Prints"},
        {"Object ID": "9", "Is Public Domain": "True", "Classification": "Paintings"},
        {"Object ID": "7", "Is Public Domain": "False", "Classification": "Paintings"},
        {"Object ID": "3", "Is Public Domain": "True", "Classification": "Vases"},
        {"Object ID": "4", "Is Public Domain": "True", "Classification": "Drawings|Ornament"},
    ])
    client = _FakeClient({9: _met_detail(9), 4: _met_detail(4, primaryImage=""), 5: _met_detail(5)})
    page = lcol.fetch_met_bulk(client, {}, segment="bulk", page_size=10, csv_path=path)
    assert client.calls == [9, 4, 5]
    assert [c.row["canonical_id"] for c in page.candidates] == ["met_9", "met_5"]   # 4 has no primaryImage
    assert page.exhausted and page.next_cursor == {"index": 3, "total": 3}


def test_met_bulk_keeps_progress_when_refused(tmp_path):
    path = _met_csv(tmp_path / "met.csv", [
        {"Object ID": str(i), "Is Public Domain": "True", "Classification": "Paintings"} for i in (1, 2, 3)])
    client = _FakeClient({1: _met_detail(1), 2: lcol.SourceBlocked("met", 403)})
    with pytest.raises(lcol.SourceBlocked) as err:
        lcol.fetch_met_bulk(client, {}, segment="bulk", page_size=10, csv_path=path)
    partial = err.value.partial
    assert partial.next_cursor == {"index": 1, "total": 3}
    assert [c.row["canonical_id"] for c in partial.candidates] == ["met_1"]


def test_met_department_segments_keep_the_search_walk(monkeypatch):
    monkeypatch.setattr(lcol, "fetch_met", lambda client, cursor, *, segment, page_size: "search")
    assert lcol.FETCHERS["met"](None, {}, segment="11", page_size=5) == "search"
    assert "met:bulk" in {s.stream_id for s in lc.STREAMS}
