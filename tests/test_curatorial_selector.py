"""Tests for topic-first artwork selection, strict date/artist/motif/rights gates, and replacement."""

from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

from src.curatorial_selector import (
    load_library_candidates_for_topic,
    matches_artist_criteria,
    matches_year_range,
    parse_exact_year,
    parse_year_span,
    select_artworks_for_topic,
    suggest_replacement_artwork,
)


def _artwork(
    cid: str,
    *,
    title: str = "Woman Reading by a Window",
    artist: str = "Claude Monet",
    date: str = "1889",
    source: str = "met",
    museum: str = "The Metropolitan Museum of Art",
    is_public_domain: bool = True,
    rights_status: str = "CONFIRMED_PUBLIC_DOMAIN",
    description: str = "Oil study with quiet daylight.",
    width: int = 1600,
    height: int = 1200,
    tags: list[str] | None = None,
) -> dict:
    return {
        "canonical_id": cid,
        "source": source,
        "source_id": cid.split("_", 1)[-1],
        "title": title,
        "artist_name": artist,
        "creation_date": date,
        "medium": "Oil on canvas",
        "museum_name": museum,
        "is_public_domain": is_public_domain,
        "rights_status": rights_status,
        "description": description,
        "image_url": f"https://example.org/{cid}.jpg",
        "image_width": width,
        "image_height": height,
        "tags": tags or [],
    }


def test_local_library_can_find_an_artist_even_when_the_title_does_not_name_them(tmp_path: Path) -> None:
    pool = tmp_path / "pool_index.json"
    pool.write_text(json.dumps({"artworks": [
        _artwork("met_1", artist="Claude Monet"),
        _artwork("met_2", artist="Mary Cassatt"),
    ]}))
    topic = {"selection_criteria": {"artist": "Claude Monet"}}
    assert {
        work["canonical_id"]
        for work in load_library_candidates_for_topic(topic, pool_index_path=pool)
        if work.get("library_origin") != "sqlite"
    } == {"met_1"}


def test_reads_open_artwork_candidates_directly_from_inventory_zip(tmp_path: Path) -> None:
    archive = tmp_path / "inventory.zip"
    columns = (
        "canonical_id,museum_code,source_object_id,accession_number,title,artist_name,"
        "creation_date,artistic_technique_json,image_url,rights_state,work_copyright_status,image_license"
    )
    rows = [
        'cma_1,cma,1,1919.876,The Ford,Claude Monet,1880,"[""oil""]",https://example.org/a.jpg,verified_open_usable,public_domain,CC0-1.0',
        'aic_2,aic,2,,Study,Claude Monet,1880,"[""oil""]",https://example.org/b.jpg,requires_review,public_domain,CC0-1.0',
    ]
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("COLLECTION-INVENTORY.csv", "\n".join([columns, *rows]))

    result = load_library_candidates_for_topic(
        {"selection_criteria": {"artist": "Claude Monet"}}, library_inventory=archive
    )
    work, = result
    assert work["canonical_id"] == "cma_1"
    assert work["source_url"] == "https://www.clevelandart.org/art/1919.876"
    assert work["library_origin"] == "inventory_csv"


def test_a_bce_date_is_no_ce_year():
    """"c. 1479-1425 BCE" once counted as 1425 to 1479, a match for a fifteenth-century topic."""
    for date in ("1350 BCE", "c. 1479\u20131425 BCE", "1523-1028 B.C.", "New Kingdom (about 1550\u20131295 BCE)"):
        assert parse_year_span(date) is None and parse_exact_year(date) is None
        assert not matches_year_range({"creation_date": date}, (1000, 1600))
    assert parse_year_span("c. 1425\u20131479") == (1425, 1479)


def test_parse_exact_year_rejects_approximate_dates_and_ranges():
    assert parse_exact_year("1889") == 1889
    assert parse_exact_year("dated 1889") == 1889
    assert parse_exact_year("June 1889") == 1889

    for approx in (
        "ca. 1889",
        "c. 1889",
        "circa 1889",
        "about 1889",
        "probably 1889",
        "1889?",
        "1888-1890",
        "1880–1890",
        "1889/1890",
        "1880s",
        "late 19th century",
    ):
        assert parse_exact_year(approx) is None, f"Should reject approximate date: {approx}"


def test_strict_artist_match_accepts_variants_and_rejects_followers():
    assert matches_artist_criteria("Claude Monet", "Claude Monet") is True
    assert matches_artist_criteria("Monet, Claude", "Claude Monet") is True
    assert matches_artist_criteria("Paul Cézanne", "Paul Cezanne") is True
    assert matches_artist_criteria("Rembrandt van Rijn", "Rembrandt") is True

    assert matches_artist_criteria("Follower of Claude Monet", "Claude Monet") is False
    assert matches_artist_criteria("After Rembrandt", "Rembrandt") is False
    assert matches_artist_criteria("Workshop of Rembrandt", "Rembrandt") is False
    assert matches_artist_criteria("Unknown Artist", "Claude Monet") is False
    assert matches_artist_criteria("Edgar Degas", "Claude Monet") is False


def test_select_exact_year_rejects_ca_and_requires_min_works():
    topic = {
        "topic_id": "year_1889",
        "title_en": "What Artists Painted in 1889",
        "selection_criteria": {"exact_year": 1889, "min_works": 4, "target_works": 6},
    }
    candidates = [
        _artwork("met_1", artist="Claude Monet", date="1889"),
        _artwork("aic_2", artist="Vincent van Gogh", date="1889"),
        _artwork("cleveland_3", artist="Edgar Degas", date="1889"),
        _artwork("rijks_4", artist="George Hendrik Breitner", date="1889"),
        _artwork("met_approx", artist="Pierre-Auguste Renoir", date="ca. 1889"),
        _artwork("aic_range", artist="Camille Pissarro", date="1888-1890"),
        _artwork("met_wrong", artist="Mary Cassatt", date="1891"),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates)
    assert result.sufficient is True
    selected_ids = {item["canonical_id"] for item in result.selected}
    assert selected_ids == {"met_1", "aic_2", "cleveland_3", "rijks_4"}
    assert result.rejected_counts["exact_year_mismatch"] == 3
    for item in result.selected:
        assert "1889" in item["inclusion_reason_en"]
        assert "1889" in item["inclusion_reason_tr"]
        assert "\u2014" not in item["inclusion_reason_en"]


def test_select_date_range_and_motif_and_rights_and_resolution():
    topic = {
        "topic_id": "motif_reading_1850_1900",
        "title_en": "Women Reading in Late 19th-Century Paint",
        "selection_criteria": {
            "year_range": [1850, 1900],
            "required_keywords": ["reading", "book"],
            "min_works": 4,
            "target_works": 5,
        },
    }
    candidates = [
        _artwork("met_1", title="Woman Reading", artist="Artist A", date="1875"),
        _artwork("aic_2", title="Young Girl with a Book", artist="Artist B", date="1882"),
        _artwork("cma_3", title="Interior Study", artist="Artist C", date="ca. 1888", description="Seated figure reading a small book."),
        _artwork("rijks_4", title="Evening Reader", artist="Artist D", date="1890-1895", tags=["reading"]),
        # Reject: outside year_range
        _artwork("met_old", title="Woman Reading", artist="Artist E", date="1790"),
        # Reject: missing motif keyword
        _artwork("met_unrelated", title="Harbor at Dusk", artist="Artist F", date="1880", description="Boats in calm water."),
        # Reject: not public domain
        _artwork("aic_copyright", title="Woman Reading", artist="Artist G", date="1885", is_public_domain=False, rights_status="RESTRICTED"),
        # Reject: low resolution
        _artwork("met_lowres", title="Woman Reading", artist="Artist H", date="1885", width=400, height=300),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates)
    assert result.sufficient is True
    assert {item["canonical_id"] for item in result.selected} == {"met_1", "aic_2", "cma_3", "rijks_4"}
    # The cover slot holds the strongest primary work (topic named in the title),
    # not the work with the richest description.
    assert result.selected[0]["canonical_id"] == "met_1"
    assert result.selected[0]["curatorial_tier"] == "primary"
    tiers = {item["canonical_id"]: item["curatorial_tier"] for item in result.selected}
    assert tiers == {"met_1": "primary", "rijks_4": "primary", "aic_2": "secondary", "cma_3": "secondary"}
    assert result.rejected_counts["year_range_mismatch"] == 1
    assert result.rejected_counts["motif_keyword_mismatch"] == 1
    assert result.rejected_counts["rights_not_public_domain"] == 1
    assert result.rejected_counts["image_resolution_or_missing"] == 1


def test_no_weak_filler_when_fewer_than_min_works_qualify():
    topic = {
        "topic_id": "artist_vermeer",
        "title_en": "Johannes Vermeer Interiors",
        "selection_criteria": {"artist": "Johannes Vermeer", "min_works": 4, "target_works": 6},
    }
    candidates = [
        _artwork("rijks_1", artist="Johannes Vermeer", date="1660"),
        _artwork("met_2", artist="Johannes Vermeer", date="1662"),
        _artwork("met_other_1", artist="Pieter de Hooch", date="1660"),
        _artwork("met_other_2", artist="Gerard ter Borch", date="1662"),
        _artwork("met_other_3", artist="Gabriel Metsu", date="1663"),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates)
    assert result.sufficient is False
    assert len(result.selected) == 2
    assert all(item["artist_name"] == "Johannes Vermeer" for item in result.selected)
    assert any("No filler added" in note for note in result.notes)


def test_local_cache_reuse_and_replacement_suggestion(tmp_path: Path):
    cache_dir = tmp_path / "img_cache"
    cache_dir.mkdir()
    cached_file = cache_dir / "aic_2.jpg"
    cached_file.write_bytes(b"fake-cached-jpeg-bytes")

    topic = {
        "topic_id": "motif_window",
        "title_en": "Open Windows in Painting",
        "selection_criteria": {"required_keywords": ["window"], "min_works": 2, "target_works": 2},
    }
    candidates = [
        _artwork("met_1", title="Open Window", artist="Artist A", date="1880"),
        _artwork("aic_2", title="By the Window", artist="Artist B", date="1882"),
        _artwork("cma_3", title="Sunlit Window", artist="Artist C", date="1884"),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates, cache_dir=cache_dir, min_works=2, target_works=2)
    assert result.sufficient is True
    cached_item = next(item for item in result.selected if item["canonical_id"] == "aic_2")
    assert cached_item["local_path"] == str(cached_file)

    replacement = suggest_replacement_artwork(
        topic,
        current_ids={"aic_2", "cma_3"},
        candidates=candidates,
        cache_dir=cache_dir,
    )
    assert replacement is not None
    assert replacement["canonical_id"] == "met_1"
    assert replacement["inclusion_reason_en"]
    assert replacement["inclusion_reason_tr"]


def test_preselects_two_to_three_eligible_fallbacks_with_rights_and_source():
    topic = {
        "topic_id": "motif_venice_canals",
        "title_en": "Venice Canals in Paint",
        "selection_criteria": {
            "required_keywords": ["venice"],
            "min_works": 4,
            "target_works": 4,
        },
    }
    candidates = [
        _artwork(f"cma_{i}", title=f"Venice Canal Study {i}", artist=f"Artist {i}", date="1885")
        for i in range(1, 10)
    ]
    # Add an ineligible restricted candidate that must never enter fallbacks
    candidates.append(
        _artwork(
            "aic_restricted",
            title="Venice Dusk",
            artist="Artist Restricted",
            date="1885",
            is_public_domain=False,
            rights_status="RESTRICTED",
        )
    )

    result = select_artworks_for_topic(topic, candidates=candidates, min_works=4, target_works=4, fallback_count=3)
    assert result.sufficient is True
    assert len(result.selected) == 4
    assert len(result.fallbacks) == 3
    selected_ids = {item["canonical_id"] for item in result.selected}
    fallback_ids = {item["canonical_id"] for item in result.fallbacks}
    assert selected_ids.isdisjoint(fallback_ids)
    assert "aic_restricted" not in fallback_ids
    assert all(item["is_public_domain"] is True and item["image_url"].startswith("https://") for item in result.fallbacks)


def test_controlled_http_403_replaces_only_from_preselected_fallbacks_and_keeps_uniqueness(tmp_path: Path, monkeypatch):
    from PIL import Image
    from src import curatorial_selector

    topic = {
        "topic_id": "motif_venice_light",
        "title_en": "Venice Light",
        "selection_criteria": {
            "required_keywords": ["venice"],
            "min_works": 6,
            "target_works": 6,
        },
    }
    # 11 candidates: 6 primary + 3 pre-selected fallbacks + 2 extra outside fallback pool
    candidates = [
        _artwork(
            f"{'aic' if i in (2, 5) else 'cma'}_{100 + i}",
            title=f"Venice Study {i}",
            artist=f"Artist {i}",
            date=str(1870 + i),
            source="aic" if i in (2, 5) else "cleveland",
        )
        for i in range(1, 12)
    ]

    # Pre-check which 3 fallbacks are pre-selected
    planned = select_artworks_for_topic(topic, candidates=candidates, min_works=6, target_works=6, fallback_count=3)
    planned_fallback_ids = {item["canonical_id"] for item in planned.fallbacks}
    assert len(planned_fallback_ids) == 3

    def fake_download(url: str, dest: Path):
        if "aic_102" in url or "aic_105" in url:
            return False, 0, 0, "HTTP 403"
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (900, 1100), (120, 140, 160)).save(dest, format="JPEG", quality=90)
        return True, 900, 1100, None

    monkeypatch.setattr(curatorial_selector, "_download_verified_image", fake_download)

    result = select_artworks_for_topic(
        topic,
        candidates=candidates,
        min_works=6,
        target_works=6,
        cache_dir=tmp_path / "cache",
        download_images=True,
        fallback_count=3,
    )
    assert result.sufficient is True
    assert result.fallbacks_exhausted is False
    assert len(result.selected) == 6
    final_ids = [item["canonical_id"] for item in result.selected]
    assert len(set(final_ids)) == 6
    assert "aic_102" not in final_ids
    assert "aic_105" not in final_ids
    assert len(result.replacements) == 2
    for rep in result.replacements:
        assert rep["reason"] == "HTTP 403"
        assert rep["reason_code"] == "http_403"
        assert rep["replaced_artwork"]["canonical_id"] in {"aic_102", "aic_105"}
        assert rep["selected_artwork"]["canonical_id"] in planned_fallback_ids


def test_exhausted_fallbacks_reports_clear_error_without_exceeding_preselected_pool(tmp_path: Path, monkeypatch):
    from PIL import Image
    from src import curatorial_selector

    topic = {
        "topic_id": "motif_venice_exhausted",
        "title_en": "Venice Canals",
        "selection_criteria": {
            "required_keywords": ["venice"],
            "min_works": 6,
            "target_works": 6,
        },
    }
    # 12 candidates: 6 primary + 3 fallbacks + 3 extras that must NOT be used once fallbacks run out
    candidates = [
        _artwork(f"aic_{200 + i}", title=f"Venice View {i}", artist=f"Artist {i}", date=str(1870 + i), source="aic")
        for i in range(1, 13)
    ]

    failing_ids = {"aic_201", "aic_202", "aic_203", "aic_204"}

    def fake_download(url: str, dest: Path):
        if any(fid in url for fid in failing_ids):
            return False, 0, 0, "HTTP 403"
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (900, 1100), (110, 130, 150)).save(dest, format="JPEG", quality=90)
        return True, 900, 1100, None

    monkeypatch.setattr(curatorial_selector, "_download_verified_image", fake_download)

    result = select_artworks_for_topic(
        topic,
        candidates=candidates,
        min_works=6,
        target_works=6,
        cache_dir=tmp_path / "cache",
        download_images=True,
        fallback_count=3,
    )
    assert result.sufficient is False
    assert result.fallbacks_exhausted is True
    assert len(result.selected) == 5  # 2 primaries + 3 fallbacks, stopped at fallback boundary
    assert any("exhausted" in note.lower() for note in result.notes)


def test_pinned_selection_is_never_silently_replaced_on_download_error(tmp_path: Path, monkeypatch):
    from PIL import Image
    from src import curatorial_selector

    topic = {
        "topic_id": "motif_venice_pinned",
        "title_en": "Venice Pinned",
        "selection_criteria": {
            "required_keywords": ["venice"],
            "min_works": 3,
            "target_works": 3,
        },
    }
    candidates = [
        _artwork(f"cma_{300 + i}", title=f"Venice Pinned {i}", artist=f"Artist {i}", date=str(1870 + i))
        for i in range(1, 7)
    ]

    def fake_download(url: str, dest: Path):
        if "cma_302" in url:
            return False, 0, 0, "HTTP 403"
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (900, 1100), (100, 120, 140)).save(dest, format="JPEG", quality=90)
        return True, 900, 1100, None

    monkeypatch.setattr(curatorial_selector, "_download_verified_image", fake_download)

    result = select_artworks_for_topic(
        topic,
        candidates=candidates,
        min_works=3,
        target_works=3,
        cache_dir=tmp_path / "cache",
        download_images=True,
        pinned_ids=["cma_301", "cma_302", "cma_303"],
    )
    assert result.sufficient is False
    assert result.replacements == ()
    assert [item["canonical_id"] for item in result.selected] == ["cma_301", "cma_303"]
    assert any("cannot be silently replaced" in note for note in result.notes)


# --- RC5: cache availability is a tie-breaker, never ahead of the topical score -----------------


def _ranking_topic(n: int) -> dict:
    return {
        "topic_id": "motif_harbour_ranking",
        "title_en": "Harbours in Painting",
        "selection_criteria": {"required_keywords": ["harbour"], "min_works": n, "target_works": n},
    }


def _ranked_candidates(prefix: str = "met") -> list[dict]:
    # Same tier and evidence; only quality_score differs, so the score order is h1 > h2 > h3 > h4.
    items = []
    for i, quality in enumerate((99.0, 95.0, 90.0, 85.0), start=1):
        item = _artwork(f"{prefix}_h{i}", title=f"Harbour View {i}", artist=f"Painter {i}", date="1880")
        item["quality_score"] = quality
        items.append(item)
    return items


def _write_cached(cache_dir: Path, cid: str) -> None:
    from PIL import Image

    cache_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1300, 1600), (90, 100, 110)).save(cache_dir / f"{cid}.jpg", format="JPEG", quality=90)


def test_prefer_cached_never_ranks_a_cached_weaker_work_above_an_uncached_stronger_one(tmp_path: Path, monkeypatch):
    from PIL import Image
    from src import curatorial_selector

    cache_dir = tmp_path / "cache"
    for cid in ("met_h3", "met_h4"):
        _write_cached(cache_dir, cid)
    downloaded: list[str] = []

    def fake_download(url: str, dest: Path):
        downloaded.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1300, 1600), (120, 140, 160)).save(dest, format="JPEG", quality=90)
        return True, 1300, 1600, None

    monkeypatch.setattr(curatorial_selector, "_download_verified_image", fake_download)
    result = select_artworks_for_topic(
        _ranking_topic(2),
        candidates=_ranked_candidates(),
        min_works=2,
        target_works=2,
        cache_dir=cache_dir,
        cache_dirs=(cache_dir,),
        download_images=True,
        validate_local_images=True,
        prefer_cached=True,
        fallback_count=2,
    )
    assert result.sufficient is True
    assert sorted(item["canonical_id"] for item in result.selected) == ["met_h1", "met_h2"]
    assert len(downloaded) == 2


def test_prefer_cached_uses_cache_only_to_break_exact_score_ties(tmp_path: Path, monkeypatch):
    from src import curatorial_selector

    cache_dir = tmp_path / "cache"
    candidates = _ranked_candidates()
    for item in candidates:
        item["quality_score"] = 90.0  # identical scores: the cached work must win the tie
    _write_cached(cache_dir, "met_h4")
    monkeypatch.setattr(
        curatorial_selector, "_download_verified_image", lambda url, dest: (False, 0, 0, "offline test")
    )
    result = select_artworks_for_topic(
        _ranking_topic(1),
        candidates=candidates,
        min_works=1,
        target_works=1,
        cache_dir=cache_dir,
        cache_dirs=(cache_dir,),
        download_images=True,
        validate_local_images=True,
        prefer_cached=True,
        fallback_count=0,
    )
    assert [item["canonical_id"] for item in result.selected] == ["met_h4"]
    assert result.failed_candidates == ()


def test_failed_download_falls_to_the_next_ranked_candidate_not_a_cached_weaker_one(tmp_path: Path, monkeypatch):
    from PIL import Image
    from src import curatorial_selector

    cache_dir = tmp_path / "cache"
    _write_cached(cache_dir, "met_h4")

    def fake_download(url: str, dest: Path):
        if "met_h1" in url:
            return False, 0, 0, "HTTP 403"
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1300, 1600), (120, 140, 160)).save(dest, format="JPEG", quality=90)
        return True, 1300, 1600, None

    monkeypatch.setattr(curatorial_selector, "_download_verified_image", fake_download)
    result = select_artworks_for_topic(
        _ranking_topic(2),
        candidates=_ranked_candidates(),
        min_works=2,
        target_works=2,
        cache_dir=cache_dir,
        cache_dirs=(cache_dir,),
        download_images=True,
        validate_local_images=True,
        prefer_cached=True,
        fallback_count=2,
    )
    assert result.sufficient is True
    assert sorted(item["canonical_id"] for item in result.selected) == ["met_h2", "met_h3"]
    assert [rep["selected_artwork"]["canonical_id"] for rep in result.replacements] == ["met_h3"]
    assert [f["canonical_id"] for f in result.failed_candidates] == ["met_h1"]


def test_offline_selection_skips_uncached_works_and_keeps_score_order(tmp_path: Path):
    cache_dir = tmp_path / "cache"
    for cid in ("met_h2", "met_h4"):
        _write_cached(cache_dir, cid)
    result = select_artworks_for_topic(
        _ranking_topic(2),
        candidates=_ranked_candidates(),
        min_works=2,
        target_works=2,
        cache_dir=cache_dir,
        cache_dirs=(cache_dir,),
        download_images=False,
        validate_local_images=True,
        prefer_cached=True,
        fallback_count=1,
    )
    assert result.sufficient is True
    assert sorted(item["canonical_id"] for item in result.selected) == ["met_h2", "met_h4"]
    assert result.failed_candidates == ()


# --- Follow-up 2026-12-09: undated works never reach a package -----------------------------------
def test_undated_works_are_excluded_from_selection():
    """Pearls and Narcissus stock packages were blocked by preflight (missing_credit_metadata:year)
    because the selector accepted NGA drawings with an empty creation_date."""
    topic = {
        "topic_id": "artist_vermeer_dates",
        "title_en": "Johannes Vermeer Interiors",
        "selection_criteria": {"artist": "Johannes Vermeer", "min_works": 2, "target_works": 3},
    }
    candidates = [
        _artwork("rijks_1", artist="Johannes Vermeer", date="1660"),
        _artwork("nga_undated", artist="Johannes Vermeer", date=""),
        _artwork("nga_blank", artist="Johannes Vermeer", date="   "),
        _artwork("met_2", artist="Johannes Vermeer", date="c. 1662"),
    ]
    result = select_artworks_for_topic(topic, candidates=candidates)
    ids = [item["canonical_id"] for item in result.selected]
    assert ids and "nga_undated" not in ids and "nga_blank" not in ids
    assert set(ids) == {"rijks_1", "met_2"}
    assert result.rejected_counts.get("missing_credit_date") == 2


def test_an_undated_pinned_work_fails_the_pinned_selection_instead_of_shipping():
    topic = {
        "topic_id": "artist_vermeer_pinned_dates",
        "title_en": "Johannes Vermeer Interiors",
        "selection_criteria": {"artist": "Johannes Vermeer", "min_works": 2, "target_works": 2},
    }
    candidates = [
        _artwork("rijks_1", artist="Johannes Vermeer", date="1660"),
        _artwork("nga_undated", artist="Johannes Vermeer", date=""),
        _artwork("met_2", artist="Johannes Vermeer", date="1662"),
    ]
    result = select_artworks_for_topic(topic, candidates=candidates, pinned_ids=["rijks_1", "nga_undated"])
    assert result.sufficient is False
    assert "nga_undated" not in [item["canonical_id"] for item in result.selected]


def test_placeholder_dates_count_as_undated_but_period_names_do_not():
    from src.curatorial_selector import has_credit_date

    for placeholder in ("?-?", "n.d.", "N.D.", "unknown date", "not dated", "date unknown", "undated",
                        "http://example.org/x"):
        assert not has_credit_date({"creation_date": placeholder}), placeholder
    for real in ("1660", "c. 1662", "17th century", "[江戸後期]", "renaissance"):
        assert has_credit_date({"creation_date": real}), real
