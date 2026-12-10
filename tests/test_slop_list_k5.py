"""Owner decision K5 (PREF-021, 2026-12-09): the banned-term list keeps real AI cliches, drops
neutral function phrases and words with real literal uses; unclear terms stay listed."""

from __future__ import annotations

import pytest

from src.carousel_copy import (
    OWNER_REMOVED_SLOP_TERMS,
    OWNER_UNCERTAIN_SLOP_TERMS,
    _load_slop_rules,
    find_slop_violations,
)

KEPT_CLICHES = ("meticulous", "testament to", "tapestry", "profound", "delve")


def _listed() -> set[str]:
    return {term for term, _ in _load_slop_rules()[0]}


@pytest.mark.parametrize("term", KEPT_CLICHES)
def test_real_ai_cliches_stay_banned(term):
    assert term in _listed()
    assert f"ai_slop:{term}" in find_slop_violations(f"A {term} sentence about the painting.")


@pytest.mark.parametrize("term", sorted(OWNER_REMOVED_SLOP_TERMS))
def test_removed_terms_no_longer_block(term):
    assert term not in _listed()
    assert not [v for v in find_slop_violations(f"The scene shows {term} near the river.") if v == f"ai_slop:{term}"]


def test_owner_examples_are_removed_with_a_reason():
    for term in ("in order to", "journey", "realm"):
        assert term in OWNER_REMOVED_SLOP_TERMS
    assert all(len(reason) > 15 for reason in OWNER_REMOVED_SLOP_TERMS.values())


def test_uncertain_terms_stay_listed():
    assert OWNER_UNCERTAIN_SLOP_TERMS
    assert set(OWNER_UNCERTAIN_SLOP_TERMS) <= _listed()
    assert not set(OWNER_UNCERTAIN_SLOP_TERMS) & set(OWNER_REMOVED_SLOP_TERMS)


def test_literal_title_words_pass():
    text = "In Rama's Journey the prince leaves the realm; a groom is mending the harness."
    assert find_slop_violations(text) == []
