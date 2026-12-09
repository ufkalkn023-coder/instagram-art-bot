"""The Studio header must not show a plain 'Editoryal 100/100' when the package is blocked.

A caption fact error (editorial_blocked) or a selection-judge review flag has to be visible
in the header badge and the package list (UI fix, launch prep 2026-12-09).
"""

from __future__ import annotations

from src.studio.html import render_studio_html


def test_header_badge_uses_one_editorial_state_helper() -> None:
    html = render_studio_html()
    assert "function editorialState(pkg)" in html
    # Fact errors block, the judge flag only warns; both are spelled out in the badge.
    assert "BLOKLU: caption olgu hatası" in html
    assert "Hakem: inceleme gerekli" in html
    # Header and list both derive from the helper, not from editorial_quality alone.
    assert html.count("editorialState(") >= 3
    assert "Editoryal: ${eq.score}/100" not in html


def test_headline_candidates_are_listed_with_a_use_button() -> None:
    html = render_studio_html()
    assert "editor.headline_candidates" in html
    assert "Başlık adayları" in html
    # Choosing a candidate fills the existing headline edit field; saving stays a manual step.
    assert 'data-use-headline' in html and 'getElementById("edit-headline")' in html
