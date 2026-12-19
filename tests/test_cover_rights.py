"""The cover and the holding institution are checked like every other work (audit O4 and O11, 2026-12-19)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import scripts.studio as studio_cli
from scripts.check_wikidata_licences import queue_hits
from src import library_promotion
from src.carousel_studio_server import StudioError
from src.feed_queue_rights import revalidate_source_rights
from src.history_tracker import ProtectedArtworkIds
from tests.test_feed_queue_sync import approve  # noqa: F401 - fixture


def _cover(cid="aic_77", **fields):
    return {"id": cid, "title": "Cover work", "artist": "Known artist", "license": "CC0-1.0", "museum": "Museum",
            "is_public_domain": True, "rights_status": "CONFIRMED_PUBLIC_DOMAIN", "local_path": "/private/x.jpg",
            **fields}


def _queued(approve):  # noqa: F811
    package = approve.local._load()["packages"][0]
    return package, approve.local._content(package)


def test_queue_names_the_cover_and_the_publisher_checks_its_rights(approve):  # noqa: F811
    approve("pkg-1", 1, cover_artwork=_cover())
    package, content = _queued(approve)
    assert content.cover_artwork["id"] == "aic_77" and "local_path" not in content.cover_artwork
    assert "aic_77" not in content.publication_ids and content.is_composite_cover

    def adapter(denied=None):
        def fetch(*, verification_id, **_):
            cid = f"aic_{verification_id}"
            return [SimpleNamespace(canonical_id=cid, is_public_domain=cid != denied,
                                    rights_status="CONFIRMED_PUBLIC_DOMAIN")]
        return SimpleNamespace(source_id="aic", fetch_candidates=fetch)

    assert revalidate_source_rights(content, adapters=[adapter()])
    assert not revalidate_source_rights(content, adapters=[adapter(denied="aic_77")])


def test_packages_queued_before_the_cover_was_named_still_pass(approve):  # noqa: F811
    approve("pkg-1", 1)
    _, content = _queued(approve)
    assert content.cover_artwork is None and revalidate_source_rights(content, adapters=[])


def test_manual_approval_refuses_a_blocked_cover(approve):  # noqa: F811
    approve.protected = lambda: ProtectedArtworkIds(["aic_77"], ["met"])
    for cid in ("aic_77", "met_5"):
        with pytest.raises(StudioError, match=f"publisher blocks these works.*{cid}"):
            approve("pkg-1", 1, cover_artwork=_cover(cid))


@pytest.mark.parametrize("where", ["cover", "inner"])
def test_manual_approval_refuses_a_non_commercial_institution(approve, where):  # noqa: F811
    """pkg-777e7805: a Mauritshuis work that Wikidata lists as public domain."""
    work = _cover("wikidata_Q17319788", museum="Mauritshuis")
    inner = [_cover(f"aic_{n}") for n in range(4)]
    fields = {"cover_artwork": work} if where == "cover" else {"artworks": [work, *inner]}
    with pytest.raises(StudioError, match="non-commercial use only: wikidata_Q17319788"):
        approve("pkg-1", 1, **fields)
    assert not approve.local.manifest.exists()


def test_studio_never_offers_and_the_library_never_promotes_such_a_work():
    rows = [{"canonical_id": "wikidata_Q1", "museum_code": "wikidata", "museum_name": name}
            for name in ("Mauritshuis", "Victoria & Albert Museum", "National Museum in Warsaw")]
    assert [r["museum_name"] for r in studio_cli._publishable(rows)] == ["National Museum in Warsaw"]
    probe = {"ok": True, "width": 3000, "height": 3600}
    reasons = [library_promotion.judge({**r, "curator_score": 99, "image_license": "PDM-1.0",
                                        "rights_state": "verified_open_usable"}, probe, phase="museum").reasons
               for r in rows]
    assert reasons == [("source_excluded",), ("source_excluded",), ()]


def test_licence_scan_lists_a_package_by_its_cover(tmp_path):
    import json

    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps({"packages": [{"id": "q-1", "state": "READY", "content": {
        "artworks": [], "publication_metadata": {"cover_artwork": _cover("wikidata_Q2")}}}]}))
    result = {"canonical_id": "wikidata_Q2", "verdict": "no", "licence": "unknown", "notes": []}
    assert [h["canonical_id"] for h in queue_hits(queue, [result])] == ["wikidata_Q2"]


def test_manual_upload_never_sends_a_package_with_a_blocked_cover():
    from scripts.sync_studio_queue_to_r2 import blocked_works

    package = {"content": {"artworks": [_cover("aic_1")], "publication_metadata": {"cover_artwork": _cover("met_5")}}}
    assert blocked_works(package, ProtectedArtworkIds([], ["met"])) == ["met_5"]
    assert blocked_works({"content": {"artworks": [_cover("aic_1")]}}, ProtectedArtworkIds([], ["met"])) == []
