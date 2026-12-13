"""Publish-side diversity limits (owner decision 2026-12-11).

The library takes every work that passes the quality rules; the museum (35%) and art type
(40%) shares that used to bound promotion now bound what is published instead. The window
is the works published in the last ``WINDOW_DAYS`` plus the works already in the queue
(the queue is published in order, so the window covers the queue order too) plus works
approved earlier in the same autopilot run.

A package breaks the limits when, after adding its works, a museum or art type it adds is
above its share *and* that share did not fall. A package that lowers an over-represented share
is always fine, so the window converges back under the limits instead of locking up. Below
``MIN_WINDOW_WORKS`` the shares are too noisy to judge (one carousel is six works).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

MAX_MUSEUM_SHARE = 0.35
MAX_TYPE_SHARE = 0.40
WINDOW_DAYS = 30
MIN_WINDOW_WORKS = 24
UNKNOWN = "unknown"

# canonical id -> (museum_code, art_type); unknown parts are "unknown" and never judged.
Profile = Callable[[str], tuple[str, str]]

LIMITS = {"museum": MAX_MUSEUM_SHARE, "art_type": MAX_TYPE_SHARE}


def museum_of(canonical_id: str) -> str:
    """Museum code from a canonical id such as ``nga_1234``."""
    head = str(canonical_id or "").split("_", 1)[0].strip().lower()
    return head or UNKNOWN


@dataclass
class DiversityWindow:
    counts: dict[str, Counter] = field(default_factory=lambda: {dim: Counter() for dim in LIMITS})
    total: int = 0

    @classmethod
    def from_ids(cls, ids: Iterable[str], profile: Profile) -> DiversityWindow:
        window = cls()
        window.add(ids, profile)
        return window

    def add(self, ids: Iterable[str], profile: Profile) -> None:
        for cid in dict.fromkeys(str(i) for i in ids if i):
            museum, art_type = profile(cid)
            self.counts["museum"][museum] += 1
            self.counts["art_type"][art_type] += 1
            self.total += 1

    def shares(self, dim: str) -> dict[str, float]:
        return {k: round(v / self.total, 3) for k, v in self.counts[dim].most_common()} if self.total else {}

    def violations(self, ids: Iterable[str], profile: Profile) -> list[dict[str, Any]]:
        """Limits a package would break: ``[{dim, key, before, after, limit}]``, worst first."""
        unique = list(dict.fromkeys(str(i) for i in ids if i))
        after_total = self.total + len(unique)
        if not unique or after_total < MIN_WINDOW_WORKS:
            return []
        added = {dim: Counter() for dim in LIMITS}
        for cid in unique:
            museum, art_type = profile(cid)
            added["museum"][museum] += 1
            added["art_type"][art_type] += 1
        out = []
        for dim, limit in LIMITS.items():
            for key, n in added[dim].items():
                if key == UNKNOWN:
                    continue
                before = self.counts[dim][key] / self.total if self.total else 0.0
                after = (self.counts[dim][key] + n) / after_total
                if after > limit and after >= before:
                    out.append({"dim": dim, "key": key, "before": round(before, 3), "after": round(after, 3),
                                "limit": limit})
        return sorted(out, key=lambda v: v["limit"] - v["after"])

    def overshoot(self, ids: Iterable[str], profile: Profile) -> float:
        """How far a package pushes shares past their limits (0 when it breaks none)."""
        return round(sum(v["after"] - v["limit"] for v in self.violations(ids, profile)), 4)


def package_ids(manifest: dict[str, Any]) -> list[str]:
    """Canonical ids of a package's cover and inner works."""
    ids = []
    for art in [manifest.get("cover_artwork") or {}, *(manifest.get("artworks") or [])]:
        cid = str(art.get("canonical_id") or art.get("id") or "")
        if cid and cid != "None":
            ids.append(cid)
    return list(dict.fromkeys(ids))


def library_profile(db_path: Any) -> Profile:
    """Profile backed by the library DB (read-only), cached per id; museum falls back to the id prefix."""
    import sqlite3

    from src.library_collection import _row_art_type

    cache: dict[str, tuple[str, str]] = {}

    def profile(cid: str) -> tuple[str, str]:
        if cid not in cache:
            row = None
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                try:
                    row = conn.execute("SELECT museum_code, classification, artistic_technique_json "
                                       "FROM normalized_artworks WHERE canonical_id = ?", (cid,)).fetchone()
                finally:
                    conn.close()
            except sqlite3.Error:
                row = None
            if row is None:
                cache[cid] = (museum_of(cid), UNKNOWN)
            else:
                cache[cid] = (str(row[0] or museum_of(cid)).lower(), _row_art_type(row[1], row[2]))
        return cache[cid]

    return profile
