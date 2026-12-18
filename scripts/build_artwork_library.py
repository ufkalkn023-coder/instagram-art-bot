#!/usr/bin/env python3
"""Build or refresh Artfolio's local SQLite artwork knowledge library.

Populates ``data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3``
with verified public-domain / CC0 paintings in the exact ``normalized_artworks``
schema consumed by ``src/curatorial_selector.py``.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.aic_image_policy import AIC_USER_AGENT  # noqa: E402
from src.artwork_enrichment import ENRICHMENT_FTS_SQL, SCHEMA_SQL as ENRICHMENT_SCHEMA_SQL  # noqa: E402
from src.artwork_enrichment import register_sql_functions as register_enrichment_sql_functions  # noqa: E402
from src.museums.smk import (  # noqa: E402
    _pick_artist_and_nationality as smk_pick_artist,
    _pick_creation_date as smk_pick_date,
    _pick_image_url as smk_pick_image,
    _pick_title as smk_pick_title,
)
from src.region import infer_region  # noqa: E402
from src.walters_creators import (  # noqa: E402
    build_walters_role_index,
    load_walters_creator_map_from_rows,
    resolve_walters_creators,
)

DEFAULT_DB_PATH = REPO_ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"
DEFAULT_POOL_INDEX = REPO_ROOT / "data" / "pool" / "pool_index.json"
USER_AGENT = "InstagramArtBot/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS normalized_artworks (
    canonical_id TEXT PRIMARY KEY,
    museum_code TEXT NOT NULL,
    source_object_id TEXT NOT NULL,
    museum_name TEXT NOT NULL,
    museum_record_url TEXT,
    title TEXT NOT NULL,
    artist_name TEXT NOT NULL,
    creation_date TEXT,
    artistic_technique_json TEXT NOT NULL,
    subjects_json TEXT NOT NULL,
    culture TEXT,
    movement_style TEXT,
    style_or_period TEXT,
    classification TEXT,
    cultural_origin TEXT,
    origin_place TEXT,
    image_url TEXT NOT NULL,
    image_width INTEGER,
    image_height INTEGER,
    rights_state TEXT NOT NULL,
    work_copyright_status TEXT NOT NULL,
    image_license TEXT NOT NULL,
    century INTEGER,
    region TEXT,
    curator_score REAL DEFAULT 0,
    aspect_ratio REAL,
    source_tier TEXT DEFAULT 'official_museum',
    archive_tier TEXT DEFAULT 'research_only',
    image_verified_status TEXT DEFAULT 'unverified',
    dedup_key TEXT
);
CREATE INDEX IF NOT EXISTS idx_artworks_museum ON normalized_artworks (museum_code);
CREATE INDEX IF NOT EXISTS idx_artworks_rights ON normalized_artworks (rights_state, work_copyright_status, image_license);
CREATE INDEX IF NOT EXISTS idx_artworks_artist ON normalized_artworks (artist_name);
"""

# Trusted enrichment terms (src/artwork_enrichment.py) are indexed in their own
# column so search finds depicted subjects without touching the raw record columns.
FTS_REBUILD_SQL = ENRICHMENT_SCHEMA_SQL + """
DROP TABLE IF EXISTS artworks_fts;
CREATE VIRTUAL TABLE artworks_fts USING fts5(
    canonical_id UNINDEXED,
    title,
    artist_name,
    creation_date,
    artistic_technique_json,
    subjects_json,
    culture,
    movement_style,
    style_or_period,
    classification,
    cultural_origin,
    origin_place,
    museum_name,
    region,
    enrichment_terms,
    tokenize='porter unicode61'
);
INSERT INTO artworks_fts (
    canonical_id, title, artist_name, creation_date, artistic_technique_json,
    subjects_json, culture, movement_style, style_or_period, classification,
    cultural_origin, origin_place, museum_name, region, enrichment_terms
)
SELECT
    canonical_id, COALESCE(title, ''), COALESCE(artist_name, ''), COALESCE(creation_date, ''),
    COALESCE(artistic_technique_json, ''), COALESCE(subjects_json, ''), COALESCE(culture, ''),
    COALESCE(movement_style, ''), COALESCE(style_or_period, ''), COALESCE(classification, ''),
    COALESCE(cultural_origin, ''), COALESCE(origin_place, ''), COALESCE(museum_name, ''),
    COALESCE(region, ''), """ + ENRICHMENT_FTS_SQL + """
FROM normalized_artworks n;
"""

UPSERT_SQL = """
INSERT OR REPLACE INTO normalized_artworks (
    canonical_id, museum_code, source_object_id, museum_name, museum_record_url,
    title, artist_name, creation_date, artistic_technique_json, subjects_json,
    culture, movement_style, style_or_period, classification, cultural_origin,
    origin_place, image_url, image_width, image_height,
    rights_state, work_copyright_status, image_license
) VALUES (
    :canonical_id, :museum_code, :source_object_id, :museum_name, :museum_record_url,
    :title, :artist_name, :creation_date, :artistic_technique_json, :subjects_json,
    :culture, :movement_style, :style_or_period, :classification, :cultural_origin,
    :origin_place, :image_url, :image_width, :image_height,
    :rights_state, :work_copyright_status, :image_license
)
"""


def _extract_century(date_text: str) -> int | None:
    m = re.search(r"\b(1[0-9]{3}|20[0-2][0-9])\b", str(date_text or ""))
    if not m:
        return None
    year = int(m.group(1))
    return (year - 1) // 100 + 1


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA_SQL)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(normalized_artworks)")}
    if "century" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN century INTEGER")
    if "region" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN region TEXT")
    if "curator_score" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN curator_score REAL DEFAULT 0")
    if "aspect_ratio" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN aspect_ratio REAL")
    if "source_tier" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN source_tier TEXT DEFAULT 'official_museum'")
    if "archive_tier" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN archive_tier TEXT DEFAULT 'research_only'")
    if "image_verified_status" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN image_verified_status TEXT DEFAULT 'unverified'")
    if "dedup_key" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN dedup_key TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_artworks_century ON normalized_artworks (century)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_artworks_region ON normalized_artworks (region)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_artworks_score ON normalized_artworks (curator_score DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_artworks_tiers ON normalized_artworks (archive_tier, source_tier)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_artworks_dedup ON normalized_artworks (dedup_key)")
    return conn


_MUSEUM_REGION_HINTS: dict[str, str] = {
    "smk": "europe",
    "stadel": "europe",
    "vam": "europe",
    "rijksmuseum": "europe",
    "jpsearch": "east_asia",
}

_MUSEUM_NAME_REGION_HINTS: tuple[tuple[str, str], ...] = (
    ("prado", "europe"),
    ("uffizi", "europe"),
    ("louvre", "europe"),
    ("orsay", "europe"),
    ("orangerie", "europe"),
    ("petit palais", "europe"),
    ("lyon", "europe"),
    ("national gallery, london", "europe"),
    ("tate", "europe"),
    ("wallace collection", "europe"),
    ("scotland", "europe"),
    ("hermitage", "europe"),
    ("tretyakov", "europe"),
    ("pushkin", "europe"),
    ("mauritshuis", "europe"),
    ("van gogh", "europe"),
    ("rijksmuseum", "europe"),
    ("kunsthistorisches", "europe"),
    ("belvedere", "europe"),
    ("albertina", "europe"),
    ("pinakothek", "europe"),
    ("gemäldegalerie", "europe"),
    ("kunsthalle hamburg", "europe"),
    ("accademia", "europe"),
    ("brera", "europe"),
    ("borghese", "europe"),
    ("pitti", "europe"),
    ("basel", "europe"),
    ("zürich", "europe"),
    ("thyssen", "europe"),
    ("catalunya", "europe"),
    ("nationalmuseum", "europe"),
    ("nasjonalmuseet", "europe"),
    ("ateneum", "europe"),
    ("são paulo", "latin_america_caribbean"),
    ("méxico", "latin_america_caribbean"),
    ("buenos aires", "latin_america_caribbean"),
)


_NOISE_TITLE_TOKENS: tuple[str, ...] = (
    "untitled", "unknown", "folio ", "leaf from", "verso", "recto",
    "fragment", "sketchbook", "study for", "studies of", "plate ", "page ",
)

_FINE_PAINTING_TOKENS: tuple[str, ...] = (
    "oil on canvas", "oil on panel", "oil on wood", "oil on copper",
    "oil on linen", "tempera", "fresco", "watercolor", "watercolour",
    "gouache", "pastel", "acrylic", "painting",
)

_ICONIC_ARTISTS: frozenset[str] = frozenset(
    {
        "rembrandt", "vermeer", "caravaggio", "monet", "van gogh", "klimt",
        "munch", "turner", "velázquez", "velazquez", "goya", "rubens",
        "titian", "raphael", "botticelli", "leonardo da vinci", "michelangelo",
        "bruegel", "bosch", "dürer", "durer", "hokusai", "hiroshige",
        "renoir", "degas", "cézanne", "cezanne", "manet", "delacroix",
        "friedrich", "constable", "sargent", "whistler", "homer", "hopper",
        "el greco", "tintoretto", "veronese", "canaletto", "tiepolo",
        "holbein", "cranach", "hals", "steen", "ruisdael", "ingres",
        "courbet", "corot", "millet", "seurat", "gauguin", "toulouse-lautrec",
        "sorolla", "repin", "aivazovsky", "shishkin", "hammershøi", "købke",
        "bouguereau", "gérôme", "gerome", "waterhouse", "millais", "rossetti",
        "alma-tadema", "bierstadt", "cole", "church", "cassatt", "morisot",
        "artemisia gentileschi", "vigée le brun", "vigee le brun",
    }
)


def _compute_curator_score(
    *,
    title: str,
    artist_name: str,
    creation_date: str,
    artistic_technique_json: str,
    subjects_json: str,
    image_width: int | None,
    image_height: int | None,
    museum_record_url: str,
    museum_code: str,
    classification: str = "",
) -> float:
    score = 26.0
    low_title = str(title or "").strip().lower()
    is_noisy_title = (
        not low_title
        or len(low_title) < 4
        or any(tok in low_title for tok in _NOISE_TITLE_TOKENS)
    )
    if is_noisy_title:
        score -= 16.0
    else:
        score += 12.0

    low_artist = str(artist_name or "").strip().lower()
    if low_artist and "unknown" not in low_artist and "anonymous" not in low_artist:
        score += 15.0
        if any(master in low_artist for master in _ICONIC_ARTISTS):
            score += 9.0

    medium_blob = f"{artistic_technique_json} {classification}".lower()
    if any(tok in medium_blob for tok in _FINE_PAINTING_TOKENS):
        score += 10.0
    elif "manuscript" in medium_blob or "book" in medium_blob:
        score -= 10.0

    if _extract_century(creation_date) is not None:
        score += 6.0

    subj_len = len(str(subjects_json or ""))
    if subj_len >= 60:
        score += 7.0
    elif subj_len > 20:
        score += 4.0

    if str(museum_record_url or "").startswith("http"):
        score += 3.0

    if image_width and image_height and image_height > 0:
        min_edge = min(image_width, image_height)
        if min_edge >= 1600:
            score += 11.0
        elif min_edge >= 1000:
            score += 8.0
        elif min_edge >= 700:
            score += 4.0
        else:
            score -= 18.0
        ratio = image_width / image_height
        if 0.62 <= ratio <= 1.35:
            score += 6.0
        elif ratio > 2.4 or ratio < 0.4:
            score -= 10.0
    elif museum_code in {"nga", "smk", "vam", "wellcome", "wikidata", "stadel", "met", "cleveland", "mia"}:
        score += 6.0
    elif museum_code == "aic":
        score += 4.0

    if museum_code in {"wikidata", "nga", "met", "rijksmuseum", "cleveland", "smk", "mia", "stadel"}:
        score += 3.0

    return round(max(0.0, min(99.5, score)), 1)


AGGREGATOR_SOURCE_CODES: frozenset[str] = frozenset({"wikidata", "jpsearch"})


def _make_dedup_key(artist: str, title: str) -> str:
    a = re.sub(r"[^a-z0-9]+", " ", str(artist or "").lower()).strip()
    t = re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).strip()
    if not t or t in {"untitled", "unknown"}:
        return ""
    return f"{a[:32]}::{t[:64]}"


def normalize_and_rebuild_fts(conn: sqlite3.Connection) -> int:
    """Prune low-res (<600px) rows, backfill century/region/tiers/dedup/curator_score, and rebuild FTS5."""
    with conn:
        conn.execute(
            "DELETE FROM normalized_artworks "
            "WHERE image_width IS NOT NULL AND image_height IS NOT NULL "
            "AND MIN(image_width, image_height) < 600"
        )
    rows = conn.execute(
        "SELECT canonical_id, museum_code, museum_name, title, artist_name, creation_date, "
        "artistic_technique_json, subjects_json, culture, origin_place, movement_style, "
        "style_or_period, image_width, image_height, museum_record_url, region, classification, "
        "image_verified_status, archive_tier "
        "FROM normalized_artworks"
    ).fetchall()
    official_dedup_keys: set[str] = set()
    for row in rows:
        m_code = str(row[1] or "").lower()
        if m_code not in AGGREGATOR_SOURCE_CODES:
            dk = _make_dedup_key(row[4] or "", row[3] or "")
            if dk:
                official_dedup_keys.add(dk)

    updates = []
    for (
        cid, museum_code, museum_name, title, artist_name, creation_date,
        tech_json, subj_json, culture, origin_place, movement_style,
        style_or_period, img_w, img_h, rec_url, existing_region, classification,
        verified_status, existing_archive_tier,
    ) in rows:
        century = _extract_century(creation_date or "")
        region = infer_region(
            culture=culture or None,
            geography=origin_place or None,
            style_or_period=style_or_period or movement_style or None,
        )
        if not region or region == "unknown":
            if existing_region and existing_region != "unknown":
                region = existing_region
            else:
                m_low = str(museum_name or "").lower()
                hinted = _MUSEUM_REGION_HINTS.get(str(museum_code or "").lower())
                if not hinted:
                    for token, reg in _MUSEUM_NAME_REGION_HINTS:
                        if token in m_low:
                            hinted = reg
                            break
                if hinted:
                    region = hinted
        c_score = _compute_curator_score(
            title=title or "",
            artist_name=artist_name or "",
            creation_date=creation_date or "",
            artistic_technique_json=tech_json or "",
            subjects_json=subj_json or "",
            image_width=img_w,
            image_height=img_h,
            museum_record_url=rec_url or "",
            museum_code=museum_code or "",
            classification=classification or "",
        )
        ratio = round(img_w / img_h, 3) if (img_w and img_h and img_h > 0) else None
        m_low_code = str(museum_code or "").lower()
        source_tier = "aggregator_discovery" if m_low_code in AGGREGATOR_SOURCE_CODES else "official_museum"
        dk = _make_dedup_key(artist_name or "", title or "")
        is_dup_of_official = (source_tier == "aggregator_discovery" and bool(dk) and dk in official_dedup_keys)
        if existing_archive_tier == "licence_excluded":
            # Rows excluded for licence reasons (e.g. V&A non-commercial) never come back.
            archive_tier = "licence_excluded"
        elif is_dup_of_official:
            archive_tier = "duplicate_shadow"
        elif verified_status == "verified_ok" and source_tier == "official_museum":
            archive_tier = "publish_ready"
        elif existing_archive_tier == "publish_ready" and source_tier == "official_museum":
            archive_tier = "publish_ready"
        else:
            archive_tier = "research_only"
        updates.append((century, region, c_score, ratio, source_tier, archive_tier, dk, cid))
    with conn:
        if updates:
            conn.executemany(
                "UPDATE normalized_artworks SET century = COALESCE(century, ?), region = ?, "
                "curator_score = ?, aspect_ratio = COALESCE(aspect_ratio, ?), "
                "source_tier = ?, archive_tier = ?, dedup_key = ? WHERE canonical_id = ?",
                updates,
            )
        register_enrichment_sql_functions(conn)
        conn.executescript(FTS_REBUILD_SQL)
    return int(conn.execute("SELECT COUNT(*) FROM artworks_fts").fetchone()[0])


def _join_list(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(x).strip() for x in value if str(x).strip())
    return str(value or "").strip()


def fetch_cleveland_paintings(max_records: int = 5000) -> list[dict[str, Any]]:
    """Fetch CC0 paintings with images from Cleveland Museum of Art Open Access API."""
    rows: list[dict[str, Any]] = []
    skip = 0
    page_size = 1000
    while len(rows) < max_records:
        url = (
            "https://openaccess-api.clevelandart.org/api/artworks/"
            f"?has_image=1&cc0=1&type=Painting&limit={page_size}&skip={skip}"
        )
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
        resp.raise_for_status()
        payload = resp.json()
        batch = payload.get("data") or []
        if not batch:
            break
        for item in batch:
            if item.get("share_license_status") != "CC0":
                continue
            images = item.get("images") or {}
            img_asset = images.get("print") or images.get("web") or {} if isinstance(images, dict) else {}
            image_url = str(img_asset.get("url") or "").strip()
            if not image_url or image_url.endswith(".tif"):
                web_img = images.get("web") or {} if isinstance(images, dict) else {}
                img_asset = web_img
                image_url = str(web_img.get("url") or "").strip()
            if not image_url:
                continue

            obj_id = str(item.get("id") or "").strip()
            if not obj_id:
                continue

            creators = item.get("creators") or []
            artist = "Unknown Artist"
            if isinstance(creators, list) and creators and isinstance(creators[0], dict):
                desc = str(creators[0].get("description") or "").strip()
                artist = desc.split("(")[0].strip() if "(" in desc else (desc or artist)

            technique = str(item.get("technique") or "Painting").strip()
            culture = _join_list(item.get("culture"))
            subjects = [
                str(x).strip()
                for x in [
                    item.get("department"),
                    item.get("wall_description"),
                    item.get("fun_fact"),
                    culture,
                ]
                if str(x or "").strip()
            ]
            rows.append(
                {
                    "canonical_id": f"cleveland_{obj_id}",
                    "museum_code": "cleveland",
                    "source_object_id": obj_id,
                    "museum_name": "Cleveland Museum of Art",
                    "museum_record_url": str(item.get("url") or "").strip(),
                    "title": str(item.get("title") or "Untitled").strip(),
                    "artist_name": artist,
                    "creation_date": str(item.get("creation_date") or "").strip(),
                    "artistic_technique_json": json.dumps([technique], ensure_ascii=False),
                    "subjects_json": json.dumps(subjects, ensure_ascii=False),
                    "culture": culture,
                    "movement_style": str(item.get("department") or "").strip(),
                    "style_or_period": str(item.get("creation_date") or "").strip(),
                    "classification": str(item.get("type") or "Painting").strip(),
                    "cultural_origin": culture,
                    "origin_place": str(item.get("creation_place") or "").strip(),
                    "image_url": image_url,
                    "image_width": int(img_asset["width"]) if str(img_asset.get("width", "")).isdigit() else None,
                    "image_height": int(img_asset["height"]) if str(img_asset.get("height", "")).isdigit() else None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "CC0-1.0",
                }
            )
            if len(rows) >= max_records:
                break
        if len(batch) < page_size:
            break
        skip += page_size
    return rows


def fetch_smk_paintings(max_records: int = 5000) -> list[dict[str, Any]]:
    """Fetch public-domain paintings from SMK (Statens Museum for Kunst) Open API."""
    rows: list[dict[str, Any]] = []
    offset = 0
    page_size = 2000
    while len(rows) < max_records:
        resp = requests.get(
            "https://api.smk.dk/api/v1/art/search/",
            params={
                "keys": "*",
                "lang": "en",
                "filters": "[has_image:true],[public_domain:true],[object_names:Painting]",
                "rows": page_size,
                "offset": offset,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
        batch = payload.get("items") or []
        if not batch:
            break
        for item in batch:
            if not isinstance(item, dict) or item.get("public_domain") is not True:
                continue
            image_url = smk_pick_image(item)
            obj_num = str(item.get("object_number") or item.get("id") or "").strip()
            if not image_url or not obj_num:
                continue
            artist_name, nationality = smk_pick_artist(item)
            techniques = [str(t).strip() for t in (item.get("techniques") or []) if str(t).strip()]
            if not techniques:
                techniques = ["Painting"]
            subjects = [str(s).strip() for s in (item.get("content_subject") or []) if str(s).strip()]
            desc = _join_list(item.get("content_description"))
            if desc:
                subjects.append(desc)
            rows.append(
                {
                    "canonical_id": f"smk_{obj_num}",
                    "museum_code": "smk",
                    "source_object_id": obj_num,
                    "museum_name": "Statens Museum for Kunst",
                    "museum_record_url": str(item.get("frontend_url") or f"https://open.smk.dk/artwork/image/{obj_num}").strip(),
                    "title": smk_pick_title(item),
                    "artist_name": artist_name,
                    "creation_date": smk_pick_date(item),
                    "artistic_technique_json": json.dumps(techniques, ensure_ascii=False),
                    "subjects_json": json.dumps(subjects, ensure_ascii=False),
                    "culture": nationality or "",
                    "movement_style": _join_list(item.get("responsible_department")),
                    "style_or_period": smk_pick_date(item),
                    "classification": "Painting",
                    "cultural_origin": nationality or "",
                    "origin_place": nationality or "",
                    "image_url": image_url,
                    "image_width": int(item["image_width"]) if isinstance(item.get("image_width"), int) else None,
                    "image_height": int(item["image_height"]) if isinstance(item.get("image_height"), int) else None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "PDM-1.0",
                }
            )
            if len(rows) >= max_records:
                break
        if len(batch) < page_size:
            break
        offset += page_size
    return rows


def fetch_aic_paintings(max_pages: int = 50, page_size: int = 100) -> list[dict[str, Any]]:
    """Fetch public-domain paintings from Art Institute of Chicago API.

    AIC's /artworks/search caps pagination at 1,000 hits per query, so we
    partition across curated thematic/departmental queries to unlock 4,000+
    distinct CC0 paintings with polite pacing.
    """
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    fields = (
        "id,title,artist_title,date_display,medium_display,place_of_origin,"
        "style_title,classification_title,department_title,subject_titles,"
        "term_titles,is_public_domain,image_id"
    )
    headers = {"AIC-User-Agent": AIC_USER_AGENT, "User-Agent": USER_AGENT}
    partitions = (
        None, "landscape", "portrait", "still life", "sea", "night", "winter",
        "flowers", "mythology", "religion", "japan", "china", "france", "italy",
        "netherlands", "america", "interior", "city", "garden", "river",
    )
    pages_per_part = max(1, min(10, max(2, max_pages // len(partitions))))

    for q in partitions:
        for page in range(1, pages_per_part + 1):
            params: dict[str, Any] = {
                "query[bool][must][0][term][is_public_domain]": "true",
                "query[bool][must][1][term][artwork_type_id]": "1",
                "fields": fields,
                "limit": page_size,
                "page": page,
            }
            if q:
                params["q"] = q
            resp = requests.get(
                "https://api.artic.edu/api/v1/artworks/search",
                params=params,
                headers=headers,
                timeout=25,
            )
            if resp.status_code in {403, 429}:
                return rows
            if resp.status_code != 200:
                break
            payload = resp.json()
            batch = payload.get("data") or []
            if not batch:
                break
            iiif_base = str((payload.get("config") or {}).get("iiif_url") or "https://www.artic.edu/iiif/2").rstrip("/")
            for item in batch:
                if not item.get("is_public_domain"):
                    continue
                image_id = str(item.get("image_id") or "").strip()
                obj_id = str(item.get("id") or "").strip()
                if not image_id or not obj_id or obj_id in seen_ids:
                    continue
                seen_ids.add(obj_id)
                medium = str(item.get("medium_display") or "Painting").strip()
                subjects = [
                    str(s).strip()
                    for s in (list(item.get("subject_titles") or []) + list(item.get("term_titles") or []))
                    if str(s).strip()
                ]
                rows.append(
                    {
                        "canonical_id": f"aic_{obj_id}",
                        "museum_code": "aic",
                        "source_object_id": obj_id,
                        "museum_name": "Art Institute of Chicago",
                        "museum_record_url": f"https://www.artic.edu/artworks/{obj_id}",
                        "title": str(item.get("title") or "Untitled").strip(),
                        "artist_name": str(item.get("artist_title") or "Unknown Artist").strip(),
                        "creation_date": str(item.get("date_display") or "").strip(),
                        "artistic_technique_json": json.dumps([medium], ensure_ascii=False),
                        "subjects_json": json.dumps(subjects[:20], ensure_ascii=False),
                        "culture": str(item.get("place_of_origin") or "").strip(),
                        "movement_style": str(item.get("style_title") or item.get("department_title") or "").strip(),
                        "style_or_period": str(item.get("style_title") or "").strip(),
                        "classification": str(item.get("classification_title") or "Painting").strip(),
                        "cultural_origin": str(item.get("place_of_origin") or "").strip(),
                        "origin_place": str(item.get("place_of_origin") or "").strip(),
                        "image_url": f"{iiif_base}/{image_id}/full/1686,/0/default.jpg",
                        "image_width": None,
                        "image_height": None,
                        "rights_state": "verified_open_usable",
                        "work_copyright_status": "public_domain",
                        "image_license": "CC0-1.0",
                    }
                )
            time.sleep(0.25)
    return rows


def fetch_met_cc0_highlights(max_per_dept: int = 45) -> list[dict[str, Any]]:
    """Fetch CC0 highlight artworks from The Met across European, Islamic, Asian, and American departments."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # Met department IDs: 11=European Paintings, 14=Islamic Art, 6=Asian Art, 1=American Decorative/Wing, 10=Egyptian
    dept_queries = (
        (11, "painting"),
        (14, "painting"),
        (14, "manuscript"),
        (14, "miniature"),
        (6, "painting"),
        (6, "screen"),
        (1, "painting"),
        (10, "painting"),
    )
    headers = {"User-Agent": USER_AGENT}
    object_ids: list[int] = []
    seen_ids: set[int] = set()

    for dept_id, q in dept_queries:
        try:
            resp = requests.get(
                "https://collectionapi.metmuseum.org/public/collection/v1.1/search",
                params={
                    "departmentId": dept_id,
                    "hasImages": "true",
                    "isHighlight": "true",
                    "q": q,
                    "offset": 0,
                    "limit": 200,
                },
                headers=headers,
                timeout=20,
            )
            ids = resp.json().get("objectIDs") or [] if resp.status_code == 200 else []
            if len(ids) < 40:
                resp2 = requests.get(
                    "https://collectionapi.metmuseum.org/public/collection/v1.1/search",
                    params={
                        "departmentId": dept_id,
                        "hasImages": "true",
                        "q": q,
                        "offset": 0,
                        "limit": 250,
                    },
                    headers=headers,
                    timeout=20,
                )
                if resp2.status_code == 200:
                    ids = list(ids) + list(resp2.json().get("objectIDs") or [])
            added = 0
            for oid in ids:
                if oid not in seen_ids:
                    seen_ids.add(oid)
                    object_ids.append(int(oid))
                    added += 1
                    if added >= max_per_dept:
                        break
        except Exception:
            continue

    def _fetch_one(oid: int) -> dict[str, Any] | None:
        try:
            r = requests.get(
                f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{oid}",
                headers=headers,
                timeout=8,
            )
            if r.status_code != 200:
                return None
            item = r.json()
            if not item.get("isPublicDomain"):
                return None
            img = str(item.get("primaryImage") or item.get("primaryImageSmall") or "").strip()
            if not img.startswith("http"):
                return None
            tags = [str(t.get("term") or "").strip() for t in (item.get("tags") or []) if isinstance(t, dict)]
            dept = str(item.get("department") or "").strip()
            culture = str(item.get("culture") or "").strip()
            country = str(item.get("country") or "").strip()
            medium = str(item.get("medium") or "Painting").strip()
            subjects = [x for x in ([dept, culture, country] + tags) if x]
            return {
                "canonical_id": f"met_{oid}",
                "museum_code": "met",
                "source_object_id": str(oid),
                "museum_name": "The Metropolitan Museum of Art",
                "museum_record_url": str(item.get("objectURL") or f"https://www.metmuseum.org/art/collection/search/{oid}").strip(),
                "title": str(item.get("title") or "Untitled").strip(),
                "artist_name": str(item.get("artistDisplayName") or culture or "Unknown Artist").strip() or "Unknown Artist",
                "creation_date": str(item.get("objectDate") or "").strip(),
                "artistic_technique_json": json.dumps([medium], ensure_ascii=False),
                "subjects_json": json.dumps(subjects[:15], ensure_ascii=False),
                "culture": culture,
                "movement_style": str(item.get("period") or dept).strip(),
                "style_or_period": str(item.get("period") or "").strip(),
                "classification": str(item.get("classification") or "Painting").strip(),
                "cultural_origin": culture or country,
                "origin_place": country or culture,
                "image_url": img,
                "image_width": None,
                "image_height": None,
                "rights_state": "verified_open_usable",
                "work_copyright_status": "public_domain",
                "image_license": "CC0-1.0",
            }
        except Exception:
            return None

    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for res in as_completed(ex.submit(_fetch_one, oid) for oid in object_ids):
            rec = res.result()
            if rec is not None:
                rows.append(rec)
    return rows


def fetch_nga_open_data(max_records: int = 20000) -> list[dict[str, Any]]:
    """Fetch CC0 paintings/drawings/watercolors from National Gallery of Art Open Data CSVs."""
    base = "https://raw.githubusercontent.com/NationalGalleryOfArt/opendata/main/data"
    headers = {"User-Agent": USER_AGENT}

    # 1) Load open-access primary images keyed by objectid
    img_resp = requests.get(f"{base}/published_images.csv", headers=headers, timeout=60)
    img_resp.raise_for_status()
    images_by_obj: dict[str, dict[str, Any]] = {}
    for row in csv.DictReader(io.StringIO(img_resp.text)):
        if str(row.get("openaccess") or "").strip() != "1":
            continue
        obj_id = str(row.get("depictstmsobjectid") or "").strip()
        iiif_url = str(row.get("iiifurl") or "").strip().rstrip("/")
        if not obj_id or not iiif_url.startswith("http"):
            continue
        is_primary = str(row.get("viewtype") or "").strip().lower() == "primary"
        if obj_id not in images_by_obj or is_primary:
            images_by_obj[obj_id] = {
                "image_url": f"{iiif_url}/full/!1600,1600/0/default.jpg",
                "width": int(row["width"]) if str(row.get("width", "")).isdigit() else None,
                "height": int(row["height"]) if str(row.get("height", "")).isdigit() else None,
            }

    # 2) Load objects.csv and join with open-access images
    obj_resp = requests.get(f"{base}/objects.csv", headers=headers, timeout=90)
    obj_resp.raise_for_status()
    allowed_classes = {"painting", "drawing", "watercolor"}
    rows: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(obj_resp.text)):
        obj_id = str(row.get("objectid") or "").strip()
        if not obj_id or obj_id not in images_by_obj:
            continue
        classification = str(row.get("classification") or "").strip()
        if classification.lower() not in allowed_classes:
            continue
        img = images_by_obj[obj_id]
        medium = str(row.get("medium") or classification or "Painting").strip()
        subjects = [
            str(x).strip()
            for x in [
                row.get("visualbrowserclassification"),
                row.get("subclassification"),
                row.get("departmentabbr"),
            ]
            if str(x or "").strip()
        ]
        rows.append(
            {
                "canonical_id": f"nga_{obj_id}",
                "museum_code": "nga",
                "source_object_id": obj_id,
                "museum_name": "National Gallery of Art",
                "museum_record_url": f"https://www.nga.gov/collection/art-object-page.{obj_id}.html",
                "title": str(row.get("title") or "Untitled").strip(),
                "artist_name": str(row.get("attribution") or "Unknown Artist").strip() or "Unknown Artist",
                "creation_date": str(row.get("displaydate") or "").strip(),
                "artistic_technique_json": json.dumps([medium], ensure_ascii=False),
                "subjects_json": json.dumps(subjects, ensure_ascii=False),
                "culture": "",
                "movement_style": str(row.get("visualbrowsertimespan") or "").strip(),
                "style_or_period": str(row.get("visualbrowsertimespan") or "").strip(),
                "classification": classification,
                "cultural_origin": "",
                "origin_place": "",
                "image_url": img["image_url"],
                "image_width": img["width"],
                "image_height": img["height"],
                "rights_state": "verified_open_usable",
                "work_copyright_status": "public_domain",
                "image_license": "CC0-1.0",
            }
        )
        if len(rows) >= max_records:
            break
    return rows


def fetch_walters_open_data(max_records: int = 8000) -> list[dict[str, Any]]:
    """Fetch CC0 paintings and illuminations from Walters Art Museum Open Data CSVs."""
    base = "https://raw.githubusercontent.com/WaltersArtMuseum/api-thewalters-org/master"
    headers = {"User-Agent": USER_AGENT}

    media_resp = requests.get(f"{base}/media.csv", headers=headers, timeout=60)
    media_resp.raise_for_status()
    img_by_obj: dict[str, str] = {}
    for row in csv.DictReader(io.StringIO(media_resp.text)):
        obj_id = str(row.get("ObjectID") or "").strip()
        img_url = str(row.get("ImageURL") or "").strip()
        if not obj_id or not img_url.startswith("http"):
            continue
        is_primary = str(row.get("IsPrimary") or "").strip().lower() in {"1", "true", "yes"}
        if obj_id not in img_by_obj or is_primary:
            img_by_obj[obj_id] = img_url

    art_resp = requests.get(f"{base}/art.csv", headers=headers, timeout=60)
    art_resp.raise_for_status()
    creators_resp = requests.get(f"{base}/creators.csv", headers=headers, timeout=60)
    creators_resp.raise_for_status()
    rel_resp = requests.get(f"{base}/relationships.csv", headers=headers, timeout=60)
    rel_resp.raise_for_status()

    csv.field_size_limit(10_000_000)
    creator_map = load_walters_creator_map_from_rows(csv.DictReader(io.StringIO(creators_resp.text)))
    rel_rows = list(csv.DictReader(io.StringIO(rel_resp.text)))
    art_rows = list(csv.DictReader(io.StringIO(art_resp.text)))
    role_index = build_walters_role_index(creator_map, art_rows, rel_rows)

    allowed_tokens = ("painting", "manuscript", "illumination", "miniature", "drawing", "watercolor")
    rows: list[dict[str, Any]] = []
    for row in art_rows:
        obj_id = str(row.get("ObjectID") or "").strip()
        if not obj_id or obj_id not in img_by_obj:
            continue
        classification = str(row.get("Classification") or "").strip()
        obj_name = str(row.get("ObjectName") or "").strip()
        blob = f"{classification} {obj_name}".lower()
        if not any(tok in blob for tok in allowed_tokens):
            continue
        end_year_str = str(row.get("DateEndYear") or "").strip()
        if end_year_str.isdigit() and int(end_year_str) > 1925:
            continue
        medium = str(row.get("Medium") or classification or "Painting").strip()
        subjects = [
            str(x).strip()
            for x in [row.get("Keywords"), row.get("Description"), row.get("Period"), row.get("Style")]
            if str(x or "").strip()
        ]
        res = resolve_walters_creators(
            str(row.get("Creators") or ""),
            creator_map,
            role_index=role_index,
            object_id=obj_id,
            classification=classification,
            object_name=obj_name,
            title=str(row.get("Title") or "").strip(),
            description=str(row.get("Description") or "").strip(),
        )
        raw_culture = str(row.get("Culture") or "").strip()
        culture = raw_culture or ", ".join(res.culture_attributions)
        rows.append(
            {
                "canonical_id": f"walters_{obj_id}",
                "museum_code": "walters",
                "source_object_id": obj_id,
                "museum_name": "The Walters Art Museum",
                "museum_record_url": str(row.get("ResourceURL") or f"https://art.thewalters.org/detail/{obj_id}/").strip(),
                "title": str(row.get("Title") or "Untitled").strip(),
                "artist_name": res.artist_name,
                "creation_date": str(row.get("DateText") or "").strip(),
                "artistic_technique_json": json.dumps([medium], ensure_ascii=False),
                "subjects_json": json.dumps(subjects[:10], ensure_ascii=False),
                "culture": culture,
                "movement_style": str(row.get("Style") or "").strip(),
                "style_or_period": str(row.get("Period") or "").strip(),
                "classification": classification or "Painting",
                "cultural_origin": culture,
                "origin_place": culture,
                "image_url": img_by_obj[obj_id],
                "image_width": None,
                "image_height": None,
                "rights_state": "verified_open_usable",
                "work_copyright_status": "public_domain",
                "image_license": "CC0-1.0",
            }
        )
        if len(rows) >= max_records:
            break
    return rows


def fetch_mia_paintings(max_records: int = 6000) -> list[dict[str, Any]]:
    """Fetch public-domain paintings from Minneapolis Institute of Art search API."""
    rows: list[dict[str, Any]] = []
    offset = 0
    page_size = 500
    while len(rows) < max_records:
        resp = requests.get(
            "https://search.artsmia.org/classification:Paintings",
            params={"size": page_size, "from": offset},
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
        resp.raise_for_status()
        hits = ((resp.json().get("hits") or {}).get("hits")) or []
        if not hits:
            break
        for hit in hits:
            src = hit.get("_source") if isinstance(hit, dict) else None
            if not isinstance(src, dict):
                continue
            if str(src.get("image") or "").lower() != "valid":
                continue
            if str(src.get("rights_type") or "").strip().lower() not in {"public domain", "no copyright - united states"}:
                continue
            if src.get("restricted") not in (None, 0, False, "0"):
                continue
            obj_id = str(src.get("id") or "").strip()
            if not obj_id:
                continue
            medium = str(src.get("medium") or "Painting").strip()
            subjects = [
                str(x).strip()
                for x in [src.get("department"), src.get("culture"), src.get("country"), src.get("description")]
                if str(x or "").strip()
            ]
            rows.append(
                {
                    "canonical_id": f"mia_{obj_id}",
                    "museum_code": "mia",
                    "source_object_id": obj_id,
                    "museum_name": "Minneapolis Institute of Art",
                    "museum_record_url": f"https://collections.artsmia.org/art/{obj_id}",
                    "title": str(src.get("title") or "Untitled").strip(),
                    "artist_name": str(src.get("artist") or "Unknown Artist").strip() or "Unknown Artist",
                    "creation_date": str(src.get("dated") or "").strip(),
                    "artistic_technique_json": json.dumps([medium], ensure_ascii=False),
                    "subjects_json": json.dumps(subjects[:10], ensure_ascii=False),
                    "culture": str(src.get("culture") or "").strip(),
                    "movement_style": str(src.get("style") or src.get("department") or "").strip(),
                    "style_or_period": str(src.get("style") or "").strip(),
                    "classification": "Painting",
                    "cultural_origin": str(src.get("culture") or "").strip(),
                    "origin_place": str(src.get("country") or "").strip(),
                    "image_url": f"https://1.api.artsmia.org/full/{obj_id}.jpg",
                    "image_width": int(src["image_width"]) if str(src.get("image_width", "")).isdigit() else None,
                    "image_height": int(src["image_height"]) if str(src.get("image_height", "")).isdigit() else None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "CC0-1.0",
                }
            )
            if len(rows) >= max_records:
                break
        if len(hits) < page_size:
            break
        offset += page_size
    return rows


def fetch_vam_paintings(max_pages: int = 35, page_size: int = 100) -> list[dict[str, Any]]:
    """Fetch pre-1926 paintings from Victoria and Albert Museum Objects API v2."""
    rows: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        resp = requests.get(
            "https://api.vam.ac.uk/v2/objects/search",
            params={
                "images_exist": 1,
                "id_category": "THES48917",
                "year_made_to": 1925,
                "page_size": page_size,
                "page": page,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=25,
        )
        if resp.status_code in {403, 429}:
            break
        resp.raise_for_status()
        records = resp.json().get("records") or []
        if not records:
            break
        for rec in records:
            sys_num = str(rec.get("systemNumber") or "").strip()
            iiif_base = str((rec.get("_images") or {}).get("_iiif_image_base_url") or "").strip().rstrip("/")
            if not sys_num or not iiif_base.startswith("http"):
                continue
            date_str = str(rec.get("_primaryDate") or "").strip()
            years = [int(y) for y in re.findall(r"\b(1[0-9]{3}|20[0-2][0-9])\b", date_str)]
            if years and max(years) > 1925:
                continue
            maker = rec.get("_primaryMaker") or {}
            artist = (str(maker.get("name") or "").strip() if isinstance(maker, dict) else "") or "Unknown Artist"
            place = str(rec.get("_primaryPlace") or "").strip()
            medium = str(rec.get("objectType") or "Painting").strip()
            rows.append(
                {
                    "canonical_id": f"vam_{sys_num}",
                    "museum_code": "vam",
                    "source_object_id": sys_num,
                    "museum_name": "Victoria and Albert Museum",
                    "museum_record_url": f"https://collections.vam.ac.uk/item/{sys_num}",
                    "title": str(rec.get("_primaryTitle") or medium or "Untitled").strip(),
                    "artist_name": artist,
                    "creation_date": date_str,
                    "artistic_technique_json": json.dumps([medium], ensure_ascii=False),
                    "subjects_json": json.dumps([place, medium] if place else [medium], ensure_ascii=False),
                    "culture": place,
                    "movement_style": "",
                    "style_or_period": date_str,
                    "classification": "Painting",
                    "cultural_origin": place,
                    "origin_place": place,
                    "image_url": f"{iiif_base}/full/!1600,1600/0/default.jpg",
                    "image_width": None,
                    "image_height": None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "OPEN_ACCESS",
                }
            )
        time.sleep(0.2)
    return rows


def fetch_wellcome_pictures(max_pages_per_query: int = 3) -> list[dict[str, Any]]:
    """Fetch PDM / CC0 historical illustrations and paintings from Wellcome Collection."""
    from src.museums.wellcome import ALLOWED_LICENSES, _wellcome_high_res_url

    queries = ("botanical", "anatomy", "astronomy", "alchemy", "landscape", "portrait", "mythology", "architecture")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for q in queries:
        for page in range(1, max_pages_per_query + 1):
            resp = requests.get(
                "https://api.wellcomecollection.org/catalogue/v2/works",
                params={
                    "query": q,
                    "workType": "k",
                    "availabilities": "online",
                    "pageSize": 100,
                    "page": page,
                    "include": "contributors,subjects",
                },
                headers={"User-Agent": USER_AGENT},
                timeout=25,
            )
            if resp.status_code in {403, 429}:
                break
            resp.raise_for_status()
            batch = resp.json().get("results") or []
            if not batch:
                break
            for item in batch:
                work_id = str(item.get("id") or "").strip()
                if not work_id or work_id in seen:
                    continue
                thumb = item.get("thumbnail") or {}
                lic_id = str(((thumb.get("license") or {}).get("id")) or "").strip().lower()
                if lic_id not in ALLOWED_LICENSES:
                    continue
                image_url = _wellcome_high_res_url(thumb.get("url", ""))
                if not image_url:
                    continue
                seen.add(work_id)
                contributors = item.get("contributors") or []
                artist = "Unknown Artist"
                if contributors and isinstance(contributors[0], dict):
                    label = str(((contributors[0].get("agent") or {}).get("label")) or "").strip()
                    if label:
                        artist = label
                created = item.get("createdDate") or {}
                date_str = str(created.get("label") or "").strip() if isinstance(created, dict) else ""
                subjects = [
                    str(s.get("label") or "").strip()
                    for s in (item.get("subjects") or [])
                    if isinstance(s, dict) and str(s.get("label") or "").strip()
                ]
                rows.append(
                    {
                        "canonical_id": f"wellcome_{work_id}",
                        "museum_code": "wellcome",
                        "source_object_id": work_id,
                        "museum_name": "Wellcome Collection",
                        "museum_record_url": f"https://wellcomecollection.org/works/{work_id}",
                        "title": str(item.get("title") or "Untitled").strip(),
                        "artist_name": artist,
                        "creation_date": date_str,
                        "artistic_technique_json": json.dumps(["Illustration / Print"], ensure_ascii=False),
                        "subjects_json": json.dumps(([q] + subjects)[:12], ensure_ascii=False),
                        "culture": "",
                        "movement_style": "",
                        "style_or_period": date_str,
                        "classification": "Illustration",
                        "cultural_origin": "",
                        "origin_place": "",
                        "image_url": image_url,
                        "image_width": None,
                        "image_height": None,
                        "rights_state": "verified_open_usable",
                        "work_copyright_status": "public_domain",
                        "image_license": "PDM-1.0" if lic_id == "pdm" else "CC0-1.0",
                    }
                )
            time.sleep(0.15)
    return rows


WIKIDATA_MUSEUM_COLLECTIONS: tuple[tuple[str, str], ...] = (
    ("Q160112", "Museo del Prado"),
    ("Q51252", "Uffizi Gallery"),
    ("Q3044768", "Musée du Louvre"),
    ("Q23402", "Musée d'Orsay"),
    ("Q180788", "National Gallery, London"),
    ("Q132783", "State Hermitage Museum"),
    ("Q221092", "Mauritshuis"),
    ("Q95569", "Kunsthistorisches Museum"),
    ("Q303139", "Belvedere, Vienna"),
    ("Q154568", "Alte Pinakothek"),
    ("Q165631", "Gemäldegalerie, Berlin"),
    ("Q338330", "Gallerie dell'Accademia"),
    ("Q150066", "Pinacoteca di Brera"),
    ("Q841506", "Galleria Borghese"),
    ("Q29286", "Palazzo Pitti"),
    ("Q224124", "Van Gogh Museum"),
    ("Q190804", "Rijksmuseum"),
    ("Q194626", "Kunstmuseum Basel"),
    ("Q685038", "Kunsthaus Zürich"),
    ("Q183334", "State Tretyakov Gallery"),
    ("Q4872", "Pushkin State Museum of Fine Arts"),
    ("Q2051997", "National Galleries of Scotland"),
    ("Q1327919", "The Wallace Collection"),
    ("Q430682", "Tate Britain"),
    ("Q49133", "Museum of Fine Arts, Boston"),
    ("Q510324", "Philadelphia Museum of Art"),
    ("Q176251", "Museo Thyssen-Bornemisza"),
    ("Q861252", "Museu Nacional d'Art de Catalunya"),
    ("Q842858", "Nationalmuseum, Stockholm"),
    ("Q1132918", "Nasjonalmuseet, Oslo"),
    ("Q754507", "Ateneum Art Museum"),
    ("Q820892", "Petit Palais"),
    ("Q726781", "Musée de l'Orangerie"),
    ("Q682827", "The Frick Collection"),
    ("Q511", "Musée des Beaux-Arts de Lyon"),
    ("Q169542", "Kunsthalle Hamburg"),
    ("Q309026", "Albertina, Vienna"),
    ("Q82941", "Museu de Arte de São Paulo"),
    ("Q1954286", "Museo Nacional de Arte, México"),
    ("Q1848918", "Museo Nacional de Bellas Artes, Buenos Aires"),
)


def _best_srcset_url(srcset: str) -> str | None:
    best_url = None
    best_w = -1
    for part in str(srcset or "").split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        url = tokens[0].strip()
        if not url.startswith("http"):
            continue
        w = 0
        if len(tokens) > 1 and tokens[1].endswith("w") and tokens[1][:-1].isdigit():
            w = int(tokens[1][:-1])
        if w >= best_w:
            best_w = w
            best_url = url
    return best_url


def fetch_stadel_paintings() -> list[dict[str, Any]]:
    """Fetch public-domain paintings from Städel Museum (Frankfurt) keyless search API."""
    queries = (
        "landscape", "portrait", "still life", "madonna", "christ", "saint", "venice",
        "sea", "forest", "flowers", "night", "mythology", "winter", "interior", "river",
        "angel", "mother", "city", "mountain", "garden", "woman", "man", "child", "bridge",
    )
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    headers = {"User-Agent": USER_AGENT}
    for q in queries:
        try:
            resp = requests.get(
                "https://sammlung.staedelmuseum.de/api/search",
                params={"q": q},
                headers=headers,
                timeout=20,
            )
            if resp.status_code != 200:
                continue
            docs = resp.json().get("documents") or []
        except Exception:
            continue
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            if str(doc.get("copyright") or "").strip():
                continue
            obj_id = str(doc.get("id") or "").strip()
            if not obj_id or obj_id in seen:
                continue
            img_info = doc.get("image") or {}
            img_url = _best_srcset_url(img_info.get("srcset", "")) if isinstance(img_info, dict) else None
            if not img_url:
                continue
            prod = str(doc.get("production") or "").strip()
            years = [int(y) for y in re.findall(r"\b(1[0-9]{3}|20[0-2][0-9])\b", prod)]
            if years and max(years) > 1925:
                continue
            seen.add(obj_id)
            physical = str(doc.get("physical") or "Painting").strip()
            rows.append(
                {
                    "canonical_id": f"stadel_{obj_id}",
                    "museum_code": "stadel",
                    "source_object_id": obj_id,
                    "museum_name": "Städel Museum",
                    "museum_record_url": str(doc.get("url") or "").strip(),
                    "title": str(doc.get("title") or "Untitled").strip(),
                    "artist_name": str(doc.get("creator") or "Unknown Artist").strip() or "Unknown Artist",
                    "creation_date": prod,
                    "artistic_technique_json": json.dumps([physical], ensure_ascii=False),
                    "subjects_json": json.dumps([q, physical], ensure_ascii=False),
                    "culture": "German / European",
                    "movement_style": "",
                    "style_or_period": prod,
                    "classification": "Painting",
                    "cultural_origin": "Europe",
                    "origin_place": "Germany",
                    "image_url": img_url,
                    "image_width": None,
                    "image_height": img_info.get("height") if isinstance(img_info, dict) and isinstance(img_info.get("height"), int) else None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "PDM-1.0",
                }
            )
        time.sleep(0.15)
    return rows


def fetch_japan_search_pd(size_per_query: int = 120) -> list[dict[str, Any]]:
    """Fetch public-domain Japanese art (ukiyo-e, screens, scrolls) from Japan Search."""
    queries = (
        "ukiyo-e", "hokusai", "hiroshige", "utamaro", "kuniyoshi", "woodblock",
        "painting", "landscape", "screen", "scroll", "flowers", "fuji", "edo",
    )
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    headers = {"User-Agent": USER_AGENT}
    for q in queries:
        try:
            resp = requests.get(
                "https://jpsearch.go.jp/api/item/search/jps-cross",
                params={"keyword": q, "f-contents": "thumb", "f-rights": "pdm", "size": size_per_query},
                headers=headers,
                timeout=20,
            )
            if resp.status_code != 200:
                continue
            items = resp.json().get("list") or []
        except Exception:
            continue
        for item in items:
            common = item.get("common") if isinstance(item, dict) else None
            if not isinstance(common, dict):
                continue
            if str(common.get("contentsRightsType") or "").lower() not in {"pdm", "cc0", "publicdomain"}:
                continue
            obj_id = str(common.get("id") or item.get("id") or "").strip()
            thumbs = common.get("thumbnailUrl") or []
            img_url = str(thumbs[0]).strip() if isinstance(thumbs, list) and thumbs else ""
            if not obj_id or obj_id in seen or not img_url.startswith("http"):
                continue
            seen.add(obj_id)
            title = str(common.get("title") or "Untitled").strip()
            contribs = common.get("contributor") or []
            artist = str(contribs[0]).strip() if isinstance(contribs, list) and contribs else "Unknown Artist"
            temporal = common.get("temporal") or []
            date_str = str(temporal[0]).strip() if isinstance(temporal, list) and temporal else ""
            db_name = str(common.get("database") or "Japan Search").strip()
            rows.append(
                {
                    "canonical_id": f"jpsearch_{obj_id}",
                    "museum_code": "jpsearch",
                    "source_object_id": obj_id,
                    "museum_name": f"Japan Search ({db_name})",
                    "museum_record_url": str(common.get("linkUrl") or "").strip(),
                    "title": title,
                    "artist_name": artist,
                    "creation_date": date_str,
                    "artistic_technique_json": json.dumps(["Japanese Art / Ukiyo-e"], ensure_ascii=False),
                    "subjects_json": json.dumps([q, "Japan", "East Asian Art"], ensure_ascii=False),
                    "culture": "Japanese",
                    "movement_style": "Edo / Japanese Art",
                    "style_or_period": date_str,
                    "classification": "Print / Painting",
                    "cultural_origin": "Japan",
                    "origin_place": "Japan",
                    "image_url": img_url,
                    "image_width": None,
                    "image_height": None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "PDM-1.0",
                }
            )
        time.sleep(0.15)
    return rows


def _commons_thumb_url(commons_file_uri: str, width: int = 1600) -> str | None:
    uri = str(commons_file_uri or "").strip()
    if "Special:FilePath/" in uri:
        filename = unquote(uri.split("Special:FilePath/", 1)[1])
        return f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(filename)}?width={width}"
    return None


def apply_commons_licences(rows: list[dict[str, Any]], *, session: Any = None,
                           sleep: Any = time.sleep) -> list[dict[str, Any]]:
    """Replace each Wikidata row's rights with the licence its Commons file states (src/commons_licence.py).

    The painter's death year only narrows the query; it is not a licence. Rows whose file could not be read
    (network error, refusal, API error) are dropped from this run instead of being written with an assumed
    licence. Rows whose file is not CC0 / public domain keep their real licence and a rights_state that the
    promotion line never accepts.
    """
    from src import commons_licence as cl

    session = session or requests.Session()
    titles = list(dict.fromkeys(t for t in (cl.commons_title(r.get("image_url") or "") for r in rows) if t))
    infos: dict[str, Any] = {}
    for start in range(0, len(titles), cl.BATCH):
        chunk = titles[start:start + cl.BATCH]
        if start:
            sleep(1.0)
        try:
            resp = session.get(cl.COMMONS_API, params=cl.imageinfo_params(chunk),
                               headers={"User-Agent": cl.USER_AGENT}, timeout=60)
            payload = resp.json() if resp.status_code == 200 else None
        except (requests.RequestException, ValueError):
            payload = None
        if not payload or payload.get("error"):
            break  # the rest of the files stay unread: their rows are dropped below
        infos.update(cl.parse_imageinfo(payload, chunk))
    out = []
    for row in rows:
        title = cl.commons_title(row.get("image_url") or "") or ""
        if title not in infos:
            continue
        out.append({**row, **cl.licence_rights(cl.file_licence(infos[title], museum_name=row.get("museum_name") or ""))})
    return out


def fetch_wikidata_century_paintings(limit_per_slice: int = 2200) -> list[dict[str, Any]]:
    """Fetch museum paintings worldwide by century slices via Wikidata SPARQL; licences from Commons."""
    slices = (
        (1400, 1499),
        (1500, 1599),
        (1600, 1699),
        (1700, 1799),
        (1800, 1849),
        (1850, 1899),
        (1900, 1925),
    )
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/sparql-results+json",
    }
    for y_start, y_end in slices:
        sparql = f"""
        SELECT ?item ?itemLabel ?creatorLabel ?museumLabel ?image ?inception ?movementLabel WHERE {{
          ?item wdt:P31 wd:Q3305213 ;
                wdt:P18 ?image ;
                wdt:P170 ?creator ;
                wdt:P195 ?museum ;
                wdt:P571 ?inception .
          ?creator wdt:P570 ?death .
          FILTER(YEAR(?death) <= 1950)
          FILTER(YEAR(?inception) >= {y_start} && YEAR(?inception) <= {y_end})
          OPTIONAL {{ ?item wdt:P135 ?movement . }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {limit_per_slice}
        """
        try:
            resp = requests.get(
                "https://query.wikidata.org/sparql",
                params={"query": sparql, "format": "json"},
                headers=headers,
                timeout=55,
            )
            if resp.status_code != 200:
                continue
            bindings = ((resp.json().get("results") or {}).get("bindings")) or []
        except Exception:
            continue

        for b in bindings:
            item_uri = str((b.get("item") or {}).get("value") or "")
            item_qid = item_uri.rsplit("/", 1)[-1].strip()
            if not item_qid or item_qid in seen:
                continue
            img_url = _commons_thumb_url((b.get("image") or {}).get("value", ""))
            if not img_url:
                continue
            title = str((b.get("itemLabel") or {}).get("value") or "").strip()
            artist = str((b.get("creatorLabel") or {}).get("value") or "").strip()
            museum_name = str((b.get("museumLabel") or {}).get("value") or "").strip()
            if not title or (title.startswith("Q") and title[1:].isdigit()):
                continue
            if not artist or (artist.startswith("Q") and artist[1:].isdigit()):
                continue
            if not museum_name or (museum_name.startswith("Q") and museum_name[1:].isdigit()):
                museum_name = "Public Museum Collection"
            inception = str((b.get("inception") or {}).get("value") or "")[:4]
            movement = str((b.get("movementLabel") or {}).get("value") or "").strip()
            if movement.startswith("Q") and movement[1:].isdigit():
                movement = ""
            seen.add(item_qid)
            rows.append(
                {
                    "canonical_id": f"wikidata_{item_qid}",
                    "museum_code": "wikidata",
                    "source_object_id": item_qid,
                    "museum_name": museum_name,
                    "museum_record_url": f"https://www.wikidata.org/wiki/{item_qid}",
                    "title": title,
                    "artist_name": artist,
                    "creation_date": inception,
                    "artistic_technique_json": json.dumps(["Oil painting"], ensure_ascii=False),
                    "subjects_json": json.dumps([museum_name, movement] if movement else [museum_name], ensure_ascii=False),
                    "culture": "",
                    "movement_style": movement,
                    "style_or_period": movement,
                    "classification": "Painting",
                    "cultural_origin": "",
                    "origin_place": "",
                    "image_url": img_url,
                    "image_width": None,
                    "image_height": None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "PDM-1.0",
                }
            )
        time.sleep(0.8)
    return apply_commons_licences(rows)


def fetch_louvre_masterpieces(limit: int = 1200) -> list[dict[str, Any]]:
    """Fetch strictly public-domain paintings from Musée du Louvre (Department of Paintings Q3044768)."""
    return fetch_wikidata_pd_masterpieces(
        limit_per_museum=limit,
        collections=(("Q3044768", "Musée du Louvre"),),
    )


def fetch_wikidata_pd_masterpieces(
    limit_per_museum: int = 450,
    collections: tuple[tuple[str, str], ...] = WIKIDATA_MUSEUM_COLLECTIONS,
) -> list[dict[str, Any]]:
    """Fetch paintings (artist died <= 1950) from major museums via Wikidata SPARQL; licences from Commons."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/sparql-results+json",
    }
    for qid, museum_name in collections:
        sparql = f"""
        SELECT ?item ?itemLabel ?creatorLabel ?image ?inception ?movementLabel WHERE {{
          ?item wdt:P31 wd:Q3305213 ;
                wdt:P195 wd:{qid} ;
                wdt:P18 ?image ;
                wdt:P170 ?creator .
          ?creator wdt:P570 ?death .
          FILTER(YEAR(?death) <= 1950)
          OPTIONAL {{ ?item wdt:P571 ?inception . }}
          OPTIONAL {{ ?item wdt:P135 ?movement . }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
        }}
        LIMIT {limit_per_museum}
        """
        try:
            resp = requests.get(
                "https://query.wikidata.org/sparql",
                params={"query": sparql, "format": "json"},
                headers=headers,
                timeout=45,
            )
            if resp.status_code != 200:
                continue
            bindings = ((resp.json().get("results") or {}).get("bindings")) or []
        except Exception:
            continue

        for b in bindings:
            item_uri = str((b.get("item") or {}).get("value") or "")
            item_qid = item_uri.rsplit("/", 1)[-1].strip()
            if not item_qid or item_qid in seen:
                continue
            img_url = _commons_thumb_url((b.get("image") or {}).get("value", ""))
            if not img_url:
                continue
            title = str((b.get("itemLabel") or {}).get("value") or "").strip()
            artist = str((b.get("creatorLabel") or {}).get("value") or "").strip()
            if not title or title.startswith("Q") and title[1:].isdigit():
                continue
            if not artist or (artist.startswith("Q") and artist[1:].isdigit()):
                artist = "Unknown Artist"
            inception = str((b.get("inception") or {}).get("value") or "")[:4]
            movement = str((b.get("movementLabel") or {}).get("value") or "").strip()
            if movement.startswith("Q") and movement[1:].isdigit():
                movement = ""
            seen.add(item_qid)
            rows.append(
                {
                    "canonical_id": f"wikidata_{item_qid}",
                    "museum_code": "wikidata",
                    "source_object_id": item_qid,
                    "museum_name": museum_name,
                    "museum_record_url": f"https://www.wikidata.org/wiki/{item_qid}",
                    "title": title,
                    "artist_name": artist,
                    "creation_date": inception,
                    "artistic_technique_json": json.dumps(["Painting"], ensure_ascii=False),
                    "subjects_json": json.dumps([museum_name, movement] if movement else [museum_name], ensure_ascii=False),
                    "culture": "",
                    "movement_style": movement,
                    "style_or_period": movement,
                    "classification": "Painting",
                    "cultural_origin": "",
                    "origin_place": "",
                    "image_url": img_url,
                    "image_width": None,
                    "image_height": None,
                    "rights_state": "verified_open_usable",
                    "work_copyright_status": "public_domain",
                    "image_license": "PDM-1.0",
                }
            )
        time.sleep(0.5)
    return apply_commons_licences(rows)


def load_local_pool_rows(pool_index_path: Path) -> list[dict[str, Any]]:
    """Import verified artworks from local data/pool/pool_index.json into SQLite rows."""
    if not pool_index_path.is_file():
        return []
    payload = json.loads(pool_index_path.read_text(encoding="utf-8"))
    rows: list[dict[str, Any]] = []
    for item in payload.get("artworks") or []:
        cid = str(item.get("canonical_id") or "").strip()
        src = str(item.get("source") or "").strip().lower()
        img_url = str(item.get("image_url") or "").strip()
        if not cid or not src or not img_url:
            continue
        source_obj_id = cid[len(src) + 1 :] if cid.startswith(f"{src}_") else cid
        medium = str(item.get("medium") or "Painting").strip()
        desc = str(item.get("description") or "").strip()
        rows.append(
            {
                "canonical_id": cid,
                "museum_code": src,
                "source_object_id": source_obj_id,
                "museum_name": str(item.get("institution") or src).strip(),
                "museum_record_url": str(item.get("museum_url") or "").strip(),
                "title": str(item.get("title") or "Untitled").strip(),
                "artist_name": str(item.get("artist") or "Unknown Artist").strip(),
                "creation_date": str(item.get("date") or "").strip(),
                "artistic_technique_json": json.dumps([medium], ensure_ascii=False),
                "subjects_json": json.dumps([desc] if desc else [], ensure_ascii=False),
                "culture": "",
                "movement_style": "",
                "style_or_period": str(item.get("date") or "").strip(),
                "classification": "Painting",
                "cultural_origin": "",
                "origin_place": "",
                "image_url": img_url,
                "image_width": item.get("width"),
                "image_height": item.get("height"),
                "rights_state": "verified_open_usable",
                "work_copyright_status": "public_domain",
                "image_license": "OPEN_ACCESS" if item.get("rights_status") == "CONFIRMED_OPEN_ACCESS" else "CC0-1.0",
            }
        )
    return rows


ALL_SOURCES: tuple[str, ...] = (
    "cleveland",
    "smk",
    "aic",
    "met",
    "louvre",
    "nga",
    "walters",
    "mia",
    "vam",
    "wellcome",
    "stadel",
    "jpsearch",
    "wikidata",
    "wikidata_global",
    "pool",
)


def build_library(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    sources: tuple[str, ...] = ALL_SOURCES,
    aic_pages: int = 50,
    pool_index_path: Path = DEFAULT_POOL_INDEX,
) -> dict[str, Any]:
    conn = init_db(db_path)
    counts: Counter[str] = Counter()
    errors: list[str] = []

    try:
        fetchers = [
            ("cleveland", lambda: fetch_cleveland_paintings()),
            ("smk", lambda: fetch_smk_paintings()),
            ("aic", lambda: fetch_aic_paintings(max_pages=aic_pages)),
            ("met", lambda: fetch_met_cc0_highlights()),
            ("louvre", lambda: fetch_louvre_masterpieces()),
            ("nga", lambda: fetch_nga_open_data()),
            ("walters", lambda: fetch_walters_open_data()),
            ("mia", lambda: fetch_mia_paintings()),
            ("vam", lambda: fetch_vam_paintings()),
            ("wellcome", lambda: fetch_wellcome_pictures()),
            ("stadel", lambda: fetch_stadel_paintings()),
            ("jpsearch", lambda: fetch_japan_search_pd()),
            ("wikidata", lambda: fetch_wikidata_pd_masterpieces()),
            ("wikidata_global", lambda: fetch_wikidata_century_paintings()),
            ("pool", lambda: load_local_pool_rows(pool_index_path)),
        ]
        for name, fn in fetchers:
            if name not in sources:
                continue
            try:
                batch = fn()
                with conn:
                    conn.executemany(UPSERT_SQL, batch)
                counts[name] += len(batch)
            except Exception as exc:
                errors.append(f"{name}: {exc}")

        fts_rows = normalize_and_rebuild_fts(conn)
        total_rows = conn.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0]
        by_museum = dict(
            conn.execute(
                "SELECT museum_code, COUNT(*) FROM normalized_artworks GROUP BY museum_code ORDER BY COUNT(*) DESC"
            ).fetchall()
        )
    finally:
        conn.close()

    return {
        "db_path": str(db_path),
        "total_rows": total_rows,
        "fts_indexed_rows": fts_rows,
        "by_museum": by_museum,
        "ingested_this_run": dict(counts),
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Artfolio local SQLite artwork knowledge library.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Target SQLite path.")
    parser.add_argument(
        "--sources",
        nargs="+",
        default=list(ALL_SOURCES),
        choices=list(ALL_SOURCES),
        help="Sources to ingest.",
    )
    parser.add_argument("--aic-pages", type=int, default=25, help="Number of AIC pages (100 rows/page).")
    args = parser.parse_args()
    summary = build_library(args.db, sources=tuple(args.sources), aic_pages=args.aic_pages)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
