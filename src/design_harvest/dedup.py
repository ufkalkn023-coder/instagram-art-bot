"""Multi-layer Deduplication & Museum Library overlap prevention.

Deduplicates across:
1. Existing Artfolio Museum Library (`artfolio_knowledge_v1_4_1.sqlite3`, read-only)
   so existing museum artworks are never duplicated or re-downloaded.
2. Source record ID (`source_platform:source_record_id`).
3. Normalized image/source URL (stripping tracking params, scheme/www noise).
4. Exact SHA-256 content hash.
5. Normalized `(title, designer)` signature.
6. Perceptual 64-bit dHash similarity (`>= 0.94`).
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.cover_lab.artwork_analysis import dhash_similarity
from src.design_harvest.database import DesignLibraryDB
from src.design_harvest.paths import DesignLibraryPaths, resolve_design_library_paths

_STRIP_PARAMS = frozenset({"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"})
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def normalize_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower().removeprefix("www.")
        path = parts.path.rstrip("/") or "/"
        kept_q = sorted((k, v) for k, v in parse_qsl(parts.query) if k.lower() not in _STRIP_PARAMS)
        query = urlencode(kept_q)
        return urlunsplit(("https", host, path, query, ""))
    except Exception:
        return raw.lower()


def compute_dedup_signature(title: str, designer: str) -> str:
    t = _NON_ALNUM_RE.sub(" ", str(title or "").lower()).strip()
    d = _NON_ALNUM_RE.sub(" ", str(designer or "").lower()).strip()
    if not t:
        return ""
    return f"{t[:80]}|{d[:48]}"


class DeduplicationIndex:
    """Fast in-memory dedup index backed by both Design Library and Museum Library SQLite."""

    def __init__(
        self,
        db: DesignLibraryDB,
        paths: DesignLibraryPaths | None = None,
        *,
        load_museum_index: bool = True,
    ):
        self.db = db
        self.paths = paths or resolve_design_library_paths()
        self.seen_record_ids: set[str] = set()
        self.seen_urls: set[str] = set()
        self.seen_hashes: set[str] = set()
        self.seen_signatures: set[str] = set()
        self.seen_phashes: list[str] = []
        self.museum_urls: set[str] = set()
        self.museum_source_ids: set[str] = set()
        self.museum_dedup_keys: set[str] = set()
        self._load_existing(load_museum_index=load_museum_index)

    def _load_existing(self, *, load_museum_index: bool) -> None:
        # 1. Load existing Design Library keys
        with self.db._connect() as conn:
            for row in conn.execute(
                "SELECT record_id, normalized_url, content_hash, dedup_signature, perceptual_hash FROM design_assets"
            ):
                self.seen_record_ids.add(row["record_id"])
                if row["normalized_url"]:
                    self.seen_urls.add(row["normalized_url"])
                if row["content_hash"]:
                    self.seen_hashes.add(row["content_hash"])
                if row["dedup_signature"]:
                    self.seen_signatures.add(row["dedup_signature"])
                if row["perceptual_hash"]:
                    self.seen_phashes.append(row["perceptual_hash"])

        # 2. Load read-only Artfolio Museum Library index to avoid re-harvesting existing artworks
        museum_db: Path = self.paths.museum_archive_db_path
        if load_museum_index and museum_db.is_file():
            try:
                uri = f"file:{museum_db}?mode=ro"
                with sqlite3.connect(uri, uri=True, timeout=10.0) as mconn:
                    for img_url, rec_url, mcode, obj_id, dkey in mconn.execute(
                        "SELECT image_url, museum_record_url, museum_code, source_object_id, dedup_key FROM normalized_artworks"
                    ):
                        if img_url:
                            self.museum_urls.add(normalize_url(img_url))
                        if rec_url:
                            self.museum_urls.add(normalize_url(rec_url))
                        if mcode and obj_id:
                            self.museum_source_ids.add(f"{mcode}:{obj_id}")
                        if dkey:
                            self.museum_dedup_keys.add(str(dkey).lower())
            except sqlite3.Error:
                pass

    def check_duplicate(
        self,
        *,
        record_id: str,
        image_url: str = "",
        source_url: str = "",
        content_hash: str = "",
        dedup_signature: str = "",
        perceptual_hash: str = "",
        museum_source_key: str = "",
        allow_update_same_id: bool = False,
    ) -> str | None:
        """Return duplicate reason string if duplicate, else None."""
        if not allow_update_same_id and record_id in self.seen_record_ids:
            return "duplicate_record_id"
        if museum_source_key and museum_source_key in self.museum_source_ids:
            return "exists_in_museum_library_id"

        norm_img = normalize_url(image_url)
        norm_src = normalize_url(source_url)
        if norm_img and norm_img in self.museum_urls:
            return "exists_in_museum_library_url"
        if norm_src and norm_src in self.museum_urls:
            return "exists_in_museum_library_url"
        if norm_img and norm_img in self.seen_urls:
            return "duplicate_image_url"

        if content_hash and content_hash in self.seen_hashes:
            return "duplicate_content_hash"
        if dedup_signature and dedup_signature in self.seen_signatures:
            return "duplicate_title_designer"

        if perceptual_hash:
            # Check recent/stored perceptual hashes for near-identical visuals
            for existing_ph in self.seen_phashes[-2500:]:
                if dhash_similarity(perceptual_hash, existing_ph) >= 0.94:
                    return "duplicate_perceptual_hash"
        return None

    def register(
        self,
        *,
        record_id: str,
        image_url: str = "",
        content_hash: str = "",
        dedup_signature: str = "",
        perceptual_hash: str = "",
    ) -> None:
        self.seen_record_ids.add(record_id)
        norm = normalize_url(image_url)
        if norm:
            self.seen_urls.add(norm)
        if content_hash:
            self.seen_hashes.add(content_hash)
        if dedup_signature:
            self.seen_signatures.add(dedup_signature)
        if perceptual_hash:
            self.seen_phashes.append(perceptual_hash)
