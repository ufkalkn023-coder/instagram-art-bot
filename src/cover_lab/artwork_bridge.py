"""Read-only bridge to Artfolio's museum artwork library, local image pool, and topic archive.

Reads from:
1. `data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3` (51,206 normalized museum records)
2. `data/pool/pool_index.json` + `data/pool/images/` (pre-downloaded local high-res museum images)
3. `output/image_cache/` (existing verified downloads)
4. `data/curatorial_topic_pool.json` (1,000 curated editorial topics)

Never mutates main repository data files. New remote downloads for verified public-domain
SQLite records are cached strictly under Cover Lab's own `output/cover_lab/artwork_cache/`.
"""

from __future__ import annotations

import json
import re
import sqlite3
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image

from src.cover_lab.paths import CoverLabPaths, resolve_cover_lab_paths

CONFIRMED_RIGHTS_VALUES: frozenset[str] = frozenset(
    {
        "verified_open_usable",
        "CONFIRMED_PUBLIC_DOMAIN",
        "PUBLIC_DOMAIN",
        "CC0",
        "OPEN_ACCESS",
        "PDM",
    }
)

_RESTRICTED_RE = re.compile(
    r"(?:in\s+copyright|all\s+rights\s+reserved|copyright\s+protected|permission\s+required|©|\brestricted\b)",
    re.IGNORECASE,
)


@dataclass
class ArtworkRecord:
    canonical_id: str
    title: str
    artist: str
    date_display: str
    museum: str
    museum_url: str
    image_url: str
    local_path: Path | None = None
    rights_status: str = ""
    license_text: str = ""
    medium: str = ""
    movement_style: str = ""
    subjects: list[str] = field(default_factory=list)
    width: int = 0
    height: int = 0
    dominant_hex: str = ""
    color_mood: str = ""
    curator_score: float = 0.0
    source_origin: str = "sqlite_archive"

    @property
    def rights_verified(self) -> bool:
        status = (self.rights_status or "").strip()
        if not status:
            return False
        if _RESTRICTED_RE.search(status) or _RESTRICTED_RE.search(self.license_text or ""):
            return False
        return status in CONFIRMED_RIGHTS_VALUES or status.upper() in CONFIRMED_RIGHTS_VALUES

    @property
    def credit_short(self) -> str:
        parts = [p for p in (self.artist.strip(), self.date_display.strip()) if p]
        return ", ".join(parts) if parts else self.museum

    @property
    def credit_full(self) -> str:
        parts = [p for p in (self.artist.strip(), self.title.strip(), self.date_display.strip(), self.museum.strip()) if p]
        return " · ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_id": self.canonical_id,
            "title": self.title,
            "artist": self.artist,
            "date_display": self.date_display,
            "museum": self.museum,
            "museum_url": self.museum_url,
            "image_url": self.image_url,
            "local_path": str(self.local_path) if self.local_path else None,
            "rights_status": self.rights_status,
            "rights_verified": self.rights_verified,
            "license_text": self.license_text,
            "medium": self.medium,
            "movement_style": self.movement_style,
            "subjects": list(self.subjects),
            "width": self.width,
            "height": self.height,
            "dominant_hex": self.dominant_hex,
            "color_mood": self.color_mood,
            "curator_score": self.curator_score,
            "source_origin": self.source_origin,
        }


def _safe_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except ValueError:
            return [raw.strip()]
    return []


def _clean_date(raw: str | None) -> str:
    txt = str(raw or "").strip()
    # Replace em/en dashes in display dates with safe slash or hyphen only inside provenance
    return txt.replace("—", "-").replace("–", "-")


class ArtworkLibraryBridge:
    """Unified, rights-enforcing read-only bridge over Artfolio's local artwork stores."""

    def __init__(self, paths: CoverLabPaths | None = None):
        self.paths = paths or resolve_cover_lab_paths()
        self._pool_cache: dict[str, ArtworkRecord] | None = None
        self._topics_cache: list[dict[str, Any]] | None = None

    def _find_existing_local_image(self, canonical_id: str, pool_path: str | None = None) -> Path | None:
        candidates: list[Path] = []
        if pool_path:
            p = Path(pool_path)
            if p.is_file():
                return p
            candidates.append(self.paths.pool_images_dir / p.name)

        safe_id = canonical_id.replace("/", "_")
        for directory in (
            self.paths.lab_image_cache_dir,
            self.paths.image_cache_dir,
            self.paths.pool_images_dir,
        ):
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                candidates.append(directory / f"{safe_id}{ext}")

        for cand in candidates:
            if cand.is_file() and cand.stat().st_size > 4096:
                return cand
        return None

    def load_local_pool(self) -> dict[str, ArtworkRecord]:
        if self._pool_cache is not None:
            return self._pool_cache
        records: dict[str, ArtworkRecord] = {}
        if self.paths.pool_index_path.is_file():
            try:
                payload = json.loads(self.paths.pool_index_path.read_text(encoding="utf-8"))
                rows = payload.get("artworks", []) if isinstance(payload, dict) else []
                for item in rows:
                    if not isinstance(item, dict):
                        continue
                    cid = str(item.get("canonical_id") or item.get("source_key") or "").strip()
                    if not cid:
                        continue
                    local = self._find_existing_local_image(cid, item.get("image_path"))
                    rec = ArtworkRecord(
                        canonical_id=cid,
                        title=str(item.get("title") or "").strip(),
                        artist=str(item.get("artist") or "").strip(),
                        date_display=_clean_date(item.get("date")),
                        museum=str(item.get("institution") or item.get("museum") or "").strip(),
                        museum_url=str(item.get("museum_url") or "").strip(),
                        image_url=str(item.get("image_url") or "").strip(),
                        local_path=local,
                        rights_status=str(item.get("rights_status") or "").strip(),
                        license_text=str(item.get("rights_basis") or "").strip(),
                        medium=str(item.get("medium") or "").strip(),
                        movement_style="",
                        subjects=[],
                        width=int(item.get("width") or 0),
                        height=int(item.get("height") or 0),
                        source_origin="local_pool",
                    )
                    if rec.rights_verified:
                        records[cid] = rec
            except (OSError, ValueError):
                pass
        self._pool_cache = records
        return records

    def _row_to_record(self, row: sqlite3.Row) -> ArtworkRecord:
        cid = str(row["canonical_id"])
        local = self._find_existing_local_image(cid)
        tech = _safe_json_list(row["artistic_technique_json"])
        subjects = _safe_json_list(row["subjects_json"])
        return ArtworkRecord(
            canonical_id=cid,
            title=str(row["title"] or "").strip(),
            artist=str(row["artist_name"] or "").strip(),
            date_display=_clean_date(row["creation_date"]),
            museum=str(row["museum_name"] or "").strip(),
            museum_url=str(row["museum_record_url"] or "").strip(),
            image_url=str(row["image_url"] or "").strip(),
            local_path=local,
            rights_status=str(row["rights_state"] or "").strip(),
            license_text=str(row["image_license"] or row["work_copyright_status"] or "").strip(),
            medium=", ".join(tech[:3]),
            movement_style=str(row["movement_style"] or row["style_or_period"] or "").strip(),
            subjects=subjects,
            width=int(row["image_width"] or 0),
            height=int(row["image_height"] or 0),
            dominant_hex=str(row["dominant_hex"] or "").strip(),
            color_mood=str(row["color_mood"] or "").strip(),
            curator_score=float(row["curator_score"] or 0.0),
            source_origin="sqlite_archive",
        )

    def _connect_sqlite(self) -> sqlite3.Connection | None:
        if not self.paths.archive_db_path.is_file():
            return None
        con = sqlite3.connect(f"file:{self.paths.archive_db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con

    def stats(self) -> dict[str, Any]:
        pool = self.load_local_pool()
        local_with_images = sum(1 for r in pool.values() if r.local_path is not None)
        sqlite_total = 0
        sqlite_publish_ready = 0
        con = self._connect_sqlite()
        if con is not None:
            try:
                sqlite_total = int(
                    con.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0]
                )
                sqlite_publish_ready = int(
                    con.execute(
                        "SELECT COUNT(*) FROM normalized_artworks "
                        "WHERE archive_tier='publish_ready' AND rights_state='verified_open_usable'"
                    ).fetchone()[0]
                )
            finally:
                con.close()
        cached_count = (
            len(list(self.paths.lab_image_cache_dir.glob("*.*")))
            if self.paths.lab_image_cache_dir.is_dir()
            else 0
        )
        return {
            "sqlite_available": self.paths.archive_db_path.is_file(),
            "sqlite_total_records": sqlite_total,
            "sqlite_publish_ready": sqlite_publish_ready,
            "local_pool_verified_images": local_with_images,
            "lab_cached_images": cached_count,
            "topic_pool_count": len(self.load_topics()),
        }

    def get_by_id(self, canonical_id: str) -> ArtworkRecord | None:
        pool = self.load_local_pool()
        if canonical_id in pool:
            return pool[canonical_id]
        con = self._connect_sqlite()
        if con is None:
            return None
        try:
            row = con.execute(
                "SELECT * FROM normalized_artworks WHERE canonical_id = ? LIMIT 1",
                (canonical_id,),
            ).fetchone()
            if row is None:
                return None
            rec = self._row_to_record(row)
            return rec if rec.rights_verified else None
        finally:
            con.close()

    def search(
        self,
        query: str = "",
        *,
        artist: str = "",
        color_mood: str = "",
        exclude_ids: set[str] | None = None,
        local_only: bool = False,
        publish_ready_only: bool = True,
        limit: int = 20,
    ) -> list[ArtworkRecord]:
        excluded = {x.strip() for x in (exclude_ids or set()) if x}
        results: list[ArtworkRecord] = []
        seen: set[str] = set()

        q_lower = query.strip().lower()
        a_lower = artist.strip().lower()
        q_tokens = [t for t in re.findall(r"[a-z0-9]+", q_lower) if len(t) >= 3]

        # 1. Check SQLite FTS / structured index first for broadest museum accuracy
        if not local_only:
            con = self._connect_sqlite()
            if con is not None:
                try:
                    clauses = ["n.rights_state = 'verified_open_usable'"]
                    params: list[Any] = []
                    if publish_ready_only:
                        clauses.append("n.archive_tier = 'publish_ready'")
                    if a_lower:
                        clauses.append("LOWER(n.artist_name) LIKE ?")
                        params.append(f"%{a_lower}%")
                    if color_mood:
                        clauses.append("LOWER(COALESCE(n.color_mood, '')) = ?")
                        params.append(color_mood.strip().lower())

                    if q_tokens:
                        fts_expr = " OR ".join(f'"{tok}"' for tok in q_tokens[:6])
                        sql = f"""
                            SELECT n.* FROM normalized_artworks n
                            JOIN artworks_fts f ON f.canonical_id = n.canonical_id
                            WHERE artworks_fts MATCH ? AND {' AND '.join(clauses)}
                            ORDER BY n.curator_score DESC, bm25(artworks_fts) ASC
                            LIMIT ?
                        """
                        rows = con.execute(sql, [fts_expr, *params, limit * 3]).fetchall()
                    else:
                        sql = f"""
                            SELECT n.* FROM normalized_artworks n
                            WHERE {' AND '.join(clauses)}
                            ORDER BY n.curator_score DESC
                            LIMIT ?
                        """
                        rows = con.execute(sql, [*params, limit * 3]).fetchall()

                    for row in rows:
                        rec = self._row_to_record(row)
                        if rec.canonical_id in excluded or rec.canonical_id in seen:
                            continue
                        if not rec.rights_verified or not rec.image_url:
                            continue
                        seen.add(rec.canonical_id)
                        results.append(rec)
                        if len(results) >= limit:
                            break
                except sqlite3.Error:
                    pass
                finally:
                    con.close()

        # 2. Supplement or serve from pre-downloaded local pool
        pool = self.load_local_pool()
        scored_pool: list[tuple[int, ArtworkRecord]] = []
        for rec in pool.values():
            if rec.canonical_id in excluded or rec.canonical_id in seen:
                continue
            if local_only and rec.local_path is None:
                continue
            hay = f"{rec.artist} {rec.title} {rec.medium} {rec.museum}".lower()
            if a_lower and a_lower not in rec.artist.lower():
                continue
            score = 0
            if q_tokens:
                hits = sum(1 for tok in q_tokens if tok in hay)
                if hits == 0 and not a_lower:
                    continue
                score += hits * 10
            if rec.local_path is not None:
                score += 5
            scored_pool.append((score, rec))

        scored_pool.sort(key=lambda pair: (-pair[0], pair[1].canonical_id))
        for _, rec in scored_pool:
            if len(results) >= limit:
                break
            seen.add(rec.canonical_id)
            results.append(rec)

        # Prioritize artworks that already have a cached local image when scores are close
        if local_only:
            results = [r for r in results if r.local_path is not None]
        return results[:limit]

    def ensure_local_image(self, record: ArtworkRecord, *, timeout: float = 20.0) -> Path:
        """Ensure a verified public-domain artwork has a valid local image file."""
        if not record.rights_verified:
            raise PermissionError(f"Artwork {record.canonical_id} failed rights verification.")
        if record.local_path and record.local_path.is_file():
            return record.local_path
        existing = self._find_existing_local_image(record.canonical_id)
        if existing is not None:
            record.local_path = existing
            return existing
        if not record.image_url:
            raise FileNotFoundError(f"Artwork {record.canonical_id} has no local file or image_url.")
        scheme = urlsplit(record.image_url).scheme.lower()
        if scheme not in ("http", "https"):
            raise ValueError(f"Unsupported image URL scheme for {record.canonical_id}: {scheme!r}")

        self.paths.lab_image_cache_dir.mkdir(parents=True, exist_ok=True)
        safe_id = record.canonical_id.replace("/", "_")
        dest = self.paths.lab_image_cache_dir / f"{safe_id}.jpg"
        tmp = self.paths.lab_image_cache_dir / f".{safe_id}.tmp"

        req = urllib.request.Request(
            record.image_url,
            headers={
                "User-Agent": "ArtfolioCoverLab/1.0 (Museum Open Access Research)",
                "Accept": "image/jpeg,image/png,image/webp,*/*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(35 * 1024 * 1024)  # 35 MB cap
            tmp.write_bytes(data)
            with Image.open(tmp) as im:
                im.load()
                rgb = im.convert("RGB")
                # Normalize huge 20,000px museum masters to fast <= 2800px working master
                max_edge = 2800
                if max(rgb.size) > max_edge:
                    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                rgb.save(dest, format="JPEG", quality=93, optimize=True)
                record.width, record.height = rgb.size
            tmp.unlink(missing_ok=True)
            record.local_path = dest
            return dest
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def load_topics(self) -> list[dict[str, Any]]:
        if self._topics_cache is not None:
            return self._topics_cache
        topics: list[dict[str, Any]] = []
        if self.paths.topic_pool_path.is_file():
            try:
                raw = json.loads(self.paths.topic_pool_path.read_text(encoding="utf-8"))
                items = raw if isinstance(raw, list) else raw.get("topics", [])
                for t in items:
                    if isinstance(t, dict) and (t.get("title_en") or t.get("topic_id")):
                        topics.append(t)
            except (OSError, ValueError):
                pass
        self._topics_cache = topics
        return topics

    def pick_auto_topic(self, *, used_topic_ids: set[str] | None = None, seed: int = 0) -> dict[str, Any]:
        used = used_topic_ids or set()
        topics = self.load_topics()
        candidates = [t for t in topics if str(t.get("topic_id") or "") not in used]
        if not candidates:
            candidates = topics
        if not candidates:
            return {
                "topic_id": "custom_light_and_shadow",
                "title_en": "How Shadow Shapes the Quiet Room",
                "category": "atmosphere_aesthetic",
                "description_en": "How painters build silence and psychological weight from window light.",
            }
        idx = abs(seed) % len(candidates)
        return dict(candidates[idx])
