"""Opt-in stage timing for autonomous production runs.

Existing Studio code wraps its expensive steps in ``stage("name")``. Outside an active
``collect_stages()`` block the wrapper is a no-op, so Studio behaviour and tests are
unchanged. Inside one, each stage records wall time *exclusive* of nested stages (for
example image downloads inside the artwork search), so the per-stage numbers add up to
the measured total instead of double counting.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator


class StageCollector:
    def __init__(self) -> None:
        self.exclusive_s: dict[str, float] = {}
        self.calls: dict[str, int] = {}
        self._stack: list[list[float]] = []  # [start, child_time]
        self.counters: dict[str, float] = {}
        self._counter_lock = threading.Lock()

    def add(self, name: str, value: float = 1) -> None:
        with self._counter_lock:  # prefetch threads count concurrently
            self.counters[name] = self.counters.get(name, 0) + value

    def _enter(self) -> None:
        self._stack.append([time.perf_counter(), 0.0])

    def _exit(self, name: str) -> None:
        start, child = self._stack.pop()
        elapsed = time.perf_counter() - start
        self.exclusive_s[name] = self.exclusive_s.get(name, 0.0) + max(0.0, elapsed - child)
        self.calls[name] = self.calls.get(name, 0) + 1
        if self._stack:
            self._stack[-1][1] += elapsed

    def summary(self) -> dict[str, dict[str, float]]:
        return {
            name: {"seconds": round(sec, 3), "calls": self.calls.get(name, 0)}
            for name, sec in sorted(self.exclusive_s.items())
        }


def count(name: str, value: float = 1) -> None:
    """Add ``value`` to counter ``name`` of the active collector (no-op outside one)."""
    collector = _ACTIVE.get()
    if collector is not None:
        collector.add(name, value)


_ACTIVE: ContextVar[StageCollector | None] = ContextVar("artfolio_stage_collector", default=None)


@contextmanager
def stage(name: str) -> Iterator[None]:
    collector = _ACTIVE.get()
    if collector is None:
        yield
        return
    collector._enter()
    try:
        yield
    finally:
        collector._exit(name)


@contextmanager
def collect_stages() -> Iterator[StageCollector]:
    collector = StageCollector()
    token = _ACTIVE.set(collector)
    try:
        yield collector
    finally:
        _ACTIVE.reset(token)
