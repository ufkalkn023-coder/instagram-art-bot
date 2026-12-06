"""Base harvester class with polite rate limiting, retries, stop control, and resumable cursors."""

from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import requests

from src.design_harvest.database import DesignAssetRecord, DesignLibraryDB
from src.design_harvest.dedup import DeduplicationIndex
from src.design_harvest.license_guard import utc_now_iso
from src.design_harvest.paths import DesignLibraryPaths, resolve_design_library_paths
from src.design_harvest.storage import StorageManager

USER_AGENT = "ArtfolioDesignHarvestEngine/1.0 (https://github.com/artfolio; open-access-design-research)"


@dataclass
class SourceHarvestResult:
    source_platform: str
    display_name: str
    connection_status: str = "connected"  # connected | pending_connection | partial | error | stopped
    api_requirements: str = "No API key required"
    found_count: int = 0
    accepted_count: int = 0
    review_sa_count: int = 0
    needs_review_count: int = 0
    rejected_count: int = 0
    duplicate_count: int = 0
    downloaded_files_count: int = 0
    downloaded_bytes: int = 0
    rejection_reasons: Counter[str] = field(default_factory=Counter)
    resume_cursor: dict[str, Any] = field(default_factory=dict)
    last_error: str = ""
    notes: str = ""
    elapsed_seconds: float = 0.0

    def to_status_dict(self) -> dict[str, Any]:
        return {
            "source_platform": self.source_platform,
            "display_name": self.display_name,
            "connection_status": self.connection_status,
            "api_requirements": self.api_requirements,
            "last_run_at": utc_now_iso(),
            "found_count": self.found_count,
            "accepted_count": self.accepted_count,
            "review_sa_count": self.review_sa_count,
            "needs_review_count": self.needs_review_count,
            "rejected_count": self.rejected_count,
            "duplicate_count": self.duplicate_count,
            "downloaded_files_count": self.downloaded_files_count,
            "downloaded_bytes": self.downloaded_bytes,
            "rejection_reasons": dict(self.rejection_reasons.most_common(20)),
            "resume_cursor": dict(self.resume_cursor),
            "last_error": self.last_error,
            "notes": self.notes,
        }


class BaseHarvester:
    source_platform: str = "base"
    display_name: str = "Base Source"
    api_requirements: str = "No API key required"

    def __init__(
        self,
        *,
        db: DesignLibraryDB,
        dedup: DeduplicationIndex,
        storage: StorageManager,
        paths: DesignLibraryPaths | None = None,
        stop_event: threading.Event | None = None,
    ):
        self.db = db
        self.dedup = dedup
        self.storage = storage
        self.paths = paths or resolve_design_library_paths()
        self.stop_event = stop_event or threading.Event()
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self.custom_families = [f for f in self.db.list_design_families() if not f.get("is_core")]

    def should_stop(self) -> bool:
        return self.stop_event.is_set()

    def get_with_retry(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: int = 20,
        max_retries: int = 3,
        stream: bool = False,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(max_retries):
            if self.should_stop():
                raise InterruptedError("Harvest stopped by user")
            try:
                resp = self.session.get(url, params=params, timeout=timeout, stream=stream, headers=headers)
                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    wait = min(15.0, float(retry_after)) if (retry_after and retry_after.isdigit()) else (2.0 * (attempt + 1))
                    resp.close()
                    time.sleep(wait)
                    continue
                if 500 <= resp.status_code < 600 and attempt < max_retries - 1:
                    resp.close()
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return resp
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < max_retries - 1:
                    time.sleep(1.5 * (attempt + 1))
        if last_exc:
            raise last_exc
        raise RuntimeError(f"Request failed after {max_retries} retries: {url}")

    def _merge_prior_counters(self, result: SourceHarvestResult, resume: bool) -> None:
        """Preserve cumulative counts when resuming an existing source."""
        if not resume:
            return
        for existing in self.db.get_source_statuses():
            if existing["source_platform"] == self.source_platform:
                result.found_count += int(existing.get("found_count", 0))
                result.accepted_count += int(existing.get("accepted_count", 0))
                result.review_sa_count += int(existing.get("review_sa_count", 0))
                result.needs_review_count += int(existing.get("needs_review_count", 0))
                result.rejected_count += int(existing.get("rejected_count", 0))
                result.duplicate_count += int(existing.get("duplicate_count", 0))
                result.downloaded_files_count += int(existing.get("downloaded_files_count", 0))
                result.downloaded_bytes += int(existing.get("downloaded_bytes", 0))
                for k, v in (existing.get("rejection_reasons") or {}).items():
                    result.rejection_reasons[k] += int(v)
                break

    def _flush_batch(self, batch: list[DesignAssetRecord]) -> None:
        if batch:
            self.db.upsert_assets_batch(batch)
            batch.clear()

    def harvest(self, *, limit: int = 50, resume: bool = True) -> SourceHarvestResult:
        raise NotImplementedError
