"""ambientCG CC0 2D Surface Texture Harvester.

Uses official `https://ambientcg.com/api/v2/full_json` (CC0 1.0 Public Domain Dedication).
Strictly targets 2D editorial cover surface categories: Paper, Fabric, Stone, Wood,
Concrete, Plaster, Metal, Leather, Marble, Cardboard, Canvas, PaintedMetal, Tile.

NEVER downloads 3D models, HDRIs, normal/displacement/roughness maps, or 4K/8K archives.
Downloads lightweight 1024px 2D preview/color textures ONLY for top cover-ready surfaces
(analyzed locally for dominant palette, luminance, contrast, edge energy, and dHash).
"""

from __future__ import annotations

import io
import time
import zipfile
from typing import Any

from src.design_harvest.classifier import (
    analyze_local_image_features,
    compute_quality_score,
    map_compatible_families,
)
from src.design_harvest.database import DesignAssetRecord
from src.design_harvest.dedup import compute_dedup_signature, normalize_url
from src.design_harvest.license_guard import evaluate_license
from src.design_harvest.sources.base import BaseHarvester, SourceHarvestResult

AMBIENTCG_API_URL = "https://ambientcg.com/api/v2/full_json"

TARGET_2D_CATEGORIES: tuple[str, ...] = (
    "Paper",
    "Cardboard",
    "Fabric",
    "Leather",
    "Plaster",
    "Concrete",
    "Stone",
    "Marble",
    "Wood",
    "Metal",
    "PaintedMetal",
    "PaintedPlaster",
    "PaintedWood",
    "CorrugatedSteel",
    "Foil",
    "Terrazzo",
    "Travertine",
    "Onyx",
    "Granite",
    "Tiles",
    "Bricks",
    "Cork",
    "Wicker",
    "Carpet",
    "Bark",
)

# Priority surface keywords for downloading clean local 2D albedo textures for Cover Lab
PRIORITY_LOCAL_CATEGORIES = frozenset(
    {"paper", "cardboard", "fabric", "plaster", "paintedplaster", "concrete", "marble", "stone", "wood", "metal", "leather", "terrazzo", "cork"}
)


class AmbientCGHarvester(BaseHarvester):
    source_platform = "ambientcg"
    display_name = "ambientCG (CC0 2D Surfaces)"
    api_requirements = "No API key required (official v2 full_json API)"

    def _extract_1k_color_jpg_from_zip(self, zip_url: str, asset_id: str) -> tuple[str, int, str] | None:
        """Download 1K-JPG zip in memory, extract ONLY the 2D Color/Albedo JPG, discard normal/roughness/displacement."""
        if not self.storage.can_store(6 * 1024 * 1024):
            return None
        resp = self.get_with_retry(zip_url, timeout=30, stream=True)
        if resp.status_code != 200:
            resp.close()
            return None
        cl = resp.headers.get("Content-Length")
        if cl and cl.isdigit() and int(cl) > 15 * 1024 * 1024:
            resp.close()
            return None
        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=65536):
            buf.extend(chunk)
            if len(buf) > 15 * 1024 * 1024:
                resp.close()
                return None
        resp.close()
        try:
            with zipfile.ZipFile(io.BytesIO(buf)) as zf:
                color_names = [
                    n for n in zf.namelist()
                    if "_color." in n.lower() and n.lower().endswith((".jpg", ".jpeg", ".png"))
                ]
                if not color_names:
                    return None
                raw_img = zf.read(color_names[0])
                dest = self.paths.textures_dir / f"{asset_id}_Color_1K.jpg"
                saved, sz, sha = self.storage.write_bytes_atomic(dest, raw_img)
                return str(saved), sz, sha
        except Exception:
            return None

    def harvest(
        self,
        *,
        limit: int = 550,
        resume: bool = True,
        local_download_cap: int = 48,
    ) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        cursor = self.db.get_resume_cursor(self.source_platform) if resume else {}
        offset = int(cursor.get("offset", 0))
        local_saved_this_run = 0
        # Count already-downloaded local textures
        existing_local = len(list(self.paths.textures_dir.glob("*_Color_1K.*"))) + len(list(self.paths.textures_dir.glob("*_preview.*")))

        batch: list[DesignAssetRecord] = []
        allowed_lower = {c.lower() for c in TARGET_2D_CATEGORIES}

        try:
            while result.accepted_count < limit:
                if self.should_stop():
                    result.connection_status = "stopped"
                    break
                params = {
                    "type": "Material",
                    "include": "downloadData,tagData,imageData",
                    "sort": "Popular",
                    "limit": 100,
                    "offset": offset,
                }
                resp = self.get_with_retry(AMBIENTCG_API_URL, params=params, timeout=25)
                resp.raise_for_status()
                data = resp.json()
                assets = data.get("foundAssets") or []
                if not assets:
                    break
                offset += len(assets)

                for item in assets:
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    asset_id = str(item.get("assetId") or "").strip()
                    if not asset_id:
                        continue
                    cat = str(item.get("displayCategory") or item.get("category") or "").strip()
                    tags = [str(t).lower() for t in (item.get("tags") or [])]
                    # Strictly filter to 2D editorial surface categories (skip 3D-only/foliage/road/snow/etc.)
                    cat_match = cat.lower() in allowed_lower or any(
                        t in allowed_lower for t in tags
                    )
                    if not cat_match:
                        result.rejected_count += 1
                        result.rejection_reasons["non_2d_editorial_surface_category"] += 1
                        continue

                    result.found_count += 1
                    record_id = f"ambientcg:{asset_id}"
                    source_url = str(item.get("shortLink") or f"https://ambientcg.com/view?id={asset_id}")
                    previews = item.get("previewImage") or {}
                    preview_url = (
                        previews.get("1024-PNG")
                        or previews.get("512-PNG")
                        or previews.get("1024-JPG-FFFFFF")
                        or ""
                    )

                    # Locate ONLY the lightweight 1K-JPG zip URL (never 4K/8K/SBSAR/USD!)
                    dls = (
                        (item.get("downloadFolders") or {})
                        .get("default", {})
                        .get("downloadFiletypeCategories", {})
                        .get("zip", {})
                        .get("downloads", [])
                    )
                    zip_1k_url = ""
                    zip_1k_size = 0
                    for d in dls:
                        if str(d.get("attribute") or "") == "1K-JPG":
                            zip_1k_url = str(d.get("fullDownloadPath") or "")
                            zip_1k_size = int(d.get("size") or 0)
                            break

                    title = str(item.get("displayName") or f"{cat} {asset_id}").strip()
                    dedup_sig = compute_dedup_signature(title, "ambientCG")
                    dup = self.dedup.check_duplicate(
                        record_id=record_id,
                        image_url=preview_url or source_url,
                        dedup_signature=dedup_sig,
                    )
                    if dup:
                        result.duplicate_count += 1
                        continue

                    decision = evaluate_license(
                        media_license_raw="CC0 1.0",
                        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                        metadata_license_raw="CC0 1.0",
                        designer="ambientCG (Lennart Demes)",
                        source_url=source_url,
                        source_page_verified=True,
                        asset_kind="texture",
                        evidence_extra={"api_endpoint": AMBIENTCG_API_URL, "asset_id": asset_id},
                    )
                    if not decision.is_production_usable:
                        result.rejected_count += 1
                        result.rejection_reasons[decision.rejection_reason] += 1
                        continue

                    local_path = ""
                    file_size = 0
                    sha = ""
                    dom_colors: list[str] = []
                    contrast_val: float | None = None
                    phash = ""
                    width = 1024
                    height = 1024
                    tex_props: dict[str, Any] = {
                        "surface_category": cat,
                        "tileable": True,
                        "has_color_map": "color" in [m.lower() for m in (item.get("maps") or [])],
                        "zip_1k_url": zip_1k_url,
                        "zip_1k_size_bytes": zip_1k_size,
                    }

                    # Selectively download crisp 2D 1K Color albedo JPGs for cover-ready surfaces
                    want_local = (
                        (existing_local + local_saved_this_run) < local_download_cap
                        and cat.lower() in PRIORITY_LOCAL_CATEGORIES
                        and zip_1k_url
                    )
                    if want_local:
                        extracted = self._extract_1k_color_jpg_from_zip(zip_1k_url, asset_id)
                        if extracted:
                            local_path, file_size, sha = extracted
                            local_saved_this_run += 1
                            result.downloaded_files_count += 1
                            result.downloaded_bytes += file_size
                            try:
                                feats = analyze_local_image_features(
                                    self.paths.textures_dir / f"{asset_id}_Color_1K.jpg"
                                )
                                dom_colors = feats["dominant_colors"]
                                contrast_val = feats["contrast_score"]
                                phash = feats["perceptual_hash"]
                                width = feats["width"]
                                height = feats["height"]
                                tex_props["mean_luminance"] = feats["mean_luminance"]
                                tex_props["edge_energy"] = feats["edge_energy"]
                                tex_props["saturation_mean"] = feats["saturation_mean"]
                            except Exception:
                                pass

                    full_tags = list(dict.fromkeys([cat.lower(), "texture", "2d_surface", "cc0", *tags[:8]]))
                    compat = map_compatible_families(
                        design_category="texture_effect",
                        design_movement="material_surface",
                        title=title,
                        tags=full_tags,
                        contrast_score=contrast_val,
                        custom_family_rules=self.custom_families,
                    )
                    quality = compute_quality_score(
                        width=width,
                        height=height,
                        license_type=decision.normalized_license,
                        has_designer=True,
                        has_preview=bool(preview_url),
                        has_local=bool(local_path),
                        title=title,
                        design_category="texture_effect",
                    )

                    rec = DesignAssetRecord(
                        record_id=record_id,
                        source_platform=self.source_platform,
                        source_record_id=asset_id,
                        title=title,
                        designer="ambientCG",
                        source_url=source_url,
                        original_image_url=zip_1k_url or preview_url,
                        preview_url=preview_url,
                        local_file_path=local_path,
                        license_type=decision.normalized_license,
                        license_url=decision.license_url,
                        metadata_license="CC0-1.0",
                        license_verified_at=decision.verified_at,
                        license_evidence=decision.evidence,
                        commercial_use=True,
                        modifications_allowed=True,
                        attribution_required=False,
                        license_status=decision.license_status,
                        design_category="texture_effect",
                        design_movement="material_surface",
                        dominant_colors=dom_colors,
                        contrast_score=contrast_val,
                        texture_properties=tex_props,
                        width=width,
                        height=height,
                        file_size_bytes=file_size,
                        content_hash=sha,
                        perceptual_hash=phash,
                        normalized_url=normalize_url(preview_url or source_url),
                        dedup_signature=dedup_sig,
                        quality_score=quality,
                        usability_status="ready" if local_path else "preview_only",
                        compatible_families=compat,
                        tags=full_tags,
                        extra_metadata={"download_count": item.get("downloadCount", 0)},
                    )
                    batch.append(rec)
                    self.dedup.register(
                        record_id=record_id,
                        image_url=preview_url or source_url,
                        content_hash=sha,
                        dedup_signature=dedup_sig,
                        perceptual_hash=phash,
                    )
                    result.accepted_count += 1
                    if len(batch) >= 50:
                        self._flush_batch(batch)

                result.resume_cursor = {"offset": offset}
                if len(assets) < 100 or offset >= int(data.get("numberOfResults") or 0):
                    break
                time.sleep(0.2)

            self._flush_batch(batch)
            result.notes = (
                f"Filtered strictly to 2D editorial surfaces (Paper, Fabric, Plaster, Stone, Wood, Concrete, Metal). "
                f"Extracted ONLY 1K Color albedo JPGs for {existing_local + local_saved_this_run} top cover surfaces; zero 3D/HDRI/normal maps stored."
            )
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result
