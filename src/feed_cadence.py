"""Pure clock derivation shared by schedule models, writers and admission."""
from datetime import datetime, timedelta, timezone

SIX_HOURLY = 'six_hourly_utc17'
# One post a day in the 17:17 UTC window. The one-hour window already keeps scheduled
# posts about a day apart; 12 h spacing only stops a burst after an off-schedule manual
# post, and lets a manual post made any time before 05:17 UTC keep the same day's slot.
DAILY_ONCE = 'daily_once_utc1717'
DAILY_ONCE_SPACING = timedelta(hours=12)
# Spacing stored by daily_once states written before the 12 h change; still accepted on load.
LEGACY_DAILY_ONCE_SPACING = timedelta(hours=20)
LEGACY_SPACING = timedelta(hours=48)
SIX_HOUR_SPACING = timedelta(hours=6)
# Feed posts a day (owner decision 2026-12-14: four, one per six_hourly_utc17 window).
# Stock days and autopilot refill divide by this; the tick hours (scripts/feed_tick.py,
# workers/feed-tick) decide which windows get a run. To post three a day, set 3 here and
# drop one six-hour window from the tick hours and the Feed workflow cron.
FEED_POSTS_PER_DAY = 4


def timestamp(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError('Schedule clock must include a timezone')
    return result.astimezone(timezone.utc)


def control_cadence(control):
    if control.get('continuous_approvals'):
        return control['continuous_approvals'][-1]['cadence']
    if control.get('permits'):
        return control['permits'][-1]['cadence']
    return 'daily_utc1717'


def nominal_success(control):
    """A completed same-policy permit can anchor the next nominal six-hour slot."""
    completed = timestamp(control['latest_successful_feed_at'])
    matching = [p for p in control.get('permits', [])
                if p.get('publication_id') == control['latest_successful_feed_id']]
    if len(matching) != 1:
        return None
    permit = matching[0]
    outcome = permit.get('outcome')
    if (permit['cadence'] != SIX_HOURLY or permit['status'] != 'SUCCESS'
            or not outcome or outcome['classification'] != 'SUCCESS'
            or outcome['cleanup_pending'] or outcome['reconciliation_pending']
            or outcome['publication_id'] != control['latest_successful_feed_id']
            or timestamp(outcome['recorded_at']) < completed):
        return None
    slot = timestamp(permit['slot_at'])
    # Keep the derivation for historical one-hour permits immutable. New wider
    # permits use completion+6h after a delayed success to prevent catch-up bursts.
    historical_window = timestamp(permit['expires_at']) <= slot + timedelta(hours=1)
    timely_completion = SIX_HOUR_SPACING if historical_window else timedelta(hours=1)
    if not slot <= completed < slot + timely_completion:
        return None
    return permit


def eligibility_deadline(control):
    completed = timestamp(control['latest_successful_feed_at'])
    if control_cadence(control) == DAILY_ONCE:
        return completed + DAILY_ONCE_SPACING
    if control['schema_version'] == 1 or control_cadence(control) != SIX_HOURLY:
        return completed + LEGACY_SPACING
    permit = nominal_success(control)
    return timestamp(permit['slot_at']) + SIX_HOUR_SPACING if permit else completed + SIX_HOUR_SPACING


def legacy_daily_once_eligibility(control, stored):
    """True when a stored daily_once deadline was written under the earlier 20 h spacing."""
    return (control_cadence(control) == DAILY_ONCE
            and stored == timestamp(control['latest_successful_feed_at']) + LEGACY_DAILY_ONCE_SPACING)
