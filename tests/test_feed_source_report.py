import copy
from datetime import datetime, timedelta, timezone

import pytest

from src.theme_feasibility import (
    MAX_OBSERVATIONS_PER_THEME,
    ThemeFeasibilityStorageError,
    validate_state,
)

NOW = datetime(2026, 9, 5, 12, tzinfo=timezone.utc)


def _observation(
    theme_id: str,
    *,
    age_days: float = 0,
    success: bool = False,
    qualified: int = 0,
    category: str | None = None,
):
    return {
        "theme_id": theme_id,
        "attempted_at": (NOW - timedelta(days=age_days)).isoformat(),
        "success": success,
        "pool_status": "preferred" if success and qualified >= 12 else "narrow" if success else "unavailable",
        "qualified_count": qualified,
        "absolute_minimum": 5,
        "preferred_target": 12,
        "raw_count": qualified,
        "unique_count": qualified,
        "rights_qualified_count": qualified,
        "quality_qualified_count": qualified,
        "relevance_qualified_count": qualified,
        "queries_attempted": 3,
        "active_sources": ["aic", "cleveland", "met"],
        "unavailable_sources": [],
        "disabled_sources": [],
        "failure_reason": None if success else "insufficient_relevance_pool",
        "outcome_category": category or ("success" if success else "theme_unavailable"),
        "evidence_mode": "METADATA",
        "adapter_failures": [],
    }



def test_source_report_separates_global_funnel_from_source_failure_evidence():
    from src.feed_source_report import build_source_report, render_source_report
    observation = _observation('flowers', success=True, qualified=6)
    observation.update(raw_count=20, unique_count=12, rights_qualified_count=9,
                       quality_qualified_count=8, relevance_qualified_count=6)
    observation['adapter_failures'] = [{'source': 'met', 'category': 'RATE_LIMITED'},
                                       {'source': 'met', 'category': 'RATE_LIMITED'}]
    state = {'schema_version': 1, 'themes': {'flowers': [observation]}}
    before = copy.deepcopy(state)
    report = build_source_report(state, now=NOW)
    assert report['funnel'] == {'raw': 20, 'unique': 12, 'rights': 9, 'quality': 8, 'relevance': 6}
    met = next(row for row in report['sources'] if row['source'] == 'met')
    assert met['active_attempts'] == 1 and met['failed_attempts'] == 1
    assert met['failure_categories'] == {'RATE_LIMITED': 1}
    assert met['downloads'] is None
    assert 'indirme verimi ölçülmemiştir' in render_source_report(report)
    assert state == before


def test_source_report_does_not_double_count_replayed_or_future_evidence():
    from src.feed_source_report import build_source_report
    first = _observation('flowers', qualified=6)
    future = _observation('flowers', qualified=20)
    future['attempted_at'] = (NOW + timedelta(hours=1)).isoformat()
    report = build_source_report({'schema_version': 1, 'themes': {'flowers': [first, first, future]}}, now=NOW)
    assert report['observations'] == 1 and report['funnel']['raw'] == 6
    conflicting = {**first, 'raw_count': 30}
    report = build_source_report({'schema_version': 1, 'themes': {'flowers': [first, conflicting]}}, now=NOW)
    assert report['observations'] == 0


def test_source_report_rejects_malformed_state_and_defaults_to_unavailable():
    from src.feed_source_report import build_source_report, render_source_report
    with pytest.raises(ValueError):
        build_source_report({'schema_version': 1, 'themes': []}, now=NOW)
    assert 'Kaynak gözlemi belirtilmedi' in render_source_report(None)


def test_stored_observations_are_accepted_only_when_whole_and_bounded():
    whole = _observation('flowers', success=True, qualified=6)
    state = {'schema_version': 1, 'themes': {'flowers': [whole] * MAX_OBSERVATIONS_PER_THEME}}
    assert validate_state(state) is state
    failure = {'source': 'met', 'category': 'RATE_LIMITED', 'response_body': 'secret'}
    for rows in ([whole] * (MAX_OBSERVATIONS_PER_THEME + 1), [{**whole, 'theme_id': 'other'}],
                 [{**whole, 'attempted_at': '2026-09-05T12:00:00'}], [{**whole, 'raw_count': -1}],
                 [{**whole, 'adapter_failures': [failure]}], ['row']):
        with pytest.raises(ThemeFeasibilityStorageError):
            validate_state({'schema_version': 1, 'themes': {'flowers': rows}})
