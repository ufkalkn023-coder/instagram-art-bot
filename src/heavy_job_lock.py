"""One heavy job at a time on the production Mac (owner decision 2026-12-18).

The spec writer (Claude runs, image downloads), the autopilot (packaging and R2 queue writes) and
the nightly library job all move a lot of data. On 2026-12-18 the spec writer and the autopilot ran
together, the line saturated and R2 writes timed out, which left uncertain queue writes behind.
Each of them now holds this lock for its whole run; a job that finds it taken waits for it.

The lock is ``fcntl.flock`` on a file, so the kernel releases it when the holder exits or dies:
there is no stale lock to clean up. ``ARTFOLIO_HEAVY_JOB_LOCK`` points it elsewhere (tests) or,
set to ``off``, turns it off.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LOCK = Path.home() / "Library" / "Application Support" / "ArtfolioStudio" / "heavy-job.lock"
ENV_LOCK = "ARTFOLIO_HEAVY_JOB_LOCK"


class HeavyJobBusy(RuntimeError):
    """Another heavy job still held the lock when the wait ran out."""


def lock_path() -> Path | None:
    value = os.environ.get(ENV_LOCK, "").strip()
    if value.lower() == "off":
        return None
    return Path(value) if value else DEFAULT_LOCK


def holder(path: Path) -> str:
    """Who holds the lock, as its holder wrote it (job and pid), for log lines."""
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return ""
    return f"{data.get('job')} (pid {data.get('pid')}, since {data.get('since')})" if data.get("job") else ""


@contextmanager
def heavy_job(name: str, *, wait_seconds: float, poll_seconds: float = 30.0, path: Path | None = None,
              log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep,
              clock: Callable[[], float] = time.monotonic) -> Iterator[Path | None]:
    """Hold the heavy-job lock for the ``with`` block, waiting up to ``wait_seconds`` for it."""
    target = path if path is not None else lock_path()
    if target is None:
        yield None
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = open(target, "a+", encoding="utf-8")  # noqa: SIM115 - held for the whole block
    try:
        deadline = clock() + wait_seconds
        announced = False
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if clock() >= deadline:
                    raise HeavyJobBusy(f"{name}: {holder(target) or 'another heavy job'} still holds "
                                       f"{target} after {int(wait_seconds)} s") from None
                if not announced:
                    log(f"{name}: waiting for {holder(target) or 'another heavy job'}")
                    announced = True
                sleep(poll_seconds)
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"job": name, "pid": os.getpid(),
                                 "since": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
        handle.flush()
        yield target
    finally:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()
