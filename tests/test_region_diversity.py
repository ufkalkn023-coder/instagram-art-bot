import pytest

from src import history_tracker
from src.models import NormalizedArtwork
from src.museums import aic
from src.region import infer_region


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"culture": "Japanese"}, "east_asia"),
        ({"geography": "China"}, "east_asia"),
        ({"artist_nationality": "French"}, "europe"),
        ({"artist_nationality": "Italian"}, "europe"),
        ({"geography": "Netherlands"}, "europe"),
        ({"style_or_period": "Edo period"}, "east_asia"),
        ({"culture": "Asian Art"}, "unknown"),
        ({}, "unknown"),
    ],
)
def test_region_inference_is_conservative_and_deterministic(metadata, expected):
    assert infer_region(**metadata) == expected
    assert infer_region(**metadata) == expected


def test_explicit_culture_has_priority_over_place_and_nationality():
    assert infer_region(culture="Japanese", geography="France", artist_nationality="French") == "east_asia"
    assert infer_region(artist_nationality="Romanian") == "europe"


def test_model_normalizes_invalid_or_missing_region_values_to_unknown():
    artwork = NormalizedArtwork(source="test", source_id="1", museum_name="Test", region="unclassified")
    assert artwork.region == "unknown"


def test_legacy_history_without_region_is_valid_and_new_reservation_stores_region(monkeypatch):
    history = {"posted_artworks": [{"id": "met_old", "status": "PUBLISHED"}]}
    uploads = []
    monkeypatch.setattr(history_tracker, "load_history_with_etag", lambda: (history, "etag"))
    monkeypatch.setattr(history_tracker, "_upload_history", lambda value, etag: uploads.append((value, etag)))

    assert history_tracker.get_recent_history() == history["posted_artworks"]
    history_tracker.reserve_artwork({"id": "aic_new", "title": "A", "artist": "B", "region": "europe"})
    assert uploads[-1][0]["posted_artworks"][-1]["region"] == "europe"


def test_aic_adapter_preserves_structured_geography_and_style(monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {"data": [{
                "id": 1, "title": "Untitled", "artist_title": "Unknown Artist",
                "artist_display": "Japanese, active 1800", "medium_display": "Ink on paper",
                "classification_title": "Painting", "place_of_origin": "Japan",
                "department_title": "Arts of Asia", "style_titles": ["Edo period"],
                "image_id": "image", "is_public_domain": True,
            }]}

    monkeypatch.setattr(aic.requests, "get", lambda *args, **kwargs: Response())
    artwork = aic.AICAdapter().fetch_candidates(limit=1)[0]
    assert artwork.geographic_origin == "Japan"
    assert artwork.artist_nationality == "Japanese, active 1800"
    assert artwork.style_or_period == "Edo period"
    assert artwork.region == "east_asia"


def test_wikidata_country_names_map_to_regions() -> None:
    from src.region import infer_region

    # Wikidata gives a painter's citizenship as state names, not adjectives.
    assert infer_region(geography="United Kingdom of Great Britain and Ireland") == "europe"
    assert infer_region(geography="Kingdom of Great Britain") == "europe"
    assert infer_region(geography="Ming dynasty") == "east_asia"
    assert infer_region(geography="Joseon") == "east_asia"
