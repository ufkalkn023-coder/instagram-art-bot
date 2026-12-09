"""Caption fact check wiring: publish gate, queue writer guard and Studio review payload."""

from __future__ import annotations

import pytest

from src.carousel_studio_server import CarouselStudioService, StudioError
from src.publish_gate import evaluate_publish_gate
from tests.test_carousel_studio_server import _make_stub_generator

WORK = {
    "id": "aic_1",
    "title": "Nocturne: Blue and Gold - Southampton Water",
    "artist": "James McNeill Whistler",
    "date": "1872",
    "medium": "Oil on canvas",
    "museum": "Art Institute of Chicago",
}
CREDIT = "1. James McNeill Whistler, Nocturne: Blue and Gold - Southampton Water, 1872, Oil on canvas, Art Institute of Chicago"


def _ready_manifest(caption: str, caption_tr: str = "") -> dict:
    return {
        "preflight": {"passed": True},
        "editorial_quality": {"passed": True},
        "selection_audit": {"model": {"requested": True, "used": True}, "research": {"sufficient": True}},
        "cover_design": {"cover_id": "c1"},
        "artworks": [WORK],
        "caption": caption,
        "caption_tr": caption_tr,
    }


def test_fact_error_blocks_an_otherwise_ready_package_as_editorial_blocked():
    clean = _ready_manifest(f"Whistler dissolves the shore in his 1872 Nocturne.\n\n{CREDIT}")
    assert evaluate_publish_gate(clean)["passed"] is True

    wrong = _ready_manifest(f"Whistler dissolves the shore in his 1885 Nocturne.\n\n{CREDIT}")
    gate = evaluate_publish_gate(wrong)
    assert gate["passed"] is False
    assert gate["blocking_statuses"] == ["editorial_blocked"]
    assert gate["editorial_status"] == "editorial_blocked"
    assert [f["code"] for f in gate["caption_fact_check"]["errors"]] == ["date_mismatch"]


def test_turkish_control_caption_errors_block_too():
    manifest = _ready_manifest(
        f"Whistler dissolves the shore in his 1872 Nocturne.\n\n{CREDIT}",
        "Whistler 1872 tarihli Nocturne'de kıyıyı eritiyor. Birincil özne: 'nocturne' in eser adı.",
    )
    gate = evaluate_publish_gate(manifest)
    assert gate["passed"] is False
    assert "editorial_blocked" in gate["blocking_statuses"]


def test_unverified_claims_never_block():
    manifest = _ready_manifest(f"Whistler later sued Ruskin over this Nocturne.\n\n{CREDIT}")
    gate = evaluate_publish_gate(manifest)
    assert gate["passed"] is True
    assert gate["caption_fact_check"]["unverified"]


def test_editorial_blocked_is_listed_once_when_the_editorial_gate_also_failed():
    manifest = _ready_manifest(f"Whistler dissolves the shore in his 1885 Nocturne.\n\n{CREDIT}")
    manifest["editorial_quality"] = {"passed": False}
    assert evaluate_publish_gate(manifest)["blocking_statuses"] == ["editorial_blocked"]


def test_queue_writer_refuses_a_caption_with_fact_errors_even_if_the_gate_says_passed(tmp_path):
    from scripts.studio import build_studio_on_approve

    on_approve = build_studio_on_approve(tmp_path / "queue")
    manifest = _ready_manifest(f"Whistler dissolves the shore in his 1885 Nocturne.\n\n{CREDIT}")
    manifest.update({"id": "pkg-x", "slides": [], "publish_gate": {"passed": True}})
    with pytest.raises(StudioError) as refused:
        on_approve(manifest, tmp_path)
    assert refused.value.status == 422
    assert "caption fact check" in str(refused.value)
    assert not (tmp_path / "queue").exists() or not any((tmp_path / "queue").iterdir())


def test_studio_approval_reports_fact_errors_and_never_queues(tmp_path):
    generator, _ = _make_stub_generator(tmp_path / "src")
    queued: list[str] = []
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=generator,
        on_approve=lambda manifest, _dir: queued.append(manifest["id"]),
    )
    draft = service.generate_drafts()[0]
    leaked_tr = (draft.get("caption_tr") or "Kontrol metni.") + "\n\nBirincil özne: 'light' in eser adı."
    edited = service.regenerate_package(
        draft["id"],
        {"mode": "edit_copy", "revision": draft["revision"], "caption": draft["caption"], "caption_tr": leaked_tr},
    )
    assert edited["caption_fact_check"]["errors"], "review payload carries the fact check"
    with pytest.raises(StudioError) as blocked:
        service.approve_package(draft["id"])
    assert blocked.value.status == 422
    assert "editorial_blocked" in blocked.value.payload["publish_gate"]["blocking_statuses"]
    assert any(v.startswith("caption_fact:leak") for v in blocked.value.payload["violations"])
    assert queued == []
