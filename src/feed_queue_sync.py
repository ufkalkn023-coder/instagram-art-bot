"""Keep the Mac's local feed queue in step with the R2 queue the publisher reads.

Approval writes a package to the local queue and then to R2. R2 is the truth: it is the only
copy that is claimed and published. Two gaps made the local copy block new approvals:

* a failed R2 write left a READY local entry of a package Studio then rejected, and that entry
  refused every later package with the same works (2026-12-18: three specs stuck), and
* the publisher marks packages CONSUMED only in R2, so the local queue could only grow until
  its package limit refused every approval.

``landed_in_r2`` settles an uncertain write at approval time; ``reconcile_local_queue`` runs at
the start of each autopilot run and clears whatever an interrupted approval left behind.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from src.feed_queue import (
    UNVERIFIED_REASON,
    WITHDRAWN_REASON,
    PreparedFeedQueue,
    QueueWithdrawRefused,
    _now,
    manifest_studio_package_id,
)
from src.r2_feed_queue import R2PreparedFeedQueue
from src.time_utils import parse_aware_timestamp

logger = logging.getLogger(__name__)

# Studio saves "approved" on its manifest only after the R2 write, so a younger entry may belong
# to an approval that is still running in the Studio service.
RELEASE_AFTER = timedelta(hours=1)
# None: the Studio package no longer exists.
NOT_APPROVED = frozenset({"draft", "rejected", None})
MIRRORED_STATES = frozenset({"CONSUMED", "QUARANTINED"})


def landed_in_r2(remote: R2PreparedFeedQueue, queue_id: str) -> bool | None:
    """Whether the R2 manifest holds ``queue_id``; None when R2 cannot be read."""
    try:
        document, _ = remote._read_manifest()
    except RuntimeError as error:
        logger.warning("queue_sync_landing_unknown queue_id=%s error_type=%s", queue_id, type(error).__name__)
        return None
    return any(item["id"] == queue_id for item in document["packages"])


def settle_open_outcomes(remote: R2PreparedFeedQueue, *, now: datetime | None = None) -> dict[str, Any]:
    """Close R2 claims and unverified failures that the publication history has since proved.

    A publisher that dies, or whose last queue write fails, leaves its package open for good.
    Nothing is guessed: what the history cannot prove stays open and the daily report names it.
    """
    from src import history_tracker

    result: dict[str, Any] = {"settled_published": [], "settled_not_published": []}
    try:
        settled = remote.settle(history_tracker.publication_outcome, now=now)
    except Exception as error:  # the next run tries again; the local sync still runs
        logger.warning("queue_settle_failed error_type=%s", type(error).__name__)
        return {**result, "error": type(error).__name__}
    return {"settled_published": settled["published"], "settled_not_published": settled["not_published"]}


def reconcile_local_queue(
    local: PreparedFeedQueue,
    remote: R2PreparedFeedQueue,
    *,
    studio_status: Callable[[str], str | None],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Copy finished states from R2 and release local entries no publisher will ever claim.

    ``studio_status`` gives a Studio package's status, or None when the package is gone. An
    approved package missing from R2 is named in the result and never dropped: the owner may
    still upload it (``scripts/sync_studio_queue_to_r2.py``). So is a package that left R2
    without being published. A package whose approval was rolled back, or that Studio rejected,
    is withdrawn from R2 when its write landed after all. Raises when R2 cannot be read, and
    nothing is changed then; a failed withdrawal only sets ``error`` beside what was done.
    """
    timestamp = _now(now)
    result: dict[str, Any] = {"mirrored": 0, "released": [], "approved_not_in_r2": [],
                              "dropped_in_r2": [], "withdrawn_from_r2": []}
    remote_items = {item["id"]: item for item in remote._read_manifest()[0]["packages"]}

    def settled(item: dict) -> bool:
        created = parse_aware_timestamp(item.get("created_at"))
        return created is not None and timestamp - created >= RELEASE_AFTER

    def awaits_outcome(item: dict) -> bool:
        return item["state"] == "QUARANTINED" and item.get("reason") == UNVERIFIED_REASON

    def mirrored(upstream: dict) -> dict[str, Any]:
        return {key: upstream[key] for key in ("state", "reason", "owner", "withdrawn_at") if key in upstream}

    updates: dict[str, dict[str, Any]] = {}
    rolled_back: set[str] = set()
    for item in local._load()["packages"]:
        if item["state"] == "QUARANTINED" and item.get("reason") == WITHDRAWN_REASON:
            rolled_back.add(item["id"])
        upstream = remote_items.get(item["id"])
        if awaits_outcome(item):  # mirrored while open; R2 may have settled it since
            if upstream is not None and upstream["state"] in MIRRORED_STATES and not awaits_outcome(upstream):
                updates[item["id"]] = mirrored(upstream)
                result["mirrored"] += 1
            continue
        if item["state"] != "READY":
            continue
        studio_id = manifest_studio_package_id(item)
        if upstream is not None:
            if upstream["state"] in MIRRORED_STATES:
                updates[item["id"]] = mirrored(upstream)
                result["mirrored"] += 1
                if upstream["state"] == "QUARANTINED" and studio_id is not None and (
                        upstream.get("reason") != WITHDRAWN_REASON or studio_status(studio_id) == "approved"):
                    result["dropped_in_r2"].append(f"{studio_id}: {upstream.get('reason')}")
            continue
        if studio_id is None or not settled(item):
            continue
        if studio_status(studio_id) in NOT_APPROVED:
            updates[item["id"]] = {"state": "QUARANTINED", "reason": WITHDRAWN_REASON, "owner": None}
            result["released"].append(studio_id)
        else:
            result["approved_not_in_r2"].append(studio_id)
    if updates:
        with local._lock():
            document = local._load()
            for item in document["packages"]:
                if item["id"] in updates and (item["state"] == "READY" or awaits_outcome(item)):
                    item.update(updates[item["id"]])
            local._write(document)

    for item in remote_items.values():
        studio_id = manifest_studio_package_id(item)
        if item["state"] != "READY" or studio_id is None:
            continue
        # A local entry withdrawn while R2 is READY can only be a rolled-back approval: an owner's
        # withdrawal goes to R2 first, and a new approval gets a new queue id. Without that
        # evidence a rejected package may be one the owner is approving again right now.
        if item["id"] not in rolled_back and not (settled(item) and studio_status(studio_id) == "rejected"):
            continue
        try:
            withdrawn = remote.withdraw(item["id"], now=timestamp)["withdrawn"]
            local.withdraw(item["id"], now=timestamp)
        except QueueWithdrawRefused:  # the publisher claimed it first
            logger.warning("queue_sync_package_already_claimed studio_id=%s", studio_id)
            continue
        except (ValueError, RuntimeError, OSError) as error:  # the next run tries again
            logger.warning("queue_sync_withdraw_failed studio_id=%s error=%s", studio_id, error)
            result["error"] = type(error).__name__
            continue
        if withdrawn:
            result["withdrawn_from_r2"].append(studio_id)
    return result
