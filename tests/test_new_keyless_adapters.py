"""Unit tests for the new keyless Mia, V&A, and Wellcome museum adapters."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.models import require_canonical_artwork_id
from src.museums import AdapterHTTPError, MiaAdapter, VAMAdapter, WellcomeAdapter


def _mock_response(status_code: int = 200, payload: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload or {}
    return resp


def test_mia_adapter_filters_public_domain_and_valid_images(monkeypatch):
    payload = {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "id": 5747,
                        "title": "Pastoral Landscape",
                        "artist": "Claude Lorrain",
                        "dated": "1638",
                        "medium": "Oil on canvas",
                        "classification": "Paintings",
                        "department": "European Art",
                        "country": "Italy",
                        "image": "valid",
                        "image_width": 5938,
                        "image_height": 4462,
                        "rights_type": "Public Domain",
                        "restricted": None,
                    }
                },
                {
                    "_source": {
                        "id": 9999,
                        "title": "Restricted Painting",
                        "image": "valid",
                        "rights_type": "In Copyright",
                        "restricted": 1,
                    }
                },
            ]
        }
    }
    monkeypatch.setattr("src.museums.mia.requests.get", lambda *a, **kw: _mock_response(200, payload))

    results = MiaAdapter().fetch_candidates(limit=5, query="landscape")
    assert len(results) == 1
    art = results[0]
    assert art.canonical_id == "mia_5747"
    assert require_canonical_artwork_id(art.canonical_id) == "mia_5747"
    assert art.image_url == "https://1.api.artsmia.org/full/5747.jpg"
    assert art.rights_status == "CONFIRMED_PUBLIC_DOMAIN"


def test_vam_adapter_enforces_pre_1926_cutoff_and_builds_iiif(monkeypatch):
    payload = {
        "records": [
            {
                "systemNumber": "O133993",
                "_primaryTitle": "Landscape with Stream",
                "_primaryMaker": {"name": "Jan van Goyen"},
                "_primaryDate": "1628",
                "_primaryPlace": "Netherlands",
                "objectType": "Oil painting",
                "_images": {"_iiif_image_base_url": "https://framemark.vam.ac.uk/collections/2017TEST/"},
            },
            {
                "systemNumber": "O1070459",
                "_primaryTitle": "Dorset Landscape",
                "_primaryMaker": {"name": "Percy Hague Jowett"},
                "_primaryDate": "c.1930",
                "objectType": "Landscape",
                "_images": {"_iiif_image_base_url": "https://framemark.vam.ac.uk/collections/2017LATE/"},
            },
        ]
    }
    monkeypatch.setattr("src.museums.vam.VAM_ENABLED", True)
    monkeypatch.setattr("src.museums.vam.requests.get", lambda *a, **kw: _mock_response(200, payload))

    results = VAMAdapter().fetch_candidates(limit=5, query="landscape")
    assert len(results) == 1
    art = results[0]
    assert art.canonical_id == "vam_O133993"
    assert require_canonical_artwork_id(art.canonical_id) == "vam_O133993"
    assert art.image_url == "https://framemark.vam.ac.uk/collections/2017TEST/full/!1600,1600/0/default.jpg"


def test_wellcome_adapter_requires_pdm_or_cc0_and_upgrades_iiif(monkeypatch):
    payload = {
        "results": [
            {
                "id": "kgjzhuqz",
                "title": "Botanical classification",
                "contributors": [{"agent": {"label": "Bernard Picart"}}],
                "createdDate": {"label": "1720"},
                "thumbnail": {
                    "url": "https://iiif.wellcomecollection.org/thumbs/b11846173_0001.jp2/full/!200,200/0/default.jpg",
                    "license": {"id": "pdm"},
                },
                "subjects": [{"label": "Botany"}],
            },
            {
                "id": "restricted1",
                "title": "CC-BY-NC Work",
                "thumbnail": {
                    "url": "https://iiif.wellcomecollection.org/thumbs/x.jp2/full/!200,200/0/default.jpg",
                    "license": {"id": "cc-by-nc"},
                },
            },
        ]
    }
    monkeypatch.setattr("src.museums.wellcome.requests.get", lambda *a, **kw: _mock_response(200, payload))

    results = WellcomeAdapter().fetch_candidates(limit=5, query="botanical")
    assert len(results) == 1
    art = results[0]
    assert art.canonical_id == "wellcome_kgjzhuqz"
    assert require_canonical_artwork_id(art.canonical_id) == "wellcome_kgjzhuqz"
    assert art.image_url == "https://iiif.wellcomecollection.org/image/b11846173_0001.jp2/full/!1600,1600/0/default.jpg"


@pytest.mark.parametrize("adapter_cls,module_path", [
    (MiaAdapter, "src.museums.mia.requests.get"),
    (VAMAdapter, "src.museums.vam.requests.get"),
    (WellcomeAdapter, "src.museums.wellcome.requests.get"),
])
def test_new_adapters_raise_on_429(monkeypatch, adapter_cls, module_path):
    monkeypatch.setattr("src.museums.vam.VAM_ENABLED", True)
    monkeypatch.setattr(module_path, lambda *a, **kw: _mock_response(429))
    with pytest.raises(AdapterHTTPError) as exc_info:
        adapter_cls().fetch_candidates(limit=2, query="landscape")
    assert exc_info.value.status_code == 429


def test_vam_adapter_disabled_by_default_for_non_commercial_licence(monkeypatch):
    def _fail(*a, **kw):
        raise AssertionError("disabled V&A adapter must not make network requests")

    monkeypatch.setattr("src.museums.vam.requests.get", _fail)
    adapter = VAMAdapter()
    assert adapter.unavailable_reason() == "non_commercial_license"
    assert adapter.fetch_candidates(limit=5, query="landscape") == []
