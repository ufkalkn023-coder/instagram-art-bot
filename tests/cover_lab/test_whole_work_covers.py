"""A cover listed as contain-safe must show the whole work (owner decision 2026-12-11).

The list is read from labels in the design system. On 2026-12-23 three listed layouts turned out
to fill a fixed box with ``object-fit: cover``: a standing Philip IV lost his head.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.layouts import PreparedAssets, render_cover_html
from tests.cover_lab.test_editorial_library import _profile

DS = CoverDesignSystem.load()
SAFE = sorted(DS.contain_safe_composition_ids())
# Las Meninas and a full-length portrait are near 0.56; a panorama is above 2.
ASPECTS = (0.45, 0.56, 0.8, 1.0, 1.5, 2.2)
MAIN = "file:///main.jpg"


def _html(comp_id: str, aspect: float, main_uri: str = MAIN, tmp: Path = Path("/nonexistent")) -> str:
    comp = DS.compositions[comp_id]
    brief = SimpleNamespace(
        headline="Velázquez and the faces of Philip IV", headline_lines=["Velázquez and the", "faces of Philip IV"],
        italic_connector="", subline="Diego Velázquez, 1635", artist="Diego Velázquez", museum="National Gallery, London",
        kicker="MONOGRAPH PLATE", artwork_id="wikidata_Q1090371", artwork_date="1635",
        artwork_title="Philip IV in Brown and Silver", texture_id="none", composition_id=comp_id,
    )
    return render_cover_html(
        brief=brief, comp=comp, palette=DS.palettes[comp.default_palette_ids[0]],
        typo=DS.typography_pairings[comp.default_typography_ids[0]], visual_profile=_profile(aspect_ratio=aspect),
        assets=PreparedAssets(main_uri=main_uri, roi_uris=["file:///r.jpg"] * 4, strip_uris=["file:///s.jpg"] * 3),
        fonts_dir=tmp, legacy_fonts_dir=tmp,
    )


def _rule(css: str, selector: str) -> str:
    return " ".join(re.findall(rf"(?m)^\s*{re.escape(selector)}\s*\{{([^}}]*)\}}", css))


def test_the_contain_safe_list_is_not_empty() -> None:
    assert len(SAFE) >= 10


@pytest.mark.parametrize("aspect", ASPECTS)
@pytest.mark.parametrize("comp_id", SAFE)
def test_the_plate_has_the_shape_of_the_work(comp_id: str, aspect: float) -> None:
    html = _html(comp_id, aspect)
    figure = re.search(rf'(?:<div class="([\w-]+)">)?<figure class="([\w-]+)"><img src="{MAIN}"', html)
    assert figure, f"{comp_id} does not place the main image in a figure"
    frame, plate = figure.groups()
    if "max-width:100%" in _rule(html, f".{plate} img"):
        return  # sized by the image itself, so nothing can be cut
    # A framed plate fills its frame, so the frame carries the size. Boxes are border-box.
    boxes = [_rule(html, f".{name}") for name in (plate, frame) if name]
    sizes = [[re.search(rf"(?<![\w-]){side}:(\d+)px", box) for side in ("width", "height")] for box in boxes]
    sized = next((n for n, size in enumerate(sizes) if all(size)), None)
    assert sized is not None, f"{comp_id} fills a box that does not follow the work: {boxes}"
    edge = sum(2 * int(px) for px in re.findall(r"(?<![\w-])(?:padding|border):(\d+)px(?=;| solid)", boxes[sized]))
    width, height = (int(side.group(1)) - edge for side in sizes[sized])
    assert width / height == pytest.approx(aspect, rel=0.01)


@pytest.mark.parametrize("comp_id", SAFE)
def test_the_browser_shows_every_edge_of_the_work(comp_id: str, tmp_path: Path) -> None:
    from PIL import Image
    from playwright.sync_api import sync_playwright

    measure = """() => { const i = [...document.images].find(x => x.src.includes('main_'));
        const b = i.getBoundingClientRect(), s = getComputedStyle(i);
        const w = i.offsetWidth, h = i.offsetHeight;  // before any rotation
        const scale = s.objectFit === 'cover' ? Math.max(w / i.naturalWidth, h / i.naturalHeight) : 0;
        let clip = 0; for (let p = i.parentElement; p; p = p.parentElement) {
          const q = p.getBoundingClientRect(); if (getComputedStyle(p).overflow !== 'visible')
            clip = Math.max(clip, q.left - b.left, q.top - b.top, b.right - q.right, b.bottom - q.bottom); }
        return {lost: Math.max(0, scale * i.naturalWidth - w, scale * i.naturalHeight - h), clip,
                left: b.left, top: b.top, right: b.right, bottom: b.bottom}; }"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1080, "height": 1350})
        for aspect in ASPECTS:
            image = tmp_path / f"main_{aspect}.jpg"
            Image.new("RGB", (round(1000 * aspect), 1000), "#7D6A54").save(image)
            doc = tmp_path / "cover.html"
            doc.write_text(_html(comp_id, aspect, image.as_uri(), tmp_path), encoding="utf-8")
            page.goto(doc.as_uri())
            seen = page.evaluate(measure)
            assert seen["lost"] <= 3 and seen["clip"] <= 3, (comp_id, aspect, seen)
            assert seen["left"] >= -1 and seen["top"] >= -1 and seen["right"] <= 1081 and seen["bottom"] <= 1351
        browser.close()
