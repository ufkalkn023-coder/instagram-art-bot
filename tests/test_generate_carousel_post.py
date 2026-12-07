"""Focused tests for scripts/generate_carousel_post.py with --library-inventory and --offline."""

from __future__ import annotations

import csv
import io
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "generate_carousel_post.py"

INVENTORY_COLUMNS = [
    "canonical_id",
    "museum_code",
    "museum_name",
    "source_object_id",
    "accession_number",
    "title",
    "artist_name",
    "creation_date",
    "primary_type",
    "secondary_type",
    "artistic_technique_json",
    "cultural_origin",
    "collection",
    "work_copyright_status",
    "image_license",
    "image_url",
    "rights_state",
    "rights_source",
]


def _sample_rows(count: int = 6) -> list[dict[str, str]]:
    museums = [
        ("aic", "Art Institute of Chicago"),
        ("cma", "Cleveland Museum of Art"),
        ("nga", "National Gallery of Art"),
    ]
    titles = [
        "Water Lilies in Morning Light",
        "Boats on the Seine at Argenteuil",
        "Cliff Walk at Pourville",
        "Bridge over a Pond of Water Lilies",
        "Fog on the River at Vetheuil",
        "Reflections in Quiet Water",
    ]
    rows: list[dict[str, str]] = []
    for idx in range(count):
        museum_code, museum_name = museums[idx % len(museums)]
        obj_id = str(1001 + idx)
        rows.append(
            {
                "canonical_id": f"{museum_code}_{obj_id}",
                "museum_code": museum_code,
                "museum_name": museum_name,
                "source_object_id": obj_id,
                "accession_number": f"192{idx}.10{idx}",
                "title": titles[idx % len(titles)],
                "artist_name": "Claude Monet",
                "creation_date": str(1880 + idx),
                "primary_type": "painting",
                "secondary_type": "landscape",
                "artistic_technique_json": json.dumps(["oil on canvas"]),
                "cultural_origin": "France",
                "collection": "European Painting",
                "work_copyright_status": "public_domain",
                "image_license": "CC0-1.0",
                "image_url": f"https://example.org/images/{museum_code}_{obj_id}.jpg",
                "rights_state": "verified_open_usable",
                "rights_source": "museum_open_access",
            }
        )
    return rows


def _write_inventory_zip(dest: Path, rows: list[dict[str, str]]) -> Path:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=INVENTORY_COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    with ZipFile(dest, "w") as archive:
        archive.writestr("COLLECTION-INVENTORY.csv", buf.getvalue())
    return dest


def _write_topic_pool(dest: Path) -> Path:
    topic = {
        "topic_id": "artist_monet_water_light",
        "title_en": "How Claude Monet Painted Moving Water and Light",
        "title_tr": "Claude Monet Hareketli Su ve Isigi Nasil Resmetti",
        "category": "visual_discovery",
        "format_type": "A",
        "description_en": "Claude Monet studies of water, reflections, and changing daylight.",
        "description_tr": "Claude Monet'nin su, yansima ve degisen gun isigi etutleri.",
        "selection_criteria": {
            "artist": "Claude Monet",
            "search_queries": ["Claude Monet", "Monet water", "Monet light"],
            "min_works": 5,
            "target_works": 5,
        },
        "potential_sources": ["aic", "cleveland", "nga"],
        "cover_family": "editorial_split",
        "palette": "warm_ivory",
        "estimated_slides": 6,
    }
    dest.write_text(json.dumps({"topics": [topic]}, indent=2), encoding="utf-8")
    return dest


def _write_local_brief(dest: Path, artwork_ids: list[str]) -> Path:
    brief = {
        "headline": "Monet and Moving Water",
        "hook_en": "Look closely at the broken horizontal strokes where sky and river merge.",
        "body_en": (
            "Across these dated canvases from the 1880s, Claude Monet builds reflections "
            "from layered dabs of cool blue, pale ochre, and green rather than smooth gradients."
        ),
        "caption_tr": (
            "Gokyuzu ile nehrin birlestigi kirik yatay firca darbelerine yakindan bakin. "
            "Claude Monet 1880'lerdeki bu tarihli tuvallerde yansimalari katmanli renk lekeleriyle kurar."
        ),
        "hashtags": ["#artfolio", "#claudemonet", "#arthistory"],
        "artwork_ids": artwork_ids,
    }
    dest.write_text(json.dumps(brief, indent=2), encoding="utf-8")
    return dest


def _write_synthetic_jpeg(dest: Path, seed: int) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (1200, 1500), (42 + seed * 18, 76 + seed * 12, 118 + seed * 10))
    draw = ImageDraw.Draw(im)
    for band in range(8):
        y0 = 120 + band * 160
        color = (
            (90 + seed * 23 + band * 17) % 240,
            (110 + seed * 19 + band * 13) % 240,
            (130 + seed * 11 + band * 21) % 240,
        )
        draw.rectangle((80 + band * 20, y0, 1120 - band * 20, y0 + 110), fill=color)
    im.save(dest, format="JPEG", quality=90)


def _run_cli(
    *,
    topic_pool: Path,
    inventory: Path,
    brief: Path,
    cache_dir: Path,
    studio_dir: Path,
    output_dir: Path,
    history_file: Path,
    min_works: int = 5,
    target_works: int = 5,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        str(SCRIPT),
        "--offline",
        "--topic-pool",
        str(topic_pool),
        "--topic-id",
        "artist_monet_water_light",
        "--library-inventory",
        str(inventory),
        "--editorial-brief",
        str(brief),
        "--cache-dir",
        str(cache_dir),
        "--studio-dir",
        str(studio_dir),
        "--output-dir",
        str(output_dir),
        "--history-file",
        str(history_file),
        "--min-works",
        str(min_works),
        "--target-works",
        str(target_works),
        "--no-history",
    ]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)


def test_offline_library_inventory_reports_missing_local_images_distinctly(tmp_path: Path) -> None:
    rows = _sample_rows(6)
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", rows)
    topic_pool = _write_topic_pool(tmp_path / "topics.json")
    brief = _write_local_brief(tmp_path / "brief.json", [r["canonical_id"] for r in rows])
    cache_dir = tmp_path / "empty_cache"
    studio_dir = tmp_path / "studio"
    output_dir = tmp_path / "out"
    history_file = tmp_path / "history.json"

    proc_zero = _run_cli(
        topic_pool=topic_pool,
        inventory=inventory,
        brief=brief,
        cache_dir=cache_dir,
        studio_dir=studio_dir,
        output_dir=output_dir,
        history_file=history_file,
    )
    assert proc_zero.returncode == 1
    assert "Insufficient eligible, dated and sourced artworks with usable images" not in proc_zero.stderr
    assert "artist_monet_water_light" in proc_zero.stderr
    assert "matched 6 eligible artworks" in proc_zero.stderr
    assert "only 0 of 6 required usable local images" in proc_zero.stderr
    assert list((studio_dir / "packages").iterdir()) == []

    # Partial cache: 2 of 6 images exist locally -> still distinguishes local image shortfall with exact counts.
    for idx in range(2):
        _write_synthetic_jpeg(cache_dir / f"{rows[idx]['canonical_id']}.jpg", idx)

    proc_partial = _run_cli(
        topic_pool=topic_pool,
        inventory=inventory,
        brief=brief,
        cache_dir=cache_dir,
        studio_dir=studio_dir,
        output_dir=output_dir,
        history_file=history_file,
    )
    assert proc_partial.returncode == 1
    assert "Insufficient eligible, dated and sourced artworks with usable images" not in proc_partial.stderr
    assert "artist_monet_water_light" in proc_partial.stderr
    assert "matched 6 eligible artworks" in proc_partial.stderr
    assert "only 2 of 6 required usable local images" in proc_partial.stderr


def test_offline_library_inventory_keeps_generic_error_when_metadata_matches_insufficient(tmp_path: Path) -> None:
    rows = _sample_rows(2)
    inventory = _write_inventory_zip(tmp_path / "small_inventory.zip", rows)
    topic_pool = _write_topic_pool(tmp_path / "topics.json")
    brief = _write_local_brief(tmp_path / "brief.json", [r["canonical_id"] for r in rows])

    proc = _run_cli(
        topic_pool=topic_pool,
        inventory=inventory,
        brief=brief,
        cache_dir=tmp_path / "empty_cache",
        studio_dir=tmp_path / "studio",
        output_dir=tmp_path / "out",
        history_file=tmp_path / "history.json",
    )
    assert proc.returncode == 1
    assert "Insufficient eligible, dated and sourced artworks with usable images" in proc.stderr


def test_offline_library_inventory_succeeds_with_local_images_and_reports_csv_origin(tmp_path: Path) -> None:
    rows = _sample_rows(6)
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", rows)
    topic_pool = _write_topic_pool(tmp_path / "topics.json")
    brief = _write_local_brief(tmp_path / "brief.json", [r["canonical_id"] for r in rows])
    cache_dir = tmp_path / "cache"
    for idx, row in enumerate(rows):
        _write_synthetic_jpeg(cache_dir / f"{row['canonical_id']}.jpg", idx)

    studio_dir = tmp_path / "studio"
    output_dir = tmp_path / "out"
    history_file = tmp_path / "history.json"

    proc = _run_cli(
        topic_pool=topic_pool,
        inventory=inventory,
        brief=brief,
        cache_dir=cache_dir,
        studio_dir=studio_dir,
        output_dir=output_dir,
        history_file=history_file,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    meta = json.loads(proc.stdout)
    assert meta["status"] == "draft_ready"
    assert meta["published"] is False
    assert meta["topic_id"] == "artist_monet_water_light"
    assert meta["artwork_count"] == 5
    assert meta["caption_origin"] == "reviewed_brief"
    assert meta["library_origin"] == "inventory_csv"
    assert meta["inventory_artworks_used"] == 6
    assert meta["sqlite_artworks_used"] == 0

    post_dir = Path(meta["output_dir"])
    assert post_dir.is_dir()
    assert str(studio_dir.resolve()) in str(post_dir.resolve())

    run_meta = json.loads((post_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert run_meta["library_origin"] == "inventory_csv"
    assert run_meta["inventory_artworks_used"] == 6
    assert run_meta["sqlite_artworks_used"] == 0

    sources = json.loads((post_dir / "sources.json").read_text(encoding="utf-8"))
    assert sources["cover"]["library_origin"] == "inventory_csv"
    assert len(sources["artworks"]) == 5
    assert all(item["library_origin"] == "inventory_csv" for item in sources["artworks"])

    manifest = json.loads((post_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["cover_artwork"]["library_origin"] == "inventory_csv"
    assert len(manifest["artworks"]) == 5
    assert all(item["library_origin"] == "inventory_csv" for item in manifest["artworks"])
    assert (post_dir / "preview_all_slides.jpg").is_file()
    assert (post_dir / "caption_en.txt").is_file()
    assert (post_dir / "caption_tr.txt").is_file()


def _brief_artworks(cache_dir: Path, *, mixed_first_origin: str | None = None) -> list[dict]:
    artworks: list[dict] = []
    for idx in range(6):
        cid = f"met_{9001 + idx}"
        img_path = cache_dir / f"{cid}.jpg"
        _write_synthetic_jpeg(img_path, idx + 10)
        item: dict = {
            "canonical_id": cid,
            "source": "met",
            "source_id": str(9001 + idx),
            "title": f"Monet River Study {idx + 1}",
            "artist": "Claude Monet",
            "artist_name": "Claude Monet",
            "year": str(1881 + idx),
            "creation_date": str(1881 + idx),
            "medium": "Oil on canvas",
            "museum": "The Metropolitan Museum of Art",
            "museum_name": "The Metropolitan Museum of Art",
            "source_url": f"https://www.metmuseum.org/art/collection/search/{9001 + idx}",
            "image_url": f"https://example.org/met_{9001 + idx}.jpg",
            "local_path": str(img_path),
            "image_path": str(img_path),
            "is_public_domain": True,
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
            "license": "CC0-1.0",
        }
        if idx == 0 and mixed_first_origin is not None:
            item["library_origin"] = mixed_first_origin
        artworks.append(item)
    return artworks


def test_brief_provided_artworks_are_not_reported_as_inventory_csv_even_with_flag(tmp_path: Path) -> None:
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", _sample_rows(6))
    topic_pool = _write_topic_pool(tmp_path / "topics.json")
    cache_dir = tmp_path / "cache"
    brief_works = _brief_artworks(cache_dir)

    brief_path = tmp_path / "brief_with_artworks.json"
    brief_payload = json.loads(_write_local_brief(tmp_path / "base_brief.json", [a["canonical_id"] for a in brief_works]).read_text(encoding="utf-8"))
    brief_payload["artworks"] = brief_works
    brief_path.write_text(json.dumps(brief_payload, indent=2), encoding="utf-8")

    proc = _run_cli(
        topic_pool=topic_pool,
        inventory=inventory,
        brief=brief_path,
        cache_dir=cache_dir,
        studio_dir=tmp_path / "studio",
        output_dir=tmp_path / "out",
        history_file=tmp_path / "history.json",
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    meta = json.loads(proc.stdout)
    assert meta["library_origin"] == "reviewed_brief"
    assert meta["inventory_artworks_used"] == 0
    assert meta["sqlite_artworks_used"] == 0

    post_dir = Path(meta["output_dir"])
    sources = json.loads((post_dir / "sources.json").read_text(encoding="utf-8"))
    assert sources["cover"]["library_origin"] is None
    assert all(item["library_origin"] is None for item in sources["artworks"])


def test_mixed_and_missing_provenance_reporting(tmp_path: Path) -> None:
    from scripts.generate_carousel_post import _summarize_library_origin

    assert _summarize_library_origin([{"library_origin": "inventory_csv"}, {"library_origin": "inventory_csv"}]) == "inventory_csv"
    assert _summarize_library_origin([{"library_origin": "sqlite"}, {"library_origin": "sqlite"}]) == "sqlite"
    assert _summarize_library_origin([{}, {}], from_brief_artworks=False) == "unknown"
    assert _summarize_library_origin([{}, {}], from_brief_artworks=True) == "reviewed_brief"
    assert _summarize_library_origin([{"library_origin": "sqlite"}, {}], from_brief_artworks=False) == "mixed"
    assert _summarize_library_origin([{"library_origin": "inventory_csv"}, {"library_origin": "sqlite"}]) == "mixed"

    # End-to-end mixed provenance: 1 inventory_csv artwork + 5 untagged brief artworks -> library_origin == "mixed"
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", _sample_rows(6))
    topic_pool = _write_topic_pool(tmp_path / "topics.json")
    cache_dir = tmp_path / "cache"
    mixed_works = _brief_artworks(cache_dir, mixed_first_origin="inventory_csv")

    brief_path = tmp_path / "mixed_brief.json"
    brief_payload = json.loads(_write_local_brief(tmp_path / "base_brief.json", [a["canonical_id"] for a in mixed_works]).read_text(encoding="utf-8"))
    brief_payload["artworks"] = mixed_works
    brief_path.write_text(json.dumps(brief_payload, indent=2), encoding="utf-8")

    proc = _run_cli(
        topic_pool=topic_pool,
        inventory=inventory,
        brief=brief_path,
        cache_dir=cache_dir,
        studio_dir=tmp_path / "studio",
        output_dir=tmp_path / "out",
        history_file=tmp_path / "history.json",
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    meta = json.loads(proc.stdout)
    assert meta["library_origin"] == "mixed"
    assert meta["inventory_artworks_used"] == 1
    assert meta["sqlite_artworks_used"] == 0



def test_online_generation_uses_cached_candidates_before_downloading(tmp_path, monkeypatch, capsys):
    from scripts import generate_carousel_post
    from src import curatorial_selector

    rows = _sample_rows(12)
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", rows)
    topics = _write_topic_pool(tmp_path / "topics.json")
    cache = tmp_path / "cache"
    for index, row in enumerate(rows[6:]):
        _write_synthetic_jpeg(cache / f"{row['canonical_id']}.jpg", index)

    def reject_download(*args, **kwargs):
        raise AssertionError("Cached artwork selection should avoid museum requests")

    def capture_caption_selection(topic, works, **kwargs):
        assert len(works) == 5
        assert {work["canonical_id"] for work in works} <= {
            row["canonical_id"] for row in rows[6:]
        }
        raise ValueError("Caption stage reached with cached works")

    monkeypatch.setattr(curatorial_selector, "_download_verified_image", reject_download)
    monkeypatch.setattr(generate_carousel_post, "build_curatorial_caption_bundle", capture_caption_selection)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT),
        "--topic-pool", str(topics),
        "--library-inventory", str(inventory),
        "--cache-dir", str(cache),
        "--output-dir", str(tmp_path / "out"),
        "--use-existing-gemini",
        "--no-history",
    ])

    assert generate_carousel_post.main() == 1
    assert "Caption stage reached with cached works" in capsys.readouterr().err


def _synthetic_jpeg_bytes(seed: int) -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", (1200, 1500), (42 + seed * 14, 76 + seed * 10, 118 + seed * 8))
    draw = ImageDraw.Draw(im)
    for band in range(6):
        y0 = 140 + band * 180
        color = ((80 + seed * 19 + band * 21) % 240, (105 + seed * 13 + band * 17) % 240, (125 + seed * 11 + band * 15) % 240)
        draw.rectangle((80 + band * 20, y0, 1120 - band * 20, y0 + 110), fill=color)
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_automatic_mode_recovers_from_controlled_403_with_consistent_caption_sources_and_studio_manifest(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from types import SimpleNamespace
    from scripts import generate_carousel_post
    from src import museum_pool
    from src.carousel_copy import CarouselCopyBundle, CuratorialCaptionResult
    from src.carousel_studio_server import CarouselStudioService, render_studio_html
    from tests._helpers import confirm_manual_copy

    # 10 distinct rows so titles and IDs are unique across primaries + fallbacks + extra
    rows = _sample_rows(10)
    for idx, row in enumerate(rows):
        row["title"] = f"Monet Water Light Study {idx + 1:02d}"
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", rows)
    topics = _write_topic_pool(tmp_path / "topics.json")
    cache_dir = tmp_path / "cache"
    studio_dir = tmp_path / "studio"
    out_dir = tmp_path / "out"

    # Simulate the Venice-pilot failure: 2 AIC images return HTTP 403
    aic_rows = [r for r in rows[:6] if r["museum_code"] == "aic"]
    assert len(aic_rows) == 2
    blocked_ids = {r["canonical_id"] for r in aic_rows}
    jpeg_by_id = {r["canonical_id"]: _synthetic_jpeg_bytes(idx + 1) for idx, r in enumerate(rows)}

    def fake_requests_get(url: str, headers=None, timeout=20, **_kwargs):
        for cid in blocked_ids:
            if cid in url:
                return SimpleNamespace(status_code=403, content=b"Forbidden")
        for cid, payload in jpeg_by_id.items():
            if cid in url:
                return SimpleNamespace(status_code=200, content=payload)
        return SimpleNamespace(status_code=404, content=b"Not Found")

    def fake_caption_bundle(topic, works, **kwargs):
        bundle = CarouselCopyBundle(
            cover_headline="Monet and Moving Water",
            opening_hook="Look closely at the broken horizontal strokes where sky and river merge.",
            narrative_paragraph=(
                "Across these dated canvases, Claude Monet builds quiet water reflections "
                "from layered strokes of cool blue and pale ochre."
            ),
            hashtags=["#artfolio", "#claudemonet", "#arthistory"],
            closing_question=None,
            seo_keywords=[],
        )
        return CuratorialCaptionResult(
            bundle=bundle,
            title_en="Monet and Moving Water",
            title_tr="Claude Monet ve Su",
            caption_en=f"{bundle.opening_hook}\n\n{bundle.narrative_paragraph}",
            caption_tr="Claude Monet bu tarihli tuvallerde su yansimalarini katmanli firca darbeleriyle kurar.",
            used_gemini=True,
        )

    monkeypatch.setattr(museum_pool.requests, "get", fake_requests_get)
    monkeypatch.setattr(generate_carousel_post, "build_curatorial_caption_bundle", fake_caption_bundle)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT),
        "--topic-pool", str(topics),
        "--topic-id", "artist_monet_water_light",
        "--library-inventory", str(inventory),
        "--cache-dir", str(cache_dir),
        "--studio-dir", str(studio_dir),
        "--output-dir", str(out_dir),
        "--history-file", str(tmp_path / "history.json"),
        "--use-existing-gemini",
        "--no-history",
    ])

    rc = generate_carousel_post.main()
    captured = capsys.readouterr()
    assert rc == 0, f"stderr:\n{captured.err}\nstdout:\n{captured.out}"

    meta = json.loads(captured.out)
    assert meta["status"] == "draft_ready"
    assert meta["preselected_fallbacks_count"] == 3
    assert meta["fallback_replacements_count"] == 2

    post_dir = Path(meta["output_dir"])
    sources = json.loads((post_dir / "sources.json").read_text(encoding="utf-8"))
    manifest = json.loads((post_dir / "manifest.json").read_text(encoding="utf-8"))
    caption_en = (post_dir / "caption_en.txt").read_text(encoding="utf-8")
    caption_tr = (post_dir / "caption_tr.txt").read_text(encoding="utf-8")

    final_works = [sources["cover"], *sources["artworks"]]
    final_ids = [item["canonical_id"] for item in final_works]
    assert len(final_ids) == 6
    assert len(set(final_ids)) == 6
    assert blocked_ids.isdisjoint(final_ids)

    # Replacement candidates must come exclusively from the 3 pre-selected fallbacks
    preselected_ids = {item["canonical_id"] for item in sources["selection_audit"]["preselected_fallbacks"]}
    assert len(preselected_ids) == 3
    replacements = sources["selection_audit"]["replacements"]
    assert len(replacements) == 2
    for rep in replacements:
        assert rep["reason"] == "HTTP 403"
        assert rep["replaced_artwork"]["canonical_id"] in blocked_ids
        assert rep["selected_artwork"]["canonical_id"] in preselected_ids
        assert rep["selected_artwork"]["source_url"].startswith("https://")

    # Caption and credits match the final artworks, never the failed AIC works
    blocked_titles = {r["title"] for r in aic_rows}
    for title in blocked_titles:
        assert title not in caption_en
        assert title not in caption_tr
    for art in sources["artworks"]:
        assert art["title"] in caption_en
        assert art["title"] in caption_tr
    assert sources["cover"]["title"] in caption_en
    assert sources["cover"]["title"] in caption_tr

    # Studio manifest, review UI, and manual approval flow work cleanly on the fallback-replaced draft
    assert manifest["selection_audit"]["replacements"] == replacements
    svc = CarouselStudioService(studio_dir)
    pkg = svc.list_packages()[0]
    assert len(pkg["selection_audit"]["replacements"]) == 2
    assert pkg["preflight"]["passed"] is True
    assert pkg["editorial_quality"]["passed"] is True
    html = render_studio_html()
    assert "selection-audit-card" in html
    assert "Yedek Eser Değişimleri" in html
    status_payload = svc.get_status()
    assert len(status_payload["packages"][0]["selection_audit"]["replacements"]) == 2
    confirm_manual_copy(svc, pkg)
    approved = svc.approve_package(pkg["id"])
    assert approved["status"] == "approved"
    assert approved["selection_audit"]["replacements"] == replacements


def test_automatic_mode_fails_clearly_when_preselected_fallbacks_are_exhausted(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from types import SimpleNamespace
    from scripts import generate_carousel_post
    from src import museum_pool

    rows = _sample_rows(12)
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", rows)
    topics = _write_topic_pool(tmp_path / "topics.json")

    # Fail every planned primary while only 3 fallbacks are pre-selected. Works whose
    # title names the topic anchor ("water") rank first, so fail all of those.
    failing_ids = {r["canonical_id"] for r in rows if "water" in r["title"].lower()}
    jpeg_by_id = {r["canonical_id"]: _synthetic_jpeg_bytes(idx + 1) for idx, r in enumerate(rows)}

    def fake_requests_get(url: str, headers=None, timeout=20, **_kwargs):
        for cid in failing_ids:
            if cid in url:
                return SimpleNamespace(status_code=403, content=b"Forbidden")
        for cid, payload in jpeg_by_id.items():
            if cid in url:
                return SimpleNamespace(status_code=200, content=payload)
        return SimpleNamespace(status_code=404, content=b"Not Found")

    monkeypatch.setattr(museum_pool.requests, "get", fake_requests_get)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT),
        "--topic-pool", str(topics),
        "--topic-id", "artist_monet_water_light",
        "--library-inventory", str(inventory),
        "--cache-dir", str(tmp_path / "cache"),
        "--studio-dir", str(tmp_path / "studio"),
        "--output-dir", str(tmp_path / "out"),
        "--history-file", str(tmp_path / "history.json"),
        "--use-existing-gemini",
        "--no-history",
    ])

    rc = generate_carousel_post.main()
    err = capsys.readouterr().err
    assert rc == 1
    assert "Fallback artworks exhausted" in err
    assert "HTTP 403" in err
    assert list((tmp_path / "studio" / "packages").iterdir()) == []


def test_pinned_manual_brief_is_not_silently_replaced_on_download_failure(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from types import SimpleNamespace
    from scripts import generate_carousel_post
    from src import museum_pool

    rows = _sample_rows(9)
    inventory = _write_inventory_zip(tmp_path / "inventory.zip", rows)
    topics = _write_topic_pool(tmp_path / "topics.json")
    pinned_ids = [r["canonical_id"] for r in rows[:6]]
    brief = _write_local_brief(tmp_path / "brief.json", pinned_ids)

    blocked_id = pinned_ids[2]
    jpeg_by_id = {r["canonical_id"]: _synthetic_jpeg_bytes(idx + 1) for idx, r in enumerate(rows)}

    def fake_requests_get(url: str, headers=None, timeout=20, **_kwargs):
        if blocked_id in url:
            return SimpleNamespace(status_code=403, content=b"Forbidden")
        for cid, payload in jpeg_by_id.items():
            if cid in url:
                return SimpleNamespace(status_code=200, content=payload)
        return SimpleNamespace(status_code=404, content=b"Not Found")

    monkeypatch.setattr(museum_pool.requests, "get", fake_requests_get)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT),
        "--topic-pool", str(topics),
        "--topic-id", "artist_monet_water_light",
        "--library-inventory", str(inventory),
        "--editorial-brief", str(brief),
        "--cache-dir", str(tmp_path / "cache"),
        "--studio-dir", str(tmp_path / "studio"),
        "--output-dir", str(tmp_path / "out"),
        "--history-file", str(tmp_path / "history.json"),
        "--no-history",
    ])

    rc = generate_carousel_post.main()
    err = capsys.readouterr().err
    assert rc == 1
    assert "not silently replaced" in err
    assert blocked_id in err
    assert "HTTP 403" in err
    assert list((tmp_path / "studio" / "packages").iterdir()) == []
