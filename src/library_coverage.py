"""Library coverage of pool topics (owner rule 2026-12-11).

Works come only from Artfolio's own library (``archive_tier = 'publish_ready'``). The
YouTube archive is a source of topics, angles and facts, never of works. A topic's
coverage is the number of publish_ready works the Studio selector qualifies for it (same
candidate search and topic checks as package generation, no image download).

* coverage counts primary works only (see ``count_coverage``);
* ``verified_ready`` when coverage >= the topic's ``min_works``; otherwise
  ``needs_research`` (the topic leaves the autopilot rotation);
* the autopilot additionally needs a full package (``PACKAGE_WORKS``) to produce it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from src.curatorial_relevance import required_primary_count

PACKAGE_WORKS = 6  # Studio carousel: cover + 5 inner works
COVERAGE_COUNT_CAP = 40


def topic_min_works(topic: Mapping[str, Any]) -> int:
    criteria = topic.get("selection_criteria") or {}
    try:
        return max(1, int(criteria.get("min_works") or 4))
    except (TypeError, ValueError):
        return 4


def count_coverage(topic: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]],
                   select: Callable[..., Any] | None = None) -> tuple[int, int]:
    """(primary, total) publish_ready works passing the selector's topic, rights and credit checks.

    Coverage is the primary count: a secondary-only match (a work that merely shares a
    word with the topic) cannot carry a package, and the editorial gate requires primary
    works and a primary cover.
    """
    if select is None:
        from src.curatorial_selector import _select_artworks_for_topic as select
    if not candidates:
        return 0, 0
    result = select(dict(topic), candidates=list(candidates), min_works=1, target_works=COVERAGE_COUNT_CAP,
                    download_images=False, fetch_live=False, prefer_cached=False, validate_local_images=False)
    primary = int((result.composition or {}).get("primary") or 0)
    return min(primary, len(result.selected)), len(result.selected)


def coverage_status(topic: Mapping[str, Any], coverage: int) -> str:
    return "verified_ready" if coverage >= topic_min_works(topic) else "needs_research"


def apply_coverage(topic: Mapping[str, Any], coverage: int, checked_at: str, *, total: int | None = None) -> dict[str, Any]:
    return {**topic, "library_coverage": int(coverage),
            "library_coverage_total": int(coverage if total is None else total),
            "library_coverage_checked_at": checked_at,
            "verification_status": coverage_status(topic, coverage)}


def rotation_eligible(topic: Mapping[str, Any]) -> bool:
    """A topic the autopilot may try: library-verified and able to fill a package.

    Topics never measured (no ``library_coverage``) are not eligible: coverage is checked
    before a topic enters the rotation, never assumed.

    A topic with an ``autopilot_hold`` reason in the tracked pool is never eligible, whatever
    its coverage: the owner reviews it first (owner decision 2026-12-13, curator layer 1c
    recoveries with weak works). The nightly overlay does not carry this field, so a coverage
    refresh cannot lift the hold; only removing it from the pool does.
    """
    if topic.get("autopilot_hold"):
        return False
    coverage = topic.get("library_coverage")
    total = topic.get("library_coverage_total", coverage)
    return (topic.get("verification_status") == "verified_ready" and isinstance(coverage, int)
            and isinstance(total, int) and total >= PACKAGE_WORKS
            and coverage >= required_primary_count(PACKAGE_WORKS))


# ------------------------------------------------------------------ nightly overlay
# The nightly library job re-measures coverage as the library grows. It writes the result to a
# git-ignored overlay instead of rewriting data/curatorial_topic_pool.json, so the tracked pool
# stays clean for pulls and PRs. The autopilot reads the pool through ``apply_coverage_overlay``.
OVERLAY_FIELDS = ("library_coverage", "library_coverage_total", "library_coverage_checked_at",
                  "verification_status")


def overlay_entry(topic: Mapping[str, Any]) -> dict[str, Any]:
    return {field: topic.get(field) for field in OVERLAY_FIELDS}


def apply_coverage_overlay(pool: Sequence[Mapping[str, Any]],
                           overlay: Mapping[str, Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Pool topics with newer overlay measurements merged in.

    An entry wins only when its ``library_coverage_checked_at`` is newer than the pool's own
    measurement, so a fresh manual ``refresh_library_coverage.py --apply`` is never undone
    by an older nightly result. Unknown topics in the overlay are ignored.
    """
    out = []
    for topic in pool:
        entry = (overlay or {}).get(str(topic.get("topic_id")))
        if entry and str(entry.get("library_coverage_checked_at") or "") > str(
                topic.get("library_coverage_checked_at") or ""):
            topic = {**topic, **{k: entry[k] for k in OVERLAY_FIELDS if k in entry}}
        out.append(dict(topic))
    return out
