"""Cover headline font pool: sans-serif only, no monospace, no hairline display faces.

Owner decision 2026-12-10: harvested design-library fonts may set a cover headline only when
they are sans-serif (Google Fonts category), not monospaced (checked on the font file, so a
"Sans Serif" entry like Rubik Mono One is still caught) and heavy enough at the smallest
headline size. Italic connector accents use the headline font's own italic, never a serif
accent face. A font pinned for a package is kept across Studio re-renders.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.cover_lab.artwork_analysis import analyze_artwork
from src.cover_lab.artwork_bridge import ArtworkLibraryBridge
from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.paths import resolve_cover_lab_paths
from src.cover_lab.renderer import CoverRenderEngine
from src.design_harvest.cover_lab_bridge import DesignLibraryCoverBridge, DesignLibraryEnrichment
from src.design_harvest.headline_fonts import (
    HEADLINE_FONT_ALLOWLIST,
    MIN_HEADLINE_STEM_PX,
    headline_font_verdict,
    nearest_headline_font,
)


_FONTS = Path(__file__).resolve().parents[2] / "assets" / "cover_lab" / "fonts"


def _rec(title: str, file: str, category: str, families: tuple[str, ...] = ("quiet_editorial",)) -> dict:
    return {"record_id": f"test:{title}", "title": title, "local_file_path": str(_FONTS / file),
            "composition_features": {"category": category}, "compatible_families": list(families),
            "source_platform": "test"}


# Synthetic library from bundled OFL fonts (tests never read the real design library).
LIBRARY = [
    _rec("Newsreader", "Newsreader-Regular.ttf", "Serif"),
    _rec("IBM Plex Mono", "IBMPlexMono-Regular.ttf", "Monospace"),
    _rec("Space Mono", "SpaceMono-Regular.ttf", "Sans Serif"),  # mislabelled: monospaced glyphs
    _rec("Bebas Neue", "BebasNeue-Regular.ttf", "Display"),
    _rec("Cormorant Hairline", "CormorantGaramond-Variable.ttf", "Sans Serif"),  # thin strokes
    _rec("Schibsted Grotesk", "SchibstedGrotesk-Regular.ttf", "Sans Serif"),
    _rec("Hanken Grotesk", "HankenGrotesk-Regular.ttf", "Sans Serif"),
    _rec("Archivo", "Archivo-Regular.ttf", "Sans Serif", ("bold_statement",)),
    _rec("Familjen Grotesk", "FamiljenGrotesk-Regular.ttf", "Sans Serif"),
]
BY_TITLE = {r["title"]: r for r in LIBRARY}


@pytest.fixture
def bridge(monkeypatch):
    br = DesignLibraryCoverBridge.__new__(DesignLibraryCoverBridge)
    monkeypatch.setattr(
        br, "_query_ready",
        lambda *, category, family_id, limit=40: [dict(r) for r in LIBRARY] if category == "font_family" else [],
    )
    return br


@pytest.mark.parametrize(
    ("title", "reason"),
    [
        ("Newsreader", "serif"),
        ("IBM Plex Mono", "monospace"),
        ("Space Mono", "monospace"),
        ("Bebas Neue", "not_sans_serif"),
        ("Cormorant Hairline", "too_thin"),
    ],
)
def test_ineligible_headline_fonts(title: str, reason: str) -> None:
    # Labelled with an allowlisted name: being on the list never overrides a safety check.
    assert headline_font_verdict(dict(BY_TITLE[title], title="Inter")) == (False, reason)


@pytest.mark.parametrize("title", ["Schibsted Grotesk", "Hanken Grotesk", "Archivo"])
def test_eligible_headline_fonts(title: str) -> None:
    assert headline_font_verdict(BY_TITLE[title]) == (True, "ok")


def test_stem_floor_sits_between_hairline_and_regular_grotesk() -> None:
    from src.design_harvest.headline_fonts import font_metrics

    assert font_metrics(BY_TITLE["Cormorant Hairline"]["local_file_path"])["stem_px"] < MIN_HEADLINE_STEM_PX
    assert font_metrics(BY_TITLE["Hanken Grotesk"]["local_file_path"])["stem_px"] >= MIN_HEADLINE_STEM_PX


def test_pick_enrichment_only_returns_eligible_headline_fonts(bridge) -> None:
    ds = CoverDesignSystem.load()
    picked = set()
    for comp_id, comp in ds.compositions.items():
        for seed in range(4):
            enr = bridge.pick_enrichment(family_id=comp.family_id, composition_id=comp_id, seed=f"s{seed}")
            assert enr.font_asset is not None
            assert headline_font_verdict(enr.font_asset)[0], (comp_id, enr.font_asset["title"])
            picked.add(enr.font_asset["title"])
    assert picked <= HEADLINE_FONT_ALLOWLIST


def test_pinned_headline_font_is_used_and_ineligible_pin_is_refused(bridge) -> None:
    enr = bridge.pick_enrichment(family_id="quiet_editorial", composition_id="qe_asym_margin_essay",
                                 seed="x", pinned_font_title="Archivo")
    assert enr.font_asset["title"] == "Archivo"
    with pytest.raises(ValueError):
        bridge.pick_enrichment(family_id="quiet_editorial", composition_id="qe_asym_margin_essay",
                               seed="x", pinned_font_title="Newsreader")


def test_nearest_sans_for_ineligible_font_is_eligible_and_stable() -> None:
    for title in ("Newsreader", "IBM Plex Mono", "Space Mono", "Cormorant Hairline"):
        first = nearest_headline_font(BY_TITLE[title], LIBRARY, prefer_family="quiet_editorial")
        again = nearest_headline_font(BY_TITLE[title], LIBRARY, prefer_family="quiet_editorial")
        assert first["title"] == again["title"] != title
        assert headline_font_verdict(first)[0]
        assert "quiet_editorial" in first["compatible_families"]


def test_studio_selection_accepts_only_eligible_headline_font(bridge) -> None:
    from src.studio.cover_lab_adapter import SELECTION_KEYS, StudioCoverDesigner

    assert "headline_font" in SELECTION_KEYS
    designer = StudioCoverDesigner()
    designer.service._design_bridge = bridge
    try:
        assert designer.validate_selection({"headline_font": "Archivo"}) == {"headline_font": "Archivo"}
        with pytest.raises(ValueError):
            designer.validate_selection({"headline_font": "Newsreader"})
    finally:
        designer.close()


@pytest.fixture(scope="module")
def italic_cover():
    ds = CoverDesignSystem.load()
    art = ArtworkLibraryBridge().search(query="", local_only=True, limit=1)[0]
    trimmed, prof = analyze_artwork(art.local_path)
    brief = CreativeDirector(ds).direct(
        topic_title="Antwerp in Myth", headline_override="Antwerp in Myth, Stone, and Winter Ice",
        artwork=art, visual_profile=prof, forced_composition_id="qe_asym_margin_essay",
    )
    return ds, art, trimmed, prof, brief


def test_italic_connectors_use_headline_font_without_design_library(tmp_path: Path, italic_cover) -> None:
    ds, art, trimmed, prof, brief = italic_cover
    with CoverRenderEngine(ds) as engine:
        result = engine.render(brief=brief, artwork=art, output_png=tmp_path / "a.png",
                               visual_profile=prof, trimmed_image=trimmed)
    probe = result.dom_metrics["font_probe"]
    display = ds.typography_pairings[brief.typography_id].display_family
    assert probe["italic_accents"], "expected italic connector spans in this headline"
    for acc in probe["italic_accents"]:
        assert acc["style"] == "italic"
        assert acc["family"].strip('"').startswith(display), acc


def test_italic_connectors_use_design_library_headline_font(tmp_path: Path, italic_cover) -> None:
    ds, art, trimmed, prof, brief = italic_cover
    font_file = resolve_cover_lab_paths().fonts_dir / "Archivo-Regular.ttf"
    enrichment = DesignLibraryEnrichment(
        font_asset={"local_file_path": str(font_file), "title": "ProbeFace", "record_id": "test"}
    )
    with CoverRenderEngine(ds) as engine:
        result = engine.render(brief=brief, artwork=art, output_png=tmp_path / "b.png",
                               visual_profile=prof, trimmed_image=trimmed, enrichment=enrichment)
    probe = result.dom_metrics["font_probe"]
    assert probe["italic_accents"]
    for acc in probe["italic_accents"]:
        assert acc["style"] == "italic"
        assert acc["family"].strip('"').startswith("DL_ProbeFace"), acc


def test_family_without_curated_sans_falls_back_to_curated_editorial_sans(monkeypatch) -> None:
    """quiet_editorial's curated list is all serif; its headline font must then come from the
    allowlist, never from a merely compatible face."""
    library = [
        _rec("Familjen Grotesk", "FamiljenGrotesk-Regular.ttf", "Sans Serif", ("quiet_editorial",)),  # not curated
        _rec("Hanken Grotesk", "HankenGrotesk-Regular.ttf", "Sans Serif", ("color_block",)),  # curated elsewhere
        _rec("Newsreader", "Newsreader-Regular.ttf", "Serif", ("quiet_editorial",)),
    ]
    br = DesignLibraryCoverBridge.__new__(DesignLibraryCoverBridge)
    monkeypatch.setattr(br, "_query_ready", lambda *, category, family_id, limit=40:
                        [dict(r) for r in library] if category == "font_family" else [])
    for seed in range(8):
        enr = br.pick_enrichment(family_id="quiet_editorial", composition_id="qe_asym_margin_essay", seed=str(seed))
        assert enr.font_asset["title"] == "Hanken Grotesk"
    tiers = br.headline_font_candidates("quiet_editorial")
    assert [f["title"] for f in tiers] == ["Hanken Grotesk"]
    assert nearest_headline_font(library[2], tiers)["title"] == "Hanken Grotesk"


# ---- 2026-12-10 (b): stroke contrast floor; locked compositions with serif type --------------


@pytest.mark.parametrize("title,file", [("Gilda Display", "GildaDisplay-Regular.ttf"),
                                        ("Bodoni Moda", "BodoniModa-Variable.ttf")])
def test_high_contrast_faces_are_excluded_even_when_labelled_sans(title: str, file: str) -> None:
    """Italiana-like faces: thin hairlines against thick stems read as fashion display, not headline sans."""
    from src.design_harvest.headline_fonts import MIN_STROKE_CONTRAST_RATIO, font_metrics

    rec = _rec("Instrument Sans", file, "Sans Serif")  # allowlisted name on a high-contrast file
    assert font_metrics(rec["local_file_path"])["stroke_contrast"] < MIN_STROKE_CONTRAST_RATIO
    assert headline_font_verdict(rec) == (False, "high_contrast")


def test_low_contrast_grotesks_pass_the_contrast_floor() -> None:
    from src.design_harvest.headline_fonts import MIN_STROKE_CONTRAST_RATIO, font_metrics

    for title in ("Schibsted Grotesk", "Hanken Grotesk", "Archivo"):
        assert font_metrics(BY_TITLE[title]["local_file_path"])["stroke_contrast"] >= MIN_STROKE_CONTRAST_RATIO


def test_every_typography_display_family_is_classified() -> None:
    from src.design_harvest.headline_fonts import display_family_is_sans

    ds = CoverDesignSystem.load()
    for typo in ds.typography_pairings.values():
        display_family_is_sans(typo.display_family)  # KeyError for an unclassified family
    assert display_family_is_sans("Oswald") is True
    assert display_family_is_sans("Bebas Neue") is True
    for serif in ("Playfair Display", "Gloock", "Bodoni Moda", "Space Mono"):
        assert display_family_is_sans(serif) is False


def _locked_render(tmp_path: Path, typography_id: str, name: str):
    ds = CoverDesignSystem.load()
    art = ArtworkLibraryBridge().search(query="", local_only=True, limit=1)[0]
    trimmed, prof = analyze_artwork(art.local_path)
    brief = CreativeDirector(ds).direct(topic_title="Quiet Rooms", artwork=art, visual_profile=prof,
                                        forced_composition_id="nm_inline_rebus", forced_typography_id=typography_id)
    assert brief.typography_id == typography_id
    enrichment = DesignLibraryEnrichment(font_asset={
        "local_file_path": str(resolve_cover_lab_paths().fonts_dir / "Archivo-Regular.ttf"),
        "title": "ProbeFace", "record_id": "test"})
    with CoverRenderEngine(ds) as engine:
        return engine.render(brief=brief, artwork=art, output_png=tmp_path / f"{name}.png",
                             visual_profile=prof, trimmed_image=trimmed, enrichment=enrichment)


def test_locked_composition_with_serif_type_takes_the_sans_headline_font(tmp_path: Path) -> None:
    result = _locked_render(tmp_path, "playfair_source_sans", "serif")
    families = result.dom_metrics["font_probe"]["computed_families"]
    assert families and all(f.strip('"').startswith("DL_ProbeFace") for f in families), families
    assert result.qa_report.technical_passed, result.qa_report.blocking_failures


def test_locked_composition_with_sans_type_keeps_its_own_voice(tmp_path: Path) -> None:
    result = _locked_render(tmp_path, "oswald_spacemono_ledger", "sans")
    families = result.dom_metrics["font_probe"]["computed_families"]
    assert families and not any("DL_ProbeFace" in f for f in families), families



# ---- 2026-12-10 (c): hand-picked allowlist --------------------------------------------------


def test_allowlist_is_the_owner_list() -> None:
    assert HEADLINE_FONT_ALLOWLIST == frozenset({
        "IBM Plex Sans", "DM Sans", "Hanken Grotesk", "Commissioner", "Libre Franklin", "Jost",
        "Bricolage Grotesque", "Inter", "Work Sans", "Instrument Sans", "Archivo", "Schibsted Grotesk",
    })


@pytest.mark.parametrize("title,file", [("Familjen Grotesk", "FamiljenGrotesk-Regular.ttf"),
                                        ("Russo One", "HankenGrotesk-Regular.ttf"),
                                        ("League Gothic", "HankenGrotesk-Regular.ttf")])
def test_font_outside_allowlist_is_refused_even_when_it_measures_fine(title: str, file: str) -> None:
    assert headline_font_verdict(_rec(title, file, "Sans Serif")) == (False, "not_allowlisted")


def test_allowlist_keeps_the_measured_safety_checks() -> None:
    # An allowlisted title on a hairline file is still refused by the stem floor.
    assert headline_font_verdict(_rec("Inter", "CormorantGaramond-Variable.ttf", "Sans Serif")) == (False, "too_thin")


def test_pick_never_returns_a_font_outside_the_allowlist(monkeypatch) -> None:
    library = [
        _rec("Familjen Grotesk", "FamiljenGrotesk-Regular.ttf", "Sans Serif", ("quiet_editorial", "color_block")),
        _rec("Hanken Grotesk", "HankenGrotesk-Regular.ttf", "Sans Serif", ("color_block",)),
        _rec("Schibsted Grotesk", "SchibstedGrotesk-Variable.ttf", "Sans Serif", ("quiet_editorial",)),
    ]
    br = DesignLibraryCoverBridge.__new__(DesignLibraryCoverBridge)
    monkeypatch.setattr(br, "_query_ready", lambda *, category, family_id, limit=40:
                        [dict(r) for r in library] if category == "font_family" else [])
    ds = CoverDesignSystem.load()
    for comp_id, comp in ds.compositions.items():
        for seed in range(3):
            title = br.pick_enrichment(family_id=comp.family_id, composition_id=comp_id, seed=str(seed)).font_asset["title"]
            assert title in HEADLINE_FONT_ALLOWLIST, (comp_id, title)
    with pytest.raises(ValueError):
        br.find_headline_font("Familjen Grotesk")
