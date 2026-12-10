"""Unit tests for the keyless SMK (Statens Museum for Kunst) museum adapter."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.models import require_canonical_artwork_id
from src.museums import AdapterHTTPError, SMKAdapter


def _mock_response(status_code: int = 200, payload: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload or {}
    return resp


def test_smk_adapter_normalizes_public_domain_iiif_and_skips_restricted(monkeypatch):
    payload = {
        "found": 2,
        "items": [
            {
                "object_number": "KMSsp404",
                "public_domain": True,
                "titles": [
                    {"title": "Portræt af Rembrandt", "language": "dansk"},
                    {"title": "Portrait of Rembrandt", "language": "engelsk"},
                ],
                "artist": ["Rembrandt School"],
                "production": [{"creator_nationality": "Dutch"}],
                "production_date": [{"period": "1632"}],
                "techniques": ["Oil on canvas"],
                "image_iiif_id": "https://iip.smk.dk/iiif/jp2/1v53k2400_kmssp404.tif.jp2",
                "image_thumbnail": "https://iip-thumb.smk.dk/thumb.jpg",
                "image_width": 4606,
                "image_height": 5581,
                "frontend_url": "https://open.smk.dk/artwork/image/KMSsp404",
                "rights": "https://creativecommons.org/publicdomain/mark/1.0/",
            },
            {
                "object_number": "KMS9999",
                "public_domain": False,
                "titles": [{"title": "Copyrighted Work", "language": "engelsk"}],
                "image_thumbnail": "https://iip-thumb.smk.dk/restricted.jpg",
            },
        ],
    }
    monkeypatch.setattr("src.museums.smk.requests.get", lambda *a, **kw: _mock_response(200, payload))

    adapter = SMKAdapter()
    results = adapter.fetch_candidates(limit=5, query="rembrandt")

    assert len(results) == 1
    art = results[0]
    assert art.source == "smk"
    assert art.canonical_id == "smk_KMSsp404"
    assert require_canonical_artwork_id(art.canonical_id) == "smk_KMSsp404"
    assert art.title == "Portrait of Rembrandt"
    assert art.artist_name == "Rembrandt School"
    assert art.creation_date == "1632"
    assert art.medium == "Oil on canvas"
    assert art.is_public_domain is True
    assert art.rights_status == "CONFIRMED_PUBLIC_DOMAIN"
    assert art.image_url == "https://iip.smk.dk/iiif/jp2/1v53k2400_kmssp404.tif.jp2/full/!2048,2048/0/default.jpg"
    assert art.image_width == 4606
    assert art.image_height == 5581


def test_smk_adapter_raises_on_rate_limit(monkeypatch):
    monkeypatch.setattr("src.museums.smk.requests.get", lambda *a, **kw: _mock_response(429))

    adapter = SMKAdapter()
    with pytest.raises(AdapterHTTPError) as exc_info:
        adapter.fetch_candidates(limit=5, query="landscape")
    assert exc_info.value.status_code == 429
    assert exc_info.value.source_id == "smk"
