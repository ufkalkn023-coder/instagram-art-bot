"""Carousel planning for the editorial slide library: roles, one creative direction, no repeats."""
from __future__ import annotations

import pytest

from src.editorial_slides.registry import DESIGNS
from src.editorial_slides.sequence import (
    ADAPTIVE,
    CROPS_WHOLE_WORK,
    ROLE_CLOSER,
    ROLE_DETAIL,
    ROLE_MIDDLE,
    ROLE_OPENER,
    SlotInput,
    plan_carousel,
)


def _traits(**kw) -> dict:
    t = {
        "identified_artist": True,
        "surname_fits": True,
        "year": True,
        "companion": False,
        "meaningful_detail_loupe": False,
        "meaningful_detail_strip": False,
        "very_wide": False,
        "wide": False,
        "portrait": True,
        "dark": False,
        "bright": False,
        "monochrome": False,
        "colourful": True,
        "short_title": True,
        "very_long_title": False,
        "extreme_title": False,
        "_detail": {
            "loupe": {"energy_ratio": 1.0, "meaningful": False},
            "strip": {"energy_ratio": 1.0, "meaningful": False},
        },
    }
    t.update(kw)
    return t


def _detail_traits(ratio: float = 1.6) -> dict:
    return _traits(
        meaningful_detail_loupe=True,
        meaningful_detail_strip=True,
        _detail={
            "loupe": {"energy_ratio": ratio, "meaningful": True},
            "strip": {"energy_ratio": ratio, "meaningful": True},
        },
    )


def _slots(n: int, *, kind: str = "Oil on canvas", year: int | None = 1650, **traits) -> list[SlotInput]:
    return [SlotInput(cid=f"w{i}", traits=_traits(**traits), kind=kind, year=year) for i in range(n)]


def test_roles_follow_the_carousel_rhythm():
    slots = _slots(5)
    slots[2] = SlotInput(cid="w2", traits=_detail_traits(), kind="Oil on canvas", year=1650)
    plan = plan_carousel(slots, seed="topic-a")
    roles = [s.role for s in plan.slots]
    assert roles[0] == ROLE_OPENER
    assert roles[-1] == ROLE_CLOSER
    assert roles[2] == ROLE_DETAIL
    assert roles.count(ROLE_DETAIL) == 1
    assert set(roles[1:-1]) <= {ROLE_MIDDLE, ROLE_DETAIL}
    assert plan.slots[2].design_id in {"A06", "B09", "B06", "C10"}


def test_detail_role_only_when_a_middle_work_has_a_meaningful_detail():
    plan = plan_carousel(_slots(5), seed="topic-a")
    assert ROLE_DETAIL not in [s.role for s in plan.slots]
    chosen = {s.design_id for s in plan.slots}
    assert not chosen & {"A06", "B09"}  # owner: only when the detail is good


def test_strongest_detail_wins_and_ends_never_take_the_detail_role():
    slots = [
        SlotInput(cid="w0", traits=_detail_traits(3.0)),
        SlotInput(cid="w1", traits=_detail_traits(1.3)),
        SlotInput(cid="w2", traits=_detail_traits(2.2)),
        SlotInput(cid="w3", traits=_traits()),
        SlotInput(cid="w4", traits=_detail_traits(4.0)),
    ]
    plan = plan_carousel(slots, seed="s")
    assert [s.role for s in plan.slots] == [ROLE_OPENER, ROLE_MIDDLE, ROLE_DETAIL, ROLE_MIDDLE, ROLE_CLOSER]


def test_no_design_repeats_within_a_carousel():
    for n in (3, 5, 7):
        plan = plan_carousel(_slots(n), seed=f"seed-{n}")
        ids = [s.design_id for s in plan.slots]
        assert None not in ids
        assert len(set(ids)) == len(ids)


def test_one_creative_direction_plus_adaptive_bridges():
    plan = plan_carousel(_slots(6), seed="direction")
    families = {DESIGNS[s.design_id].family for s in plan.slots}
    assert families <= {plan.family, ADAPTIVE}


@pytest.mark.parametrize(
    "kind, year, family",
    [
        ("Woodblock print; ink and color on paper", 1830, "museum_catalogue"),
        ("Bronze sculpture", 1500, "museum_catalogue"),
        ("Oil on panel", 1640, "art_book"),
        ("Oil on canvas", 1925, "contemporary_editorial"),
    ],
)
def test_direction_follows_the_works(kind, year, family):
    plan = plan_carousel(_slots(5, kind=kind, year=year), seed="any")
    assert plan.family == family


def test_plan_is_deterministic_but_varies_between_carousels():
    slots = _slots(5)
    first = plan_carousel(slots, seed="same")
    assert plan_carousel(slots, seed="same") == first
    variants = {tuple(s.design_id for s in plan_carousel(slots, seed=f"topic-{i}").slots) for i in range(8)}
    assert len(variants) > 1


def test_rule_blocked_designs_are_never_chosen():
    slots = _slots(6, identified_artist=False, surname_fits=False, year=False)
    for seed in ("a", "b", "c", "d"):
        plan = plan_carousel(slots, seed=seed)
        chosen = {s.design_id for s in plan.slots}
        assert not chosen & {"A03", "B01", "B04", "B10", "B02", "A06", "B09"}


def test_multi_panel_works_are_never_cropped():
    slots = [SlotInput(cid=f"w{i}", traits=_traits(), kind="Oil on panel", year=1480, multi_panel=True) for i in range(6)]
    for seed in ("a", "b", "c", "d", "e", "f"):
        plan = plan_carousel(slots, seed=seed)
        for slot in plan.slots:
            assert not set(slot.candidates) & CROPS_WHOLE_WORK


def test_comparison_design_is_never_used_without_a_companion():
    for seed in ("a", "b", "c"):
        plan = plan_carousel(_slots(7, kind="Bronze sculpture"), seed=seed)
        assert all("C09" not in s.candidates for s in plan.slots)


def test_pinned_designs_are_kept_and_not_reused():
    slots = _slots(5)
    base = plan_carousel(slots, seed="pin")
    pinned = {0: base.slots[0].design_id, 4: base.slots[4].design_id}
    replan = plan_carousel(slots, seed="other-seed", pinned=pinned)
    assert replan.slots[0].design_id == pinned[0]
    assert replan.slots[4].design_id == pinned[4]
    middle = {s.design_id for s in replan.slots[1:4]}
    assert not middle & set(pinned.values())


def test_candidates_are_fallbacks_in_rank_order_without_the_chosen_designs_of_other_slots():
    plan = plan_carousel(_slots(5), seed="fallbacks")
    chosen = [s.design_id for s in plan.slots]
    for idx, slot in enumerate(plan.slots):
        others = set(chosen[:idx] + chosen[idx + 1:])
        assert slot.candidates[0] == slot.design_id
        assert len(slot.candidates) > 1
        assert not set(slot.candidates) & others


def test_unsuitable_everywhere_gives_no_design():
    # extreme titles plus an unidentified, undated maker still leave several designs; but a
    # slot whose traits block every design must say so instead of inventing one.
    blocked_all = _traits(identified_artist=False, surname_fits=False, year=False)
    plan = plan_carousel([SlotInput(cid="x", traits=blocked_all)], seed="x", allowed=frozenset({"A03"}))
    assert plan.slots[0].design_id is None
    assert plan.slots[0].candidates == ()


def test_per_work_blocked_designs_are_never_planned():
    from src.editorial_slides.sequence import SURNAME_DESIGNS

    slots = [SlotInput(cid=f"w{i}", traits=_traits(), kind="Ink on silk", year=1650, blocked=SURNAME_DESIGNS)
             for i in range(6)]
    for seed in ("a", "b", "c", "d"):
        for slot in plan_carousel(slots, seed=seed).slots:
            assert not set(slot.candidates) & SURNAME_DESIGNS


def test_typographic_bridge_is_not_used_on_very_wide_works():
    slots = [SlotInput(cid=f"w{i}", traits=_traits(very_wide=True, wide=True, portrait=False), kind="Ink on paper",
                       year=1650) for i in range(6)]
    for seed in ("a", "b", "c", "d", "e"):
        for slot in plan_carousel(slots, seed=seed).slots:
            assert "N2-08" not in slot.candidates


def test_recently_used_designs_give_way_to_fresh_ones():
    slots = _slots(5)
    base = plan_carousel(slots, seed="fresh")
    recent = {s.design_id: 2 for s in base.slots}
    again = plan_carousel(slots, seed="fresh", recent=recent)
    assert again.family == base.family  # freshness never changes the creative direction
    changed = sum(a.design_id != b.design_id for a, b in zip(again.slots, base.slots))
    assert changed >= 2
    assert len({s.design_id for s in again.slots}) == len(again.slots)
