"""Guards the ``src.history_tracker`` compatibility facade over ``src.history``.

Tests and runtime code patch ``history_tracker.<name>``; the facade must forward
those patches to every ``src.history`` submodule that resolves the name, or internal
cross-module callers would silently keep using the real implementation.
"""

import logging

import pytest

from src import history_tracker
from src.history import queries, reservations, storage


def _implementation_names():
    return sorted({
        name
        for module in history_tracker._IMPLEMENTATION_MODULES
        for name in vars(module)
        if not name.startswith("__")
    })


def test_facade_exposes_every_implementation_name():
    missing = [name for name in _implementation_names() if not hasattr(history_tracker, name)]
    assert missing == []


def test_facade_patches_reach_every_submodule_and_undo_restores(monkeypatch):
    modules = history_tracker._IMPLEMENTATION_MODULES
    originals = {
        (module.__name__, name): value
        for module in modules
        for name, value in vars(module).items()
        if not name.startswith("__")
    }
    sentinel = object()
    with monkeypatch.context() as patch:
        for name in _implementation_names():
            patch.setattr(history_tracker, name, sentinel)
        unforwarded = [
            (module.__name__, name)
            for (module_name, name) in originals
            for module in modules
            if module.__name__ == module_name and vars(module)[name] is not sentinel
        ]
        assert unforwarded == []
    for module in modules:
        for name, value in vars(module).items():
            if (module.__name__, name) in originals:
                assert value is originals[(module.__name__, name)]


def test_patched_loader_and_uploader_drive_cross_module_callers(monkeypatch):
    history = {"posted_artworks": [], "publications": []}
    uploads = []
    monkeypatch.setattr(history_tracker, "load_history_with_etag", lambda: (history, "etag-1"))
    monkeypatch.setattr(
        history_tracker,
        "_upload_history",
        lambda payload, etag=None: uploads.append((payload, etag)),
    )

    assert queries.load_history_with_etag is history_tracker.load_history_with_etag
    assert reservations._upload_history is history_tracker._upload_history
    assert storage._upload_history is history_tracker._upload_history

    history_tracker.reserve_artworks([{"id": "aic_1", "title": "T", "artist": "A"}], "single")

    assert len(uploads) == 1
    assert uploads[0][1] == "etag-1"
    assert "aic_1" in history_tracker.get_posted_ids()


def test_history_logs_keep_the_historical_logger_name(caplog):
    for module in history_tracker._IMPLEMENTATION_MODULES:
        logger = vars(module).get("logger")
        if logger is not None:
            assert logger.name == "src.history_tracker"
    with caplog.at_level(logging.INFO, logger="src.history_tracker"):
        history_tracker.logger.info("facade-probe")
    assert any(record.name == "src.history_tracker" for record in caplog.records)


@pytest.mark.parametrize("name", ["datetime", "random", "uuid", "timezone", "boto3"])
def test_original_collaborator_imports_remain_reachable(name):
    assert hasattr(history_tracker, name)
