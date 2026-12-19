"""Cover experiment: Design Library V2 covers against Studio covers (owner decision 2026-12-18)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src import cover_experiment as ce
from src.carousel_studio_server import CarouselStudioService, StudioError


def test_flag_is_off_unless_autopilot():
    assert not ce.enabled({}) and not ce.enabled({ce.FLAG_ENV: "studio"})
    assert ce.enabled({ce.FLAG_ENV: "autopilot"})


def test_arms_are_stable_and_roughly_half():
    keys = [f"artist-{i:02d}" for i in range(200)]
    arms = [ce.arm_for(k) for k in keys]
    assert arms == [ce.arm_for(k) for k in keys]
    assert 70 <= arms.count("v2") <= 130


def test_design_pick_is_stable_and_avoids_recent_ones():
    offered = ["V01", "V04", "V07", "V10"]
    first = ce.choose_design("monet-03", offered)
    assert first == ce.choose_design("monet-03", list(reversed(offered)))
    assert ce.choose_design("monet-03", offered, recent=[first]) != first
    assert ce.choose_design("monet-03", ["V10"], recent=["V10"]) == "V10"  # only one: still used
    assert ce.choose_design("x-01", []) is None


def _service_with_draft(tmp_path: Path) -> tuple[CarouselStudioService, Path]:
    service = CarouselStudioService(tmp_path / "studio", draft_generator=lambda **_: {})
    pkg = tmp_path / "studio" / "packages" / "pkg-1"
    (pkg / "slides").mkdir(parents=True)
    Image.new("RGB", ce.COVER_SIZE, (10, 10, 10)).save(pkg / "slides" / "slide_01_cover.jpg")
    manifest = {"id": "pkg-1", "status": "draft", "slides": ["slide_01_cover.jpg"],
                "cover_design": {"engine": "cover_lab"}}
    (pkg / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return service, pkg


def test_v2_arm_replaces_the_cover_and_records_the_design(tmp_path, monkeypatch):
    service, pkg = _service_with_draft(tmp_path)
    monkeypatch.setattr(ce, "arm_for", lambda key: "v2")

    def fake_render(spec, out, *, recent_designs=()):
        Image.new("RGB", ce.COVER_SIZE, (250, 250, 250)).save(out)
        return {"applied": True, "design_id": "V04"}

    monkeypatch.setattr(ce, "render_v2_cover", fake_render)
    record = service.apply_cover_experiment("pkg-1", {"key": "k-01"})
    assert record == {"experiment": ce.EXPERIMENT, "arm": "v2", "design_id": "V04"}
    with Image.open(pkg / "slides" / "slide_01_cover.jpg") as cover:
        assert cover.getpixel((5, 5))[0] > 200
    manifest = json.loads((pkg / "manifest.json").read_text())
    assert manifest["cover_design"]["engine"] == ce.ENGINE and manifest["cover_design"]["replaced"] == {"engine": "cover_lab"}
    assert not list((pkg / "slides").glob(".v2_cover_*"))


def test_failed_v2_render_keeps_the_studio_cover_as_fallback(tmp_path, monkeypatch):
    service, pkg = _service_with_draft(tmp_path)
    monkeypatch.setattr(ce, "arm_for", lambda key: "v2")
    monkeypatch.setattr(ce, "render_v2_cover", lambda spec, out, **_: {"applied": False, "reason": "no_design_offered"})
    record = service.apply_cover_experiment("pkg-1", {"key": "k-01"})
    assert record["arm"] == "v2_fallback" and record["fallback"] == {"reason": "no_design_offered"}
    with Image.open(pkg / "slides" / "slide_01_cover.jpg") as cover:
        assert cover.getpixel((5, 5))[0] < 50
    assert json.loads((pkg / "manifest.json").read_text())["cover_design"] == {"engine": "cover_lab"}


def test_control_arm_only_records_the_arm_and_approved_packages_are_refused(tmp_path, monkeypatch):
    service, pkg = _service_with_draft(tmp_path)
    monkeypatch.setattr(ce, "arm_for", lambda key: "control")
    monkeypatch.setattr(ce, "render_v2_cover", lambda *a, **k: pytest.fail("control never renders"))
    assert service.apply_cover_experiment("pkg-1", {"key": "k-01"})["arm"] == "control"
    manifest = json.loads((pkg / "manifest.json").read_text())
    (pkg / "manifest.json").write_text(json.dumps({**manifest, "status": "approved"}), encoding="utf-8")
    with pytest.raises(StudioError):
        service.apply_cover_experiment("pkg-1", {"key": "k-01"})


def test_render_reports_missing_cover_work(tmp_path, monkeypatch):
    import src.design_library_v2.loader as loader

    class Report:
        missing_images, missing_records = ["a"], []

    monkeypatch.setattr(loader, "load_post", lambda *a, **k: (None, Report()))
    result = ce.render_v2_cover({"key": "k-01", "pinned_ids": ["a"]}, tmp_path / "x.jpg", image_dirs=[tmp_path])
    assert result == {"applied": False, "reason": "cover_work_not_loaded", "missing_images": ["a"], "missing_records": []}


def test_v2_render_borrows_the_thread_browser(tmp_path, monkeypatch):
    """Studio already runs a Playwright driver in this thread; a second one cannot start."""
    import src.design_library_v2.loader as loader
    import src.design_library_v2.render as v2_render
    from src.cover_lab import renderer as cover_renderer

    class Browser:
        def is_connected(self):
            return True

    state = {"pw": None, "browser": Browser(), "refs": 1, "closed": False}
    monkeypatch.setattr(cover_renderer._THREAD_BROWSER, "state", state, raising=False)
    monkeypatch.setattr(loader, "load_post", lambda *a, **k: (SimpleNamespace(headline="Monet at Vetheuil"), None))
    monkeypatch.setattr(ce, "offered_covers", lambda post: ["V04"])
    seen = []

    def fake_render(jobs, *, browser=None, **_):
        seen.append((browser, state["refs"]))
        Image.new("RGB", ce.COVER_SIZE).save(jobs[0].out)
        return {str(jobs[0].out): {"qa_issues": [], "texts": [{"t": "Monet at Vetheuil"}, {"t": "7", "deco": True},
                                                              {"t": "Claude Monet, 1880"}]}}

    monkeypatch.setattr(v2_render, "render", fake_render)
    result = ce.render_v2_cover({"key": "k-01", "pinned_ids": []}, tmp_path / "x.jpg", image_dirs=[tmp_path])
    assert result["applied"] and seen == [(state["browser"], 2)]
    assert (result["headline"], result["subline"]) == ("Monet at Vetheuil", "Monet at Vetheuil Claude Monet, 1880")
    assert state["refs"] == 1 and not state["closed"]  # Studio's browser stays open


def test_every_offered_cover_passes_the_contain_gate_once_applied(tmp_path, monkeypatch):
    """2026-12-19: the gate knew only Cover Lab, so every rendered V2 cover was refused and its spec skipped."""
    from src.contain_policy import manifest_contain_violations
    from src.design_library_v2 import registry

    monkeypatch.setattr(registry, "missing", lambda design_id, post: [])
    monkeypatch.setattr(ce, "arm_for", lambda key: "v2")
    offered = ce.offered_covers(object())
    assert offered == ["V01", "V04", "V07", "V10", "V11", "V15"]  # V03 is out (owner, 2026-12-19)
    for design_id in offered:
        service, pkg = _service_with_draft(tmp_path / design_id)

        def fake_render(spec, out, *, recent_designs=(), design_id=design_id):
            Image.new("RGB", ce.COVER_SIZE).save(out)
            return {"applied": True, "design_id": design_id, "headline": "Monet at Vetheuil", "subline": "Claude Monet"}

        monkeypatch.setattr(ce, "render_v2_cover", fake_render)
        service.apply_cover_experiment("pkg-1", {"key": "k-01"})
        manifest = {**json.loads((pkg / "manifest.json").read_text()), "inner_slides": {"slides": []}}
        assert manifest_contain_violations(manifest, safe_composition_ids={"qe_monograph_plate"}) == []
        assert manifest["cover_design"]["headline"] == "Monet at Vetheuil"
