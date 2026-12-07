"""Tests for Artfolio Design Harvest Engine V1 (License Guard, DB, Dedup, Storage, Bridge, Studio API)."""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from src.cover_lab.second_brain import CoverLabSecondBrain
from src.cover_lab.studio_server import create_cover_lab_server
from src.cover_lab.studio_service import CoverLabService
from src.design_harvest.classifier import (
    analyze_local_image_features,
    classify_design_category,
    classify_design_movement,
    map_compatible_families,
)
from src.design_harvest.cover_lab_bridge import (
    DesignLibraryCoverBridge,
    apply_design_library_enrichment_to_html,
)
from src.design_harvest.database import DesignAssetRecord, DesignLibraryDB
from src.design_harvest.dedup import (
    DeduplicationIndex,
    compute_dedup_signature,
    normalize_url,
)
from src.design_harvest.engine import DesignHarvestEngine
from src.design_harvest.license_guard import evaluate_license
from src.design_harvest.paths import resolve_design_library_paths
from src.design_harvest.second_brain_sync import sync_design_knowledge_to_second_brain
from src.design_harvest.sources.europeana import EuropeanaHarvester
from src.design_harvest.storage import StorageManager


def test_license_guard_accepts_priority_open_licenses() -> None:
    cc0 = evaluate_license(media_license_raw="CC0 1.0", source_url="https://example.org/1")
    assert cc0.is_production_usable and cc0.normalized_license == "CC0-1.0" and not cc0.attribution_required

    pdm = evaluate_license(media_license_raw="Public Domain Mark 1.0", source_url="https://example.org/2")
    assert pdm.is_production_usable and pdm.normalized_license == "PDM-1.0"

    mit = evaluate_license(
        media_license_raw="MIT License",
        designer="OpenTempl",
        source_url="https://github.com/noah-thing/opentempl",
        asset_kind="template_code",
    )
    assert mit.is_production_usable and mit.normalized_license == "MIT"

    ofl = evaluate_license(
        media_license_raw="SIL Open Font License 1.1",
        source_url="https://github.com/google/fonts",
        asset_kind="font",
    )
    assert ofl.is_production_usable and ofl.normalized_license == "OFL-1.1"


def test_license_guard_enforces_cc_by_attribution_and_quarantines_by_sa() -> None:
    cc_by_ok = evaluate_license(
        media_license_raw="CC BY 4.0",
        designer="Jane Designer",
        source_url="https://commons.wikimedia.org/wiki/File:Poster.jpg",
    )
    assert cc_by_ok.is_production_usable and cc_by_ok.attribution_required and "Jane Designer" in cc_by_ok.attribution_text

    cc_by_missing_credit = evaluate_license(media_license_raw="CC BY 4.0", designer="", source_url="")
    assert not cc_by_missing_credit.is_production_usable
    assert cc_by_missing_credit.license_status == "needs_review"

    cc_by_sa = evaluate_license(
        media_license_raw="CC BY-SA 4.0",
        designer="Author",
        source_url="https://commons.wikimedia.org/wiki/File:X.jpg",
    )
    assert not cc_by_sa.is_production_usable
    assert cc_by_sa.license_status == "review_sa"


def test_license_guard_rejects_nc_nd_arr_trademark_and_metadata_only_cc0() -> None:
    for bad in ("CC BY-NC 4.0", "CC BY-ND 4.0", "All Rights Reserved", "In Copyright", "©Victoria and Albert Museum"):
        dec = evaluate_license(media_license_raw=bad, source_url="https://example.org/bad")
        assert not dec.is_production_usable
        assert dec.license_status == "rejected"

    # Metadata CC0 without verified media license MUST be rejected (e.g., Cooper Hewitt non-CC0 media)
    meta_only = evaluate_license(media_license_raw="", metadata_license_raw="CC0 1.0", source_url="https://cooperhewitt.org")
    assert not meta_only.is_production_usable
    assert meta_only.rejection_reason == "metadata_only_license_media_unverified"

    # Third-party trademark / personality restriction MUST be rejected even on PD
    tm = evaluate_license(
        media_license_raw="Public Domain",
        restrictions_raw="trademarked personality",
        source_url="https://commons.wikimedia.org",
    )
    assert not tm.is_production_usable
    assert tm.license_status == "rejected"

    # Unverified source page MUST NOT enter production
    unverified = evaluate_license(
        media_license_raw="CC0 1.0",
        source_url="https://flickr.com/photos/x/1",
        source_page_verified=False,
    )
    assert not unverified.is_production_usable
    assert unverified.license_status == "needs_review"


def test_storage_cap_and_database_fts_and_dedup(tmp_path: Path) -> None:
    paths = resolve_design_library_paths(
        data_dir=tmp_path / "data",
        assets_root=tmp_path / "assets",
        storage_limit_bytes=4096,  # Tiny cap to test hard enforcement
    )
    storage = StorageManager(paths=paths)
    # Fits within 4 KB
    p, sz, sha = storage.write_bytes_atomic(paths.components_dir / "tiny.svg", b"<svg></svg>")
    assert p.is_file() and sz == 11 and len(sha) == 64
    # Exceeding cap MUST raise OSError
    with pytest.raises(OSError):
        storage.write_bytes_atomic(paths.textures_dir / "huge.bin", b"x" * 5000)

    db = DesignLibraryDB(paths=paths)
    # Extensible design family registration
    db.register_design_family("neo_swiss_archive", "Neo Swiss Archive", {"keywords": ["swiss", "grid"]})
    fams = [f["family_id"] for f in db.list_design_families()]
    assert len(fams) == 10 and "neo_swiss_archive" in fams

    rec = DesignAssetRecord(
        record_id="test:poster_1",
        source_platform="cooper_hewitt",
        source_record_id="poster_1",
        title="Bauhaus Exhibition Poster 1923",
        designer="Joost Schmidt",
        source_url="https://collection.cooperhewitt.org/objects/1/",
        original_image_url="https://ids.si.edu/ids/deliveryService?id=CHSDM-1",
        preview_url="https://ids.si.edu/ids/deliveryService?id=CHSDM-1&max=600",
        license_type="CC0-1.0",
        license_status="accepted",
        commercial_use=True,
        modifications_allowed=True,
        design_category="graphic_design_poster",
        design_movement="bauhaus",
        dominant_colors=["#D7261E", "#141414", "#EFE8D8"],
        normalized_url=normalize_url("https://ids.si.edu/ids/deliveryService?id=CHSDM-1"),
        dedup_signature=compute_dedup_signature("Bauhaus Exhibition Poster 1923", "Joost Schmidt"),
        quality_score=91.0,
        compatible_families=["color_block", "bold_statement"],
        tags=["bauhaus", "poster", "typography"],
    )
    assert db.upsert_asset(rec) == "inserted"
    found = db.search_assets(q="bauhaus", family_id="color_block", color_hex="#D7261E")
    assert found["total"] == 1 and found["items"][0]["record_id"] == "test:poster_1"

    # Usage tracking
    db.record_asset_usage("test:poster_1", {"cover_id": "exp01", "role": "composition_blueprint"})
    after = db.get_asset("test:poster_1")
    assert after and len(after["usage_history"]) == 1

    # Dedup against both Design Library and synthetic Museum Library SQLite
    fake_museum_db = tmp_path / "museum.sqlite3"
    with sqlite3.connect(fake_museum_db) as mc:
        mc.execute(
            "CREATE TABLE normalized_artworks (image_url TEXT, museum_record_url TEXT, museum_code TEXT, source_object_id TEXT, dedup_key TEXT)"
        )
        mc.execute(
            "INSERT INTO normalized_artworks VALUES ('https://www.artic.edu/iiif/2/abc/full/1600,/0/default.jpg', 'https://www.artic.edu/artworks/999', 'aic', '999', 'k')"
        )
        mc.commit()

    paths_with_museum = paths.__class__(**{**paths.__dict__, "museum_archive_db_path": fake_museum_db})
    dedup = DeduplicationIndex(db, paths=paths_with_museum, load_museum_index=True)
    assert dedup.check_duplicate(record_id="test:poster_1") == "duplicate_record_id"
    assert dedup.check_duplicate(record_id="new:999", museum_source_key="aic:999") == "exists_in_museum_library_id"
    assert (
        dedup.check_duplicate(
            record_id="new:url",
            image_url="https://www.artic.edu/iiif/2/abc/full/1600,/0/default.jpg?utm_source=test",
        )
        == "exists_in_museum_library_url"
    )


def test_europeana_marks_pending_connection_without_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EUROPEANA_API_KEY", raising=False)
    paths = resolve_design_library_paths(data_dir=tmp_path / "data", assets_root=tmp_path / "assets")
    db = DesignLibraryDB(paths=paths)
    storage = StorageManager(paths=paths)
    dedup = DeduplicationIndex(db, paths=paths, load_museum_index=False)
    harvester = EuropeanaHarvester(db=db, dedup=dedup, storage=storage, paths=paths)
    res = harvester.harvest(limit=10)
    assert res.connection_status == "pending_connection"
    assert res.accepted_count == 0


def test_classifier_local_image_analysis_and_cover_lab_bridge_and_second_brain(tmp_path: Path) -> None:
    paths = resolve_design_library_paths(data_dir=tmp_path / "data", assets_root=tmp_path / "assets")
    db = DesignLibraryDB(paths=paths)
    StorageManager(paths=paths)

    # Create real local texture, font placeholder, SVG component, and OpenTempl blueprint
    tex_path = paths.textures_dir / "PaperTest_Color_1K.jpg"
    Image.new("RGB", (256, 256), (235, 226, 210)).save(tex_path, format="JPEG")
    feats = analyze_local_image_features(tex_path)
    assert feats["width"] == 256 and len(feats["dominant_colors"]) >= 1 and len(feats["perceptual_hash"]) == 16

    svg_path = paths.components_dir / "mark.svg"
    svg_path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><circle cx="20" cy="20" r="14" fill="currentColor"/><script>alert(1)</script></svg>', encoding="utf-8")

    bp_path = paths.templates_dir / "bp.json"
    bp_path.write_text(json.dumps({"color_combinations": ["#D7261E", "#FAF7F0", "#151517"]}), encoding="utf-8")

    cat = classify_design_category(title="Bauhaus Poster 1924", tags=["poster"])
    mov = classify_design_movement("Bauhaus Poster 1924", ["poster"])
    fams = map_compatible_families(design_category=cat, design_movement=mov, title="Bauhaus Poster 1924")
    assert cat == "graphic_design_poster" and mov == "bauhaus" and "color_block" in fams

    for rec in (
        DesignAssetRecord(
            record_id="ambientcg:PaperTest",
            source_platform="ambientcg",
            source_record_id="PaperTest",
            title="Paper Test",
            local_file_path=str(tex_path),
            license_type="CC0-1.0",
            license_status="accepted",
            commercial_use=True,
            modifications_allowed=True,
            design_category="texture_effect",
            dominant_colors=feats["dominant_colors"],
            compatible_families=["quiet_editorial", "color_block"],
            quality_score=90.0,
        ),
        DesignAssetRecord(
            record_id="opentempl_svg:mark",
            source_platform="opentempl",
            source_record_id="mark",
            title="Geometric Seal",
            local_file_path=str(svg_path),
            license_type="MIT",
            license_status="accepted",
            commercial_use=True,
            modifications_allowed=True,
            design_category="graphic_component",
            compatible_families=["quiet_editorial", "color_block"],
            quality_score=88.0,
        ),
        DesignAssetRecord(
            record_id="opentempl:bp1",
            source_platform="opentempl",
            source_record_id="bp1",
            title="Swiss Grid Blueprint",
            local_file_path=str(bp_path),
            license_type="MIT",
            license_status="accepted",
            commercial_use=True,
            modifications_allowed=True,
            design_category="editable_template",
            dominant_colors=["#D7261E", "#FAF7F0", "#151517"],
            composition_features={"reusable_techniques": ["modular_swiss_grid"]},
            compatible_families=["quiet_editorial", "color_block"],
            quality_score=92.0,
        ),
    ):
        db.upsert_asset(rec)

    bridge = DesignLibraryCoverBridge(db=db, paths=paths)
    enr = bridge.pick_enrichment(family_id="color_block", composition_id="cb_vermilion_aperture", ground_hex="#F3EFE7")
    assert enr.texture_asset is not None
    assert enr.component_asset is not None
    assert enr.template_blueprint is not None

    base_html = '<html><head></head><body><div class="canvas"><h1 data-role="headline">Test</h1></div><script></script></body></html>'
    enhanced = apply_design_library_enrichment_to_html(base_html, enr)
    assert "dl-surface-texture" in enhanced
    assert "dl-svg-component" in enhanced
    assert "dl-blueprint-frame" in enhanced
    assert "<script>alert(1)</script>" not in enhanced  # SVG script sanitized!
    assert "<circle" not in enhanced  # harvested SVG markup is never inlined
    assert "mask-image: url(\"file://" in enhanced  # only referenced as a CSS mask image

    # Cover Lab pages: overlays land directly inside the canvas, never inside a nested block.
    page = ('<html><head></head><body><main class="canvas"><section class="lab"><div class="rows">'
            '<div>row</div></div></section></main><script></script></body></html>')
    nested = apply_design_library_enrichment_to_html(page, enr)
    assert nested.index('<div class="dl-surface-texture"') > nested.index("</section>")
    assert nested.index('<div class="dl-surface-texture"') < nested.index("</main>")

    # Second Brain durable-only sync (must NOT dump raw asset list)
    brain = CoverLabSecondBrain(state_path=tmp_path / "sb.json")
    knowledge = sync_design_knowledge_to_second_brain(db=db, brain=brain, paths=paths)
    assert "proven_composition_techniques" in knowledge
    assert "apca_verified_color_relationships" in knowledge
    assert "raw_assets" not in knowledge


def test_studio_server_design_library_routes(tmp_path: Path) -> None:
    dl_paths = resolve_design_library_paths(data_dir=tmp_path / "dl_data", assets_root=tmp_path / "dl_assets")
    eng = DesignHarvestEngine(paths=dl_paths)
    eng.db.upsert_asset(
        DesignAssetRecord(
            record_id="wm:123",
            source_platform="wikimedia_commons",
            source_record_id="123",
            title="Art Deco Exhibition Poster",
            designer="A. M. Cassandre",
            license_type="CC-BY-SA",
            license_status="review_sa",
            design_category="graphic_design_poster",
            compatible_families=["bold_statement"],
            quality_score=80.0,
        )
    )

    svc = CoverLabService(output_dir=tmp_path / "runs")
    svc._design_engine = eng
    server = create_cover_lab_server(svc, host="127.0.0.1", port=0)
    port = server.server_address[1]
    token = server.cover_lab_token  # type: ignore[attr-defined]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/cover-lab/design-library/status") as r:
            st = json.loads(r.read().decode("utf-8"))
        assert st["library"]["total_records"] == 1
        assert st["storage"]["limit_gb"] == 5.0

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/cover-lab/design-library/assets?missing_license=1") as r:
            miss = json.loads(r.read().decode("utf-8"))
        assert miss["total"] == 1 and miss["items"][0]["record_id"] == "wm:123"

        # Favorite + approve via authenticated POST
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/cover-lab/design-library/curate",
            data=json.dumps({"record_id": "wm:123", "is_favorite": True, "license_status": "accepted"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Cover-Lab-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req) as r:
            cur = json.loads(r.read().decode("utf-8"))
        assert cur["asset"]["is_favorite"] is True and cur["asset"]["license_status"] == "accepted"

        # Unauthenticated POST must fail 403
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/cover-lab/design-library/curate",
            data=json.dumps({"record_id": "wm:123", "is_favorite": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad_req)
        assert exc.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        svc.close()
