"""Tests for topic-first artwork selection, strict date/artist/motif/rights gates, and replacement."""

from __future__ import annotations

from pathlib import Path

from src.curatorial_selector import (
    matches_artist_criteria,
    parse_exact_year,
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
    assert result.selected[0]["canonical_id"] == "cma_3"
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
