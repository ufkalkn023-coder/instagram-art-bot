"""Legacy story publications from origin/main stay readable; new story records stay forbidden.

Production durable state holds Feed publications written by the retired story
delivery path (``story_delivery`` v1/v3), including a one-source carousel. The
fixtures copy only their structure; every value is synthetic.
"""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src import history_tracker, publication_state
from src.models import PublicationReceipt, PublicationRecord
from tests.test_publication_state import safety_candidate, store_for

SHAPES = json.loads(
    (Path(__file__).parent / "fixtures/legacy_story_publications.json").read_text()
)
SHAPE_NAMES = sorted(name for name in SHAPES if not name.startswith("_"))
POSTED_AT = "2026-10-20T12:00:00Z"


def publication(name: str, index: int = 1) -> dict:
    shape = copy.deepcopy(SHAPES[name])
    return {
        "id": f"legacy-story-{index}",
        "type": shape["type"],
        "media_id": f"media-{index}",
        "artwork_ids": shape["artwork_ids"],
        "posted_at": POSTED_AT,
        "content_type": "editorial_story",
        "permalink": f"https://www.instagram.com/p/legacy{index}/",
        "story_delivery": shape["story_delivery"],
    }


def receipt_for(pub: dict) -> dict:
    return {
        "publication_id": pub["id"], "instagram_media_id": pub["media_id"],
        "publication_type": pub["type"], "historical_state": None,
        "current_durable_lifecycle_state": None, "record_origin": "NEW",
        "identity_completeness": "COMPLETE", "occurred_at": pub["posted_at"],
        "permalink": pub["permalink"], "workflow_run_id": None,
        "artwork_positions": [
            {"position": n, "canonical_artwork_id": artwork_id,
             "instagram_child_media_id": None, "caption_label": None}
            for n, artwork_id in enumerate(pub["artwork_ids"], start=1)
        ],
        "evidence_ref": f"new-publication:{pub['id']}",
        "story_delivery": copy.deepcopy(pub["story_delivery"]),
    }


def state_with(publications: list[dict]) -> dict:
    """A sealed safety state whose projection holds the given finalized publications."""
    state = copy.deepcopy(safety_candidate())
    state.pop("payload_sha256", None)
    protection = state["published_artwork_protection"]
    protection.pop("payload_sha256", None)
    rows = []
    for pub in publications:
        for artwork_id in pub["artwork_ids"]:
            protection["entries"][artwork_id] = {
                "canonical_artwork_id": artwork_id, "classification": "PROVEN",
                "provenance_refs": [f"new-publication:{pub['id']}"],
                "first_known_publication_reference": {
                    "publication_id": pub["id"], "instagram_media_id": pub["media_id"]},
                "historical_reuse_publication_ids": [], "origin": "NEW",
            }
            rows.append({
                "id": artwork_id, "publication_id": pub["id"], "status": "PUBLISHED",
                "media_id": pub["media_id"], "posted_at": pub["posted_at"],
                "container_id": f"container-{pub['id']}",
                "publication_metadata": {"story_delivery": copy.deepcopy(pub["story_delivery"])},
            })
    protection["entry_count"] = len(protection["entries"])
    state["published_artwork_protection"] = publication_state.seal(protection)
    state["active_publication_state"]["posted_artworks"] = rows
    state["operational_projection"]["publications"] = copy.deepcopy(publications)
    state["operational_projection"]["grid_publication_count"] = len(publications)
    return publication_state.seal(state)


def ledger_with(receipts: list[dict]) -> dict:
    return publication_state.seal({
        "schema_version": 2, "generation": 1, "source_artifact": "test",
        "source_sha256": "a" * 64, "record_count": len(receipts), "records": receipts,
    })


# --- Reading legacy shapes -------------------------------------------------


@pytest.mark.parametrize("name", SHAPE_NAMES)
def test_legacy_story_publication_shapes_validate(name):
    PublicationRecord.model_validate(publication(name))


@pytest.mark.parametrize("name", SHAPE_NAMES)
def test_legacy_story_receipt_shapes_validate(name):
    PublicationReceipt.model_validate(receipt_for(publication(name)))


def test_one_source_story_carousel_passes_production_history_validation():
    pubs = [publication(name, n) for n, name in enumerate(SHAPE_NAMES, start=1)]
    history = {"posted_artworks": [], "publications": pubs, "grid_publication_count": len(pubs)}
    history_tracker.validate_carousel_history_for_production(history)


def test_store_loads_state_and_receipts_with_legacy_story_publications():
    pubs = [publication(name, n) for n, name in enumerate(SHAPE_NAMES, start=1)]
    store, _ = store_for(state_with(pubs), ledger_with([receipt_for(p) for p in pubs]))
    state, _ = store.load_safety()
    receipts, _ = store.load_receipts()
    publication_state.validate_live_receipt_coverage(state, receipts)


def test_receipt_coverage_still_detects_story_mismatch():
    pub = publication("v1_single_source_carousel")
    receipt = receipt_for(pub)
    receipt["story_delivery"]["reviewed_revision"] = 2
    store, _ = store_for(state_with([pub]), ledger_with([receipt]))
    state, _ = store.load_safety()
    receipts, _ = store.load_receipts()
    with pytest.raises(publication_state.StateValidationError, match="Story receipt differs"):
        publication_state.validate_live_receipt_coverage(state, receipts)


# --- Strictness that must not loosen ----------------------------------------


def test_one_artwork_carousel_without_story_is_still_rejected():
    pub = publication("v1_single_source_carousel")
    del pub["story_delivery"]
    with pytest.raises(ValidationError, match="at least two artworks"):
        PublicationRecord.model_validate(pub)
    receipt = receipt_for(publication("v1_single_source_carousel"))
    del receipt["story_delivery"]
    with pytest.raises(ValidationError, match="multiple positions"):
        PublicationReceipt.model_validate(receipt)


@pytest.mark.parametrize("mutate, reason", [
    (lambda s: s.update(schema_version="artfolio-story-delivery-v9"), "unknown schema"),
    (lambda s: s.update(source_ids=["aic_1"]), "source mismatch"),
    (lambda s: s.update(pages=[]), "no pages"),
    (lambda s: s.update(unexpected="x"), "extra field"),
])
def test_malformed_story_cannot_bypass_carousel_count(mutate, reason):
    pub = publication("v1_single_source_carousel")
    mutate(pub["story_delivery"])
    with pytest.raises(ValidationError):
        PublicationRecord.model_validate(pub)
    receipt = receipt_for(publication("v1_single_source_carousel"))
    mutate(receipt["story_delivery"])
    with pytest.raises(ValidationError):
        PublicationReceipt.model_validate(receipt)


def test_story_format_must_match_publication_type():
    pub = publication("v3_single_page_single")
    pub["type"] = "carousel"
    with pytest.raises(ValidationError):
        PublicationRecord.model_validate(pub)


# --- Writing new story records stays forbidden -------------------------------


def test_new_story_publication_cannot_be_written():
    legacy = publication("v3_thematic_carousel", 1)
    store, _ = store_for(state_with([legacy]), ledger_with([receipt_for(legacy)]))
    current, etag = store.load_safety()
    candidate_pubs = [legacy, publication("v1_single_source_carousel", 2)]
    payload = state_with(candidate_pubs)
    payload = {k: v for k, v in payload.items() if k != "payload_sha256"}
    payload["generation"] = current.generation + 1
    with pytest.raises(publication_state.StateValidationError, match="story"):
        store.update_safety(publication_state.seal(payload), etag)


def test_new_story_reservation_cannot_be_written():
    store, _ = store_for(safety_candidate())
    current, etag = store.load_safety()
    payload = current.model_dump(mode="json")
    payload.pop("payload_sha256", None)
    payload["generation"] = current.generation + 1
    payload["active_publication_state"]["posted_artworks"] = [{
        "id": "aic_9100001", "publication_id": "new-story-1", "status": "PENDING",
        "reserved_at": "2026-12-09T10:00:00Z",
        "publication_metadata": {
            "story_delivery": SHAPES["v1_single_source_carousel"]["story_delivery"]},
    }]
    with pytest.raises(publication_state.StateValidationError, match="story"):
        store.update_safety(publication_state.seal(payload), etag)


def test_new_story_receipt_cannot_be_appended_but_existing_one_replays():
    legacy = publication("v1_single_source_carousel", 1)
    existing = receipt_for(legacy)
    store, client = store_for(state_with([legacy]), ledger_with([existing]))
    store.append_receipt(existing)
    assert client.puts == 0
    fresh = receipt_for(publication("v3_thematic_carousel", 2))
    with pytest.raises(publication_state.StateValidationError, match="story"):
        store.append_receipt(fresh)
