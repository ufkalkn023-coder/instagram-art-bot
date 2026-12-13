"""NGA bulk collector: local open-data CSVs -> library candidates (no network)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from src import library_collection as lc
from src.library_collectors import FETCHERS, SourceUnavailable, fetch_nga, normalize_nga

OBJ_COLS = ["objectid", "accessionnum", "title", "displaydate", "medium", "attribution", "classification",
            "subclassification", "visualbrowserclassification", "visualbrowsertimespan", "wikidataid"]
IMG_COLS = ["uuid", "iiifurl", "viewtype", "width", "height", "openaccess", "depictstmsobjectid"]


def _write(path: Path, cols: list[str], rows: list[dict]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})
    return path


@pytest.fixture()
def nga_files(tmp_path: Path) -> dict[str, Path]:
    objects = _write(tmp_path / "objects.csv", OBJ_COLS, [
        {"objectid": "1", "accessionnum": "1937.1.1", "title": "Madonna", "displaydate": "c. 1320",
         "medium": "tempera on panel", "attribution": "Duccio", "classification": "Painting",
         "visualbrowsertimespan": "1301 to 1350", "wikidataid": "Q123"},
        {"objectid": "2", "title": "No open image", "classification": "Painting", "attribution": "X"},
        {"objectid": "3", "title": "Weathervane rendering", "classification": "Index of American Design"},
        {"objectid": "4", "title": "Study", "classification": "Drawing", "medium": "red chalk"},
    ])
    images = _write(tmp_path / "images.csv", IMG_COLS, [
        {"iiifurl": "https://api.nga.gov/iiif/aaa", "viewtype": "alternate", "width": "800", "height": "600",
         "openaccess": "1", "depictstmsobjectid": "1"},
        {"iiifurl": "https://api.nga.gov/iiif/bbb", "viewtype": "primary", "width": "4000", "height": "3000",
         "openaccess": "1", "depictstmsobjectid": "1"},
        {"iiifurl": "https://api.nga.gov/iiif/ccc", "viewtype": "primary", "width": "4000", "height": "3000",
         "openaccess": "0", "depictstmsobjectid": "2"},
        {"iiifurl": "https://api.nga.gov/iiif/ddd", "viewtype": "primary", "openaccess": "1",
         "depictstmsobjectid": "3"},
        {"iiifurl": "https://api.nga.gov/iiif/eee", "viewtype": "primary", "width": "2000", "height": "2500",
         "openaccess": "1", "depictstmsobjectid": "4"},
    ])
    terms = _write(tmp_path / "terms.csv", ["termid", "objectid", "termtype", "term"], [
        {"termid": "9", "objectid": "1", "termtype": "Style", "term": "Gothic"},
    ])
    return {"objects_csv": objects, "images_csv": images, "terms_csv": terms}


def test_fetch_nga_keeps_only_open_access_and_skips_index_of_american_design(nga_files) -> None:
    page = fetch_nga(None, {}, segment="all", page_size=100, **nga_files)
    ids = [c.row["canonical_id"] for c in page.candidates]
    assert ids == ["nga_1", "nga_4"]
    assert page.exhausted and page.scanned == 4 and page.next_cursor == {"row": 4, "total": 4}


def test_nga_row_matches_existing_library_format(nga_files) -> None:
    cand = fetch_nga(None, {}, segment="all", page_size=1, **nga_files).candidates[0]
    row = cand.row
    assert row["museum_record_url"] == "https://www.nga.gov/collection/art-object-page.1.html"
    # primary view wins over the alternate one listed first
    assert row["image_url"] == "https://api.nga.gov/iiif/bbb/full/!1600,1600/0/default.jpg"
    assert (row["image_width"], row["image_height"]) == (4000, 3000)
    assert row["image_license"] == "CC0-1.0" and row["rights_state"] == "verified_open_usable"
    assert row["artist_name"] == "Duccio" and row["style_or_period"] == "1301 to 1350"
    assert ("wikidata", "Q123", "museum_record") in cand.identifiers
    assert cand.official_payload and cand.raw["terms"][0]["term"] == "Gothic"
    assert lc.classify_art_type(cand.type_hint) == "painting"


def test_fetch_nga_resumes_from_cursor(nga_files) -> None:
    first = fetch_nga(None, {}, segment="all", page_size=2, **nga_files)
    assert [c.row["canonical_id"] for c in first.candidates] == ["nga_1"] and not first.exhausted
    second = fetch_nga(None, first.next_cursor, segment="all", page_size=2, **nga_files)
    assert [c.row["canonical_id"] for c in second.candidates] == ["nga_4"] and second.exhausted


def test_fetch_nga_missing_cache_is_unavailable(tmp_path: Path) -> None:
    with pytest.raises(SourceUnavailable):
        fetch_nga(None, {}, segment="all", page_size=10,
                  objects_csv=tmp_path / "nope.csv", images_csv=tmp_path / "nope2.csv")


def test_normalize_nga_requires_open_image() -> None:
    assert normalize_nga({"objectid": "5", "title": "T", "classification": "Painting"}, None) is None


def test_nga_is_wired_into_registry_and_image_allowlist() -> None:
    assert FETCHERS["nga"] is fetch_nga
    stream = {s.stream_id: s for s in lc.STREAMS}["nga:all"]
    assert stream.page_size > 0 and lc.DEFAULT_BUDGETS["nga"].max_requests == 0
    assert lc._host_allowed("api.nga.gov", resolve=lambda _h: ["151.101.1.1"])
