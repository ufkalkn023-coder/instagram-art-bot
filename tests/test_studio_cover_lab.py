"""Regression tests for the Carousel Studio <-> Cover Lab integration."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from src.carousel_copy import CarouselCopyBundle
from src.carousel_studio_server import CarouselStudioService, StudioError
from tests._helpers import MODEL_COPY_AUDIT
from src.studio.cover_lab_adapter import (
    COVER_ENGINE_COVER_LAB,
    COVER_ENGINE_LEGACY,
    StudioCoverDesigner,
    studio_artwork_to_record,
)

COVER_LAB_COLOR = (12, 200, 40)


def _image(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 750), color).save(path, format="JPEG", quality=92)
    return path


def _artworks(root: Path, count: int = 5) -> list[dict[str, Any]]:
    colors = [(164, 72, 58), (58, 102, 148), (82, 132, 92), (178, 138, 62), (124, 84, 136)]
    return [
        {
            "id": f"met:art-{idx}",
            "title": f"Study Number {idx}",
            "artist": f"Artist {idx}",
            "year": f"18{80 + idx}",
            "medium": "Oil on canvas",
            "museum": "The Metropolitan Museum of Art",
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
            "inclusion_reason_en": f"Dated 18{80 + idx}, within the 1880-1890 span.",
            "image_path": str(_image(root / f"art_{idx}.jpg", colors[(idx - 1) % len(colors)])),
        }
        for idx in range(1, count + 1)
    ]


def _bundle(headline: str = "Quiet Light Across Rooms") -> CarouselCopyBundle:
    return CarouselCopyBundle(
        cover_headline=headline,
        opening_hook="Four museum paintings compared side by side.",
        narrative_paragraph=(
            "Drawn from The Metropolitan Museum of Art, these works show how artists "
            "balance shadow, framing, and brushwork in oil on canvas."
        ),
        closing_question="Which composition holds your eye longest?",
        hashtags=["#ArtHistory", "#MuseumArt", "#OilPainting", "#Artfolio"],
        seo_keywords=["quiet light", "oil on canvas", "museum collection"],
    )


class FakeDesigner:
    """Stands in for StudioCoverDesigner without launching Chromium."""

    FAMILIES = ("layered_typography", "quiet_editorial", "color_block", "archival_spine")

    def __init__(self, *, fail: bool = False, qa_passed: bool = True):
        self.fail = fail
        self.qa_passed = qa_passed
        self.calls: list[dict[str, Any]] = []

    def validate_selection(self, selection: dict[str, Any]) -> dict[str, str]:
        clean = {k: str(v) for k, v in selection.items() if k.endswith("_id") and v}
        if clean.get("family_id", "").startswith("unknown"):
            raise ValueError("Unknown Cover Lab family_id")
        return clean

    def catalog(self) -> dict[str, Any]:
        return {"families": [{"id": f} for f in self.FAMILIES]}

    def render(self, *, cover_artwork, headline, topic, inner_artworks, output_jpg, selection=None,
               variation_index=0, exclude_families=None, record_history=True, harmony_hex=None):
        self.calls.append(
            {"selection": dict(selection or {}), "headline": headline, "record_history": record_history,
             "harmony_hex": harmony_hex}
        )
        if self.fail:
            raise RuntimeError("chromium unavailable")
        family = (selection or {}).get("family_id") or next(
            f for f in self.FAMILIES if f not in (exclude_families or set())
        )
        Image.new("RGB", (1080, 1350), COVER_LAB_COLOR).save(output_jpg, format="JPEG")
        return {
            "engine": COVER_ENGINE_COVER_LAB,
            "selection_mode": "manual" if selection else "auto",
            "family_id": family,
            "composition_id": f"{family}_comp",
            "palette_id": "pal",
            "typography_id": "typo",
            "qa_passed": self.qa_passed,
            "qa_checks": {"zero_dom_overflow": self.qa_passed},
        }

    def render_options(self, *, target_dir, count=4, current_family=None, **kwargs):
        target_dir.mkdir(parents=True, exist_ok=True)
        shown = {current_family} if current_family else set()
        out = []
        for idx in range(count):
            path = target_dir / f"opt-{idx + 1}.jpg"
            design = self.render(output_jpg=path, exclude_families=set(shown), record_history=False, **kwargs)
            design.update(option_id=f"opt-{idx + 1}", filename=path.name)
            shown.add(design["family_id"])
            out.append(design)
        return out


def _period_topic() -> dict[str, Any]:
    breakdown = {
        "curiosity": 13, "thematic_link": 17, "visual_appeal": 13, "originality": 8,
        "save_potential": 8, "share_potential": 8, "source_reliability": 14, "completeness": 5,
    }
    return {
        "topic_id": "period_1880_1890_paintings",
        "title_en": "Paintings Made Between 1880 and 1890",
        "category": "date_range_period",
        "format_type": "C",
        "description_en": "Verified museum paintings made between 1880 and 1890.",
        "selection_criteria": {"year_range": [1880, 1890], "min_works": 3, "target_works": 5},
        "score_breakdown": breakdown,
        "editorial_score": sum(breakdown.values()),
    }


def _service(
    tmp_path: Path, designer: Any, *, with_cover: bool = True, topic: dict[str, Any] | None = None
) -> CarouselStudioService:
    cover, *inner = _artworks(tmp_path / "src")
    draft: dict[str, Any] = {
        "artworks": inner if with_cover else [cover, *inner],
        "copy_bundle": _bundle(),
        "cover_template": "classic_dark" if with_cover else "hero_triptych",
        "palette": "charcoal" if with_cover else "light",
        "slide_style": "artfolio_gallery" if with_cover else "auto",
        "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT),
    }
    if with_cover:
        draft["cover_artwork"] = cover
    if topic is not None:
        draft["topic"] = topic
    return CarouselStudioService(tmp_path / "studio", draft_generator=lambda: dict(draft),
                                 cover_designer=designer)


def _cover_pixel(service: CarouselStudioService, pkg: dict[str, Any]) -> tuple[int, int, int]:
    with Image.open(service.get_slide_path(pkg["id"], pkg["slides"][0])) as img:
        return img.convert("RGB").getpixel((540, 675))


def _is_cover_lab_pixel(px: tuple[int, int, int]) -> bool:
    return all(abs(a - b) <= 12 for a, b in zip(px, COVER_LAB_COLOR))


def test_draft_uses_cover_lab_cover_and_records_design(tmp_path: Path) -> None:
    designer = FakeDesigner()
    service = _service(tmp_path, designer)
    (pkg,) = service.generate_drafts()
    assert pkg["cover_design"]["engine"] == COVER_ENGINE_COVER_LAB
    assert pkg["cover_design"]["selection_mode"] == "auto"
    assert _is_cover_lab_pixel(_cover_pixel(service, pkg))
    assert pkg["preflight"]["passed"] is True
    assert "review_cover" not in pkg  # legacy alternative is replaced by Cover Lab options
    assert service.get_status()["cover_design"]["configured"] is True


def test_draft_passes_inner_slide_background_as_cover_harmony_hint(tmp_path: Path) -> None:
    from src.carousel_design import PALETTES_V2

    designer = FakeDesigner()
    service = _service(tmp_path, designer)
    (pkg,) = service.generate_drafts()
    r, g, b = PALETTES_V2[pkg["palette"]].background
    assert designer.calls[0]["harmony_hex"] == f"#{r:02X}{g:02X}{b:02X}"


def test_cover_lab_failure_keeps_legacy_cover_as_fallback(tmp_path: Path) -> None:
    service = _service(tmp_path, FakeDesigner(fail=True))
    (pkg,) = service.generate_drafts()
    assert pkg["cover_design"]["engine"] == COVER_ENGINE_LEGACY
    assert "chromium unavailable" in pkg["cover_design"]["fallback_reason"]
    assert not _is_cover_lab_pixel(_cover_pixel(service, pkg))
    assert pkg["preflight"]["passed"] is True


def test_cover_lab_qa_failure_falls_back_to_legacy(tmp_path: Path) -> None:
    service = _service(tmp_path, FakeDesigner(qa_passed=False))
    (pkg,) = service.generate_drafts()
    assert pkg["cover_design"]["engine"] == COVER_ENGINE_LEGACY
    assert "zero_dom_overflow" in pkg["cover_design"]["fallback_reason"]
    assert not _is_cover_lab_pixel(_cover_pixel(service, pkg))


def test_cover_lab_needs_separate_cover_artwork(tmp_path: Path) -> None:
    designer = FakeDesigner()
    service = _service(tmp_path, designer, with_cover=False)
    (pkg,) = service.generate_drafts()
    assert pkg["cover_design"]["engine"] == COVER_ENGINE_LEGACY
    assert "separate cover artwork" in pkg["cover_design"]["fallback_reason"]
    assert designer.calls == []


def test_without_designer_manifest_is_unchanged(tmp_path: Path) -> None:
    service = _service(tmp_path, None)
    (pkg,) = service.generate_drafts()
    assert "cover_design" not in pkg
    assert service.get_status()["cover_design"]["configured"] is False


def test_headline_edit_rerenders_with_pinned_design(tmp_path: Path) -> None:
    designer = FakeDesigner()
    service = _service(tmp_path, designer)
    (pkg,) = service.generate_drafts()
    family = pkg["cover_design"]["family_id"]
    updated = service.update_style(pkg["id"], {"cover_headline": "Rooms That Hold the Light",
                                               "revision": pkg["revision"]})
    assert designer.calls[-1]["selection"]["family_id"] == family
    assert designer.calls[-1]["headline"] == "Rooms That Hold the Light"
    assert updated["cover_design"]["family_id"] == family
    assert _is_cover_lab_pixel(_cover_pixel(service, updated))


def test_user_can_switch_to_legacy_and_undo_back(tmp_path: Path) -> None:
    service = _service(tmp_path, FakeDesigner())
    (pkg,) = service.generate_drafts()
    legacy = service.update_style(pkg["id"], {"cover_design": {"engine": "legacy"},
                                              "revision": pkg["revision"]})
    assert legacy["cover_design"]["engine"] == COVER_ENGINE_LEGACY
    assert not _is_cover_lab_pixel(_cover_pixel(service, legacy))
    undone = service.undo_cover(pkg["id"], {"revision": legacy["revision"]})
    assert undone["cover_design"]["engine"] == COVER_ENGINE_COVER_LAB
    assert _is_cover_lab_pixel(_cover_pixel(service, undone))


def test_cover_options_are_distinct_families_and_selection_pins_choice(tmp_path: Path) -> None:
    designer = FakeDesigner()
    service = _service(tmp_path, designer)
    (pkg,) = service.generate_drafts()
    current = pkg["cover_design"]["family_id"]
    result = service.generate_cover_options(pkg["id"], {"count": 3})
    families = [o["family_id"] for o in result["options"]]
    assert len(set(families)) == 3 and current not in families
    assert all(call["record_history"] is False for call in designer.calls[1:4])
    assert service.get_cover_option_path(pkg["id"], "opt-2.jpg").is_file()

    chosen = service.select_cover_option(pkg["id"], {"option_id": "opt-2", "revision": pkg["revision"]})
    assert chosen["cover_design"]["family_id"] == families[1]
    assert chosen["cover_design"]["selection_mode"] == "manual"
    assert chosen["previous_cover"]["url"]
    assert chosen["status"] == "draft"


def test_cover_design_requests_are_validated(tmp_path: Path) -> None:
    service = _service(tmp_path, FakeDesigner())
    (pkg,) = service.generate_drafts()
    with pytest.raises(StudioError) as bad_engine:
        service.update_style(pkg["id"], {"cover_design": {"engine": "canva"}})
    assert bad_engine.value.status == 400
    with pytest.raises(StudioError) as bad_family:
        service.update_style(pkg["id"], {"cover_design": {"family_id": "unknown_family"}})
    assert bad_family.value.status == 400
    with pytest.raises(StudioError) as bad_count:
        service.generate_cover_options(pkg["id"], {"count": 40})
    assert bad_count.value.status == 400
    with pytest.raises(StudioError) as traversal:
        service.get_cover_option_path(pkg["id"], "../manifest.json")
    assert traversal.value.status == 400


def test_approval_flow_still_runs_preflight_with_cover_lab_cover(tmp_path: Path) -> None:
    # Approval needs a topic the works verifiably belong to (editorial gate).
    service = _service(tmp_path, FakeDesigner(), topic=_period_topic())
    (pkg,) = service.generate_drafts()
    approved = service.approve_package(pkg["id"])
    assert approved["status"] == "approved"
    assert approved["cover_design"]["engine"] == COVER_ENGINE_COVER_LAB
    with pytest.raises(StudioError):
        service.generate_cover_options(pkg["id"], {"count": 2})


def test_adapter_rejects_cover_reused_inside_inner_slides(tmp_path: Path) -> None:
    cover, *inner = _artworks(tmp_path / "src")
    record = studio_artwork_to_record(cover)
    assert record.canonical_id == "met:art-1"
    assert record.rights_verified
    with pytest.raises(FileNotFoundError):
        studio_artwork_to_record({"id": "x", "image_path": str(tmp_path / "missing.jpg")})

    class _Svc:
        ds = None

    designer = StudioCoverDesigner(cover_lab_service=_Svc())
    designer.validate_selection = lambda selection: {}  # type: ignore[method-assign]
    with pytest.raises(ValueError, match="inner slide"):
        designer.render(cover_artwork=cover, headline="H", topic=None, inner_artworks=[cover, *inner],
                        output_jpg=tmp_path / "out.jpg")


_HAS_RENDER_DEPS = all(importlib.util.find_spec(m) for m in ("playwright", "scipy", "numpy"))


@pytest.mark.skipif(not _HAS_RENDER_DEPS, reason="Cover Lab render dependencies are not installed")
def test_real_cover_lab_render_produces_studio_cover(tmp_path: Path) -> None:
    cover, *inner = _artworks(tmp_path / "src")
    designer = StudioCoverDesigner(use_design_library=False)
    try:
        design = designer.render(
            cover_artwork=cover,
            headline="Quiet Light Across Rooms",
            topic={"title_en": "Quiet Light Across Rooms"},
            inner_artworks=inner,
            output_jpg=tmp_path / "cover.jpg",
            record_history=False,
        )
    finally:
        designer.close()
    with Image.open(tmp_path / "cover.jpg") as img:
        assert img.size == (1080, 1350)
    assert design["engine"] == COVER_ENGINE_COVER_LAB
    assert design["family_id"]
    assert design["render_ms"] > 0


class _PinnedCompositionFailsDesigner(FakeDesigner):
    """QA fails while the composition is pinned, passes once it is free."""

    def render(self, **kwargs):
        design = super().render(**kwargs)
        pinned = bool((kwargs.get("selection") or {}).get("composition_id"))
        design["qa_passed"] = not pinned
        design["qa_checks"] = {"headline_last_line_ok": not pinned}
        return design


def test_pinned_composition_qa_failure_retries_in_family_before_legacy(tmp_path: Path) -> None:
    designer = _PinnedCompositionFailsDesigner()
    service = _service(tmp_path, designer)
    cover = tmp_path / "cover.jpg"
    _image(cover, (10, 10, 10))
    selection = {"family_id": "quiet_editorial", "composition_id": "qe_x", "palette_id": "pal"}
    design = service._apply_cover_design(
        cover, cover_artwork=_artworks(tmp_path / "c", 1)[0], headline="A new headline for the cover",
        topic=None, artworks=[], request=selection,
    )
    assert design["engine"] == COVER_ENGINE_COVER_LAB
    assert design["selection_retry"]["requested"]["composition_id"] == "qe_x"
    assert "composition_id" not in design["selection_retry"]["used"]
    assert [c["selection"].get("composition_id") for c in designer.calls[-2:]] == ["qe_x", None]
    assert designer.calls[-1]["selection"]["family_id"] == "quiet_editorial"
    assert designer.calls[-1]["selection"]["palette_id"] == "pal"


def test_selection_retries_end_with_an_unpinned_render_then_legacy(tmp_path: Path) -> None:
    designer = FakeDesigner(qa_passed=False)
    service = _service(tmp_path, designer)
    cover = tmp_path / "cover.jpg"
    _image(cover, (10, 10, 10))
    calls_before = len(designer.calls)
    design = service._apply_cover_design(
        cover, cover_artwork=_artworks(tmp_path / "c", 1)[0], headline="A new headline for the cover",
        topic=None, artworks=[], request={"family_id": "quiet_editorial", "composition_id": "qe_x"},
    )
    assert design["engine"] == COVER_ENGINE_LEGACY
    tried = [c["selection"] for c in designer.calls[calls_before:]]
    assert tried == [{"family_id": "quiet_editorial", "composition_id": "qe_x"},
                     {"family_id": "quiet_editorial"}, {}]


def test_auto_selection_qa_failure_falls_back_without_retry(tmp_path: Path) -> None:
    designer = FakeDesigner(qa_passed=False)
    service = _service(tmp_path, designer)
    cover = tmp_path / "cover.jpg"
    _image(cover, (10, 10, 10))
    calls_before = len(designer.calls)
    design = service._apply_cover_design(
        cover, cover_artwork=_artworks(tmp_path / "c", 1)[0], headline="A new headline for the cover",
        topic=None, artworks=[], request=None,
    )
    assert design["engine"] == COVER_ENGINE_LEGACY
    assert len(designer.calls) - calls_before == 1
