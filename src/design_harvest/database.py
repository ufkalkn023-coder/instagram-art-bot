"""SQLite + FTS5 Design Library database for Artfolio Design Harvest Engine V1.

Follows Artfolio's existing SQLite + FTS5 architecture (`artfolio_knowledge_v1_4_1.sqlite3`)
while strictly separating metadata (SQLite) from local asset binaries (`assets/design_library/`).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.design_harvest.license_guard import utc_now_iso
from src.design_harvest.paths import DesignLibraryPaths, resolve_design_library_paths

DEFAULT_COVER_LAB_FAMILIES: list[dict[str, Any]] = [
    {"id": "layered_typography", "name": "Layered Typography", "is_core": 1},
    {"id": "cinematic_editorial", "name": "Cinematic Editorial", "is_core": 1},
    {"id": "color_block", "name": "Color Block", "is_core": 1},
    {"id": "quiet_editorial", "name": "Quiet Editorial", "is_core": 1},
    {"id": "fragment_detail", "name": "Fragment Detail", "is_core": 1},
    {"id": "bold_statement", "name": "Bold Statement", "is_core": 1},
    {"id": "conceptual_editorial", "name": "Conceptual Editorial", "is_core": 1},
    {"id": "experimental_graphic", "name": "Experimental Graphic", "is_core": 1},
    {"id": "archival_spine", "name": "Archival Spine", "is_core": 1},
]

DESIGN_CATEGORIES: tuple[str, ...] = (
    "graphic_design_poster",
    "illustration",
    "book_magazine_cover",
    "graphic_component",
    "pattern_motif",
    "texture_effect",
    "font_family",
    "editable_template",
)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS design_assets (
    record_id TEXT PRIMARY KEY,
    source_platform TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    title TEXT NOT NULL,
    designer TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    original_image_url TEXT NOT NULL DEFAULT '',
    preview_url TEXT NOT NULL DEFAULT '',
    local_file_path TEXT NOT NULL DEFAULT '',
    license_type TEXT NOT NULL,
    license_url TEXT NOT NULL DEFAULT '',
    metadata_license TEXT NOT NULL DEFAULT '',
    license_verified_at TEXT NOT NULL,
    license_evidence_json TEXT NOT NULL DEFAULT '{}',
    commercial_use INTEGER NOT NULL DEFAULT 0,
    modifications_allowed INTEGER NOT NULL DEFAULT 0,
    attribution_required INTEGER NOT NULL DEFAULT 0,
    attribution_text TEXT NOT NULL DEFAULT '',
    license_status TEXT NOT NULL DEFAULT 'rejected',
    rejection_reason TEXT NOT NULL DEFAULT '',
    design_category TEXT NOT NULL DEFAULT 'graphic_design_poster',
    design_movement TEXT NOT NULL DEFAULT '',
    dominant_colors_json TEXT NOT NULL DEFAULT '[]',
    contrast_score REAL,
    typography_character TEXT NOT NULL DEFAULT '',
    composition_features_json TEXT NOT NULL DEFAULT '{}',
    graphic_component_type TEXT NOT NULL DEFAULT '',
    texture_properties_json TEXT NOT NULL DEFAULT '{}',
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    file_size_bytes INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL DEFAULT '',
    perceptual_hash TEXT NOT NULL DEFAULT '',
    normalized_url TEXT NOT NULL DEFAULT '',
    dedup_signature TEXT NOT NULL DEFAULT '',
    quality_score REAL NOT NULL DEFAULT 0.0,
    usability_status TEXT NOT NULL DEFAULT 'metadata_only',
    compatible_families_json TEXT NOT NULL DEFAULT '[]',
    usage_history_json TEXT NOT NULL DEFAULT '[]',
    is_favorite INTEGER NOT NULL DEFAULT 0,
    is_rejected_by_user INTEGER NOT NULL DEFAULT 0,
    user_notes TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    extra_metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source_platform, source_record_id)
);

CREATE INDEX IF NOT EXISTS idx_da_source ON design_assets(source_platform);
CREATE INDEX IF NOT EXISTS idx_da_category ON design_assets(design_category);
CREATE INDEX IF NOT EXISTS idx_da_license_status ON design_assets(license_status);
CREATE INDEX IF NOT EXISTS idx_da_license_type ON design_assets(license_type);
CREATE INDEX IF NOT EXISTS idx_da_norm_url ON design_assets(normalized_url);
CREATE INDEX IF NOT EXISTS idx_da_content_hash ON design_assets(content_hash);
CREATE INDEX IF NOT EXISTS idx_da_phash ON design_assets(perceptual_hash);
CREATE INDEX IF NOT EXISTS idx_da_dedup_sig ON design_assets(dedup_signature);
CREATE INDEX IF NOT EXISTS idx_da_quality ON design_assets(quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_da_fav ON design_assets(is_favorite);

CREATE VIRTUAL TABLE IF NOT EXISTS design_assets_fts USING fts5(
    record_id UNINDEXED,
    title,
    designer,
    design_category,
    design_movement,
    typography_character,
    graphic_component_type,
    tags_json,
    compatible_families_json,
    tokenize='porter unicode61'
);

CREATE TABLE IF NOT EXISTS design_families_registry (
    family_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    is_core INTEGER NOT NULL DEFAULT 0,
    rules_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_status (
    source_platform TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    connection_status TEXT NOT NULL DEFAULT 'not_started',
    api_requirements TEXT NOT NULL DEFAULT '',
    last_run_at TEXT NOT NULL DEFAULT '',
    found_count INTEGER NOT NULL DEFAULT 0,
    accepted_count INTEGER NOT NULL DEFAULT 0,
    review_sa_count INTEGER NOT NULL DEFAULT 0,
    needs_review_count INTEGER NOT NULL DEFAULT 0,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    downloaded_files_count INTEGER NOT NULL DEFAULT 0,
    downloaded_bytes INTEGER NOT NULL DEFAULT 0,
    rejection_reasons_json TEXT NOT NULL DEFAULT '{}',
    resume_cursor_json TEXT NOT NULL DEFAULT '{}',
    last_error TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS harvest_runs (
    run_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    summary_json TEXT NOT NULL DEFAULT '{}'
);
"""


@dataclass
class DesignAssetRecord:
    record_id: str
    source_platform: str
    source_record_id: str
    title: str
    designer: str = ""
    source_url: str = ""
    original_image_url: str = ""
    preview_url: str = ""
    local_file_path: str = ""
    license_type: str = "UNKNOWN"
    license_url: str = ""
    metadata_license: str = ""
    license_verified_at: str = ""
    license_evidence: dict[str, Any] = field(default_factory=dict)
    commercial_use: bool = False
    modifications_allowed: bool = False
    attribution_required: bool = False
    attribution_text: str = ""
    license_status: str = "rejected"
    rejection_reason: str = ""
    design_category: str = "graphic_design_poster"
    design_movement: str = ""
    dominant_colors: list[str] = field(default_factory=list)
    contrast_score: float | None = None
    typography_character: str = ""
    composition_features: dict[str, Any] = field(default_factory=dict)
    graphic_component_type: str = ""
    texture_properties: dict[str, Any] = field(default_factory=dict)
    width: int = 0
    height: int = 0
    file_size_bytes: int = 0
    content_hash: str = ""
    perceptual_hash: str = ""
    normalized_url: str = ""
    dedup_signature: str = ""
    quality_score: float = 0.0
    usability_status: str = "metadata_only"
    compatible_families: list[str] = field(default_factory=list)
    usage_history: list[dict[str, Any]] = field(default_factory=list)
    is_favorite: bool = False
    is_rejected_by_user: bool = False
    user_notes: str = ""
    tags: list[str] = field(default_factory=list)
    extra_metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "source_platform": self.source_platform,
            "source_record_id": self.source_record_id,
            "title": self.title,
            "designer": self.designer,
            "source_url": self.source_url,
            "original_image_url": self.original_image_url,
            "preview_url": self.preview_url,
            "local_file_path": self.local_file_path,
            "license_type": self.license_type,
            "license_url": self.license_url,
            "metadata_license": self.metadata_license,
            "license_verified_at": self.license_verified_at,
            "license_evidence": dict(self.license_evidence),
            "commercial_use": self.commercial_use,
            "modifications_allowed": self.modifications_allowed,
            "attribution_required": self.attribution_required,
            "attribution_text": self.attribution_text,
            "license_status": self.license_status,
            "rejection_reason": self.rejection_reason,
            "design_category": self.design_category,
            "design_movement": self.design_movement,
            "dominant_colors": list(self.dominant_colors),
            "contrast_score": self.contrast_score,
            "typography_character": self.typography_character,
            "composition_features": dict(self.composition_features),
            "graphic_component_type": self.graphic_component_type,
            "texture_properties": dict(self.texture_properties),
            "width": self.width,
            "height": self.height,
            "file_size_bytes": self.file_size_bytes,
            "content_hash": self.content_hash,
            "perceptual_hash": self.perceptual_hash,
            "normalized_url": self.normalized_url,
            "dedup_signature": self.dedup_signature,
            "quality_score": self.quality_score,
            "usability_status": self.usability_status,
            "compatible_families": list(self.compatible_families),
            "usage_history": list(self.usage_history),
            "is_favorite": self.is_favorite,
            "is_rejected_by_user": self.is_rejected_by_user,
            "user_notes": self.user_notes,
            "tags": list(self.tags),
            "extra_metadata": dict(self.extra_metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _loads_safe(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "record_id": row["record_id"],
        "source_platform": row["source_platform"],
        "source_record_id": row["source_record_id"],
        "title": row["title"],
        "designer": row["designer"],
        "source_url": row["source_url"],
        "original_image_url": row["original_image_url"],
        "preview_url": row["preview_url"],
        "local_file_path": row["local_file_path"],
        "license_type": row["license_type"],
        "license_url": row["license_url"],
        "metadata_license": row["metadata_license"],
        "license_verified_at": row["license_verified_at"],
        "license_evidence": _loads_safe(row["license_evidence_json"], {}),
        "commercial_use": bool(row["commercial_use"]),
        "modifications_allowed": bool(row["modifications_allowed"]),
        "attribution_required": bool(row["attribution_required"]),
        "attribution_text": row["attribution_text"],
        "license_status": row["license_status"],
        "rejection_reason": row["rejection_reason"],
        "design_category": row["design_category"],
        "design_movement": row["design_movement"],
        "dominant_colors": _loads_safe(row["dominant_colors_json"], []),
        "contrast_score": row["contrast_score"],
        "typography_character": row["typography_character"],
        "composition_features": _loads_safe(row["composition_features_json"], {}),
        "graphic_component_type": row["graphic_component_type"],
        "texture_properties": _loads_safe(row["texture_properties_json"], {}),
        "width": int(row["width"] or 0),
        "height": int(row["height"] or 0),
        "file_size_bytes": int(row["file_size_bytes"] or 0),
        "content_hash": row["content_hash"],
        "perceptual_hash": row["perceptual_hash"],
        "normalized_url": row["normalized_url"],
        "dedup_signature": row["dedup_signature"],
        "quality_score": float(row["quality_score"] or 0.0),
        "usability_status": row["usability_status"],
        "compatible_families": _loads_safe(row["compatible_families_json"], []),
        "usage_history": _loads_safe(row["usage_history_json"], []),
        "is_favorite": bool(row["is_favorite"]),
        "is_rejected_by_user": bool(row["is_rejected_by_user"]),
        "user_notes": row["user_notes"],
        "tags": _loads_safe(row["tags_json"], []),
        "extra_metadata": _loads_safe(row["extra_metadata_json"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class DesignLibraryDB:
    """Thread-safe SQLite + FTS5 repository for Artfolio's Design Library."""

    def __init__(self, db_path: Path | None = None, paths: DesignLibraryPaths | None = None):
        resolved_paths = paths or resolve_design_library_paths()
        self.db_path = (db_path or resolved_paths.db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            now = utc_now_iso()
            for fam in DEFAULT_COVER_LAB_FAMILIES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO design_families_registry (family_id, name, is_core, rules_json, created_at)
                    VALUES (?, ?, ?, '{}', ?)
                    """,
                    (fam["id"], fam["name"], fam["is_core"], now),
                )
            conn.commit()

    def register_design_family(self, family_id: str, name: str, rules: dict[str, Any] | None = None) -> None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO design_families_registry (family_id, name, is_core, rules_json, created_at)
                VALUES (?, ?, 0, ?, ?)
                ON CONFLICT(family_id) DO UPDATE SET name=excluded.name, rules_json=excluded.rules_json
                """,
                (family_id, name, json.dumps(rules or {}, ensure_ascii=False), now),
            )
            conn.commit()

    def list_design_families(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT family_id, name, is_core, rules_json, created_at FROM design_families_registry ORDER BY is_core DESC, family_id ASC"
            ).fetchall()
            return [
                {
                    "family_id": r["family_id"],
                    "name": r["name"],
                    "is_core": bool(r["is_core"]),
                    "rules": _loads_safe(r["rules_json"], {}),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def upsert_asset(self, record: DesignAssetRecord) -> str:
        """Insert or update a design asset and synchronize its FTS5 index row.

        Returns 'inserted' or 'updated'.
        """
        now = utc_now_iso()
        created = record.created_at or now
        updated = now
        verified = record.license_verified_at or now
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT record_id, created_at, usage_history_json, is_favorite, is_rejected_by_user, user_notes FROM design_assets WHERE record_id = ?",
                (record.record_id,),
            ).fetchone()
            status = "updated" if existing else "inserted"
            usage_json = (
                existing["usage_history_json"]
                if existing and not record.usage_history
                else json.dumps(record.usage_history, ensure_ascii=False)
            )
            is_fav = int(existing["is_favorite"]) if existing and not record.is_favorite else int(record.is_favorite)
            is_rej = (
                int(existing["is_rejected_by_user"])
                if existing and not record.is_rejected_by_user
                else int(record.is_rejected_by_user)
            )
            user_notes = existing["user_notes"] if existing and not record.user_notes else record.user_notes
            created_at = existing["created_at"] if existing else created

            tags_str = json.dumps(record.tags, ensure_ascii=False)
            compat_str = json.dumps(record.compatible_families, ensure_ascii=False)

            conn.execute(
                """
                INSERT INTO design_assets (
                    record_id, source_platform, source_record_id, title, designer,
                    source_url, original_image_url, preview_url, local_file_path,
                    license_type, license_url, metadata_license, license_verified_at, license_evidence_json,
                    commercial_use, modifications_allowed, attribution_required, attribution_text,
                    license_status, rejection_reason,
                    design_category, design_movement, dominant_colors_json, contrast_score,
                    typography_character, composition_features_json, graphic_component_type,
                    texture_properties_json, width, height, file_size_bytes,
                    content_hash, perceptual_hash, normalized_url, dedup_signature,
                    quality_score, usability_status, compatible_families_json, usage_history_json,
                    is_favorite, is_rejected_by_user, user_notes, tags_json, extra_metadata_json,
                    created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(record_id) DO UPDATE SET
                    title=excluded.title,
                    designer=excluded.designer,
                    source_url=excluded.source_url,
                    original_image_url=excluded.original_image_url,
                    preview_url=excluded.preview_url,
                    local_file_path=CASE WHEN excluded.local_file_path != '' THEN excluded.local_file_path ELSE design_assets.local_file_path END,
                    license_type=excluded.license_type,
                    license_url=excluded.license_url,
                    metadata_license=excluded.metadata_license,
                    license_verified_at=excluded.license_verified_at,
                    license_evidence_json=excluded.license_evidence_json,
                    commercial_use=excluded.commercial_use,
                    modifications_allowed=excluded.modifications_allowed,
                    attribution_required=excluded.attribution_required,
                    attribution_text=excluded.attribution_text,
                    license_status=excluded.license_status,
                    rejection_reason=excluded.rejection_reason,
                    design_category=excluded.design_category,
                    design_movement=excluded.design_movement,
                    dominant_colors_json=CASE WHEN excluded.dominant_colors_json != '[]' THEN excluded.dominant_colors_json ELSE design_assets.dominant_colors_json END,
                    contrast_score=COALESCE(excluded.contrast_score, design_assets.contrast_score),
                    typography_character=excluded.typography_character,
                    composition_features_json=excluded.composition_features_json,
                    graphic_component_type=excluded.graphic_component_type,
                    texture_properties_json=excluded.texture_properties_json,
                    width=MAX(excluded.width, design_assets.width),
                    height=MAX(excluded.height, design_assets.height),
                    file_size_bytes=MAX(excluded.file_size_bytes, design_assets.file_size_bytes),
                    content_hash=CASE WHEN excluded.content_hash != '' THEN excluded.content_hash ELSE design_assets.content_hash END,
                    perceptual_hash=CASE WHEN excluded.perceptual_hash != '' THEN excluded.perceptual_hash ELSE design_assets.perceptual_hash END,
                    normalized_url=excluded.normalized_url,
                    dedup_signature=excluded.dedup_signature,
                    quality_score=excluded.quality_score,
                    usability_status=excluded.usability_status,
                    compatible_families_json=excluded.compatible_families_json,
                    tags_json=excluded.tags_json,
                    extra_metadata_json=excluded.extra_metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    record.record_id,
                    record.source_platform,
                    record.source_record_id,
                    record.title,
                    record.designer,
                    record.source_url,
                    record.original_image_url,
                    record.preview_url,
                    record.local_file_path,
                    record.license_type,
                    record.license_url,
                    record.metadata_license,
                    verified,
                    json.dumps(record.license_evidence, ensure_ascii=False),
                    int(record.commercial_use),
                    int(record.modifications_allowed),
                    int(record.attribution_required),
                    record.attribution_text,
                    record.license_status,
                    record.rejection_reason,
                    record.design_category,
                    record.design_movement,
                    json.dumps(record.dominant_colors, ensure_ascii=False),
                    record.contrast_score,
                    record.typography_character,
                    json.dumps(record.composition_features, ensure_ascii=False),
                    record.graphic_component_type,
                    json.dumps(record.texture_properties, ensure_ascii=False),
                    int(record.width or 0),
                    int(record.height or 0),
                    int(record.file_size_bytes or 0),
                    record.content_hash,
                    record.perceptual_hash,
                    record.normalized_url,
                    record.dedup_signature,
                    float(record.quality_score or 0.0),
                    record.usability_status,
                    compat_str,
                    usage_json,
                    is_fav,
                    is_rej,
                    user_notes,
                    tags_str,
                    json.dumps(record.extra_metadata, ensure_ascii=False),
                    created_at,
                    updated,
                ),
            )
            conn.execute("DELETE FROM design_assets_fts WHERE record_id = ?", (record.record_id,))
            conn.execute(
                """
                INSERT INTO design_assets_fts (
                    record_id, title, designer, design_category, design_movement,
                    typography_character, graphic_component_type, tags_json, compatible_families_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.record_id,
                    record.title,
                    record.designer,
                    record.design_category,
                    record.design_movement,
                    record.typography_character,
                    record.graphic_component_type,
                    tags_str,
                    compat_str,
                ),
            )
            conn.commit()
            return status

    def upsert_assets_batch(self, records: list[DesignAssetRecord]) -> tuple[int, int]:
        """Batch-upsert records in a single SQLite transaction for fast high-volume harvesting."""
        if not records:
            return 0, 0
        now = utc_now_iso()
        inserted = 0
        updated = 0
        with self._lock, self._connect() as conn:
            for record in records:
                existing = conn.execute(
                    "SELECT created_at, usage_history_json, is_favorite, is_rejected_by_user, user_notes FROM design_assets WHERE record_id = ?",
                    (record.record_id,),
                ).fetchone()
                if existing:
                    updated += 1
                    created_at = existing["created_at"]
                    usage_json = (
                        existing["usage_history_json"]
                        if not record.usage_history
                        else json.dumps(record.usage_history, ensure_ascii=False)
                    )
                    is_fav = int(existing["is_favorite"]) if not record.is_favorite else int(record.is_favorite)
                    is_rej = (
                        int(existing["is_rejected_by_user"])
                        if not record.is_rejected_by_user
                        else int(record.is_rejected_by_user)
                    )
                    user_notes = existing["user_notes"] if not record.user_notes else record.user_notes
                else:
                    inserted += 1
                    created_at = record.created_at or now
                    usage_json = json.dumps(record.usage_history, ensure_ascii=False)
                    is_fav = int(record.is_favorite)
                    is_rej = int(record.is_rejected_by_user)
                    user_notes = record.user_notes

                tags_str = json.dumps(record.tags, ensure_ascii=False)
                compat_str = json.dumps(record.compatible_families, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO design_assets (
                        record_id, source_platform, source_record_id, title, designer,
                        source_url, original_image_url, preview_url, local_file_path,
                        license_type, license_url, metadata_license, license_verified_at, license_evidence_json,
                        commercial_use, modifications_allowed, attribution_required, attribution_text,
                        license_status, rejection_reason,
                        design_category, design_movement, dominant_colors_json, contrast_score,
                        typography_character, composition_features_json, graphic_component_type,
                        texture_properties_json, width, height, file_size_bytes,
                        content_hash, perceptual_hash, normalized_url, dedup_signature,
                        quality_score, usability_status, compatible_families_json, usage_history_json,
                        is_favorite, is_rejected_by_user, user_notes, tags_json, extra_metadata_json,
                        created_at, updated_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?
                    )
                    ON CONFLICT(record_id) DO UPDATE SET
                        title=excluded.title,
                        designer=excluded.designer,
                        source_url=excluded.source_url,
                        original_image_url=excluded.original_image_url,
                        preview_url=excluded.preview_url,
                        local_file_path=CASE WHEN excluded.local_file_path != '' THEN excluded.local_file_path ELSE design_assets.local_file_path END,
                        license_type=excluded.license_type,
                        license_url=excluded.license_url,
                        metadata_license=excluded.metadata_license,
                        license_verified_at=excluded.license_verified_at,
                        license_evidence_json=excluded.license_evidence_json,
                        commercial_use=excluded.commercial_use,
                        modifications_allowed=excluded.modifications_allowed,
                        attribution_required=excluded.attribution_required,
                        attribution_text=excluded.attribution_text,
                        license_status=excluded.license_status,
                        rejection_reason=excluded.rejection_reason,
                        design_category=excluded.design_category,
                        design_movement=excluded.design_movement,
                        dominant_colors_json=CASE WHEN excluded.dominant_colors_json != '[]' THEN excluded.dominant_colors_json ELSE design_assets.dominant_colors_json END,
                        contrast_score=COALESCE(excluded.contrast_score, design_assets.contrast_score),
                        typography_character=excluded.typography_character,
                        composition_features_json=excluded.composition_features_json,
                        graphic_component_type=excluded.graphic_component_type,
                        texture_properties_json=excluded.texture_properties_json,
                        width=MAX(excluded.width, design_assets.width),
                        height=MAX(excluded.height, design_assets.height),
                        file_size_bytes=MAX(excluded.file_size_bytes, design_assets.file_size_bytes),
                        content_hash=CASE WHEN excluded.content_hash != '' THEN excluded.content_hash ELSE design_assets.content_hash END,
                        perceptual_hash=CASE WHEN excluded.perceptual_hash != '' THEN excluded.perceptual_hash ELSE design_assets.perceptual_hash END,
                        normalized_url=excluded.normalized_url,
                        dedup_signature=excluded.dedup_signature,
                        quality_score=excluded.quality_score,
                        usability_status=excluded.usability_status,
                        compatible_families_json=excluded.compatible_families_json,
                        tags_json=excluded.tags_json,
                        extra_metadata_json=excluded.extra_metadata_json,
                        updated_at=excluded.updated_at
                    """,
                    (
                        record.record_id,
                        record.source_platform,
                        record.source_record_id,
                        record.title,
                        record.designer,
                        record.source_url,
                        record.original_image_url,
                        record.preview_url,
                        record.local_file_path,
                        record.license_type,
                        record.license_url,
                        record.metadata_license,
                        record.license_verified_at or now,
                        json.dumps(record.license_evidence, ensure_ascii=False),
                        int(record.commercial_use),
                        int(record.modifications_allowed),
                        int(record.attribution_required),
                        record.attribution_text,
                        record.license_status,
                        record.rejection_reason,
                        record.design_category,
                        record.design_movement,
                        json.dumps(record.dominant_colors, ensure_ascii=False),
                        record.contrast_score,
                        record.typography_character,
                        json.dumps(record.composition_features, ensure_ascii=False),
                        record.graphic_component_type,
                        json.dumps(record.texture_properties, ensure_ascii=False),
                        int(record.width or 0),
                        int(record.height or 0),
                        int(record.file_size_bytes or 0),
                        record.content_hash,
                        record.perceptual_hash,
                        record.normalized_url,
                        record.dedup_signature,
                        float(record.quality_score or 0.0),
                        record.usability_status,
                        compat_str,
                        usage_json,
                        is_fav,
                        is_rej,
                        user_notes,
                        tags_str,
                        json.dumps(record.extra_metadata, ensure_ascii=False),
                        created_at,
                        now,
                    ),
                )
                conn.execute("DELETE FROM design_assets_fts WHERE record_id = ?", (record.record_id,))
                conn.execute(
                    """
                    INSERT INTO design_assets_fts (
                        record_id, title, designer, design_category, design_movement,
                        typography_character, graphic_component_type, tags_json, compatible_families_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.record_id,
                        record.title,
                        record.designer,
                        record.design_category,
                        record.design_movement,
                        record.typography_character,
                        record.graphic_component_type,
                        tags_str,
                        compat_str,
                    ),
                )
            conn.commit()
        return inserted, updated

    def get_asset(self, record_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM design_assets WHERE record_id = ?", (record_id,)).fetchone()
            return _row_to_dict(row) if row else None

    def record_asset_usage(self, record_id: str, usage_entry: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT usage_history_json FROM design_assets WHERE record_id = ?",
                (record_id,),
            ).fetchone()
            if not row:
                return
            history = _loads_safe(row["usage_history_json"], [])
            if not isinstance(history, list):
                history = []
            entry = dict(usage_entry)
            entry.setdefault("used_at", utc_now_iso())
            history.append(entry)
            conn.execute(
                "UPDATE design_assets SET usage_history_json = ?, updated_at = ? WHERE record_id = ?",
                (json.dumps(history[-100:], ensure_ascii=False), utc_now_iso(), record_id),
            )
            conn.commit()

    def update_user_curation(
        self,
        record_id: str,
        *,
        is_favorite: bool | None = None,
        is_rejected_by_user: bool | None = None,
        user_notes: str | None = None,
        license_status: str | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = ["updated_at = ?"]
        params: list[Any] = [utc_now_iso()]
        if is_favorite is not None:
            sets.append("is_favorite = ?")
            params.append(int(bool(is_favorite)))
        if is_rejected_by_user is not None:
            sets.append("is_rejected_by_user = ?")
            params.append(int(bool(is_rejected_by_user)))
        if user_notes is not None:
            sets.append("user_notes = ?")
            params.append(str(user_notes))
        if license_status in ("accepted", "review_sa", "rejected", "needs_review"):
            sets.append("license_status = ?")
            params.append(license_status)
            if license_status == "accepted":
                sets.append("commercial_use = 1")
                sets.append("modifications_allowed = 1")
        params.append(record_id)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE design_assets SET {', '.join(sets)} WHERE record_id = ?", params)
            conn.commit()
        return self.get_asset(record_id)

    def update_local_file(
        self,
        record_id: str,
        *,
        local_file_path: str,
        file_size_bytes: int,
        content_hash: str,
        perceptual_hash: str = "",
        dominant_colors: list[str] | None = None,
        contrast_score: float | None = None,
        width: int = 0,
        height: int = 0,
        usability_status: str = "ready",
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE design_assets SET
                    local_file_path = ?,
                    file_size_bytes = ?,
                    content_hash = ?,
                    perceptual_hash = CASE WHEN ? != '' THEN ? ELSE perceptual_hash END,
                    dominant_colors_json = CASE WHEN ? IS NOT NULL THEN ? ELSE dominant_colors_json END,
                    contrast_score = COALESCE(?, contrast_score),
                    width = MAX(?, width),
                    height = MAX(?, height),
                    usability_status = ?,
                    updated_at = ?
                WHERE record_id = ?
                """,
                (
                    local_file_path,
                    int(file_size_bytes),
                    content_hash,
                    perceptual_hash,
                    perceptual_hash,
                    "1" if dominant_colors is not None else None,
                    json.dumps(dominant_colors or [], ensure_ascii=False),
                    contrast_score,
                    int(width or 0),
                    int(height or 0),
                    usability_status,
                    utc_now_iso(),
                    record_id,
                ),
            )
            conn.commit()

    def search_assets(
        self,
        *,
        q: str = "",
        source_platform: str = "",
        design_category: str = "",
        license_status: str = "",
        license_type: str = "",
        family_id: str = "",
        color_hex: str = "",
        favorites_only: bool = False,
        rejected_only: bool = False,
        missing_license_only: bool = False,
        local_only: bool = False,
        limit: int = 60,
        offset: int = 0,
    ) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        join_fts = ""

        clean_q = q.strip()
        if clean_q:
            tokens = [t for t in "".join(c if c.isalnum() else " " for c in clean_q).split() if len(t) >= 2]
            if tokens:
                fts_expr = " AND ".join(f'"{t}"*' for t in tokens[:6])
                join_fts = "JOIN design_assets_fts fts ON fts.record_id = da.record_id"
                where.append("design_assets_fts MATCH ?")
                params.append(fts_expr)

        if source_platform:
            where.append("da.source_platform = ?")
            params.append(source_platform)
        if design_category:
            where.append("da.design_category = ?")
            params.append(design_category)
        if missing_license_only:
            where.append("da.license_status IN ('review_sa', 'needs_review', 'rejected')")
        elif license_status:
            where.append("da.license_status = ?")
            params.append(license_status)
        if license_type:
            where.append("da.license_type LIKE ?")
            params.append(f"%{license_type}%")
        if family_id:
            where.append("da.compatible_families_json LIKE ?")
            params.append(f'%"{family_id}"%')
        if color_hex:
            norm_hex = color_hex.strip().lstrip("#").upper()
            if norm_hex:
                where.append("UPPER(da.dominant_colors_json) LIKE ?")
                params.append(f"%{norm_hex}%")
        if favorites_only:
            where.append("da.is_favorite = 1")
        if rejected_only:
            where.append("(da.is_rejected_by_user = 1 OR da.license_status = 'rejected')")
        elif not missing_license_only and license_status != "rejected":
            where.append("da.is_rejected_by_user = 0")
        if local_only:
            where.append("da.local_file_path != ''")

        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        with self._lock, self._connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM design_assets da {join_fts} {where_sql}",
                params,
            ).fetchone()[0]
            rows = conn.execute(
                f"""
                SELECT da.* FROM design_assets da
                {join_fts}
                {where_sql}
                ORDER BY da.is_favorite DESC, da.quality_score DESC, da.updated_at DESC
                LIMIT ? OFFSET ?
                """,
                [*params, int(limit), int(offset)],
            ).fetchall()
            return {
                "total": int(total),
                "limit": int(limit),
                "offset": int(offset),
                "items": [_row_to_dict(r) for r in rows],
            }

    def upsert_source_status(self, status_dict: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO source_status (
                    source_platform, display_name, connection_status, api_requirements,
                    last_run_at, found_count, accepted_count, review_sa_count, needs_review_count,
                    rejected_count, duplicate_count, downloaded_files_count, downloaded_bytes,
                    rejection_reasons_json, resume_cursor_json, last_error, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_platform) DO UPDATE SET
                    display_name=excluded.display_name,
                    connection_status=excluded.connection_status,
                    api_requirements=excluded.api_requirements,
                    last_run_at=excluded.last_run_at,
                    found_count=excluded.found_count,
                    accepted_count=excluded.accepted_count,
                    review_sa_count=excluded.review_sa_count,
                    needs_review_count=excluded.needs_review_count,
                    rejected_count=excluded.rejected_count,
                    duplicate_count=excluded.duplicate_count,
                    downloaded_files_count=excluded.downloaded_files_count,
                    downloaded_bytes=excluded.downloaded_bytes,
                    rejection_reasons_json=excluded.rejection_reasons_json,
                    resume_cursor_json=excluded.resume_cursor_json,
                    last_error=excluded.last_error,
                    notes=excluded.notes
                """,
                (
                    status_dict["source_platform"],
                    status_dict.get("display_name", status_dict["source_platform"]),
                    status_dict.get("connection_status", "unknown"),
                    status_dict.get("api_requirements", ""),
                    status_dict.get("last_run_at", utc_now_iso()),
                    int(status_dict.get("found_count", 0)),
                    int(status_dict.get("accepted_count", 0)),
                    int(status_dict.get("review_sa_count", 0)),
                    int(status_dict.get("needs_review_count", 0)),
                    int(status_dict.get("rejected_count", 0)),
                    int(status_dict.get("duplicate_count", 0)),
                    int(status_dict.get("downloaded_files_count", 0)),
                    int(status_dict.get("downloaded_bytes", 0)),
                    json.dumps(status_dict.get("rejection_reasons", {}), ensure_ascii=False),
                    json.dumps(status_dict.get("resume_cursor", {}), ensure_ascii=False),
                    str(status_dict.get("last_error", "")),
                    str(status_dict.get("notes", "")),
                ),
            )
            conn.commit()

    def get_source_statuses(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM source_status ORDER BY source_platform ASC").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "source_platform": r["source_platform"],
                        "display_name": r["display_name"],
                        "connection_status": r["connection_status"],
                        "api_requirements": r["api_requirements"],
                        "last_run_at": r["last_run_at"],
                        "found_count": int(r["found_count"]),
                        "accepted_count": int(r["accepted_count"]),
                        "review_sa_count": int(r["review_sa_count"]),
                        "needs_review_count": int(r["needs_review_count"]),
                        "rejected_count": int(r["rejected_count"]),
                        "duplicate_count": int(r["duplicate_count"]),
                        "downloaded_files_count": int(r["downloaded_files_count"]),
                        "downloaded_bytes": int(r["downloaded_bytes"]),
                        "rejection_reasons": _loads_safe(r["rejection_reasons_json"], {}),
                        "resume_cursor": _loads_safe(r["resume_cursor_json"], {}),
                        "last_error": r["last_error"],
                        "notes": r["notes"],
                    }
                )
            return out

    def get_resume_cursor(self, source_platform: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT resume_cursor_json FROM source_status WHERE source_platform = ?",
                (source_platform,),
            ).fetchone()
            return _loads_safe(row["resume_cursor_json"], {}) if row else {}

    def record_harvest_run(
        self,
        *,
        run_id: str,
        mode: str,
        sources: list[str],
        status: str,
        started_at: str,
        finished_at: str = "",
        summary: dict[str, Any] | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO harvest_runs (run_id, mode, sources_json, status, started_at, finished_at, summary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status=excluded.status,
                    finished_at=excluded.finished_at,
                    summary_json=excluded.summary_json
                """,
                (
                    run_id,
                    mode,
                    json.dumps(sources, ensure_ascii=False),
                    status,
                    started_at,
                    finished_at,
                    json.dumps(summary or {}, ensure_ascii=False),
                ),
            )
            conn.commit()

    def stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM design_assets").fetchone()[0])
            by_status = dict(
                conn.execute("SELECT license_status, COUNT(*) FROM design_assets GROUP BY license_status").fetchall()
            )
            by_source = dict(
                conn.execute(
                    "SELECT source_platform, COUNT(*) FROM design_assets WHERE license_status = 'accepted' GROUP BY source_platform ORDER BY COUNT(*) DESC"
                ).fetchall()
            )
            by_source_all = dict(
                conn.execute(
                    "SELECT source_platform, COUNT(*) FROM design_assets GROUP BY source_platform ORDER BY COUNT(*) DESC"
                ).fetchall()
            )
            by_category = dict(
                conn.execute(
                    "SELECT design_category, COUNT(*) FROM design_assets WHERE license_status = 'accepted' GROUP BY design_category ORDER BY COUNT(*) DESC"
                ).fetchall()
            )
            by_license = dict(
                conn.execute(
                    "SELECT license_type, COUNT(*) FROM design_assets WHERE license_status = 'accepted' GROUP BY license_type ORDER BY COUNT(*) DESC"
                ).fetchall()
            )
            local_count = int(
                conn.execute("SELECT COUNT(*) FROM design_assets WHERE local_file_path != ''").fetchone()[0]
            )
            fav_count = int(conn.execute("SELECT COUNT(*) FROM design_assets WHERE is_favorite = 1").fetchone()[0])
            user_rej = int(
                conn.execute("SELECT COUNT(*) FROM design_assets WHERE is_rejected_by_user = 1").fetchone()[0]
            )
            used_count = int(
                conn.execute("SELECT COUNT(*) FROM design_assets WHERE usage_history_json != '[]'").fetchone()[0]
            )
            recent_runs = [
                {
                    "run_id": r["run_id"],
                    "mode": r["mode"],
                    "sources": _loads_safe(r["sources_json"], []),
                    "status": r["status"],
                    "started_at": r["started_at"],
                    "finished_at": r["finished_at"],
                }
                for r in conn.execute(
                    "SELECT run_id, mode, sources_json, status, started_at, finished_at FROM harvest_runs ORDER BY started_at DESC LIMIT 10"
                ).fetchall()
            ]
        return {
            "total_records": total,
            "accepted_records": int(by_status.get("accepted", 0)),
            "review_sa_records": int(by_status.get("review_sa", 0)),
            "needs_review_records": int(by_status.get("needs_review", 0)),
            "rejected_records": int(by_status.get("rejected", 0)),
            "local_files_indexed": local_count,
            "favorites_count": fav_count,
            "user_rejected_count": user_rej,
            "used_in_cover_lab_count": used_count,
            "by_license_status": by_status,
            "by_source_accepted": by_source,
            "by_source_all": by_source_all,
            "by_category_accepted": by_category,
            "by_license_accepted": by_license,
            "sources": self.get_source_statuses(),
            "recent_runs": recent_runs,
        }
