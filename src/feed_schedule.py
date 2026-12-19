"""Single-slot and continuously approved Feed attempts use the same safety CAS."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable
from uuid import uuid4

from src.models import (
    GITHUB_TERMINAL_CONCLUSIONS,
    FeedScheduleControl,
    FeedScheduleOutcome,
    FeedSchedulePermit,
    FeedScheduleReview,
    FeedContinuousApproval,
    PublicationReceipts,
    PublicationSafetyState,
    parse_receipt_occurrence,
)
from src import publication_state, r2_media
from src.feed_cadence import DAILY_ONCE, SIX_HOURLY, eligibility_deadline, nominal_success
from src.production_authorization import (
    SCHEDULE_EVENTS,
    ProductionAuthorization,
    ProductionAuthorizationError,
)
from src.production_config import (
    ProductionConfigurationError,
    require_clear_publication_state,
)

FEED_REPOSITORY = "ufkalkn023-coder/instagram-art-bot"
FEED_WORKFLOW = ".github/workflows/instagram_bot.yml"
COOLDOWN = timedelta(hours=48)
FAILURE_BACKOFF = timedelta(hours=24)
# In a six-hour window the window itself bounds the attempts, so the next one only waits this long.
WINDOW_BACKOFF = timedelta(hours=1)
# False stops new retries of a failed once-a-day window. States that already hold one stay valid:
# the state model (FeedScheduleControl.window_retry_allowed) must keep accepting them.
WINDOW_RETRY_ENABLED = True


class FeedScheduleError(RuntimeError):
    """No scheduled production may follow a rejected or uncertain state transition."""


def require_fresh(authorization: ProductionAuthorization, now: datetime) -> None:
    try:
        authorization.require_fresh(now)
    except ProductionAuthorizationError as error:
        raise FeedScheduleError("SCHEDULE_RUN_NOT_FRESH") from error


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise FeedScheduleError("SCHEDULE_TIME_INVALID")
    return value.astimezone(timezone.utc)


def stamp(value: datetime) -> str:
    return utc(value).isoformat().replace("+00:00", "Z")


PUBLICATION_STALL_ALERT = timedelta(hours=24)
PUBLICATION_CLOCK_SKEW = timedelta(minutes=5)


def _alert_token(value: Any) -> str:
    """Reduce a state value to a safe single token for CI logs and annotations."""
    token = re.sub(r"[^A-Za-z0-9_.-]", "_", str(value))[:64]
    return token or "_"


def publication_stall(
    status: dict[str, Any], *, now: datetime, max_quiet: timedelta = PUBLICATION_STALL_ALERT
) -> str | None:
    """Return an alert when no Feed publication succeeded within ``max_quiet``.

    Read-only and independent of readiness: a scheduler that skips safely (for
    example on APPROVED_SHA_MISMATCH) still reports success, so silence itself is
    the signal. Missing or malformed evidence fails closed.
    """
    context = f"status={_alert_token(status.get('status'))}, reason={_alert_token(status.get('reason'))}"
    raw = status.get("last_successful_feed_at")
    try:
        if not isinstance(raw, str) or not raw:
            raise ValueError
        last = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if last.tzinfo is None:
            raise ValueError
    except ValueError:
        return f"FEED_PUBLICATION_STALLED: last_successful_feed_at unavailable ({context})"
    last = last.astimezone(timezone.utc)
    if last > utc(now) + PUBLICATION_CLOCK_SKEW:
        # A future success time is untrusted evidence; never let it read as healthy.
        return f"FEED_PUBLICATION_STALLED: last_successful_feed_at {stamp(last)} is in the future ({context})"
    quiet = max(timedelta(0), utc(now) - last)
    if quiet <= max_quiet:
        return None
    hours = int(quiet.total_seconds() // 3600)
    return (
        f"FEED_PUBLICATION_STALLED: no confirmed Feed publication for {hours}h "
        f"since {stamp(last)} ({context})"
    )


def latest_success(
    state: PublicationSafetyState, ledger: PublicationReceipts
) -> tuple[datetime, str]:
    publication_state.validate_live_receipt_coverage(state, ledger)
    completed = [
        r for r in ledger.records if r.publication_type in {"single", "carousel"}
    ]
    live = {event["id"]: event for event in state.operational_projection.publications}
    new_receipts = [r for r in completed if r.record_origin == "NEW"]
    for receipt in new_receipts:
        event = live.get(receipt.publication_id)
        if (
            receipt.occurred_at is None
            or event is None
            or parse_receipt_occurrence(receipt.occurred_at)
            != parse_receipt_occurrence(event["posted_at"])
        ):
            raise FeedScheduleError("SCHEDULE_COMPLETION_EVIDENCE_MISMATCH")
    # Recovered history predates the reviewed recovery baseline. Once a strict
    # post-recovery Feed completion exists, old unknown times do not replace it.
    if not completed or (
        not new_receipts and any(r.occurred_at is None for r in completed)
    ):
        raise FeedScheduleError("SCHEDULE_COMPLETION_EVIDENCE_MISSING")
    dated = [r for r in completed if r.occurred_at is not None]
    latest = max(dated, key=lambda r: parse_receipt_occurrence(r.occurred_at))
    return utc(parse_receipt_occurrence(latest.occurred_at)), latest.publication_id


def initial_control(
    state: PublicationSafetyState, ledger: PublicationReceipts
) -> FeedScheduleControl:
    """Pure migration builder; never initializes storage or fabricates a permit."""
    completed, publication_id = latest_success(state, ledger)
    return FeedScheduleControl(
        schema_version=1,
        paused=True,
        pause_reason="STAGE_B_NOT_ARMED",
        latest_successful_feed_at=stamp(completed),
        latest_successful_feed_id=publication_id,
        next_eligible_at=stamp(completed + COOLDOWN),
    )


def control_for(state: PublicationSafetyState) -> FeedScheduleControl:
    if state.feed_schedule_control is None:
        raise FeedScheduleError("STAGE_B_SCHEDULE_NOT_INITIALIZED")
    return state.feed_schedule_control


def continuous_approval(control: FeedScheduleControl) -> FeedContinuousApproval | None:
    if control.continuous_approvals and control.continuous_approvals[-1].revoked_at is None:
        return control.continuous_approvals[-1]
    return None


def safe_completed_attempt(permit: FeedSchedulePermit) -> bool:
    return bool(
        permit.outcome is not None
        and permit.status in {"SUCCESS", "DEFINITIVE_FAILURE"}
        and not permit.outcome.cleanup_pending
        and not permit.outcome.reconciliation_pending
    )


def retry_open(control: FeedScheduleControl, prior: FeedSchedulePermit, *, slot: datetime, cadence: str) -> bool:
    """Whether an attempt in ``slot`` may repeat ``prior``: same window, same cadence, the rule on."""
    return (WINDOW_RETRY_ENABLED and cadence == prior.cadence
            and parse_receipt_occurrence(prior.slot_at) == slot and control.window_retry_allowed(prior))


def next_open_window(control: FeedScheduleControl, at: datetime, cadence: str) -> datetime:
    """Earliest instant at or after ``at`` in a window the latest attempt has not used up."""
    at = next_window_at_or_after(at, cadence)
    latest = control.permits[-1] if control.permits else None
    if latest is None or latest.owner_run_id is None:
        return at
    while True:
        slot, expiry = cadence_window(at, cadence)
        if slot >= parse_receipt_occurrence(latest.expires_at) or retry_open(control, latest, slot=slot, cadence=cadence):
            return at
        at = next_window_at_or_after(expiry, cadence)


def attempt_backoff(control: FeedScheduleControl) -> datetime | None:
    """Return the latest durable clock from a safely closed failed attempt."""
    failures = [
        parse_receipt_occurrence(permit.outcome.recorded_at)
        + (WINDOW_BACKOFF if permit.cadence in (SIX_HOURLY, DAILY_ONCE) else FAILURE_BACKOFF)
        for permit in control.permits
        if permit.status == "DEFINITIVE_FAILURE"
        and permit.outcome is not None
        and (
            safe_completed_attempt(permit)
            or permit.acknowledgement is not None
        )
    ]
    return max(failures) if failures else None


def cadence_window(now: datetime, cadence: str) -> tuple[datetime, datetime]:
    """Return the current nominal slot and its exclusive admission deadline."""
    now = utc(now)
    if cadence in ("daily_utc1717", DAILY_ONCE):
        slot = now.replace(hour=17, minute=17, second=0, microsecond=0)
    elif cadence == SIX_HOURLY:
        slot = now.replace(hour=now.hour - now.hour % 6, minute=17, second=0, microsecond=0)
        if now < slot:
            slot -= timedelta(hours=6)
    elif cadence == "hourly_utc17":
        slot = now.replace(minute=17, second=0, microsecond=0)
        if now.minute < 17:
            slot -= timedelta(hours=1)
    else:
        raise FeedScheduleError("SCHEDULE_CADENCE_INVALID")
    # daily_once gets a six-hour window (17:17-23:17 UTC) because GitHub drops many
    # scheduled runs; its 12 h spacing still allows only one post per window.
    return slot, slot + timedelta(hours=6 if cadence in (SIX_HOURLY, DAILY_ONCE) else 1)


def next_window_at_or_after(at: datetime, cadence: str) -> datetime:
    """Return the earliest instant at or after ``at`` inside a cadence window."""
    at = utc(at)
    slot, expiry = cadence_window(at, cadence)
    if slot <= at < expiry:
        return at
    if cadence == SIX_HOURLY:
        return slot + timedelta(hours=6)
    if cadence == "hourly_utc17":
        return at.replace(minute=17, second=0, microsecond=0)
    next_slot = slot if at < slot else slot + timedelta(days=1)
    return next_slot


def _next_feed_format(state: PublicationSafetyState) -> str:
    """Mirror auto-format alternation from the newest projected Feed success."""
    publications = [
        row for row in state.operational_projection.publications
        if row.get("type") in {"single", "carousel"}
    ]
    if not publications:
        return "carousel"
    latest = max(
        publications,
        key=lambda row: parse_receipt_occurrence(row["posted_at"]),
    )
    return "single" if latest["type"] == "carousel" else "carousel"


def require_cooldown(
    state: PublicationSafetyState, ledger: PublicationReceipts, at: datetime
) -> None:
    completed, publication_id = latest_success(state, ledger)
    control = control_for(state)
    if (
        parse_receipt_occurrence(control.latest_successful_feed_at) != completed
        or control.latest_successful_feed_id != publication_id
    ):
        raise FeedScheduleError("SCHEDULE_COMPLETION_BASELINE_MISMATCH")
    raw_control = control.model_dump(mode='json')
    nominal = nominal_success(raw_control) if control.schema_version == 2 else None
    if nominal is not None and control.continuous_approvals[-1].cadence == SIX_HOURLY:
        receipt = next((r for r in ledger.records if r.publication_id == publication_id), None)
        if receipt is None or receipt.instagram_media_id != nominal['outcome']['instagram_media_id']:
            raise FeedScheduleError('SCHEDULE_NOMINAL_SUCCESS_EVIDENCE_MISMATCH')
    if utc(at) < eligibility_deadline(raw_control):
        raise FeedScheduleError("SCHEDULE_COOLDOWN_NOT_SATISFIED")


def require_owner(
    state: PublicationSafetyState,
    authorization: ProductionAuthorization,
    *,
    status: str,
    now: datetime,
) -> FeedSchedulePermit:
    require_fresh(authorization, now)
    control = control_for(state)
    if not control.permits:
        raise FeedScheduleError("SCHEDULE_NOT_ARMED")
    permit = control.permits[-1]
    if permit.continuous_approval_id is not None:
        approval = continuous_approval(control)
        if (control.paused or approval is None
                or approval.approval_id != permit.continuous_approval_id
                or approval.approved_sha != authorization.head_sha):
            raise FeedScheduleError("CONTINUOUS_APPROVAL_REVOKED")
    if (
        not authorization.is_scheduled_feed
        or permit.status != status
        or permit.revoked_at is not None
        or permit.acknowledgement is not None
        or authorization.repository != FEED_REPOSITORY
        or authorization.workflow_path != FEED_WORKFLOW
        or type(authorization.run_attempt) is not int
        or authorization.run_attempt != 1
        or permit.owner_run_id != authorization.run_id
        or permit.owner_run_attempt != authorization.run_attempt
        or permit.authorization_key != authorization.key
        or permit.approved_sha != authorization.head_sha
        or not parse_receipt_occurrence(permit.slot_at)
        <= utc(now)
        < parse_receipt_occurrence(permit.expires_at)
    ):
        raise FeedScheduleError("SCHEDULE_OWNER_OR_WINDOW_INVALID")
    return permit


def require_control_update(
    old: FeedScheduleControl | None, new: FeedScheduleControl | None
) -> None:
    """Normal state writes cannot erase permits, outcomes, ownership or acknowledgements."""
    if old is None:
        if new is not None and (not new.paused or new.permits):
            raise publication_state.StateValidationError(
                "Schedule initialization must be paused"
            )
        return
    if new is None or len(new.permits) < len(old.permits):
        raise publication_state.StateValidationError(
            "Schedule evidence cannot disappear"
        )
    if (len(new.continuous_approvals) < len(old.continuous_approvals)
            or len(new.continuous_approvals) > len(old.continuous_approvals) + 1):
        raise publication_state.StateValidationError("Continuous approvals are append-only")
    for prior, candidate in zip(old.continuous_approvals, new.continuous_approvals):
        if any(getattr(prior, field) != getattr(candidate, field) for field in (
            "approval_id", "approved_sha", "cadence", "created_at", "approval_ref",
        )) or (prior.revoked_at is not None and prior.revoked_at != candidate.revoked_at):
            raise publication_state.StateValidationError("Continuous approval evidence is immutable")
    if parse_receipt_occurrence(
        new.latest_successful_feed_at
    ) < parse_receipt_occurrence(old.latest_successful_feed_at):
        raise publication_state.StateValidationError(
            "Successful Feed clock cannot move backward"
        )
    allowed = {
        "ARMED": {"ARMED", "ADMITTED", "EXPIRED", "REVOKED"},
        "ADMITTED": {
            "ADMITTED",
            "RESERVED",
            "DEFINITIVE_FAILURE",
            "CANCELLED",
            "INCOMPLETE",
        },
        "RESERVED": {
            "RESERVED",
            "PUBLISHING",
            "DEFINITIVE_FAILURE",
            "CANCELLED",
            "INCOMPLETE",
        },
        "PUBLISHING": {
            "PUBLISHING",
            "SUCCESS",
            "DEFINITIVE_FAILURE",
            "AMBIGUOUS",
            "CANCELLED",
            "INCOMPLETE",
        },
    }
    for prior, candidate in zip(old.permits, new.permits):
        for field in (
            "permit_id",
            "slot_at",
            "expires_at",
            "approved_sha",
            "cadence",
            "created_at",
            "approval_ref",
            "continuous_approval_id",
        ):
            if getattr(prior, field) != getattr(candidate, field):
                raise publication_state.StateValidationError(
                    "Permit approval is immutable"
                )
        for field in (
            "owner_run_id",
            "owner_run_attempt",
            "authorization_key",
            "admitted_at",
            "publication_id",
            "reservation_generation",
            "outcome",
            "acknowledgement",
            "revoked_at",
        ):
            before = getattr(prior, field)
            if before is not None and before != getattr(candidate, field):
                raise publication_state.StateValidationError(
                    "Scheduled attempt evidence is immutable"
                )
        if candidate.status not in allowed.get(prior.status, {prior.status}):
            raise publication_state.StateValidationError(
                "Schedule permit cannot reopen or move backward"
            )
        if prior.acknowledgement is not None and prior != candidate:
            raise publication_state.StateValidationError(
                "Reviewed schedule evidence is immutable"
            )
    if len(new.permits) > len(old.permits) + 1:
        raise publication_state.StateValidationError("Only one permit may be armed")
    newly_approved = len(new.continuous_approvals) == len(old.continuous_approvals) + 1
    if new.schema_version < old.schema_version:
        raise publication_state.StateValidationError('Schedule policy cannot be downgraded')
    if new.schema_version != old.schema_version and not (
        old.schema_version == 1 and new.schema_version == 2 and newly_approved
        and new.continuous_approvals[-1].cadence == SIX_HOURLY
    ):
        raise publication_state.StateValidationError('Schedule migration requires a new six-hour approval')
    if not new.paused and (len(new.permits) == len(old.permits) and old.paused) and not newly_approved:
        raise publication_state.StateValidationError(
            "An existing permit cannot be rearmed"
        )


class FeedScheduleManager:
    def __init__(
        self,
        store: publication_state.PublicationStateStore | None = None,
        *,
        owned_media: Callable[..., set[str]] | None = None,
    ):
        self.store = store or publication_state.PublicationStateStore()
        self.owned_media = owned_media or r2_media.list_owned_publication_ids

    def inspect(self, *, now: datetime | None = None) -> dict[str, Any]:
        state, _ = self.store.load_safety()
        ledger, _ = self.store.load_receipts()
        control = state.feed_schedule_control
        effective_paused = True
        effective_reason = (
            control.pause_reason if control else "STAGE_B_SCHEDULE_NOT_INITIALIZED"
        )
        if control is not None and not control.paused and continuous_approval(control) is not None:
            effective_paused = False
            effective_reason = "CONTINUOUS_ENABLED"
        elif control is not None and not control.paused and control.permits:
            permit = control.permits[-1]
            effective_paused = not (
                parse_receipt_occurrence(permit.slot_at)
                <= utc(now or datetime.now(timezone.utc))
                < parse_receipt_occurrence(permit.expires_at)
            )
            effective_reason = (
                "SCHEDULE_WINDOW_CLOSED" if effective_paused else "ONE_SLOT_ARMED"
            )
        return {
            "safety_generation": state.generation,
            "receipt_generation": ledger.generation,
            "schedule_control": control.model_dump(mode="json") if control else None,
            "effective_paused": effective_paused,
            "effective_pause_reason": effective_reason,
        }

    def status(
        self, *, expected_sha: str | None = None, now: datetime | None = None
    ) -> dict[str, Any]:
        """Return a sanitized read-only readiness snapshot for scheduled Feed work."""
        now = utc(now or datetime.now(timezone.utc))
        state, _ = self.store.load_safety()
        ledger, _ = self.store.load_receipts()
        control = state.feed_schedule_control
        completed, publication_id = latest_success(state, ledger)
        next_eligible = eligibility_deadline(control.model_dump(mode='json')) if control is not None else completed + COOLDOWN
        active = continuous_approval(control) if control is not None else None
        latest = control.permits[-1] if control is not None and control.permits else None
        cadence = active.cadence if active is not None else (
            latest.cadence if latest is not None else "daily_utc1717"
        )
        approved_sha = active.approved_sha if active is not None else (
            latest.approved_sha if latest is not None else None
        )
        failure_due = attempt_backoff(control) if control is not None else None
        due_at = max(next_eligible, failure_due) if failure_due is not None else next_eligible
        next_attempt = (next_open_window(control, max(now, due_at), cadence) if active is not None
                        else next_window_at_or_after(max(now, due_at), cadence))
        legacy_slot = legacy_expiry = None
        if active is None and latest is not None and latest.status == "ARMED":
            legacy_slot = parse_receipt_occurrence(latest.slot_at)
            legacy_expiry = parse_receipt_occurrence(latest.expires_at)
            candidate = max(now, due_at, legacy_slot)
            next_attempt = candidate if candidate < legacy_expiry else None
        next_format = _next_feed_format(state)
        base = {
            "ready": False,
            "status": "UNINITIALIZED" if control is None else "PAUSED",
            "reason": "SCHEDULE_NOT_INITIALIZED" if control is None else "SCHEDULE_PAUSED",
            "checked_at": stamp(now),
            "last_successful_feed_at": stamp(completed),
            "last_successful_feed_id": publication_id,
            "last_successful_feed_run_id": next(
                (item["run_id"] for item in state.active_publication_state.consumed_authorizations
                 if item["publication_id"] == publication_id),
                next(receipt.workflow_run_id for receipt in ledger.records
                     if receipt.publication_id == publication_id),
            ),
            "next_eligible_at": stamp(next_eligible),
            "next_attempt_at": stamp(next_attempt) if next_attempt is not None else None,
            "next_check_at": stamp(next_attempt) if next_attempt is not None else None,
            "next_format": next_format,
            "cadence": cadence,
            "post_interval_hours": 6 if cadence == SIX_HOURLY else 12 if cadence == DAILY_ONCE else 48,
            "approved_sha": approved_sha,
            "generation": state.generation,
        }
        try:
            self._clean(state, ledger, now)
        except ProductionConfigurationError:
            base.update(
                status="BLOCKED", reason="PUBLICATION_STATE_BLOCKED",
                next_attempt_at=None, next_check_at=None,
            )
            return base
        if control is None:
            base.update(next_attempt_at=None, next_check_at=None)
            return base
        if (
            parse_receipt_occurrence(control.latest_successful_feed_at) != completed
            or control.latest_successful_feed_id != publication_id
        ):
            raise FeedScheduleError("SCHEDULE_COMPLETION_BASELINE_MISMATCH")
        require_cooldown(state, ledger, next_eligible)
        if latest is not None and latest.owner_run_id is not None and (
            not safe_completed_attempt(latest) and latest.acknowledgement is None
        ):
            base.update(
                status="ATTEMPT_ACTIVE", reason="PREVIOUS_ATTEMPT_UNRESOLVED", attempt_since=latest.admitted_at,
                next_attempt_at=None, next_check_at=None,
            )
            return base
        has_sha_match = (
            expected_sha is None
            or (active is not None and active.approved_sha == expected_sha)
            or (active is None and latest is not None and latest.approved_sha == expected_sha)
        )
        if not has_sha_match:
            base.update(
                status="SHA_MISMATCH", reason="APPROVED_SHA_MISMATCH",
                next_attempt_at=None, next_check_at=None,
            )
            return base
        if control.paused:
            base.update(next_attempt_at=None, next_check_at=None)
            return base
        if active is None and (
            latest is None or latest.status != "ARMED" or latest.revoked_at is not None
        ):
            base.update(
                status="ATTEMPT_ACTIVE", reason="NO_AVAILABLE_PERMIT",
                next_attempt_at=None, next_check_at=None,
            )
            return base
        if active is None:
            if now >= legacy_expiry:
                base.update(
                    status="WAITING_WINDOW", reason="SCHEDULE_WINDOW_CLOSED",
                    next_attempt_at=None, next_check_at=None,
                )
                return base
            if due_at >= legacy_expiry:
                base.update(
                    status="WAITING_WINDOW", reason="SCHEDULE_WINDOW_CLOSED",
                    next_attempt_at=None, next_check_at=stamp(legacy_expiry),
                )
                return base
            if now < due_at:
                waiting = (
                    "WAITING_FAILURE_BACKOFF"
                    if failure_due is not None and failure_due > next_eligible
                    else "WAITING_COOLDOWN"
                )
                base.update(status=waiting, reason=waiting)
                base["next_check_at"] = stamp(due_at)
                return base
            if now < legacy_slot:
                base.update(status="WAITING_WINDOW", reason="OUTSIDE_PERMIT_WINDOW")
                base["next_attempt_at"] = stamp(legacy_slot)
                base["next_check_at"] = stamp(legacy_slot)
                return base
            base.update(ready=True, status="READY", reason="READY", next_check_at=None)
            return base
        if now < due_at:
            waiting = "WAITING_FAILURE_BACKOFF" if failure_due is not None and failure_due > next_eligible else "WAITING_COOLDOWN"
            base.update(status=waiting, reason=waiting)
            base["next_check_at"] = stamp(due_at)
            return base
        slot, expiry = cadence_window(now, cadence)
        if not slot <= now < expiry:
            base.update(status="WAITING_WINDOW", reason="OUTSIDE_CADENCE_WINDOW")
            base["next_check_at"] = stamp(next_attempt)
            return base
        if latest is not None and latest.owner_run_id is not None and (
            parse_receipt_occurrence(latest.slot_at) == slot
            or slot < parse_receipt_occurrence(latest.expires_at)
        ) and not retry_open(control, latest, slot=slot, cadence=cadence):
            base.update(
                status="WAITING_WINDOW", reason="SLOT_ALREADY_CONSUMED",
                next_attempt_at=stamp(next_attempt), next_check_at=stamp(next_attempt),
            )
            return base
        base.update(ready=True, status="READY", reason="READY", next_check_at=None)
        return base

    def is_slot_ready(
        self, *, expected_sha: str | None = None, now: datetime | None = None
    ) -> tuple[bool, dict[str, Any]]:
        """Check whether the next scheduled 6-hour slot is ready via durable state."""
        snapshot = self.status(expected_sha=expected_sha, now=now)
        return bool(snapshot.get("ready")), snapshot

    def _clean(
        self, state: PublicationSafetyState, ledger: PublicationReceipts, now: datetime
    ) -> None:
        require_clear_publication_state(
            state,
            ledger,
            owned_feed_ids=self.owned_media(),
            owned_reel_ids=self.owned_media(reel=True),
            now=now,
        )

    def _save(
        self, state: PublicationSafetyState, etag: str, control: FeedScheduleControl
    ) -> None:
        value = state.model_dump(mode="json")
        value["feed_schedule_control"] = control.model_dump(mode="json")
        value["generation"] += 1
        # No retry after conflict or uncertain write; no mutation can publish.
        self.store.update_safety(publication_state.seal(value), etag)

    def _expected(
        self, generation: int
    ) -> tuple[PublicationSafetyState, str, FeedScheduleControl]:
        state, etag = self.store.load_safety()
        if type(generation) is not int or state.generation != generation:
            raise publication_state.StateConflictError(
                "Schedule expected generation changed"
            )
        return state, etag, control_for(state).model_copy(deep=True)

    def arm(
        self,
        *,
        expected_generation: int,
        approved_sha: str,
        main_sha: str,
        slot: datetime,
        expires_at: datetime,
        review_ref: str,
        now: datetime | None = None,
    ) -> str:
        now = utc(now or datetime.now(timezone.utc))
        state, etag, control = self._expected(expected_generation)
        ledger, _ = self.store.load_receipts()
        self._clean(state, ledger, now)
        require_cooldown(state, ledger, slot)
        if (
            approved_sha != main_sha
            or not control.paused
            or control.permits
            and control.permits[-1].acknowledgement is None
        ):
            raise FeedScheduleError("SCHEDULE_APPROVAL_OR_REVIEW_REQUIRED")
        permit = FeedSchedulePermit(
            permit_id=str(uuid4()),
            slot_at=stamp(slot),
            expires_at=stamp(expires_at),
            approved_sha=approved_sha,
            created_at=stamp(now),
            approval_ref=review_ref,
            status="ARMED",
        )
        control.permits.append(permit)
        control.paused = False
        control.pause_reason = "ONE_SLOT_ARMED"
        self._save(state, etag, control)
        return permit.permit_id

    def enable_continuous(
        self, *, expected_generation: int, approved_sha: str, main_sha: str,
        review_ref: str, cadence: str = "daily_utc1717",
        now: datetime | None = None,
    ) -> str:
        now = utc(now or datetime.now(timezone.utc))
        state, etag, control = self._expected(expected_generation)
        ledger, _ = self.store.load_receipts()
        self._clean(state, ledger, now)
        completed, publication_id = latest_success(state, ledger)
        if (approved_sha != main_sha
                or completed != parse_receipt_occurrence(control.latest_successful_feed_at)
                or publication_id != control.latest_successful_feed_id):
            raise FeedScheduleError("CONTINUOUS_APPROVAL_OR_BASELINE_INVALID")
        active = continuous_approval(control)
        if (
            active is not None and not control.paused
            and active.approved_sha == approved_sha and active.cadence == cadence
        ):
            return active.approval_id
        if control.permits:
            prior = control.permits[-1]
            if prior.owner_run_id is not None and not safe_completed_attempt(prior) and prior.acknowledgement is None:
                raise FeedScheduleError("CONTINUOUS_PREVIOUS_ATTEMPT_UNRESOLVED")
            if prior.status == "ARMED":
                prior.status = "REVOKED"
                prior.revoked_at = stamp(now)
        if active is not None:
            active.revoked_at = stamp(now)
        approval = FeedContinuousApproval(
            approval_id=str(uuid4()), approved_sha=approved_sha,
            cadence=cadence, created_at=stamp(now), approval_ref=review_ref,
        )
        control.continuous_approvals.append(approval)
        if cadence == SIX_HOURLY:
            control.schema_version = 2
        control.next_eligible_at = stamp(eligibility_deadline(control.model_dump(mode='json')))
        control.paused = False
        control.pause_reason = "CONTINUOUS_ENABLED"
        self._save(state, etag, control)
        return approval.approval_id

    def _admit_continuous(
        self, state: PublicationSafetyState, etag: str, control: FeedScheduleControl,
        ledger: PublicationReceipts, authorization: ProductionAuthorization,
        now: datetime, approval: FeedContinuousApproval,
    ) -> str | None:
        slot, expiry = cadence_window(now, approval.cadence)
        if (not authorization.is_scheduled_feed
                or authorization.repository != FEED_REPOSITORY
                or authorization.workflow_path != FEED_WORKFLOW
                or type(authorization.run_attempt) is not int or authorization.run_attempt != 1
                or authorization.head_sha != approval.approved_sha
                or authorization.key != f"schedule:{authorization.run_id}"
                or not parse_receipt_occurrence(approval.created_at) <= utc(authorization.created_at)
                or not slot <= utc(authorization.created_at) <= now < expiry
                or any(a["run_id"] == authorization.run_id or a["key"] == authorization.key
                       for a in state.active_publication_state.consumed_authorizations)):
            raise FeedScheduleError("CONTINUOUS_RUN_IDENTITY_OR_WINDOW_INVALID")
        if control.permits:
            prior = control.permits[-1]
            if prior.owner_run_id is not None and (
                slot < parse_receipt_occurrence(prior.expires_at) and not retry_open(
                    control, prior, slot=slot, cadence=approval.cadence)
                or not safe_completed_attempt(prior) and prior.acknowledgement is None
            ):
                raise FeedScheduleError("CONTINUOUS_PREVIOUS_ATTEMPT_UNRESOLVED")
            if prior.owner_run_id is None and prior.status not in {"EXPIRED", "REVOKED"}:
                raise FeedScheduleError("CONTINUOUS_PREVIOUS_PERMIT_UNRESOLVED")
        completed, _ = latest_success(state, ledger)
        next_eligible = eligibility_deadline(control.model_dump(mode='json')) if control is not None else completed + COOLDOWN
        failure_due = attempt_backoff(control)
        due_at = max(next_eligible, failure_due) if failure_due is not None else next_eligible
        if now < due_at:
            # Prove the stored baseline even on a read-only cooldown skip.
            require_cooldown(state, ledger, next_eligible)
            return None
        require_cooldown(state, ledger, now)
        permit = FeedSchedulePermit(
            permit_id=str(uuid4()), slot_at=stamp(slot), expires_at=stamp(expiry),
            approved_sha=approval.approved_sha, created_at=stamp(now),
            approval_ref=approval.approval_ref, continuous_approval_id=approval.approval_id,
            cadence=approval.cadence, status="ADMITTED", owner_run_id=authorization.run_id, owner_run_attempt=1,
            authorization_key=authorization.key, admitted_at=stamp(now),
        )
        control.permits.append(permit)
        control.pause_reason = "CONTINUOUS_ATTEMPT_ACTIVE"
        self._save(state, etag, control)
        return permit.permit_id

    def admit(
        self, authorization: ProductionAuthorization, *, now: datetime | None = None
    ) -> str | None:
        now = utc(now or datetime.now(timezone.utc))
        require_fresh(authorization, now)
        state, etag = self.store.load_safety()
        control = control_for(state).model_copy(deep=True)
        if control.paused:
            raise FeedScheduleError("SCHEDULE_NOT_ARMED")
        ledger, _ = self.store.load_receipts()
        self._clean(state, ledger, now)
        approval = continuous_approval(control)
        if approval is not None:
            return self._admit_continuous(state, etag, control, ledger, authorization, now, approval)
        if not control.permits:
            raise FeedScheduleError("SCHEDULE_NOT_ARMED")
        require_cooldown(state, ledger, now)
        permit = control.permits[-1]
        if (
            permit.status != "ARMED"
            or permit.revoked_at is not None
            or permit.acknowledgement is not None
            or not authorization.is_scheduled_feed
            or authorization.repository != FEED_REPOSITORY
            or authorization.workflow_path != FEED_WORKFLOW
            or type(authorization.run_attempt) is not int
            or authorization.run_attempt != 1
            or authorization.head_sha != permit.approved_sha
            or authorization.key != f"schedule:{authorization.run_id}"
            or not parse_receipt_occurrence(permit.slot_at)
            <= utc(authorization.created_at)
            <= now
            < parse_receipt_occurrence(permit.expires_at)
            or any(
                a["run_id"] == authorization.run_id or a["key"] == authorization.key
                for a in state.active_publication_state.consumed_authorizations
            )
        ):
            raise FeedScheduleError("SCHEDULE_IDENTITY_OR_WINDOW_INVALID")
        permit.status = "ADMITTED"
        permit.owner_run_id = authorization.run_id
        permit.owner_run_attempt = 1
        permit.authorization_key = authorization.key
        permit.admitted_at = stamp(now)
        control.paused = True
        control.pause_reason = "ADMITTED_OPERATOR_REVIEW_REQUIRED"
        self._save(state, etag, control)
        return permit.permit_id

    def pause(
        self, *, expected_generation: int, reason: str, now: datetime | None = None
    ) -> None:
        state, etag, control = self._expected(expected_generation)
        control.paused = True
        control.pause_reason = reason
        approval = continuous_approval(control)
        if approval is not None:
            approval.revoked_at = stamp(now or datetime.now(timezone.utc))
        if control.permits:
            permit = control.permits[-1]
            if permit.acknowledgement is None and permit.revoked_at is None:
                permit.revoked_at = stamp(now or datetime.now(timezone.utc))
                if permit.status == "ARMED":
                    permit.status = "REVOKED"
        self._save(state, etag, control)

    def revoke(
        self, *, expected_generation: int, reason: str, now: datetime | None = None
    ) -> None:
        state, _, control = self._expected(expected_generation)
        if not control.permits or control.permits[-1].owner_run_id is not None:
            raise FeedScheduleError("SCHEDULE_REVOKE_REQUIRES_UNCONSUMED_PERMIT")
        self.pause(expected_generation=state.generation, reason=reason, now=now)

    def record_outcome(
        self,
        authorization: ProductionAuthorization,
        *,
        interrupted: str | None = None,
        now: datetime | None = None,
    ) -> None:
        now = utc(now or datetime.now(timezone.utc))
        state, etag = self.store.load_safety()
        control = control_for(state).model_copy(deep=True)
        if not control.permits:
            raise FeedScheduleError("SCHEDULE_OUTCOME_OWNER_INVALID")
        permit = control.permits[-1]
        if (
            permit.owner_run_id != authorization.run_id
            or permit.authorization_key != authorization.key
            or permit.owner_run_attempt != authorization.run_attempt
            or permit.approved_sha != authorization.head_sha
            or authorization.repository != FEED_REPOSITORY
            or authorization.workflow_path != FEED_WORKFLOW
        ):
            raise FeedScheduleError("SCHEDULE_OUTCOME_OWNER_INVALID")
        if permit.outcome is not None:
            raise FeedScheduleError("SCHEDULE_OUTCOME_ALREADY_RECORDED")
        ledger, _ = self.store.load_receipts()
        outcome = outcome_from_state(
            state, ledger, permit, now, interrupted=interrupted
        )
        permit.outcome = outcome
        permit.status = outcome.classification
        control.next_eligible_at = stamp(eligibility_deadline(control.model_dump(mode='json')))
        keep_enabled = (
            not control.paused and permit.continuous_approval_id is not None
            and continuous_approval(control) is not None and safe_completed_attempt(permit)
        )
        control.paused = not keep_enabled
        control.pause_reason = (
            "CONTINUOUS_ENABLED" if keep_enabled else f"{permit.status}_OPERATOR_REVIEW_REQUIRED"
        )
        self._save(state, etag, control)

    def acknowledge(
        self,
        *,
        expected_generation: int,
        evidence_ref: str,
        audit_runs: Callable[[FeedSchedulePermit], list[dict[str, Any]]],
        now: datetime | None = None,
    ) -> None:
        now = utc(now or datetime.now(timezone.utc))
        state, etag, control = self._expected(expected_generation)
        ledger, _ = self.store.load_receipts()
        self._clean(state, ledger, now)
        if not control.permits:
            raise FeedScheduleError("SCHEDULE_REVIEW_NO_PERMIT")
        permit = control.permits[-1]
        if permit.acknowledgement is not None or now < parse_receipt_occurrence(
            permit.expires_at
        ):
            raise FeedScheduleError("SCHEDULE_REVIEW_REQUIRES_CLOSED_WINDOW")
        runs = audit_runs(permit)
        ids, conclusions = reviewed_runs(permit, runs)
        if permit.owner_run_id is None:
            if permit.status == "ARMED":
                permit.status = "EXPIRED"
        elif permit.outcome is None:
            owner = next(r for r in runs if r["id"] == permit.owner_run_id)
            interrupted = (
                "CANCELLED" if owner["conclusion"] == "cancelled" else "INCOMPLETE"
            )
            permit.outcome = outcome_from_state(
                state, ledger, permit, now, interrupted=interrupted
            )
            permit.status = permit.outcome.classification
        permit.acknowledgement = FeedScheduleReview(
            reviewed_at=stamp(now),
            evidence_ref=evidence_ref,
            run_ids=ids,
            conclusions=conclusions,
        )
        control.next_eligible_at = stamp(eligibility_deadline(control.model_dump(mode='json')))
        control.paused = True
        control.pause_reason = "REVIEWED_EXPLICIT_NEW_PERMIT_REQUIRED"
        self._save(state, etag, control)


def reviewed_runs(
    permit: FeedSchedulePermit, runs: list[dict[str, Any]]
) -> tuple[list[int], list[str]]:
    ids: list[int] = []
    conclusions: list[str] = []
    for run in runs:
        if (
            type(run.get("id")) is not int
            or run["id"] < 1
            or run["id"] in ids
            or run.get("status") != "completed"
            or not isinstance(run.get("conclusion"), str)
            or run["conclusion"] not in GITHUB_TERMINAL_CONCLUSIONS
            or run.get("event") not in SCHEDULE_EVENTS
            or run.get("path") != FEED_WORKFLOW
            or run.get("head_branch") != "main"
            or run.get("repository", {}).get("full_name") != FEED_REPOSITORY
            or run.get("head_sha") != permit.approved_sha
            or type(run.get("run_attempt")) is not int
            or run.get("run_attempt") != 1
            or not parse_receipt_occurrence(permit.slot_at)
            <= parse_receipt_occurrence(run["created_at"])
            < parse_receipt_occurrence(permit.expires_at)
        ):
            raise FeedScheduleError("SCHEDULE_RUN_REVIEW_INVALID_OR_NONTERMINAL")
        ids.append(run["id"])
        conclusions.append(run["conclusion"])
    if permit.owner_run_id is not None and permit.owner_run_id not in ids:
        raise FeedScheduleError("SCHEDULE_OWNER_RUN_EVIDENCE_MISSING")
    return ids, conclusions


def outcome_from_state(
    state: PublicationSafetyState,
    ledger: PublicationReceipts,
    permit: FeedSchedulePermit,
    now: datetime,
    *,
    interrupted: str | None = None,
) -> FeedScheduleOutcome:
    rows = [
        r
        for r in state.active_publication_state.posted_artworks
        if r["publication_id"] == permit.publication_id
    ]
    statuses = {r["status"] for r in rows}
    receipt = next(
        (r for r in ledger.records if r.publication_id == permit.publication_id), None
    )
    if statuses == {"PUBLISHED"}:
        publication_state.validate_live_receipt_coverage(state, ledger)
        classification = "SUCCESS"
    elif statuses & {"PUBLISHING", "AMBIGUOUS"}:
        classification = "AMBIGUOUS"
    elif statuses == {"EXPIRED"} or permit.publication_id is None:
        classification = interrupted or "DEFINITIVE_FAILURE"
    else:
        classification = interrupted or "INCOMPLETE"
    media_ids = {r.get("publish_response_media_id") or r.get("media_id") for r in rows}
    media_ids.discard(None)
    media_id = receipt.instagram_media_id if receipt else next(iter(media_ids), None)
    return FeedScheduleOutcome(
        classification=classification,
        recorded_at=stamp(now),
        safety_generation=state.generation + 1,
        receipt_generation=ledger.generation,
        publication_id=permit.publication_id,
        instagram_media_id=media_id,
        cleanup_pending=bool(
            state.active_publication_state.staging_media_cleanup_queue
            or state.active_publication_state.reel_staging_cleanup_queue
        ),
        reconciliation_pending=bool(
            statuses & {"PENDING", "PUBLISHING", "AMBIGUOUS"}
            or state.active_publication_state.receipt_sync_pending
        ),
    )


def reserve_in_history(
    history: dict[str, Any],
    authorization: ProductionAuthorization,
    publication_id: str,
    now: datetime,
) -> None:
    state = publication_state.validate_safety_state(history["_safety_state"])
    require_owner(state, authorization, status="ADMITTED", now=now)
    control = control_for(state).model_copy(deep=True)
    current = control.permits[-1]
    current.status = "RESERVED"
    current.publication_id = publication_id
    current.reservation_generation = state.generation + 1
    history["feed_schedule_control"] = control.model_dump(mode="json")


def before_publish_in_history(
    history: dict[str, Any],
    publication_id: str,
    authorization: ProductionAuthorization | None,
    now: datetime,
) -> None:
    consumed = next(
        (
            a
            for a in history.get("consumed_authorizations", [])
            if a["publication_id"] == publication_id
            and a["key"].startswith("schedule:")
        ),
        None,
    )
    if consumed is None:
        if authorization is not None and authorization.is_scheduled_feed:
            raise FeedScheduleError("SCHEDULE_RESERVATION_MISSING")
        return
    if authorization is None:
        raise FeedScheduleError("SCHEDULE_BOUNDARY_REQUIRES_OWNER")
    state = publication_state.validate_safety_state(history["_safety_state"])
    permit = require_owner(state, authorization, status="RESERVED", now=now)
    if permit.publication_id != publication_id or consumed["key"] != authorization.key:
        raise FeedScheduleError("SCHEDULE_RESERVATION_OWNER_INVALID")
    ledger, _ = publication_state.PublicationStateStore().load_receipts()
    require_cooldown(state, ledger, now)
    # Our own PENDING unit/media are expected; every other unresolved unit still blocks.
    filtered = state.model_dump(mode="json")
    filtered["active_publication_state"]["posted_artworks"] = [
        r
        for r in filtered["active_publication_state"]["posted_artworks"]
        if r["publication_id"] != publication_id
    ]
    require_clear_publication_state(
        publication_state.validate_safety_state(publication_state.seal(filtered)),
        ledger,
        owned_feed_ids=r2_media.list_owned_publication_ids() - {publication_id},
        owned_reel_ids=r2_media.list_owned_publication_ids(reel=True),
        now=now,
    )
    control = control_for(state).model_copy(deep=True)
    control.permits[-1].status = "PUBLISHING"
    history["feed_schedule_control"] = control.model_dump(mode="json")
