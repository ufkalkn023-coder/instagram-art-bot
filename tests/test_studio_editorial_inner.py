"""Studio inner slides from the owner-approved editorial library, with a safe legacy fallback."""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from src.studio import editorial_inner as ei
from src.studio import rendering
from src.studio.common import StudioError
from src.editorial_slides.registry import DESIGNS


# ---------------------------------------------------------------- fixtures
def _image(path: Path, seed: int, size=(900, 1125)) -> Path:
    rng = np.random.default_rng(seed)
    im = Image.new("RGB", size, tuple(int(c) for c in rng.integers(60, 200, 3)))
    d = ImageDraw.Draw(im)
    w, h = size
    for _ in range(90):
        x, y, r = int(rng.random() * w), int(rng.random() * h), int(8 + rng.random() * 30)
        d.ellipse([x - r, y - r, x + r, y + r], fill=tuple(int(c) for c in rng.integers(0, 255, 3)))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="JPEG", quality=92)
    return path


def _artworks(root: Path, n: int = 4, prefix: str = "w") -> list[dict]:
    return [
        {
            "id": f"met_{prefix}{i}",
            "canonical_id": f"met_{prefix}{i}",
            "title": f"Harbour at Dusk, Study {i}",
            "artist": "Jan van Goyen",
            "year": f"16{40 + i}",
            "medium": "Oil on panel",
            "museum": "The Metropolitan Museum of Art",
            "image_path": str(_image(root / f"{prefix}{i}.jpg", seed=i)),
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
            "license": "Public Domain (museum record)",
            "is_public_domain": True,
        }
        for i in range(1, n + 1)
    ]


def _cover(root: Path) -> dict:
    return {
        "id": "met_cover",
        "canonical_id": "met_cover",
        "title": "River Landscape",
        "artist": "Salomon van Ruysdael",
        "year": "1650",
        "medium": "Oil on panel",
        "museum": "The Metropolitan Museum of Art",
        "image_path": str(_image(root / "cover.jpg", seed=99)),
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
    }


class FakeRenderer:
    """Writes a valid 1080x1350 JPEG; qa results are taken from a script, then clean."""

    def __init__(self, script: list[list[str]] | None = None):
        self.script = list(script or [])
        self.docs: list[str] = []
        self.opened = 0

    def render_html(self, doc: str, out: Path) -> dict:
        self.docs.append(doc)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1080, 1350), (240, 235, 225)).save(out, format="JPEG", quality=92)
        issues = self.script.pop(0) if self.script else []
        return {"qa_issues": list(issues), "render_ms": 7, "size": [1080, 1350]}


@pytest.fixture
def fake_renderer(monkeypatch):
    holder: dict = {}

    def install(script=None, fail_open: Exception | None = None) -> FakeRenderer:
        fake = FakeRenderer(script)
        holder["fake"] = fake

        @contextmanager
        def _open(cache_dir):
            if fail_open is not None:
                raise fail_open
            fake.opened += 1
            yield fake

        monkeypatch.setattr(ei, "_open_renderer", _open)
        return fake

    return install


@pytest.fixture
def legacy_spy(monkeypatch):
    calls: list[str] = []
    real = rendering.render_artwork_slide

    def spy(artwork, image, **kw):
        calls.append(str(artwork.get("canonical_id")))
        return real(artwork, image, **kw)

    monkeypatch.setattr(rendering, "render_artwork_slide", spy)
    return calls


def _render(tmp_path: Path, artworks, *, editorial, report=None, **kw):
    return rendering._render_slides_into(
        artworks,
        headline="Harbours and Rivers at Dusk",
        cover_template=kw.pop("cover_template", "hero_triptych"),
        palette="warm_ivory",
        handle="@artfolio.db",
        target_dir=tmp_path / kw.pop("target", "slides"),
        cover_artwork=kw.pop("cover_artwork", None),
        topic=kw.pop("topic", {"topic_id": "dutch_harbours", "title_en": "Harbours at Dusk"}),
        editorial_slides=editorial,
        inner_slides_out=report,
        **kw,
    )


# ---------------------------------------------------------------- flag
def test_flag_defaults_to_on_from_config(monkeypatch):
    monkeypatch.delenv(ei.ENV_FLAG, raising=False)
    assert ei.editorial_slides_enabled() is True


@pytest.mark.parametrize("value, expected", [("0", False), ("off", False), ("false", False), ("1", True), ("on", True)])
def test_flag_env_override(monkeypatch, value, expected):
    monkeypatch.setenv(ei.ENV_FLAG, value)
    assert ei.editorial_slides_enabled() is expected


def test_explicit_flag_wins_over_env(monkeypatch):
    monkeypatch.setenv(ei.ENV_FLAG, "off")
    assert ei.editorial_slides_enabled(True) is True
    monkeypatch.setenv(ei.ENV_FLAG, "on")
    assert ei.editorial_slides_enabled(False) is False


# ---------------------------------------------------------------- record mapping
def test_slide_record_uses_viewer_title_and_credit_helpers(tmp_path):
    art = _artworks(tmp_path, 1)[0]
    art.update(
        artist="Rembrandt van Rijn (værksted)",
        title="Mitsuke: Ferries Crossing the Tenryu River (Mitsuke, Tenryugawa funawatashi), from the series "
        "Fifty-three Stations of the Tokaido Road (Tokaido gojusan tsugi no uchi)",
        year="c. 1630–1635",
    )
    rec = ei.slide_record(art)
    assert rec["artist_name"] == "Workshop of Rembrandt van Rijn"
    assert rec["display_title"] == "Mitsuke: Ferries Crossing the Tenryu River"
    assert rec["creation_date"] == "c. 1630-1635"  # library clean(): no en or em dashes on slides
    assert rec["museum_name"] == "The Metropolitan Museum of Art"
    assert rec["classification"] == "Oil on panel"  # medium when there is no classification
    assert rec["image_license"] == "PDM-1.0"
    assert "—" not in json.dumps(rec, ensure_ascii=False)


@pytest.mark.parametrize(
    "license_text, rights, expected",
    [("CC0 1.0", "", "CC0-1.0"), ("Public Domain (museum record)", "", "PDM-1.0"), ("", "CONFIRMED_PUBLIC_DOMAIN", "PDM-1.0"), ("", "", "OPEN_ACCESS")],
)
def test_licence_mapping(license_text, rights, expected):
    rec = ei.slide_record({"title": "t", "artist": "a", "license": license_text, "rights_status": rights})
    assert rec["image_license"] == expected


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"title": "The Annunciation Triptych"}, True),
        ({"title": "Altarpiece with Wings"}, True),
        ({"title": "Saint John", "medium": "Oil on panel, diptych wing"}, True),
        ({"title": "River Landscape", "medium": "Oil on panel"}, False),
        ({"title": "x", "category": "multi_panel"}, True),
    ],
)
def test_multi_panel_detection(fields, expected):
    assert ei.is_multi_panel(fields) is expected


# ---------------------------------------------------------------- shared browser
class _Browser:
    def __init__(self):
        self.closed = False

    def is_connected(self):
        return True

    def close(self):
        self.closed = True


def test_a_bce_date_is_not_a_modern_year():
    assert ei._year({"date": "1878\u20131840 BCE"}) is None and ei._year({"date": "1878"}) == 1878


def test_thread_browser_reuses_cover_lab_shared_browser(monkeypatch):
    from src.cover_lab import renderer as cover_renderer

    browser = _Browser()
    state = {"pw": object(), "browser": browser, "refs": 1, "closed": False}
    monkeypatch.setattr(cover_renderer._THREAD_BROWSER, "state", state, raising=False)
    with ei.thread_browser() as got:
        assert got is browser
        assert state["refs"] == 2
    assert state["refs"] == 1 and not state["closed"] and not browser.closed


# ---------------------------------------------------------------- rendering paths
def test_flag_off_is_exactly_the_legacy_path(tmp_path, fake_renderer, legacy_spy):
    fake = fake_renderer()
    arts = _artworks(tmp_path / "src", 4)
    report: dict = {}
    names = _render(tmp_path, arts, editorial=False, report=report)
    assert names == ["slide_01_cover.jpg", "slide_02.jpg", "slide_03.jpg", "slide_04.jpg", "slide_05.jpg"]
    assert legacy_spy == [a["canonical_id"] for a in arts]
    assert fake.opened == 0 and report == {}

    # byte-identical to a run that never knew about the flag
    baseline = rendering._render_slides_into(
        arts, headline="Harbours and Rivers at Dusk", cover_template="hero_triptych", palette="warm_ivory",
        handle="@artfolio.db", target_dir=tmp_path / "baseline",
        topic={"topic_id": "dutch_harbours", "title_en": "Harbours at Dusk"}, editorial_slides=False,
    )
    for name in baseline:
        assert (tmp_path / "slides" / name).read_bytes() == (tmp_path / "baseline" / name).read_bytes()


def test_flag_on_renders_every_inner_slide_from_the_library(tmp_path, fake_renderer, legacy_spy):
    fake = fake_renderer()
    arts = _artworks(tmp_path / "src", 5)
    report: dict = {}
    names = _render(tmp_path, arts, editorial=True, report=report)
    assert len(names) == 6 and legacy_spy == []
    assert fake.opened == 1  # one renderer (one browser page) for the whole carousel
    assert report["engine"] == "editorial_slides" and report["enabled"] is True
    slides = report["slides"]
    assert [s["slide"] for s in slides] == names[1:]
    assert [s["canonical_id"] for s in slides] == [a["canonical_id"] for a in arts]
    assert all(s["engine"] == "editorial_slides" and s["qa_issues"] == [] for s in slides)
    assert slides[0]["role"] == "opener" and slides[-1]["role"] == "closer"
    ids = [s["design_id"] for s in slides]
    assert len(set(ids)) == len(ids) and all(d in DESIGNS for d in ids)
    assert {DESIGNS[d].family for d in ids} <= {report["family"], "adaptive"}
    assert report["fallback_count"] == 0 and report["qa_issue_count"] == 0
    for name in names[1:]:
        with Image.open(tmp_path / "slides" / name) as im:
            assert im.size == (1080, 1350)


def test_cover_artwork_never_reaches_an_inner_slide(tmp_path, fake_renderer):
    fake = fake_renderer()
    arts = _artworks(tmp_path / "src", 4)
    cover = _cover(tmp_path / "src")
    _render(tmp_path, arts, editorial=True, report={}, cover_artwork=cover, cover_template="warm_editorial")
    cover_uri = Path(cover["image_path"]).resolve().as_uri()
    assert fake.docs and all(cover_uri not in doc for doc in fake.docs)
    dup = dict(arts[0], image_path=cover["image_path"])
    with pytest.raises(StudioError):
        _render(tmp_path, [dup, *arts[1:]], editorial=True, report={}, cover_artwork=cover,
                cover_template="warm_editorial", target="dup")


def test_qa_failure_moves_to_the_next_candidate_and_is_recorded(tmp_path, fake_renderer, legacy_spy):
    fake_renderer(script=[["text_clipped"]])  # the opener's first design clips text
    report: dict = {}
    _render(tmp_path, _artworks(tmp_path / "src", 4), editorial=True, report=report)
    opener = report["slides"][0]
    assert opener["engine"] == "editorial_slides" and opener["qa_issues"] == []
    assert opener["attempts"][0]["qa_issues"] == ["text_clipped"]
    assert opener["attempts"][0]["design_id"] != opener["design_id"]
    assert report["qa_issue_count"] == 1 and legacy_spy == []


def test_a_slide_falls_back_to_legacy_when_no_design_passes_qa(tmp_path, fake_renderer, legacy_spy):
    fake_renderer(script=[["low_text_contrast"]] * ei.MAX_ATTEMPTS)
    arts = _artworks(tmp_path / "src", 4)
    report: dict = {}
    _render(tmp_path, arts, editorial=True, report=report)
    first = report["slides"][0]
    assert first["engine"] == "legacy" and first["fallback_reason"] == "qa_failed"
    assert len(first["attempts"]) == ei.MAX_ATTEMPTS
    assert legacy_spy == [arts[0]["canonical_id"]]
    assert report["fallback_count"] == 1
    assert all(s["engine"] == "editorial_slides" for s in report["slides"][1:])


def test_renderer_unavailable_falls_back_to_legacy_for_the_whole_carousel(tmp_path, fake_renderer, legacy_spy):
    fake_renderer(fail_open=RuntimeError("chromium missing"))
    arts = _artworks(tmp_path / "src", 4)
    report: dict = {}
    names = _render(tmp_path, arts, editorial=True, report=report)
    assert len(names) == 5 and legacy_spy == [a["canonical_id"] for a in arts]
    assert report["engine"] == "legacy" and report["fallback_count"] == 4
    assert all(s["fallback_reason"].startswith("renderer_unavailable") for s in report["slides"])


def test_single_slide_style_request_keeps_legacy_for_that_slide_and_pins_the_rest(tmp_path, fake_renderer, legacy_spy):
    fake_renderer()
    arts = _artworks(tmp_path / "src", 4)
    first: dict = {}
    _render(tmp_path, arts, editorial=True, report=first)
    second: dict = {}
    _render(
        tmp_path, arts, editorial=True, report=second, target="slides2",
        existing_slides_dir=tmp_path / "slides", render_cover=False,
        render_inner_indices={2}, per_slide_styles={2: "editorial_context"}, previous_inner_slides=first,
    )
    assert legacy_spy == [arts[1]["canonical_id"]]
    assert second["slides"][1]["engine"] == "legacy"
    assert second["slides"][1]["fallback_reason"] == "owner_requested_legacy_style"
    for idx in (0, 2, 3):
        assert second["slides"][idx]["design_id"] == first["slides"][idx]["design_id"]
        assert (tmp_path / "slides2" / f"slide_{idx + 2:02d}.jpg").read_bytes() == (
            tmp_path / "slides" / f"slide_{idx + 2:02d}.jpg"
        ).read_bytes()


def test_partial_rerender_keeps_other_designs_and_avoids_reusing_them(tmp_path, fake_renderer):
    fake_renderer()
    arts = _artworks(tmp_path / "src", 5)
    first: dict = {}
    _render(tmp_path, arts, editorial=True, report=first)
    replaced = [*arts[:2], _artworks(tmp_path / "src2", 1, prefix="r")[0], *arts[3:]]
    second: dict = {}
    _render(tmp_path, replaced, editorial=True, report=second, target="slides2",
            existing_slides_dir=tmp_path / "slides", render_cover=False, render_inner_indices={3},
            previous_inner_slides=first)
    kept = [s["design_id"] for i, s in enumerate(second["slides"]) if i != 2]
    assert kept == [s["design_id"] for i, s in enumerate(first["slides"]) if i != 2]
    assert second["slides"][2]["design_id"] not in kept
    assert second["slides"][2]["canonical_id"] == "met_r1"


# ---------------------------------------------------------------- Studio package + judge flag
def test_studio_package_records_inner_slides_next_to_the_judge_flag(tmp_path, monkeypatch, fake_renderer):
    from tests.test_studio_judge_flag import TOPIC_ID, _service

    fake_renderer()
    monkeypatch.setenv(ei.ENV_FLAG, "on")
    service, args = _service(tmp_path, "--offline")
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    assert draft["selection_audit"]["judge"]["status"] == "disabled"
    inner = draft["inner_slides"]
    assert inner["engine"] == "editorial_slides" and len(inner["slides"]) == len(draft["artworks"])
    manifest = json.loads((args.studio_dir / "packages" / draft["id"] / "manifest.json").read_text())
    assert manifest["inner_slides"] == inner
    assert draft["cover_artwork"]["canonical_id"] not in {s["canonical_id"] for s in inner["slides"]}


def test_studio_package_has_no_inner_slides_record_when_the_flag_is_off(tmp_path, monkeypatch, fake_renderer):
    from tests.test_studio_judge_flag import TOPIC_ID, _service

    fake = fake_renderer()
    monkeypatch.setenv(ei.ENV_FLAG, "off")
    service, _ = _service(tmp_path, "--offline")
    draft = service.generate_drafts(count=1, use_gemini=False, topic_id=TOPIC_ID)[0]
    assert "inner_slides" not in draft and fake.opened == 0


# ---------------------------------------------------------------- real Chromium smoke test
def test_real_chromium_render_is_clean(tmp_path, legacy_spy):
    pytest.importorskip("playwright.sync_api")
    arts = _artworks(tmp_path / "src", 3)
    report: dict = {}
    names = _render(tmp_path, arts, editorial=True, report=report)
    assert report["engine"] == "editorial_slides", report
    assert legacy_spy == []
    for slide in report["slides"]:
        assert slide["qa_issues"] == [] and slide["engine"] == "editorial_slides"
    for name in names[1:]:
        with Image.open(tmp_path / "slides" / name) as im:
            assert im.size == (1080, 1350) and im.format == "JPEG"


def test_record_stays_truthful_when_the_flag_is_turned_off_for_a_rerender():
    from src.studio.service import _inner_slides_after_legacy_rerender

    previous = {"engine": "editorial_slides", "slides": [
        {"index": 1, "design_id": "A01", "engine": "editorial_slides"},
        {"index": 2, "design_id": "A07", "engine": "editorial_slides"},
    ]}
    assert _inner_slides_after_legacy_rerender(previous, None, 2) is None
    assert _inner_slides_after_legacy_rerender(previous, set(), 2) == previous
    partial = _inner_slides_after_legacy_rerender(previous, {2}, 2)
    assert partial["slides"][0]["design_id"] == "A01"
    assert partial["slides"][1] == {"index": 2, "design_id": None, "engine": "legacy", "qa_issues": [],
                                    "attempts": [], "fallback_reason": "flag_off"}
    assert previous["slides"][1]["design_id"] == "A07"  # input untouched


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"region": "east_asia"}, True),
        ({"context_region": "east_asia"}, True),
        ({"culture": "China, Ming dynasty (1368-1644)"}, True),
        ({"origin_place": "Japan"}, True),
        ({"culture": "Korean"}, True),
        ({"culture": "Dutch", "region": "europe"}, False),
        ({}, False),
    ],
)
def test_family_name_first_detection(fields, expected):
    assert ei.family_name_first(fields) is expected


def test_slot_blocks_surname_designs_for_family_name_first_makers_and_reads_kind_fully(tmp_path):
    from src.editorial_slides.sequence import SURNAME_DESIGNS

    art = _artworks(tmp_path, 1)[0] | {"region": "east_asia", "classification": "Painting",
                                        "medium": "Hanging scroll; ink on silk"}
    slot = ei.slot_input(art, ei.SlideWork(record=ei.slide_record(art), path=Path(art["image_path"])))
    assert slot.blocked >= SURNAME_DESIGNS
    assert "painting" in slot.kind.lower() and "silk" in slot.kind.lower()


def test_recent_designs_are_counted_from_the_latest_other_packages():
    from src.studio.service import _recent_inner_designs

    manifests = [
        {"id": "p1", "created_at": "2026-12-01T00:00:00Z", "inner_slides": {"slides": [{"design_id": "A02"}, {"design_id": "A07"}]}},
        {"id": "p2", "created_at": "2026-12-03T00:00:00Z", "inner_slides": {"slides": [{"design_id": "A02"}, {"design_id": None}]}},
        {"id": "p3", "created_at": "2026-12-02T00:00:00Z", "status": "rejected", "inner_slides": {"slides": [{"design_id": "B05"}]}},
        {"id": "p4", "created_at": "2026-12-04T00:00:00Z"},
    ]
    assert _recent_inner_designs(manifests, limit=5) == {"A02": 2, "A07": 1}
    assert _recent_inner_designs(manifests, limit=1) == {"A02": 1}
