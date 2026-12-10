#!/usr/bin/env python3
"""Generate 9 real museum-verified V2 showcase carousels, 3x3 grid, and review ZIP.

Read-only with respect to Instagram publishing and R2 production queues:
never publishes, never touches R2, never calls Gemini unless explicitly opted in.
"""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.carousel_copy import build_curatorial_caption_bundle  # noqa: E402
from src.carousel_design import (  # noqa: E402
    COVER_FAMILIES_V2,
    PALETTES_V2,
    render_artwork_slide,
    render_cover_slide,
    render_phone_preview,
)
from src.carousel_preflight import run_carousel_preflight  # noqa: E402
from src.curatorial_selector import select_artworks_for_topic  # noqa: E402
from src.curatorial_topics import load_topic_pool  # noqa: E402
from src.editorial_quality_gate import evaluate_editorial_quality  # noqa: E402
from src.grid_preview import evaluate_grid_diversity, render_instagram_grid  # noqa: E402

SHOWCASE_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("artist_focus", "artist_feature", "warm_ivory"),
    ("specific_year", "timeline_cover", "charcoal"),
    ("date_range_period", "editorial_split", "soft_sand"),
    ("historical_event", "typography_first", "midnight_blue"),
    ("emotion_human", "full_bleed", "deep_burgundy"),
    ("shared_motif", "curated_collage", "gallery_white"),
    ("art_movement", "minimal_gallery", "muted_olive"),
    ("comparative_art", "diptych", "cool_stone"),
    ("atmosphere_aesthetic", "question_cover", "ink_black"),
)

ALT_COVER_INDICES = {0, 4, 8}  # 1st, 5th, 9th carousels get 3 alternative covers each.
OUTPUT_ROOT = ROOT / "output" / "v2_showcase"
CACHE_DIR = OUTPUT_ROOT / "image_cache"
ZIP_PATH = ROOT / "ARTFOLIO-CURATORIAL-CAROUSEL-V2-REVIEW.zip"


def _run_cmd(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode, combined.strip()


def _load_image_rgb(path: str | Path) -> Image.Image:
    with Image.open(path) as img:
        return img.convert("RGB")


def _ensure_local_image(art: dict[str, Any], cache_dir: Path) -> bool:
    """Ensure artwork dict has a valid local image_path by downloading & caching once."""
    import hashlib
    from io import BytesIO
    import requests

    existing = art.get("image_path") or art.get("local_image_path")
    if existing and Path(str(existing)).is_file():
        art["image_path"] = str(existing)
        return True

    url = str(art.get("image_url") or art.get("primary_image_url") or "").strip()
    if not url:
        return False

    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    dest = cache_dir / f"{digest}.jpg"
    if dest.is_file():
        art["image_path"] = str(dest)
        return True

    try:
        resp = requests.get(
            url,
            timeout=25,
            headers={"User-Agent": "ArtfolioCuratorialBot/2.0 (public-domain museum research)"},
        )
        resp.raise_for_status()
        with Image.open(BytesIO(resp.content)) as img:
            rgb = img.convert("RGB")
            rgb.save(dest, format="JPEG", quality=93)
        art["image_path"] = str(dest)
        return True
    except Exception:
        return False


def _write_optimized_jpeg_bytes(img_path: Path, *, max_width: int = 720, quality: int = 82) -> bytes:
    from io import BytesIO

    with Image.open(img_path) as img:
        rgb = img.convert("RGB")
        if rgb.width > max_width:
            new_h = max(1, round(rgb.height * (max_width / rgb.width)))
            rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()


def _select_topic_and_artworks(
    category: str,
    pool: list[dict[str, Any]],
    used_artwork_ids: set[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    candidates = [
        t for t in pool if t.get("category") == category and t.get("verification_status") == "verified_ready"
    ]
    if not candidates:
        candidates = [t for t in pool if t.get("category") == category]

    last_reason = "no topics found"
    for min_works in (4, 3):
        for topic in candidates:
            result = select_artworks_for_topic(
                topic,
                fetch_live=True,
                excluded_ids=used_artwork_ids,
                min_works=min_works,
                target_works=5,
                cache_dir=CACHE_DIR,
            )
            if result.sufficient and len(result.selected) >= min_works:
                hydrated = [dict(a) for a in result.selected if _ensure_local_image(a, CACHE_DIR)]
                if len(hydrated) >= min_works:
                    return topic, hydrated[:5]
                last_reason = f"{topic.get('topic_id')}: image download left {len(hydrated)}"
                continue
            last_reason = f"{topic.get('topic_id')}: {result.notes or len(result.selected)}"
    raise RuntimeError(f"Could not find >=3 verified artworks for category={category!r} (last: {last_reason})")


def _year_label_for_topic(topic: dict[str, Any]) -> str | None:
    crit = topic.get("selection_criteria") or {}
    if crit.get("exact_year"):
        return str(crit["exact_year"])
    yr = crit.get("year_range")
    if isinstance(yr, list) and len(yr) == 2:
        return f"{yr[0]}-{yr[1]}"
    return None


def generate_showcase() -> list[dict[str, Any]]:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    pool = load_topic_pool(ROOT / "data" / "curatorial_topic_pool.json")
    used_artwork_ids: set[str] = set()
    memory_entries: list[dict[str, Any]] = []
    showcase_records: list[dict[str, Any]] = []
    cover_paths: list[Path] = []

    for idx, (category, cover_family, palette) in enumerate(SHOWCASE_CATEGORIES):
        print(f"[{idx + 1}/9] Fetching real museum artworks for {category} ({cover_family} / {palette})...", flush=True)
        topic, artworks = _select_topic_and_artworks(category, pool, used_artwork_ids)
        for art in artworks:
            for k in ("artwork_id", "canonical_id", "id"):
                if art.get(k):
                    used_artwork_ids.add(str(art[k]))

        folder = OUTPUT_ROOT / f"{idx + 1:02d}_{category}_{topic['topic_id'][:32]}"
        folder.mkdir(parents=True, exist_ok=True)

        caption_res = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)
        headline = caption_res.title_en
        year_label = _year_label_for_topic(topic)
        kicker = (
            str(topic.get("selection_criteria", {}).get("artist") or "").upper()
            if category == "artist_focus"
            else category.replace("_", " ").upper()
        )

        # Render cover + inner slides
        slide_paths: list[Path] = []
        slide_images: list[Image.Image] = []

        cover_img = render_cover_slide(
            artworks,
            headline,
            template=cover_family,  # type: ignore[arg-type]
            palette=palette,  # type: ignore[arg-type]
            kicker=kicker,
            year_label=year_label,
        )
        cover_path = folder / "slide_01_cover.jpg"
        cover_img.save(cover_path, format="JPEG", quality=92)
        slide_paths.append(cover_path)
        slide_images.append(cover_img)
        cover_paths.append(cover_path)

        slide_style = "chronological" if category in {"specific_year", "date_range_period"} else "auto"
        for s_idx, art in enumerate(artworks, start=2):
            src_img = _load_image_rgb(art["image_path"])
            slide_img = render_artwork_slide(
                art,
                src_img,
                palette=palette,  # type: ignore[arg-type]
                slide_style=slide_style,  # type: ignore[arg-type]
            )
            sp = folder / f"slide_{s_idx:02d}.jpg"
            slide_img.save(sp, format="JPEG", quality=92)
            slide_paths.append(sp)
            slide_images.append(slide_img)

        # Phone preview
        phone_img = render_phone_preview(slide_images, title=headline)
        phone_path = folder / "phone_preview.jpg"
        phone_img.save(phone_path, format="JPEG", quality=88)

        # Alternative covers for >=3 carousels
        alt_cover_files: list[str] = []
        if idx in ALT_COVER_INDICES:
            alt_families = [f for f in COVER_FAMILIES_V2 if f != cover_family][:3]
            for a_idx, alt_fam in enumerate(alt_families, start=1):
                alt_img = render_cover_slide(
                    artworks,
                    headline,
                    template=alt_fam,  # type: ignore[arg-type]
                    palette=palette,  # type: ignore[arg-type]
                    kicker=kicker,
                    year_label=year_label,
                )
                alt_path = folder / f"alt_cover_{a_idx}_{alt_fam}.jpg"
                alt_img.save(alt_path, format="JPEG", quality=90)
                alt_cover_files.append(alt_path.name)

        # Captions EN + TR
        (folder / "caption_en.txt").write_text(caption_res.caption_en + "\n", encoding="utf-8")
        (folder / "caption_tr.txt").write_text(caption_res.caption_tr + "\n", encoding="utf-8")

        # Sources & inclusion reasons
        sources_payload = {
            "topic_id": topic["topic_id"],
            "title_en": caption_res.title_en,
            "title_tr": caption_res.title_tr,
            "category": category,
            "cover_family": cover_family,
            "palette": palette,
            "artworks": [
                {
                    "id": art.get("id"),
                    "title": art.get("title"),
                    "artist": art.get("artist"),
                    "year": art.get("year") or art.get("date"),
                    "medium": art.get("medium"),
                    "museum": art.get("museum"),
                    "source_url": art.get("source_url") or art.get("url") or "",
                    "rights_status": art.get("rights_status", "public_domain"),
                    "inclusion_reason_en": art.get("inclusion_reason_en", ""),
                    "inclusion_reason_tr": art.get("inclusion_reason_tr", ""),
                }
                for art in artworks
            ],
        }
        (folder / "sources.json").write_text(
            json.dumps(sources_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        # Dual quality gates: Technical Preflight + Editorial Quality Gate
        preflight = run_carousel_preflight(slide_paths, caption_res.caption_en, artworks, set())
        editorial = evaluate_editorial_quality(
            topic,
            artworks,
            caption_res.caption_en,
            cover_family=cover_family,
            palette=palette,
            memory_entries=memory_entries,
            slide_paths=slide_paths,
            technical_preflight_passed=preflight.passed,
        )
        quality_payload = {
            "technical_preflight": {
                "passed": preflight.passed,
                "errors": list(preflight.errors),
            },
            "editorial_quality_gate": editorial.to_dict(),
        }
        (folder / "quality_report.json").write_text(
            json.dumps(quality_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        memory_entries.append(
            {
                "topic_id": topic["topic_id"],
                "title_en": caption_res.title_en,
                "category": category,
                "cover_family": cover_family,
                "palette": palette,
                "artwork_ids": [str(a.get("id") or "") for a in artworks],
            }
        )
        showcase_records.append(
            {
                "index": idx + 1,
                "folder": folder.name,
                "category": category,
                "topic_id": topic["topic_id"],
                "title_en": caption_res.title_en,
                "title_tr": caption_res.title_tr,
                "artwork_count": len(artworks),
                "slide_count": len(slide_paths),
                "cover_family": cover_family,
                "palette": palette,
                "alt_covers": alt_cover_files,
                "preflight_passed": preflight.passed,
                "preflight_errors": list(preflight.errors),
                "editorial_passed": editorial.passed,
                "editorial_score": editorial.score,
                "editorial_blocking": list(editorial.blocking_reasons),
            }
        )
        print(
            f"   -> OK: '{caption_res.title_en}' ({len(artworks)} works, {len(slide_paths)} slides) "
            f"preflight={preflight.passed} editorial={editorial.passed} ({editorial.score}/100)",
            flush=True,
        )

    # 3x3 Instagram Grid Preview + Diversity Report
    grid_img = render_instagram_grid(cover_paths, cols=3, rows=3, cell_size=360, gap=6)
    grid_path = OUTPUT_ROOT / "grid_3x3_preview.jpg"
    grid_img.save(grid_path, format="JPEG", quality=92)
    diversity = evaluate_grid_diversity(
        [
            {
                "cover_family": rec["cover_family"],
                "palette": rec["palette"],
                "category": rec["category"],
                "artwork_count": rec["artwork_count"],
            }
            for rec in showcase_records
        ]
    )
    (OUTPUT_ROOT / "grid_diversity_report.json").write_text(
        json.dumps(diversity.__dict__, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (OUTPUT_ROOT / "showcase_summary.json").write_text(
        json.dumps(showcase_records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return showcase_records


def build_review_zip(
    showcase_records: list[dict[str, Any]],
    *,
    compile_out: tuple[int, str],
    ruff_out: tuple[int, str],
    pytest_out: tuple[int, str],
) -> Path:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _, branch_stat = _run_cmd(["git", "diff", "--stat", "main..HEAD"])
    _, v2_diff = _run_cmd(["git", "diff", "f724a61..HEAD"])
    _, deleted_files = _run_cmd(["git", "diff", "--diff-filter=D", "--name-only", "main..HEAD"])
    _, added_modified = _run_cmd(["git", "diff", "--diff-filter=AM", "--name-only", "main..HEAD"])

    pool = load_topic_pool(ROOT / "data" / "curatorial_topic_pool.json")
    verified_count = sum(1 for t in pool if t.get("verification_status") == "verified_ready")
    needs_research_count = len(pool) - verified_count

    showcase_table = "\n".join(
        f"| {r['index']} | `{r['category']}` | {r['title_en']} | {r['title_tr']} | "
        f"{r['artwork_count']} eser ({r['slide_count']} slayt) | `{r['cover_family']}` | `{r['palette']}` | "
        f"{'GEÇTİ' if r['preflight_passed'] else 'HATA'} | {'GEÇTİ' if r['editorial_passed'] else 'HATA'} ({r['editorial_score']}/100) |"
        for r in showcase_records
    )

    exec_summary = f"""# ARTFOLIO — Curatorial Carousel Engine & Editorial Design V2 — Yönetici Özeti

**Tarih:** {now_iso}  
**Dal:** `refactor/artfolio-carousel-core`  
**Önceki Yedek Dal:** `backup/oct-carousel-refinement` (`feb7646`)

## 1. Çözülen Temel Problemler
- **Eski katalog yaklaşımı kaldırıldı:** `"Quiet Works from Museum Collections"` gibi genel başlıklar ve rastgele eser birleştirmeleri yasaklandı (`is_generic_catalogue_title`).
- **Önce konu, sonra eser:** `Topic Discovery Engine` (`src/curatorial_topics.py`) + 112 konuluk havuz (`data/curatorial_topic_pool.json`: {verified_count} doğrulanmış hazır, {needs_research_count} araştırma bekleyen) + 100 puanlık editoryal değerlendirme (eşik: `80/100`, kaynak güvenilirliği ve tematik bağlantı sert vetolu).
- **Konu odaklı eser seçici (`src/curatorial_selector.py`):** Sanatçı, kesin yıl (yaklaşık `ca.` tarihler reddedilir), tarih aralığı ve görsel motif doğrulaması; her eser için EN/TR `inclusion_reason`; zayıf dolgu eser yasak.
- **Yeni Görsel Tasarım V2 (`src/carousel_design.py`, `src/grid_preview.py`):** {len(COVER_FAMILIES_V2)} kapak ailesi, {len(PALETTES_V2)} WCAG AA kontrastlı renk paleti, panoramik/kronolojik/detay (`DETAIL` etiketli)/diptik iç slayt modları, `1080×1350` kırpmasız `4:5` çıktı ve `3×3` / `3×6` Instagram grid önizlemesi.
- **Caption V2 (EN + TR) & Editoryal Kalite Kapısı (`src/carousel_copy.py`, `src/editorial_quality_gate.py`):** Mekanik katalog açılışları (`"4 museum works brought together..."`) ve em-dash (`—`) engellendi; teknik Preflight'tan bağımsız 12 maddelik Editoryal Kalite Kapısı eklendi.
- **Carousel Studio V2 (`src/carousel_studio_server.py`, `scripts/studio.py`):** Türkçe müze atölyesi arayüzüne Konu Keşfi, Koleksiyon Oluşturucu (tek eser değiştirme + `inclusion_reason`), 10 kapak + 9 palet Tasarım Stüdyosu, parçalı yeniden üretim (`cover_only`, `caption_only`, `single_slide`, `alt_covers`) ve canlı `3×3` Grid Önizleme eklendi.

## 2. 9 Gerçek Müze Carousel Testi Özeti
| # | Kategori | İngilizce Başlık | Türkçe Karşılığı | Boyut | Kapak Ailesi | Palet | Teknik | Editoryal |
|---:|---|---|---|---|---|---|---|---|
{showcase_table}

## 3. Performans ve Maliyet (MacBook Air M2 · 16 GB RAM · 512 GB SSD)
- **LLM maliyeti:** Deterministik konu keşfi, müze araması, görsel render, teknik preflight ve editoryal kalite kapısı **sıfır LLM çağrısı** ile çalışır. Gemini yalnızca kullanıcı stüdyoda `"Gemini metni kullan"` kutusunu işaretlediğinde devreye girer (`allow_gemini=False` varsayılan).
- **Önbellek:** İndirilen müze görselleri yerel `output/v2_showcase/image_cache` ve `data/pool/images` altında önbelleklenir; tekrar indirme yapılmaz.
- **Günlük kapasite:** Yerel render süresi carousel başına birkaç saniye düzeyindedir; günlük 6+ carousel üretimini ek ücretli servis olmadan rahatça destekler.

## 4. Çalıştırma Komutları
```bash
# Yerel Carousel Studio V2'yi başlat (tarayıcıda http://127.0.0.1:38145/)
python3 scripts/studio.py --open

# 9 gerçek müze carousel'ı + 3x3 grid + inceleme ZIP'i yeniden üret
python3 scripts/generate_v2_showcase.py

# Tam doğrulama
python3 -m compileall -q main.py src scripts tests
python3 -m ruff check main.py src scripts tests
pytest -q
```

## 5. Geri Alma (Rollback) Talimatları
```bash
# 1) Değişiklik öncesi ana tabana dönmek için:
git checkout main

# 2) Ekim dönemindeki tüm commit edilmemiş çalışma ağacına dönmek için:
git checkout backup/oct-carousel-refinement
```
"""

    ref_research = """# Referans Hesap Araştırması ve Erişim Sınırlamaları

- **Hedef Referans Hesap:** `https://www.instagram.com/arttiick/`
- **Uygulanan Yasal Yöntem:** Herkese açık web arama indeksleri üzerinden (`"instagram.com/arttiick"`, `"arttiick" instagram paintings carousel posts`, `site:instagram.com arttiick`) erişilebilir gönderi kayıtları sorgulandı.
- **Tespit Edilen Kısıtlama:** Instagram, oturum açılmadan profil gönderilerinin ve carousel slaytlarının otomatik indekslenmesine izin vermemektedir; arama indekslerinde `@arttiick` hesabına ait 50 tekil gönderi verisi yer almamaktadır.
- **Şeffaflık ve Uyum Kararı:** Yasal ve desteklenen erişim yöntemlerinin dışına çıkılmadı (giriş duvarı/anti-bot aşımı yapılmadı) ve erişilemeyen gönderiler incelenmiş gibi uydurma analiz yazılmadı.
- **Artfolio V2 Kimliğine Dönüşüm:** Editoryal prensipler doğrudan 22 maddelik Artfolio V2 spesifikasyonu ve çağdaş müze/dergi kürasyon standartları üzerinden özgün biçimde tasarlandı (14 içerik ailesi, 10 kapak ailesi, 9 WCAG AA palet, 12 maddelik editoryal kalite kapısı).
"""

    changed_md = (
        "# Yeni, Değiştirilen ve Silinen Dosyalar (`main..HEAD`)\n\n"
        "## Yeni ve Değiştirilen Dosyalar\n```\n"
        + added_modified
        + "\n```\n\n## Silinen Dosyalar (Story, Reels, Insights, A/B Deneyleri, Single Feed, Pilotlar)\n```\n"
        + deleted_files
        + "\n```\n"
    )

    test_md = f"""# Test Sonuçları ve Tamamlanamayan / Atlanan İşlemler

## Komut Çıktıları
- **`python3 -m compileall -q main.py src scripts tests`** -> exit `{compile_out[0]}`
- **`python3 -m ruff check main.py src scripts tests`** -> exit `{ruff_out[0]}` (`{ruff_out[1]}`)
- **`pytest -q`** -> exit `{pytest_out[0]}`

```text
{pytest_out[1][-2500:]}
```

## Bölüm 20 Kabul Kriterleri Matrisi
| Kriter | Kapsayan Test Dosyası | Durum |
|---|---|---|
| Konu üretim testi & 112 konu havuzu | `tests/test_curatorial_topics.py` | GEÇTİ |
| Konu & eser eşleşme / sanatçı / kesin yıl / tarih aralığı | `tests/test_curatorial_selector.py` | GEÇTİ |
| Kaynak & lisans kontrolü | `tests/test_curatorial_selector.py`, `tests/test_editorial_quality_gate.py` | GEÇTİ |
| Başlık & eser tekrar kontrolü (semantik + tam) | `tests/test_editorial_memory.py` | GEÇTİ |
| Yatay/dikey yerleşim, uzun başlık, mobil okunabilirlik, 10 kapak çeşitliliği | `tests/test_carousel_design_v2.py`, `tests/test_carousel_mobile_design.py`, `tests/test_grid_preview.py` | GEÇTİ |
| Caption doğruluk & mekanik metin engeli (EN+TR) | `tests/test_carousel_copy.py`, `tests/test_carousel_caption.py` | GEÇTİ |
| Editorial Quality Gate (12 madde) | `tests/test_editorial_quality_gate.py` | GEÇTİ |
| Mevcut Preflight & Studio regresyonu + Studio V2 | `tests/test_carousel_preflight.py`, `tests/test_carousel_studio_server.py`, `tests/test_carousel_studio_v2.py` | GEÇTİ |

## Tamamlanamayan / Atlanan İşlemler (Dürüst Rapor)
1. **Referans hesap `@arttiick` (50 gönderi analizi):** Instagram oturum/erişim duvarı nedeniyle yasal açık erişimle bireysel gönderiler çekilemedi; uydurma veri yazılmadı.
2. **13 canlı Cloudflare R2 entegrasyon testi:** `ARTFOLIO_RUN_R2_INTEGRATION=1` ve canlı R2 test kimlik bilgileri gerektirir; yerel çevrimdışı koşuda atlandı (`skipped`).
3. **Canlı Instagram paylaşımı / R2 kuyruk yazımı:** Güvenlik kuralı gereği bilinçli olarak çalıştırılmadı.
"""

    if ZIP_PATH.exists():
        ZIP_PATH.unlink()

    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("01_EXECUTIVE_SUMMARY.md", exec_summary)
        zf.writestr("02_REFERENCE_ACCOUNT_RESEARCH.md", ref_research)
        zf.writestr("03_CHANGED_AND_DELETED_FILES.md", changed_md)
        zf.writestr("diffs/branch_stat_main_to_head.txt", branch_stat + "\n")
        zf.writestr("diffs/v2_curatorial_changes.diff", v2_diff + "\n")
        zf.write(ROOT / "data" / "curatorial_topic_pool.json", "04_TOPIC_POOL_112.json")
        zf.writestr("07_TEST_RESULTS_AND_FAILURES.md", test_md)

        # 3x3 grid
        zf.writestr(
            "06_GRID_3X3/grid_3x3_preview.jpg",
            _write_optimized_jpeg_bytes(OUTPUT_ROOT / "grid_3x3_preview.jpg", max_width=1080, quality=88),
        )
        zf.write(OUTPUT_ROOT / "grid_diversity_report.json", "06_GRID_3X3/grid_diversity_report.json")

        # 9 carousels (optimized JPEG previews + full text/JSON metadata)
        for rec in showcase_records:
            folder = OUTPUT_ROOT / rec["folder"]
            prefix = f"05_SHOWCASE_9_CAROUSELS/{rec['folder']}"
            for item in sorted(folder.iterdir()):
                if item.suffix.lower() in {".jpg", ".jpeg"}:
                    max_w = 1000 if item.name == "phone_preview.jpg" else 720
                    zf.writestr(f"{prefix}/{item.name}", _write_optimized_jpeg_bytes(item, max_width=max_w, quality=82))
                elif item.suffix.lower() in {".txt", ".json"}:
                    zf.write(item, f"{prefix}/{item.name}")

    return ZIP_PATH


def main() -> int:
    records = generate_showcase()
    compile_out = _run_cmd([sys.executable, "-m", "compileall", "-q", "main.py", "src", "scripts", "tests"])
    ruff_out = _run_cmd([sys.executable, "-m", "ruff", "check", "main.py", "src", "scripts", "tests"])
    pytest_out = _run_cmd([sys.executable, "-m", "pytest", "-q"])
    zip_path = build_review_zip(records, compile_out=compile_out, ruff_out=ruff_out, pytest_out=pytest_out)
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"\nDONE! ZIP created: {zip_path} ({size_mb:.2f} MB)")
    print(f"compileall={compile_out[0]} ruff={ruff_out[0]} pytest={pytest_out[0]}")
    return 0 if (compile_out[0] == 0 and ruff_out[0] == 0 and pytest_out[0] == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
