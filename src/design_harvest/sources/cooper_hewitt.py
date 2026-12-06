"""Cooper Hewitt, Smithsonian Design Museum Harvester (Official Smithsonian Open Access S3).

Streams Cooper Hewitt's official EDAN JSONL open-access dataset (`chndm`, 256 shards) from
`https://smithsonian-open-access.s3-us-west-2.amazonaws.com/metadata/edan/chndm/`.

CRITICAL LICENSE DISCIPLINE:
Cooper Hewitt metadata is CC0 (`cooperhewitt/collection/LICENSING.md`), whereas individual
media images may have different rights! This harvester strictly inspects each media entry's
explicit `usage.access` field and ONLY accepts images explicitly verified `usage.access == "CC0"`.
Metadata-only CC0 records with non-CC0/unverified images are strictly rejected and counted.
"""

from __future__ import annotations

import json
import time
from typing import Any

from src.design_harvest.classifier import (
    classify_design_category,
    classify_design_movement,
    compute_quality_score,
    is_junk_title,
    map_compatible_families,
)
from src.design_harvest.database import DesignAssetRecord
from src.design_harvest.dedup import compute_dedup_signature, normalize_url
from src.design_harvest.license_guard import evaluate_license
from src.design_harvest.sources.base import BaseHarvester, SourceHarvestResult

CHNDM_S3_BASE = "https://smithsonian-open-access.s3-us-west-2.amazonaws.com/metadata/edan/chndm"

# Graphic design / visual design object-type keywords prioritized for Cover Lab
_GRAPHIC_PRIORITY_TYPES = (
    "poster", "print", "book", "cover", "title page", "bookplate", "illustration",
    "drawing", "ornament", "wallpaper", "textile", "pattern", "frieze", "border",
    "packaging", "label", "advertisement", "brochure", "card", "menu", "ticket",
    "ephemera", "typography", "letterhead", "album", "collage", "blueprint",
    "greeting", "invitation", "magazine", "journal", "pamphlet", "calendar",
    "trade card", "woodblock", "lithograph", "engraving", "etching", "stencil",
    "tile", "mosaic", "embroidery", "lace", "motif", "endpaper", "stamp",
)

# Skip 3D industrial/furniture/hardware objects that rarely translate into 2D cover graphic design
_SKIP_OBJECT_TYPES = (
    "chair", "table", "spoon", "fork", "knife", "teacup", "saucer", "teapot",
    "pitcher", "bowl", "vase", "jug", "bottle", "lamp", "candlestick", "button",
    "shoe", "dress", "coat", "hat", "ring", "necklace", "earring", "bracelet",
    "telephone", "radio", "camera", "toaster", "iron", "clock", "watch", "key",
)


def _extract_chndm_designer(freetext: dict[str, Any], indexed: dict[str, Any]) -> str:
    for entry in (freetext.get("name") or []):
        if isinstance(entry, dict) and entry.get("content"):
            lbl = str(entry.get("label") or "").lower()
            if any(k in lbl for k in ("designer", "artist", "illustrator", "maker", "printer", "publisher", "author")):
                return str(entry["content"]).strip()
    names = indexed.get("name") or []
    if names:
        return str(names[0]).strip()
    return ""


def _map_chndm_category(title: str, obj_types: list[str], topics: list[str]) -> str:
    blob = " ".join([title, " ".join(obj_types), " ".join(topics)]).lower()
    if any(k in blob for k in ("poster", "placard", "broadside", "playbill", "billboard", "advertisement", "advertising", "brochure", "flyer", "menu", "ticket", "packaging", "label", "letterhead", "typography", "ephemera")):
        return "graphic_design_poster"
    if any(k in blob for k in ("book cover", "bookjacket", "book jacket", "dust jacket", "title page", "bookplate", "magazine", "periodical", "bookbinding", "album", "pamphlet", "journal")):
        return "book_magazine_cover"
    if any(k in blob for k in ("wallpaper", "textile", "pattern", "frieze", "border", "endpaper", "tile", "damask", "repeat", "printed cotton", "brocade")):
        return "pattern_motif"
    if any(k in blob for k in ("ornament", "vignette", "emblem", "crest", "seal", "stamp", "cartouche", "fleuron", "initial", "symbol", "logo", "monogram", "frame")):
        return "graphic_component"
    if any(k in blob for k in ("illustration", "print", "engraving", "etching", "lithograph", "woodblock", "woodcut", "drawing", "sketch", "botanical", "watercolor", "gouache")):
        return "illustration"
    return classify_design_category(title=title, tags=topics, object_types=obj_types)


class CooperHewittHarvester(BaseHarvester):
    source_platform = "cooper_hewitt"
    display_name = "Cooper Hewitt Design Museum (Smithsonian S3 CC0)"
    api_requirements = "No API key required (official Smithsonian Open Access S3 chndm shards)"

    def harvest(self, *, limit: int = 3200, resume: bool = True) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        cursor = self.db.get_resume_cursor(self.source_platform) if resume else {}
        start_shard = int(cursor.get("shard_idx", 0))
        batch: list[DesignAssetRecord] = []

        try:
            for shard_idx in range(start_shard, 256):
                if self.should_stop() or result.accepted_count >= limit:
                    break
                shard_hex = f"{shard_idx:02x}"
                shard_url = f"{CHNDM_S3_BASE}/{shard_hex}.txt"
                resp = self.get_with_retry(shard_url, timeout=30, stream=True)
                if resp.status_code == 404:
                    resp.close()
                    continue
                resp.raise_for_status()

                for raw_line in resp.iter_lines(decode_unicode=True):
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    if not raw_line:
                        continue
                    try:
                        rec_json = json.loads(raw_line)
                    except ValueError:
                        continue

                    content = rec_json.get("content") or {}
                    dnr = content.get("descriptiveNonRepeating") or {}
                    indexed = content.get("indexedStructured") or {}
                    freetext = content.get("freetext") or {}

                    obj_types = [str(x) for x in (indexed.get("object_type") or [])]
                    topics = [str(x) for x in (indexed.get("topic") or [])]
                    title_obj = dnr.get("title") or {}
                    title = str(
                        title_obj.get("content") if isinstance(title_obj, dict) else (rec_json.get("title") or "")
                    ).strip()
                    if not title or is_junk_title(title):
                        continue

                    type_blob = " ".join(obj_types + [title]).lower()
                    if any(sk in type_blob for sk in _SKIP_OBJECT_TYPES) and not any(
                        gp in type_blob for gp in ("poster", "print", "book", "pattern", "ornament", "drawing", "illustration")
                    ):
                        continue
                    if not any(gp in type_blob for gp in _GRAPHIC_PRIORITY_TYPES):
                        continue

                    result.found_count += 1

                    # Separate metadata license vs per-media image license!
                    meta_usage = str((dnr.get("metadata_usage") or {}).get("access") or "").strip()
                    media_list = (dnr.get("online_media") or {}).get("media") or []
                    if not media_list:
                        result.rejected_count += 1
                        result.rejection_reasons["no_online_media"] += 1
                        continue

                    chosen_media: dict[str, Any] | None = None
                    first_non_cc0_access = ""
                    for m in media_list:
                        if not isinstance(m, dict) or not m.get("content"):
                            continue
                        m_access = str((m.get("usage") or {}).get("access") or "").strip()
                        if m_access.upper() == "CC0":
                            chosen_media = m
                            break
                        if not first_non_cc0_access:
                            first_non_cc0_access = m_access

                    if chosen_media is None:
                        # Explicitly test through License Guard so metadata-only CC0 is cleanly rejected & audited
                        dec = evaluate_license(
                            media_license_raw=first_non_cc0_access,
                            metadata_license_raw=meta_usage or "CC0",
                            source_url=str(dnr.get("record_link") or ""),
                            asset_kind="image",
                        )
                        result.rejected_count += 1
                        result.rejection_reasons[dec.rejection_reason or "media_not_cc0"] += 1
                        continue

                    source_id = str(dnr.get("record_ID") or rec_json.get("id") or "").strip()
                    if not source_id:
                        continue
                    record_id = f"cooper_hewitt:{source_id}"
                    image_url = str(chosen_media.get("content") or "").strip()
                    thumb_url = str(chosen_media.get("thumbnail") or image_url).strip()
                    source_url = str(dnr.get("record_link") or f"https://collection.cooperhewitt.org/objects/{source_id}/").strip()
                    designer = _extract_chndm_designer(freetext, indexed)
                    dedup_sig = compute_dedup_signature(title, designer)

                    dup = self.dedup.check_duplicate(
                        record_id=record_id,
                        image_url=image_url,
                        source_url=source_url,
                        dedup_signature=dedup_sig,
                    )
                    if dup:
                        result.duplicate_count += 1
                        continue

                    decision = evaluate_license(
                        media_license_raw="CC0",
                        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                        metadata_license_raw=meta_usage or "CC0",
                        designer=designer,
                        source_url=source_url,
                        source_page_verified=True,
                        asset_kind="image",
                        evidence_extra={
                            "s3_shard": shard_url,
                            "edan_id": rec_json.get("id"),
                            "media_usage": chosen_media.get("usage"),
                        },
                    )
                    if not decision.is_production_usable:
                        result.rejected_count += 1
                        result.rejection_reasons[decision.rejection_reason] += 1
                        continue

                    cat = _map_chndm_category(title, obj_types, topics)
                    dates = [str(x) for x in (indexed.get("date") or [])]
                    tags = list(dict.fromkeys([t.lower() for t in (*obj_types[:4], *topics[:5], *dates[:2]) if t]))
                    movement = classify_design_movement(title, tags, " ".join(dates))
                    compat = map_compatible_families(
                        design_category=cat,
                        design_movement=movement,
                        title=title,
                        tags=tags,
                        custom_family_rules=self.custom_families,
                    )
                    quality = compute_quality_score(
                        width=1200,
                        height=1200,
                        license_type=decision.normalized_license,
                        has_designer=bool(designer),
                        has_preview=bool(thumb_url),
                        has_local=False,
                        title=title,
                        design_category=cat,
                    )

                    rec = DesignAssetRecord(
                        record_id=record_id,
                        source_platform=self.source_platform,
                        source_record_id=source_id,
                        title=title[:220],
                        designer=designer[:140],
                        source_url=source_url,
                        original_image_url=image_url,
                        preview_url=f"{thumb_url}&max=600" if ("ids.si.edu" in thumb_url and "max=" not in thumb_url) else thumb_url,
                        license_type=decision.normalized_license,
                        license_url=decision.license_url,
                        metadata_license=meta_usage or "CC0",
                        license_verified_at=decision.verified_at,
                        license_evidence=decision.evidence,
                        commercial_use=True,
                        modifications_allowed=True,
                        attribution_required=False,
                        license_status=decision.license_status,
                        design_category=cat,
                        design_movement=movement,
                        graphic_component_type=obj_types[0] if cat == "graphic_component" and obj_types else "",
                        normalized_url=normalize_url(image_url),
                        dedup_signature=dedup_sig,
                        quality_score=quality,
                        usability_status="preview_only",
                        compatible_families=compat,
                        tags=tags[:12],
                        extra_metadata={
                            "object_types": obj_types[:5],
                            "dates": dates[:3],
                            "unit_code": "CHNDM",
                        },
                    )
                    batch.append(rec)
                    self.dedup.register(
                        record_id=record_id,
                        image_url=image_url,
                        dedup_signature=dedup_sig,
                    )
                    result.accepted_count += 1
                    if len(batch) >= 100:
                        self._flush_batch(batch)

                resp.close()
                result.resume_cursor = {"shard_idx": shard_idx + 1}
                self._flush_batch(batch)
                self.db.upsert_source_status(result.to_status_dict())

            result.notes = (
                "Harvested directly from official Smithsonian Open Access S3 chndm shards "
                "(legacy api.collection.cooperhewitt.org/rest/ returns 404). Enforced strict per-media usage.access == CC0."
            )
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        self._flush_batch(batch)
        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result
