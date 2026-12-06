"""Museum supply failures must degrade the pool visibly, never silently."""

from __future__ import annotations

from src import museum_pool


class _FailingAdapter:
    def fetch_candidates(self, **_kwargs):
        raise ConnectionError("museum unreachable")


def test_failing_museum_adapter_is_logged_by_name(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(
        museum_pool,
        "_default_pool_adapter_specs",
        lambda _query_count: [("smk", _FailingAdapter(), 2, 1)],
    )
    with caplog.at_level("WARNING", logger="src.museum_pool"):
        result = museum_pool.fetch_verified_museum_pool(tmp_path, target_count=1, queries=("light",))
    assert result["newly_fetched"] == 0
    messages = [r.getMessage() for r in caplog.records]
    assert any("museum_pool_adapter_failed" in m and "adapter=smk" in m and "ConnectionError" in m for m in messages)
    assert all("museum unreachable" not in m for m in messages)


def test_corrupt_pool_index_is_reported_before_refetching(monkeypatch, tmp_path, caplog):
    (tmp_path / "pool_index.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(museum_pool, "_default_pool_adapter_specs", lambda _query_count: [])
    with caplog.at_level("WARNING", logger="src.museum_pool"):
        museum_pool.fetch_verified_museum_pool(tmp_path, target_count=1, queries=("light",))
    assert any("museum_pool_index_unreadable" in r.getMessage() for r in caplog.records)

