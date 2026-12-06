#!/usr/bin/env python3
"""Extract dominant color hex, luminance, saturation, and curatorial color mood
for Artfolio's publish_ready artworks into SQLite.

Uses lightweight IIIF thumbnail derivatives when available so thousands of
artworks can be analyzed quickly without downloading full-resolution files.
"""

from __future__ import annotations

import argparse
import colorsys
import io
import json
import sqlite3
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from PIL import Image
from requests.adapters import HTTPAdapter

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_artwork_library import DEFAULT_DB_PATH  # noqa: E402
from src.aic_image_policy import aic_request_headers  # noqa: E402

USER_AGENT = "InstagramArtBot/1.0 (+https://github.com/ufkalkn023-coder/instagram-art-bot)"
_thread_local = threading.local()


def _get_session() -> requests.Session:
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update({"User-Agent": USER_AGENT})
        _thread_local.session = sess
    return sess


def ensure_color_columns(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(normalized_artworks)")}
    if "dominant_hex" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN dominant_hex TEXT")
    if "color_mood" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN color_mood TEXT")
    if "luminance" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN luminance REAL")
    if "saturation" not in cols:
        conn.execute("ALTER TABLE normalized_artworks ADD COLUMN saturation REAL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_artworks_color_mood ON normalized_artworks (color_mood)")


def _thumbnail_url(url: str) -> str:
    """Downsize IIIF URLs to fast ~200px derivatives for color analysis."""
    u = str(url or "").strip()
    for token in ("/full/!2048,2048/", "/full/!1600,1600/", "/full/1686,/", "/full/843,/", "/full/2560,/"):
        if token in u:
            return u.replace(token, "/full/!200,200/")
    if "commons.wikimedia.org/wiki/Special:FilePath/" in u and "width=1600" in u:
        return u.replace("width=1600", "width=240")
    return u


def classify_color_mood(r: int, g: int, b: int, *, mean_lum: float, mean_sat: float) -> str:
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    hue_deg = h * 360.0
    if mean_sat < 0.14 and s < 0.18:
        return "monochrome"
    if mean_lum < 0.27:
        if 185 <= hue_deg <= 260 and s >= 0.22:
            return "midnight_blue"
        return "chiaroscuro_dark"
    if mean_lum > 0.72 and mean_sat < 0.36:
        return "soft_pastel"
    if 185 <= hue_deg <= 265:
        return "midnight_blue"
    if 75 <= hue_deg < 185:
        return "emerald_nature"
    if (hue_deg >= 335 or hue_deg < 16) and s >= 0.30:
        return "crimson_dramatic"
    if 16 <= hue_deg < 62 and s >= 0.34 and mean_lum >= 0.42:
        return "warm_gold"
    return "earth_sepia"


def analyze_image_bytes(raw: bytes) -> tuple[str, str, float, float] | None:
    try:
        with Image.open(io.BytesIO(raw)) as im:
            rgb = im.convert("RGB")
            # Crop 10% border to avoid wooden frames / calibration strips
            w, h = rgb.size
            if w >= 40 and h >= 40:
                rgb = rgb.crop((int(w * 0.10), int(h * 0.10), int(w * 0.90), int(h * 0.90)))
            small = rgb.resize((48, 48), Image.Resampling.BILINEAR)
            pixels = list(small.getdata())
    except Exception:
        return None

    if not pixels:
        return None

    total_lum = 0.0
    total_sat = 0.0
    # Quantize to 32-step buckets weighted slightly toward colorful pixels
    buckets: Counter[tuple[int, int, int]] = Counter()
    for r, g, b in pixels:
        lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
        _, s, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        total_lum += lum
        total_sat += s
        key = ((r // 24) * 24 + 12, (g // 24) * 24 + 12, (b // 24) * 24 + 12)
        buckets[key] += 2 if s > 0.25 else 1

    n = len(pixels)
    mean_lum = round(total_lum / n, 3)
    mean_sat = round(total_sat / n, 3)
    dom_r, dom_g, dom_b = buckets.most_common(1)[0][0]
    dom_r = min(255, dom_r)
    dom_g = min(255, dom_g)
    dom_b = min(255, dom_b)
    dom_hex = f"#{dom_r:02x}{dom_g:02x}{dom_b:02x}"
    mood = classify_color_mood(dom_r, dom_g, dom_b, mean_lum=mean_lum, mean_sat=mean_sat)
    return dom_hex, mood, mean_lum, mean_sat


def _fetch_and_analyze(cid: str, url: str) -> tuple[str, tuple[str, str, float, float] | None]:
    thumb = _thumbnail_url(url)
    headers = aic_request_headers(thumb, {"User-Agent": USER_AGENT})
    sess = _get_session()
    try:
        r = sess.get(thumb, headers=headers, timeout=10)
        if r.status_code != 200 or len(r.content) < 500:
            return cid, None
        return cid, analyze_image_bytes(r.content)
    except Exception:
        return cid, None


def extract_colors(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    limit: int = 2000,
    workers: int = 24,
    only_publish_ready: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    conn = sqlite3.connect(str(db_path))
    ensure_color_columns(conn)

    tier_clause = "archive_tier = 'publish_ready'" if only_publish_ready else "archive_tier NOT IN ('broken_image', 'low_quality_excluded', 'duplicate_shadow')"
    rows = conn.execute(
        f"""
        SELECT canonical_id, image_url
        FROM normalized_artworks
        WHERE {tier_clause}
          AND (color_mood IS NULL OR color_mood = '')
          AND museum_code != 'aic'
        ORDER BY curator_score DESC, canonical_id
        LIMIT ?
        """,
        (limit,),
    ).fetchall()

    updates: list[tuple[str, str, float, float, str]] = []
    mood_counts: Counter[str] = Counter()
    failed = 0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_fetch_and_analyze, cid, url) for cid, url in rows]
        for fut in as_completed(futs):
            cid, result = fut.result()
            if result is None:
                failed += 1
                continue
            dom_hex, mood, lum, sat = result
            updates.append((dom_hex, mood, lum, sat, cid))
            mood_counts[mood] += 1

    with conn:
        if updates:
            conn.executemany(
                "UPDATE normalized_artworks SET dominant_hex = ?, color_mood = ?, luminance = ?, saturation = ? "
                "WHERE canonical_id = ?",
                updates,
            )

    total_colored = int(
        conn.execute("SELECT COUNT(*) FROM normalized_artworks WHERE color_mood IS NOT NULL AND color_mood != ''").fetchone()[0]
    )
    all_moods = dict(
        conn.execute(
            "SELECT color_mood, COUNT(*) FROM normalized_artworks "
            "WHERE color_mood IS NOT NULL AND color_mood != '' GROUP BY color_mood ORDER BY COUNT(*) DESC"
        ).fetchall()
    )
    conn.close()

    return {
        "elapsed_seconds": round(time.perf_counter() - t0, 1),
        "attempted": len(rows),
        "extracted_this_run": len(updates),
        "failed": failed,
        "total_colored_in_db": total_colored,
        "mood_distribution": all_moods,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract dominant color and atmosphere mood for Artfolio archive.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--limit", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=24)
    args = parser.parse_args()
    summary = extract_colors(args.db, limit=args.limit, workers=args.workers)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
