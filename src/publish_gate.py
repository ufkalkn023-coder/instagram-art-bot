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
    """Selection-judge review flag.

    It never changes the gate's ``passed`` or blocking statuses. Since round 4 (owner brief
    2026-12-09) it does decide approvability: see ``approval_blockers``.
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


# Round 4 (owner brief 2026-12-09): approvability = the publish gate AND the selection judge.
# The gate may still pass; a judge "off-topic" or "unsure" verdict makes the package
# "review required" until the owner writes a reason.
MIN_OVERRIDE_REASON_CHARS = 15


def review_override_valid(manifest: Mapping[str, Any]) -> bool:
    """An owner override counts only for the judge findings it was written against."""
    override = manifest.get("review_override")
    if not isinstance(override, Mapping):
        return False
    reason = str(override.get("reason") or "").strip()
    if len(reason) < MIN_OVERRIDE_REASON_CHARS:
        return False
    current = sorted(judge_review_flags(manifest)["reasons"])
    return sorted(str(r) for r in override.get("review_reasons") or []) == current


def approval_blockers(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Reasons a package may not be approved or queued even when its publish gate passed."""
    blockers: list[dict[str, Any]] = []
    flags = judge_review_flags(manifest)
    if flags["needs_human_review"] and not review_override_valid(manifest):
        blockers.append({"code": "review_required", "reasons": flags["reasons"],
                         "message": "Model hakemi inceleme istiyor; sahibi gerekçe yazmadan onaylanamaz."})
    return blockers


def approvability(manifest: Mapping[str, Any], gate: Mapping[str, Any] | None = None) -> dict[str, Any]:
    gate = gate if gate is not None else manifest.get("publish_gate")
    gate_passed = isinstance(gate, Mapping) and gate.get("passed") is True
    blockers = approval_blockers(manifest)
    if not gate_passed:
        status = "blocked"
    elif blockers:
        status = blockers[0]["code"]
    else:
        status = "approvable"
    return {"approvable": gate_passed and not blockers, "status": status, "gate_passed": gate_passed,
            "blockers": blockers}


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
