"""Wikimedia Commons Official MediaWiki API Harvester.

Queries `https://commons.wikimedia.org/w/api.php` across curated graphic design,
poster, book cover, illustration, ornament, geometric SVG, pattern, and texture queries.

Performs per-file license, artist, source, and third-party restriction (`Restrictions`)
verification via `prop=imageinfo&iiprop=url|size|mime|extmetadata|sha1` and passes
every file through License Guard (quarantining CC BY-SA into `review_sa`, rejecting
NC/ND/trademarked/personality-restricted/unknown files).

Also selectively downloads lightweight (<250 KB) CC0/PD SVG graphic components locally
for immediate vector rendering in Cover Lab!
"""

from __future__ import annotations

import html
import re
import time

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

COMMONS_API_URL = "https://commons.wikimedia.org/w/api.php"
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# (search_query, hint_category, movement_hint)
WIKIMEDIA_QUERIES: list[tuple[str, str, str]] = [
    ("vintage exhibition poster", "graphic_design_poster", "editorial_vintage"),
    ("Art Deco poster", "graphic_design_poster", "art_deco"),
    ("Art Nouveau poster", "graphic_design_poster", "art_nouveau"),
    ("Bauhaus poster typography", "graphic_design_poster", "bauhaus"),
    ("Constructivism poster", "graphic_design_poster", "constructivism"),
    ("Swiss typography poster", "graphic_design_poster", "swiss_international"),
    ("vintage travel poster", "graphic_design_poster", "editorial_vintage"),
    ("vintage theatre poster lithograph", "graphic_design_poster", "art_nouveau"),
    ("historical advertising poster chromolithograph", "graphic_design_poster", "editorial_vintage"),
    ("type specimen letterpress", "graphic_design_poster", "editorial_vintage"),
    ("vintage book cover design", "book_magazine_cover", "editorial_vintage"),
    ("Art Nouveau book cover", "book_magazine_cover", "art_nouveau"),
    ("antique magazine cover illustration", "book_magazine_cover", "editorial_vintage"),
    ("decorated title page woodcut", "book_magazine_cover", "botanical_engraving"),
    ("bookplate ex libris engraving", "book_magazine_cover", "botanical_engraving"),
    ("botanical illustration plate", "illustration", "botanical_engraving"),
    ("natural history engraving flora", "illustration", "botanical_engraving"),
    ("Japanese woodblock print ukiyo-e", "illustration", "ukiyo_e"),
    ("antique anatomical engraving", "illustration", "botanical_engraving"),
    ("astronomical chart engraving", "illustration", "botanical_engraving"),
    ("architectural elevation engraving", "illustration", "editorial_vintage"),
    ("decorative ornament vignette", "graphic_component", "botanical_engraving"),
    ("typographic fleuron ornament svg", "graphic_component", "editorial_vintage"),
    ("geometric shape ornament svg", "graphic_component", "bauhaus"),
    ("Art Deco border frame svg", "graphic_component", "art_deco"),
    ("vintage seal emblem crest svg", "graphic_component", "editorial_vintage"),
    ("illuminated initial drop cap", "graphic_component", "botanical_engraving"),
    ("seamless geometric pattern tile", "pattern_motif", "art_deco"),
    ("William Morris wallpaper pattern", "pattern_motif", "art_nouveau"),
    ("Japanese kimono textile pattern", "pattern_motif", "ukiyo_e"),
    ("Islamic geometric tile pattern", "pattern_motif", "minimalist"),
    ("antique marbled endpaper pattern", "pattern_motif", "editorial_vintage"),
    ("vintage paper texture parchment", "texture_effect", "editorial_vintage"),
    ("halftone dot pattern texture", "texture_effect", "brutalist"),
    ("linen canvas paper texture", "texture_effect", "minimalist"),
]


def _strip_html(raw: str) -> str:
    txt = html.unescape(_HTML_TAG_RE.sub(" ", str(raw or "")))
    return re.sub(r"\s+", " ", txt).strip()


class WikimediaCommonsHarvester(BaseHarvester):
    source_platform = "wikimedia_commons"
    display_name = "Wikimedia Commons (MediaWiki API)"
    api_requirements = "No API key required (official MediaWiki API with polite User-Agent)"

    def harvest(
        self,
        *,
        limit: int = 2400,
        resume: bool = True,
        pages_per_query: int = 3,
        local_svg_cap: int = 80,
    ) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        cursor = self.db.get_resume_cursor(self.source_platform) if resume else {}
        start_q_idx = int(cursor.get("query_idx", 0))
        existing_svgs = len(list((self.paths.components_dir / "wikimedia_svg").glob("*.svg"))) if (self.paths.components_dir / "wikimedia_svg").is_dir() else 0
        svgs_saved = 0
        batch: list[DesignAssetRecord] = []

        try:
            for q_idx in range(start_q_idx, len(WIKIMEDIA_QUERIES)):
                if self.should_stop() or result.accepted_count >= limit:
                    break
                query_text, hint_cat, move_hint = WIKIMEDIA_QUERIES[q_idx]
                sroffset = 0

                for _page in range(pages_per_query):
                    if self.should_stop() or result.accepted_count >= limit:
                        break
                    params = {
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": query_text,
                        "gsrnamespace": 6,
                        "gsrlimit": 50,
                        "gsroffset": sroffset,
                        "prop": "imageinfo",
                        "iiprop": "url|size|mime|extmetadata|sha1",
                        "iiurlwidth": 800,
                        "format": "json",
                    }
                    resp = self.get_with_retry(COMMONS_API_URL, params=params, timeout=25)
                    resp.raise_for_status()
                    payload = resp.json()
                    pages = (payload.get("query") or {}).get("pages") or {}
                    if not pages:
                        break

                    for page_id, page_obj in pages.items():
                        if self.should_stop() or result.accepted_count >= limit:
                            break
                        infos = page_obj.get("imageinfo") or []
                        if not infos:
                            continue
                        info = infos[0]
                        mime = str(info.get("mime") or "").lower()
                        if mime not in ("image/jpeg", "image/png", "image/svg+xml", "image/webp", "image/tiff"):
                            continue

                        width = int(info.get("width") or 0)
                        height = int(info.get("height") or 0)
                        if mime != "image/svg+xml" and (width < 400 or height < 400):
                            result.rejected_count += 1
                            result.rejection_reasons["low_resolution"] += 1
                            continue

                        raw_title = str(page_obj.get("title") or "").removeprefix("File:").rsplit(".", 1)[0]
                        ext = info.get("extmetadata") or {}
                        obj_name = _strip_html((ext.get("ObjectName") or {}).get("value", ""))
                        title = (obj_name or raw_title).replace("_", " ").strip()
                        if is_junk_title(title):
                            result.rejected_count += 1
                            result.rejection_reasons["junk_or_irrelevant_title"] += 1
                            continue

                        result.found_count += 1
                        source_id = str(page_id)
                        record_id = f"wikimedia:{source_id}"
                        orig_url = str(info.get("url") or "").strip()
                        thumb_url = str(info.get("thumburl") or orig_url).strip()
                        source_url = str(info.get("descriptionurl") or f"https://commons.wikimedia.org/?curid={source_id}").strip()
                        artist = _strip_html((ext.get("Artist") or {}).get("value", ""))[:140]
                        credit = _strip_html((ext.get("Credit") or {}).get("value", ""))[:140]
                        designer = artist or credit
                        lic_short = _strip_html((ext.get("LicenseShortName") or {}).get("value", ""))
                        lic_url = _strip_html((ext.get("LicenseUrl") or {}).get("value", ""))
                        usage_terms = _strip_html((ext.get("UsageTerms") or {}).get("value", ""))
                        restrictions = _strip_html((ext.get("Restrictions") or {}).get("value", ""))
                        sha1_hex = str(info.get("sha1") or "")

                        dedup_sig = compute_dedup_signature(title, designer)
                        dup = self.dedup.check_duplicate(
                            record_id=record_id,
                            image_url=orig_url,
                            source_url=source_url,
                            dedup_signature=dedup_sig,
                        )
                        if dup:
                            result.duplicate_count += 1
                            continue

                        decision = evaluate_license(
                            media_license_raw=f"{lic_short} {usage_terms}".strip(),
                            license_url=lic_url,
                            metadata_license_raw=lic_short,
                            designer=designer,
                            source_url=source_url,
                            restrictions_raw=restrictions,
                            source_page_verified=True,
                            asset_kind="svg" if mime == "image/svg+xml" else "image",
                            evidence_extra={
                                "commons_page_id": source_id,
                                "LicenseShortName": lic_short,
                                "Restrictions": restrictions,
                            },
                        )

                        # Keep accepted AND quarantine review_sa / needs_review records cleanly for UI inspection
                        if decision.license_status == "rejected":
                            result.rejected_count += 1
                            result.rejection_reasons[decision.rejection_reason or "license_rejected"] += 1
                            continue

                        cat = classify_design_category(
                            title=title,
                            tags=[query_text],
                            hint_category="graphic_component" if mime == "image/svg+xml" else hint_cat,
                            mime=mime,
                        )
                        tags = list(dict.fromkeys([*query_text.lower().split(), mime.split("/")[-1], decision.normalized_license.lower()]))
                        movement = classify_design_movement(title, tags, move_hint)
                        if movement == "general_editorial" and move_hint:
                            movement = move_hint

                        local_path = ""
                        file_bytes = int(info.get("size") or 0)
                        content_hash = sha1_hex
                        # Download lightweight verified CC0/PD SVGs locally for Cover Lab graphic components!
                        if (
                            decision.is_production_usable
                            and mime == "image/svg+xml"
                            and file_bytes <= 250_000
                            and (existing_svgs + svgs_saved) < local_svg_cap
                        ):
                            try:
                                svg_dest = self.paths.components_dir / "wikimedia_svg" / f"wm_{source_id}.svg"
                                saved_p, dl_b, sha256 = self.storage.download_file(
                                    orig_url, svg_dest, session=self.session, max_bytes=250_000, timeout=15
                                )
                                # Sanitize check: reject SVG with embedded script tags
                                raw_svg = saved_p.read_text(encoding="utf-8", errors="ignore").lower()
                                if "<script" in raw_svg:
                                    saved_p.unlink(missing_ok=True)
                                else:
                                    local_path = str(saved_p)
                                    file_bytes = dl_b
                                    content_hash = sha256
                                    svgs_saved += 1
                                    result.downloaded_files_count += 1
                                    result.downloaded_bytes += dl_b
                            except Exception:
                                pass

                        compat = map_compatible_families(
                            design_category=cat,
                            design_movement=movement,
                            title=title,
                            tags=tags,
                            custom_family_rules=self.custom_families,
                        )
                        quality = compute_quality_score(
                            width=width,
                            height=height,
                            license_type=decision.normalized_license,
                            has_designer=bool(designer),
                            has_preview=bool(thumb_url),
                            has_local=bool(local_path),
                            title=title,
                            design_category=cat,
                        )
                        rec = DesignAssetRecord(
                            record_id=record_id,
                            source_platform=self.source_platform,
                            source_record_id=source_id,
                            title=title[:220],
                            designer=designer,
                            source_url=source_url,
                            original_image_url=orig_url,
                            preview_url=thumb_url,
                            local_file_path=local_path,
                            license_type=decision.normalized_license,
                            license_url=decision.license_url,
                            metadata_license=lic_short,
                            license_verified_at=decision.verified_at,
                            license_evidence=decision.evidence,
                            commercial_use=decision.commercial_use,
                            modifications_allowed=decision.modifications_allowed,
                            attribution_required=decision.attribution_required,
                            attribution_text=decision.attribution_text,
                            license_status=decision.license_status,
                            rejection_reason=decision.rejection_reason,
                            design_category=cat,
                            design_movement=movement,
                            graphic_component_type="svg_vector" if mime == "image/svg+xml" else "",
                            width=width,
                            height=height,
                            file_size_bytes=file_bytes,
                            content_hash=content_hash,
                            normalized_url=normalize_url(orig_url),
                            dedup_signature=dedup_sig,
                            quality_score=quality,
                            usability_status="ready" if local_path else "preview_only",
                            compatible_families=compat,
                            tags=tags[:12],
                            extra_metadata={"mime": mime, "query": query_text},
                        )
                        batch.append(rec)
                        self.dedup.register(
                            record_id=record_id,
                            image_url=orig_url,
                            content_hash=content_hash,
                            dedup_signature=dedup_sig,
                        )
                        if decision.license_status == "accepted":
                            result.accepted_count += 1
                        elif decision.license_status == "review_sa":
                            result.review_sa_count += 1
                        else:
                            result.needs_review_count += 1

                        if len(batch) >= 80:
                            self._flush_batch(batch)

                    cont = (payload.get("continue") or {}).get("gsroffset")
                    if cont is None:
                        break
                    sroffset = int(cont)
                    time.sleep(0.25)

                result.resume_cursor = {"query_idx": q_idx + 1}
                self._flush_batch(batch)
                self.db.upsert_source_status(result.to_status_dict())

            result.notes = (
                f"Per-file MediaWiki extmetadata license & Restrictions verified. "
                f"Quarantined {result.review_sa_count} CC BY-SA items to separate review queue. "
                f"Saved {existing_svgs + svgs_saved} clean SVG graphic components locally."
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
