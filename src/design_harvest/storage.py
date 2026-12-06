"""Storage budget manager (5 GB default cap) and safe local file downloader.

Enforces metadata-first storage discipline on MacBook Air M2 (512 GB SSD):
- Tracks exact disk usage across `data/design_library` and `assets/design_library`.
- Blocks local downloads once the configured cap (5 GB) would be exceeded, while
  allowing lightweight metadata indexing to continue cleanly.
- Computes SHA-256 content hashes atomically on download.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from src.design_harvest.paths import DesignLibraryPaths, resolve_design_library_paths

ALLOWED_DOWNLOAD_SCHEMES = frozenset({"https", "http"})


@dataclass(frozen=True)
class StorageSnapshot:
    total_bytes: int
    limit_bytes: int
    remaining_bytes: int
    utilization_pct: float
    by_bucket_bytes: dict[str, int]
    file_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_bytes": self.total_bytes,
            "total_mb": round(self.total_bytes / (1024 * 1024), 2),
            "limit_bytes": self.limit_bytes,
            "limit_gb": round(self.limit_bytes / (1024 * 1024 * 1024), 2),
            "remaining_bytes": self.remaining_bytes,
            "remaining_mb": round(self.remaining_bytes / (1024 * 1024), 2),
            "utilization_pct": round(self.utilization_pct, 2),
            "by_bucket_mb": {k: round(v / (1024 * 1024), 2) for k, v in self.by_bucket_bytes.items()},
            "by_bucket_bytes": dict(self.by_bucket_bytes),
            "file_counts": dict(self.file_counts),
        }


class StorageManager:
    """Enforces the Design Library storage cap and manages atomic local asset writes."""

    def __init__(self, paths: DesignLibraryPaths | None = None):
        self.paths = paths or resolve_design_library_paths()
        for d in (
            self.paths.data_dir,
            self.paths.fonts_dir,
            self.paths.templates_dir,
            self.paths.textures_dir,
            self.paths.components_dir,
            self.paths.previews_dir,
            self.paths.downloads_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    def _dir_stats(self, root: Path) -> tuple[int, int]:
        if not root.exists():
            return 0, 0
        total = 0
        count = 0
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                    count += 1
                except OSError:
                    continue
        return total, count

    def snapshot(self) -> StorageSnapshot:
        buckets = {
            "database_and_state": self.paths.data_dir,
            "fonts": self.paths.fonts_dir,
            "templates": self.paths.templates_dir,
            "textures": self.paths.textures_dir,
            "components": self.paths.components_dir,
            "previews": self.paths.previews_dir,
            "on_demand": self.paths.downloads_dir,
        }
        by_bucket: dict[str, int] = {}
        counts: dict[str, int] = {}
        total = 0
        for name, directory in buckets.items():
            b, c = self._dir_stats(directory)
            by_bucket[name] = b
            counts[name] = c
            total += b
        limit = max(1, self.paths.storage_limit_bytes)
        remaining = max(0, limit - total)
        return StorageSnapshot(
            total_bytes=total,
            limit_bytes=limit,
            remaining_bytes=remaining,
            utilization_pct=(total / limit) * 100.0,
            by_bucket_bytes=by_bucket,
            file_counts=counts,
        )

    def can_store(self, additional_bytes: int) -> bool:
        snap = self.snapshot()
        return (snap.total_bytes + max(0, additional_bytes)) <= snap.limit_bytes

    def write_bytes_atomic(self, dest: Path, data: bytes) -> tuple[Path, int, str]:
        if not self.can_store(len(data)):
            raise OSError(
                f"Design Library storage limit ({self.paths.storage_limit_bytes} bytes) reached; "
                f"refusing to write {len(data)} bytes to {dest.name}."
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(data).hexdigest()
        fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=dest.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
            os.replace(tmp_name, dest)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return dest, len(data), digest

    def download_file(
        self,
        url: str,
        dest: Path,
        *,
        session: requests.Session | None = None,
        max_bytes: int = 25 * 1024 * 1024,
        timeout: int = 25,
    ) -> tuple[Path, int, str]:
        """Safely download a single file with size cap, storage cap, and SHA-256 verification."""
        parsed = urlsplit(url)
        if parsed.scheme not in ALLOWED_DOWNLOAD_SCHEMES:
            raise ValueError(f"Unsupported URL scheme: {parsed.scheme}")
        if dest.is_file() and dest.stat().st_size > 0:
            raw = dest.read_bytes()
            return dest, len(raw), hashlib.sha256(raw).hexdigest()

        sess = session or requests.Session()
        resp = sess.get(url, timeout=timeout, stream=True)
        resp.raise_for_status()
        cl = resp.headers.get("Content-Length")
        if cl and cl.isdigit():
            expected = int(cl)
            if expected > max_bytes:
                resp.close()
                raise ValueError(f"Remote file too large ({expected} > {max_bytes} bytes): {url}")
            if not self.can_store(expected):
                resp.close()
                raise OSError("Design Library 5 GB storage limit would be exceeded.")

        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > max_bytes:
                resp.close()
                raise ValueError(f"Downloaded bytes exceeded max_bytes ({max_bytes}) for {url}")
        resp.close()
        return self.write_bytes_atomic(dest, bytes(buf))
