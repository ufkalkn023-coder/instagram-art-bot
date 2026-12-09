"""Publish-queue gate for Studio packages (Artfolio 1.0 closure, owner decision 2026-12-07).

A package may reach the publish queue only when a fresh re-validation at approval time
shows it is not in one of the blocked editorial states:

* ``technical_failed``  - carousel preflight failed,
* ``editorial_blocked`` - the editorial quality gate failed,
* ``awaiting_model``    - the copy is still a deterministic template (no model copy and no
  human-written copy).

A caption fact error (``src.caption_fact_check``: date or century mismatch, wrong artist,
dropped attribution qualifier, leaked system note) also yields ``editorial_blocked``;
unverified claims are reported in ``caption_fact_check`` and never block.

Stored labels (``production.editorial_status``) are never trusted on their own: the
decision is recomputed from the manifest after ``approve_package`` has re-run preflight
and the editorial gate. Copy edited by hand counts as ready only after that re-validation
passed on the edited text; the edit itself always resets the package to
"re-validation required".
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.autonomous_production import classify_package
from src.caption_fact_check import check_caption_facts

BLOCKED_EDITORIAL_STATUSES = frozenset({"awaiting_model", "editorial_blocked", "technical_failed"})


def manual_copy_pending(manifest: Mapping[str, Any]) -> bool:
    manual = manifest.get("manual_copy")
    return isinstance(manual, Mapping) and not manual.get("revalidated")


def judge_review_flags(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Selection-judge review flag (owner decision 2026-12-09): information only.

    It is reported next to the gate decision and never changes ``passed`` or the blocking
    statuses; publishing stays a human approval.
    """
    audit = manifest.get("selection_audit") if isinstance(manifest.get("selection_audit"), Mapping) else {}
    judge = (audit or {}).get("judge")
    if not isinstance(judge, Mapping) or not judge.get("enabled"):
        return {"needs_human_review": False, "reasons": [], "source": None}
    return {
        "needs_human_review": bool(judge.get("needs_human_review")),
        "reasons": [str(r) for r in judge.get("review_reasons") or []],
        "source": "selection_judge",
    }


def evaluate_publish_gate(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Gate decision for a manifest whose ``preflight`` and ``editorial_quality`` are fresh."""
    readiness = classify_package(manifest, model_policy="enabled")
    preflight_ok = readiness["technical_status"] == "passed"
    editorial_ok = bool(readiness["editorial_qa_passed"])
    model_copy = readiness["model_status"] == "used"
    manual = manifest.get("manual_copy") if isinstance(manifest.get("manual_copy"), Mapping) else None

    # Evaluate each blocking condition on its own: the single editorial_status label hides
    # a template caption behind needs_research, which must still keep it out of the queue.
    blocked: list[str] = []
    if not preflight_ok:
        blocked.append("technical_failed")
    fact_check = check_caption_facts(manifest).to_dict()
    if not editorial_ok or fact_check["errors"]:
        blocked.append("editorial_blocked")
    if not model_copy and manual is None:
        blocked.append("awaiting_model")

    if blocked:
        status = blocked[0]
    elif not model_copy:
        status = "manual_copy_revalidated"
    else:
        status = readiness["editorial_status"]
    production = manifest.get("production") if isinstance(manifest.get("production"), Mapping) else {}
    return {
        "passed": not blocked,
        "editorial_status": status,
        "blocking_statuses": blocked,
        "stored_editorial_status": (production or {}).get("editorial_status"),
        "copy_origin": "manual" if manual is not None else readiness["copy_origin"],
        "model_status": readiness["model_status"],
        "review_flags": judge_review_flags(manifest),
        "caption_fact_check": fact_check,
    }
