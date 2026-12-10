"""Policy helpers for the existing museum image cache (Phase 9).

Kept small on purpose; the cache itself is still the per-artwork ``<canonical_id>.jpg``
files that Studio and the selector already use. This module adds:

* failure memory: a URL that just failed is not requested again on every slot
  (permanent failures such as 403/404 or a too-small image for 14 days, transient
  ones such as 429/5xx/522/timeouts for 6 hours),
* per-host politeness: at most two concurrent requests and a minimum gap between
  requests to the same museum host; ``Retry-After`` is honoured, never bypassed,
* provenance sidecars ``<id>.meta.json`` (artwork id, URL, source, licence, size, sha256),
* quarantine instead of deletion for corrupt or invalid cached files,
* cache size reporting for the soft disk limit.

Nothing here deletes a cached image.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

FAILURE_FILE = "_fetch_failures.json"
QUARANTINE_DIR = "_quarantine"
PERMANENT_RETRY_AFTER = timedelta(days=14)
TRANSIENT_RETRY_AFTER = timedelta(hours=6)
PER_HOST_CONCURRENCY = 2
PER_HOST_MIN_INTERVAL_S = 0.5
# A museum host that times out or returns 5xx this many times in a row is skipped for
# HOST_CIRCUIT_OPEN_S (the Phase 8 Cleveland 522/ReadTimeout pattern cost 20 s per image).
# The open state is also written to the cache dir, because every scheduled slot is a new
# process and would otherwise pay the three slow failures again.
HOST_FAILURE_THRESHOLD = 3
HOST_FAILURE_WINDOW = 6  # a partly working host (one success among many 522s) still trips
HOST_CIRCUIT_OPEN_S = 1800.0
HOSTS_KEY = "__hosts_unavailable_until__"
DEFAULT_CACHE_SOFT_LIMIT_GB = 4.0

_PERMANENT_PREFIXES = (
    "HTTP 400", "HTTP 401", "HTTP 403", "HTTP 404", "HTTP 410", "HTTP 451",
    "invalid_image",
)


def is_permanent_failure(reason: str) -> bool:
    return any(str(reason).startswith(p) for p in _PERMANENT_PREFIXES)


def is_retryable_status(status: int) -> bool:
    return status in (429, 500, 502, 503, 504, 520, 521, 522, 523, 524)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ failure memory
_FAILURE_LOCK = threading.Lock()


def _failure_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / FAILURE_FILE


def _load_failures(cache_dir: Path) -> dict[str, Any]:
    path = _failure_path(cache_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def recent_failure(cache_dir: Path | None, url: str, *, now: datetime | None = None) -> str | None:
    """The remembered failure reason when ``url`` failed recently enough to skip it."""
    if cache_dir is None or not url:
        return None
    with _FAILURE_LOCK:
        entry = _load_failures(Path(cache_dir)).get(url)
    if not isinstance(entry, Mapping):
        return None
    try:
        failed_at = datetime.fromisoformat(str(entry.get("at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    reason = str(entry.get("reason") or "download_failed")
    window = PERMANENT_RETRY_AFTER if is_permanent_failure(reason) else TRANSIENT_RETRY_AFTER
    if (now or _now()) - failed_at < window:
        return reason
    return None


def remember_failure(cache_dir: Path | None, url: str, reason: str) -> None:
    if cache_dir is None or not url:
        return
    cache_dir = Path(cache_dir)
    with _FAILURE_LOCK:
        data = _load_failures(cache_dir)
        prev = data.get(url) if isinstance(data.get(url), Mapping) else {}
        data[url] = {
            "reason": reason,
            "at": _now().isoformat().replace("+00:00", "Z"),
            "count": int(prev.get("count") or 0) + 1,
        }
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = _failure_path(cache_dir).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(_failure_path(cache_dir))


def forget_failure(cache_dir: Path | None, url: str) -> None:
    if cache_dir is None or not url:
        return
    with _FAILURE_LOCK:
        data = _load_failures(Path(cache_dir))
        if url in data:
            data.pop(url)
            tmp = _failure_path(Path(cache_dir)).with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
            tmp.replace(_failure_path(Path(cache_dir)))


def host_open_persisted(cache_dir: Path | None, url: str, *, now: datetime | None = None) -> bool:
    if cache_dir is None:
        return False
    host = urlsplit(url).netloc.lower()
    with _FAILURE_LOCK:
        hosts = _load_failures(Path(cache_dir)).get(HOSTS_KEY) or {}
    try:
        until = datetime.fromisoformat(str(hosts.get(host)).replace("Z", "+00:00"))
    except ValueError:
        return False
    return (now or _now()) < until


def persist_host_open(cache_dir: Path | None, url: str) -> None:
    if cache_dir is None:
        return
    host = urlsplit(url).netloc.lower()
    until = (_now() + timedelta(seconds=HOST_CIRCUIT_OPEN_S)).isoformat().replace("+00:00", "Z")
    with _FAILURE_LOCK:
        data = _load_failures(Path(cache_dir))
        hosts = data.get(HOSTS_KEY) if isinstance(data.get(HOSTS_KEY), dict) else {}
        hosts[host] = until
        data[HOSTS_KEY] = hosts
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
        tmp = _failure_path(Path(cache_dir)).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(_failure_path(Path(cache_dir)))


# ------------------------------------------------------------------ host politeness
class _HostGate:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sems: dict[str, threading.BoundedSemaphore] = {}
        self._last: dict[str, float] = {}
        self._blocked_until: dict[str, float] = {}
        self._recent: dict[str, list[bool]] = {}  # True = transient failure
        self._open_until: dict[str, float] = {}

    def is_open(self, url: str) -> bool:
        """True while the host's circuit is open (requests are skipped, not sent)."""
        host = urlsplit(url).netloc.lower()
        with self._lock:
            return time.monotonic() < self._open_until.get(host, 0.0)

    def report(self, url: str, *, transient_failure: bool) -> bool:
        """Record one result; True when this result just opened the host circuit.

        Opens when at least HOST_FAILURE_THRESHOLD of the last HOST_FAILURE_WINDOW results
        for the host are transient failures and they are at least half of that window.
        """
        host = urlsplit(url).netloc.lower()
        with self._lock:
            window = self._recent.setdefault(host, [])
            window.append(transient_failure)
            del window[:-HOST_FAILURE_WINDOW]
            failures = sum(window)
            if transient_failure and failures >= HOST_FAILURE_THRESHOLD and failures * 2 >= len(window):
                self._open_until[host] = time.monotonic() + HOST_CIRCUIT_OPEN_S
                window.clear()
                return True
            return False

    def reset(self) -> None:
        with self._lock:
            self._blocked_until.clear()
            self._recent.clear()
            self._open_until.clear()
            self._last.clear()

    def _sem(self, host: str) -> threading.BoundedSemaphore:
        with self._lock:
            if host not in self._sems:
                self._sems[host] = threading.BoundedSemaphore(PER_HOST_CONCURRENCY)
            return self._sems[host]

    def acquire(self, url: str) -> str:
        host = urlsplit(url).netloc.lower()
        self._sem(host).acquire()
        while True:
            with self._lock:
                now = time.monotonic()
                ready_at = max(
                    self._last.get(host, 0.0) + PER_HOST_MIN_INTERVAL_S,
                    self._blocked_until.get(host, 0.0),
                )
                if now >= ready_at:
                    self._last[host] = now
                    return host
            time.sleep(min(ready_at - now, 1.0))

    def release(self, host: str) -> None:
        self._sem(host).release()

    def back_off(self, url: str, seconds: float) -> None:
        host = urlsplit(url).netloc.lower()
        with self._lock:
            self._blocked_until[host] = max(self._blocked_until.get(host, 0.0), time.monotonic() + seconds)


HOST_GATE = _HostGate()


def retry_after_seconds(headers: Mapping[str, str] | None, default: float = 2.0) -> float:
    raw = str((headers or {}).get("Retry-After") or "").strip()
    if raw.isdigit():
        return float(raw)
    return default


# ------------------------------------------------------------------ provenance / integrity
def sidecar_path(image_path: Path) -> Path:
    return image_path.with_name(image_path.stem + ".meta.json")


def write_sidecar(image_path: Path, item: Mapping[str, Any], *, width: int, height: int) -> None:
    """Record where a cached image came from and under which licence (best effort)."""
    try:
        data = image_path.read_bytes()
    except OSError:
        return
    meta = {
        "canonical_id": str(item.get("canonical_id") or item.get("id") or ""),
        "image_url": str(item.get("image_url") or ""),
        "source_url": str(item.get("source_url") or item.get("artwork_url") or ""),
        "museum": str(item.get("museum") or item.get("museum_name") or item.get("source") or ""),
        "license": str(item.get("license") or item.get("image_license") or ""),
        "rights_status": str(item.get("rights_status") or ""),
        "width": width,
        "height": height,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "fetched_at": _now().isoformat().replace("+00:00", "Z"),
    }
    tmp = sidecar_path(image_path).with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(sidecar_path(image_path))
    except OSError:
        tmp.unlink(missing_ok=True)


def read_sidecar(image_path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(sidecar_path(image_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def quarantine(path: Path, reason: str) -> Path | None:
    """Move an invalid cached file aside instead of deleting it."""
    if not path.is_file():
        return None
    qdir = path.parent / QUARANTINE_DIR
    qdir.mkdir(parents=True, exist_ok=True)
    target = qdir / f"{path.stem}.{int(time.time())}{path.suffix}"
    try:
        shutil.move(str(path), target)
        target.with_suffix(target.suffix + ".reason.txt").write_text(reason + "\n", encoding="utf-8")
        return target
    except OSError:
        return None


def cache_size_bytes(*dirs: Path | None) -> int:
    total = 0
    for directory in dirs:
        if directory is None or not Path(directory).is_dir():
            continue
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
    return total


def cache_soft_limit_bytes() -> int:
    raw = os.environ.get("ARTFOLIO_IMAGE_CACHE_SOFT_LIMIT_GB", "")
    try:
        gb = float(raw) if raw else DEFAULT_CACHE_SOFT_LIMIT_GB
    except ValueError:
        gb = DEFAULT_CACHE_SOFT_LIMIT_GB
    return int(gb * 1e9)


# ------------------------------------------------------------------ working resolution
# Covers use at most 1800 px and slides 1080 px. Cover Lab already normalises its own
# downloads to 2800 px; the Studio cache and render loaders now use the same ceiling, so a
# 62 MP museum master (Mia, 6459x9620) is no longer decoded at full size several times.
WORKING_MAX_EDGE = 2800


def load_working_rgb(path: Path | str, max_edge: int = WORKING_MAX_EDGE):
    """Open an image as RGB, decoded at most ``max_edge`` on the long side (file untouched)."""
    from PIL import Image, ImageOps

    with Image.open(path) as raw:
        if raw.format == "JPEG":
            raw.draft("RGB", (max_edge, max_edge))  # DCT scaling: decode smaller, far less memory
        img = ImageOps.exif_transpose(raw).convert("RGB")
    if max(img.size) > max_edge:
        img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return img
