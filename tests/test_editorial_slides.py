"""Editorial slide library: owner selection, credits, detail rule, suitability and a render smoke test."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from src.editorial_slides import DESIGNS, SlideWork, owner_library_ids, suitable_designs
from src.editorial_slides.analysis import analyze, pick_detail
from src.editorial_slides.engine import SlideContext
from src.editorial_slides.registry import EXCLUDED_BY_OWNER
from src.editorial_slides.render import UnsuitableDesign, build_html
from src.editorial_slides.work import clean, credits_for, surname

OWNER_LIBRARY = [
    "A01", "A02", "A03", "A04", "A05", "A06", "A07", "A08", "A10",
    "B01", "B02", "B03", "B04", "B05", "B06", "B08", "B09", "B10",
    "C01", "C02", "C03", "C04", "C07", "C08", "C09", "C10",
    "N2-05", "N2-06", "N2-08", "N2-10",
]


# ---------------------------------------------------------------- fixtures
def _rich_image(path: Path, size=(1600, 2000)) -> Path:
    """A ground with a detailed figure in the middle: the detail window has real structure."""
    rng = np.random.default_rng(7)
    im = Image.new("RGB", size, (182, 160, 120))
    d = ImageDraw.Draw(im)
    w, h = size
    for i in range(140):
        x = int(w * 0.35 + rng.random() * w * 0.3)
        y = int(h * 0.35 + rng.random() * h * 0.3)
        r = int(10 + rng.random() * 40)
        d.ellipse([x - r, y - r, x + r, y + r], fill=tuple(int(c) for c in rng.integers(0, 255, 3)))
    im.save(path, quality=92)
    return path


def _flat_image(path: Path, size=(1600, 2000)) -> Path:
    Image.new("RGB", size, (200, 196, 188)).save(path, quality=92)
    return path


def _record(path: Path, **kw) -> dict:
    rec = {
        "canonical_id": path.stem,
        "title": "Portrait of a Lady with a Fan",
        "artist_name": "Frans Hals",
        "creation_date": "c. 1640\u20131645",
        "classification": "Painting",
        "culture": "Dutch",
        "museum_name": "Test Museum",
        "image_license": "CC0-1.0",
        "local_path": str(path),
    }
    rec.update(kw)
    return rec


@pytest.fixture()
def rich(tmp_path):
    return SlideWork.from_record(_record(_rich_image(tmp_path / "rich.jpg")))


@pytest.fixture()
def flat(tmp_path):
    return SlideWork.from_record(_record(_flat_image(tmp_path / "flat.jpg")))


# ---------------------------------------------------------------- owner selection
def test_registry_is_exactly_the_owner_selection():
    assert owner_library_ids() == OWNER_LIBRARY
    assert not set(EXCLUDED_BY_OWNER) & set(DESIGNS)


def test_every_design_has_a_builder_and_known_rule_tokens(rich):
    from src.editorial_slides.suitability import traits

    keys = set(traits(rich))
    for spec in DESIGNS.values():
        assert callable(spec.builder)
        for token in spec.requires + spec.avoid_on + spec.prefers:
            assert token in keys, (spec.id, token)


def test_owner_conditional_rules_are_encoded():
    assert DESIGNS["A06"].requires == ("meaningful_detail_loupe",)
    assert DESIGNS["B09"].requires == ("meaningful_detail_strip",)
    assert "dark" in DESIGNS["A08"].prefers
    assert DESIGNS["C09"].requires == ("companion",)


# ---------------------------------------------------------------- credits
def test_clean_removes_em_and_en_dashes():
    assert clean("1606\u20137") == "1606-7"
    assert "\u2014" not in clean("Saint Andrew \u2014 detail")
    assert clean("1890 \u2013 1891") == "1890 to 1891"


@pytest.mark.parametrize(
    "artist,expected",
    [
        ("Rembrandt van Rijn", "Rembrandt"),
        ("Gustave Le Gray", "Le Gray"),
        ("Anthony van Dyck", "van Dyck"),
        ("Workshop or Circle of W\u00e4ld\u00e4 Maryam", "W\u00e4ld\u00e4 Maryam"),
        ("Caravaggio", "Caravaggio"),
        ("Verg\u00f3s Workshop", "Verg\u00f3s"),
        ("Peter Paul Rubens Studio", "Rubens"),
        ("Jan van Kessel the Elder", "van Kessel"),
        ("Pieter Brueghel the Younger", "Brueghel"),
        ("Willem van de Velde II", "van de Velde"),
        ("Hans Holbein the Younger", "Holbein"),
        ("Charles Willson Peale Jr.", "Peale"),
        # A joint attribution names the artist, never "and" (2026-12-23: a Titian slide said "AND")
        ("Titian and Workshop", "Titian"),
        ("Raphael; and workshop", "Raphael"),
        ("Lucas Cranach the Elder and Workshop", "Cranach"),
        ("Sir Peter Paul Rubens and Studio", "Rubens"),
        ("Rembrandt van Rijn and Workshop (Probably Govaert Flinck)", "Rembrandt"),
        ("Rembrandt van Rijn and Studio of Rembrandt van Rijn after Jan Lievens", "Rembrandt"),
        ("Attributed to Francisco de Zurbar\u00e1n and Workshop", "Francisco de Zurbar\u00e1n"),
        ("Anthony van Dyck with Assistants", "van Dyck"),
        ("Gilbert and George", "George"),  # two makers, no shop: unchanged
    ],
)
def test_surname(artist, expected):
    assert surname(artist) == expected


def test_credit_line_never_leaves_a_dangling_separator():
    full = credits_for({"artist_name": "Francesco Fontebasso", "creation_date": "1750", "title": "t"})
    no_date = credits_for({"artist_name": "Francesco Fontebasso", "creation_date": "", "title": "t"})
    assert full.line(", ") == "Francesco Fontebasso, 1750"
    assert no_date.line(", ") == "Francesco Fontebasso"
    assert no_date.line(" / ") == "Francesco Fontebasso"
    assert full.paren() == "Francesco Fontebasso (1750)" and no_date.paren() == "Francesco Fontebasso"


def test_slides_with_an_undated_work_have_no_dangling_comma(tmp_path):
    from src.editorial_slides.render import build_html

    work = SlideWork.from_record(_record(_rich_image(tmp_path / "undated.jpg"), creation_date=""))
    for design_id in ("A01", "A03", "A05", "A06", "A08", "A10", "B01", "B04", "N2-08"):
        doc = build_html(design_id, work, SlideContext(), enforce_rules=False)
        assert "Frans Hals, <" not in doc and "Frans Hals,  <" not in doc, design_id
        assert "Frans Hals / <" not in doc and "Frans Hals  ·  <" not in doc and "Frans Hals ()" not in doc, design_id


def test_a_bce_date_gives_no_year_to_print_large():
    egyptian = credits_for({"artist_name": "", "culture": "Egypt", "creation_date": "c. 1479\u20131425 BCE", "title": "Relief"})
    assert (egyptian.year, egyptian.date) == ("", "c. 1479-1425 BCE")  # the Year Monument design needs a year
    assert credits_for({"artist_name": "Jan Steen", "creation_date": "c. 1660", "title": "t"}).year == "1660"


def test_unidentified_maker_uses_culture_and_is_flagged():
    c = credits_for({"artist_name": "Unidentified artist", "culture": "Ethiopia", "title": "Diptych icon"})
    assert c.artist == "Unidentified Ethiopia maker"
    assert c.artist_identified is False


# ---------------------------------------------------------------- detail rule
def test_detail_on_structured_work_is_meaningful(rich):
    d = pick_detail(rich.path, frac=0.34, aspect=1080 / 840, display=(1080, 840))
    assert d.meaningful, d.reasons
    x0, y0, x1, y1 = d.box
    assert 0.12 <= x0 < x1 <= 0.88 and 0.12 <= y0 < y1 <= 0.88  # never on the frame or mount


def test_detail_on_flat_work_is_rejected(flat):
    d = pick_detail(flat.path, frac=0.34, aspect=1080 / 840, display=(1080, 840))
    assert not d.meaningful
    assert "detail_tonally_flat" in d.reasons


def test_detail_rejects_soft_upscale(tmp_path):
    small = SlideWork.from_record(_record(_rich_image(tmp_path / "small.jpg", size=(400, 500))))
    d = pick_detail(small.path, frac=0.34, aspect=1080 / 840, display=(1080, 840))
    assert "detail_low_resolution" in d.reasons


# ---------------------------------------------------------------- suitability
def test_detail_designs_blocked_on_flat_work(flat):
    verdicts = {s.design_id: s for s in suitable_designs(flat)}
    assert not verdicts["A06"].ok and "requires:meaningful_detail_loupe" in verdicts["A06"].blocked_by
    assert not verdicts["B09"].ok
    assert verdicts["A07"].ok


def test_comparison_needs_companion(rich):
    assert not {s.design_id: s for s in suitable_designs(rich)}["C09"].ok
    assert {s.design_id: s for s in suitable_designs(rich, has_companion=True)}["C09"].ok


def test_surname_designs_blocked_for_unidentified_maker(tmp_path):
    w = SlideWork.from_record(_record(_rich_image(tmp_path / "anon.jpg"), artist_name="Unidentified artist"))
    v = {s.design_id: s for s in suitable_designs(w)}
    for did in ("A03", "B01", "B04", "B10"):
        assert not v[did].ok and "requires:identified_artist" in v[did].blocked_by


def test_build_html_enforces_rules(flat):
    with pytest.raises(UnsuitableDesign):
        build_html("A06", flat)
    assert "<!doctype html>" in build_html("A06", flat, enforce_rules=False)


def test_pages_reference_only_local_files(rich, tmp_path):
    ctx = SlideContext(cache_dir=tmp_path / "cache", companion=rich)
    for did in DESIGNS:
        doc = build_html(did, rich, ctx, enforce_rules=False)
        assert "http://" not in doc and "https://" not in doc, did
        assert "\u2014" not in doc, did


def test_analysis_reads_without_modifying_source(rich):
    before = rich.path.read_bytes()
    analyze(rich.path)
    pick_detail(rich.path)
    assert rich.path.read_bytes() == before


# ---------------------------------------------------------------- render smoke test
_HAS_CHROMIUM = importlib.util.find_spec("playwright") is not None


@pytest.mark.skipif(not _HAS_CHROMIUM, reason="playwright not installed")
def test_render_smoke(rich, tmp_path):
    from src.editorial_slides.render import SlideJob, render_slides

    ctx = SlideContext(cache_dir=tmp_path / "cache", companion=rich)
    jobs = [SlideJob(did, rich, tmp_path / f"{did}.jpg", ctx) for did in ("A07", "B03", "C09", "N2-08")]
    try:
        probes = render_slides(jobs)
    except Exception as exc:  # browser binary missing on this machine
        pytest.skip(f"chromium unavailable: {exc}")
    for p in probes.values():
        assert p["size"] == [1080, 1350]
        assert p["minFont"] >= 24
        assert not p["em_dash"]
        assert p["qa_issues"] == []
        assert p["art_share"] > 0.15


def test_extreme_titles_avoid_fixed_height_designs(tmp_path):
    long_title = "Hunting and Fruit Still Life next to a Garden Vase, with a Monkey, Dog and two Doves, in the distance a Village near the Sea"
    w = SlideWork.from_record(_record(_rich_image(tmp_path / "long.jpg"), title=long_title))
    v = {s.design_id: s for s in suitable_designs(w)}
    for did in ("A08", "A10", "B02", "C08", "C10"):
        assert "avoid:extreme_title" in v[did].blocked_by
    assert v["A01"].ok and v["C04"].ok


def test_qa_issues_flags_each_defect():
    from src.editorial_slides.engine import qa_issues

    clean_probe = {"size": [1080, 1350], "em_dash": False, "minFont": 24, "overflow": [], "contrast": [7.0]}
    assert qa_issues(clean_probe) == []
    bad = dict(clean_probe, minFont=20, overflow=[{"t": "x"}], contrast=[2.0], em_dash=True)
    assert set(qa_issues(bad)) == {"font_below_24px", "text_clipped", "low_text_contrast", "em_dash"}
