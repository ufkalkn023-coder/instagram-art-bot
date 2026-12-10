"""Owner decision K2 (2026-12-09): no ornament is drawn over the original artwork.

The sy_generative_form family (geometric forms and rings computed over the painting) is not
selectable in Cover Lab. Code-level only: the design system JSON and the design library
database are not changed.
"""

from __future__ import annotations

import pytest

from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem, disabled_cover_families

from tests.cover_lab.test_creative_director_and_diversity import _sample_artwork, _sample_profile

DISABLED = "sy_generative_form"


@pytest.fixture(scope="module")
def ds() -> CoverDesignSystem:
    return CoverDesignSystem.load()


def test_generative_form_is_disabled_by_owner_decision(ds: CoverDesignSystem) -> None:
    assert DISABLED in disabled_cover_families()
    # The family stays in the design system (data untouched); only selection skips it.
    assert DISABLED in ds.families
    assert ds.compositions_for_family(DISABLED)
    assert all(c.family_id != DISABLED for c in ds.selectable_compositions())


def test_director_never_picks_a_disabled_family(ds: CoverDesignSystem) -> None:
    director = CreativeDirector(ds)
    options = director.direct_multiple_options(
        topic_title="Measuring Light in a Quiet Room",
        description="analytical experimental conceptual modern avant garde",
        artwork=_sample_artwork(),
        visual_profile=_sample_profile(),
        count=8,
    )
    assert options and all(o.family_id != DISABLED for o in options)


def test_forcing_a_disabled_composition_or_family_is_ignored(ds: CoverDesignSystem) -> None:
    director = CreativeDirector(ds)
    for kwargs in ({"forced_composition_id": "sy_iris_rings"}, {"forced_family_id": DISABLED}):
        brief = director.direct(
            topic_title="Rings of Light",
            artwork=_sample_artwork(),
            visual_profile=_sample_profile(),
            **kwargs,
        )
        assert brief.family_id != DISABLED


def test_catalog_and_studio_selection_reject_the_disabled_family() -> None:
    from src.studio.cover_lab_adapter import StudioCoverDesigner

    ds = CoverDesignSystem.load()
    lab = StudioCoverDesigner(type("S", (), {"ds": ds, "list_catalog": lambda self: {}})())
    with pytest.raises(ValueError, match="disabled"):
        lab.validate_selection({"family_id": DISABLED})
    with pytest.raises(ValueError, match="disabled"):
        lab.validate_selection({"composition_id": "sy_zoom_tunnel"})


def test_env_cannot_re_enable_but_can_add_families(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARTFOLIO_COVER_DISABLED_FAMILIES", "color_block")
    assert {DISABLED, "color_block"} <= disabled_cover_families()
