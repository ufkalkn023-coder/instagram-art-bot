"""Google Fonts Selective Commercial-License Harvester.

Uses official `https://fonts.google.com/metadata/fonts` + `https://github.com/google/fonts`
to selectively harvest 250+ high-craft open-licensed font families (SIL OFL 1.1 / Apache-2.0 / UFL)
across Serif, Sans Serif, Condensed, Display, Grotesk, Geometric, Editorial, Monospace,
Variable Fonts, and Experimental Typography—NEVER downloading the entire Google Fonts repo.

Stores each family's font binary (.ttf) together with its verified upstream license file.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from src.design_harvest.classifier import compute_quality_score, map_compatible_families
from src.design_harvest.database import DesignAssetRecord
from src.design_harvest.dedup import compute_dedup_signature, normalize_url
from src.design_harvest.license_guard import evaluate_license
from src.design_harvest.sources.base import BaseHarvester, SourceHarvestResult

GFONTS_META_URL = "https://fonts.google.com/metadata/fonts"
GFONTS_RAW_BASE = "https://raw.githubusercontent.com/google/fonts/main"
GFONTS_CSS2_URL = "https://fonts.googleapis.com/css2"

# Editorial-priority hand-picked families guaranteed to be included first across all requested sub-styles
PRIORITY_FAMILIES: list[str] = [
    # Editorial & Display Serifs
    "Newsreader", "Source Serif 4", "Instrument Serif", "Cormorant Garamond", "Bodoni Moda",
    "Fraunces", "Playfair Display", "EB Garamond", "Libre Baskerville", "Spectral", "Cardo",
    "Crimson Pro", "Lora", "Merriweather", "Bitter", "Vollkorn", "Alegreya", "Prata",
    "Cinzel", "Marcellus", "Yeseva One", "Italiana", "Gloock", "Young Serif", "DM Serif Display",
    "DM Serif Text", "PT Serif", "Noto Serif", "Noto Serif Display", "Brygada 1918", "Castoro",
    "Gelasio", "Literata", "STIX Two Text", "Piazzolla", "Petrona", "Besley", "Bona Nova",
    "Cormorant", "Cormorant Infant", "Cormorant SC", "Imbue", "Oranienbaum", "Vidaloka",
    "Abril Fatface", "Rozha One", "Lustria", "Old Standard TT", "Sorts Mill Goudy", "Gilda Display",
    "Cormorant Upright", "Caudex", "Arapey", "Frank Ruhl Libre", "David Libre", "Baskervville",
    "Gowun Batang", "Shippori Mincho", "Zen Old Mincho", "Kaisei Decol",
    # Grotesk, Neo-Grotesk & Editorial Sans
    "Inter", "Space Grotesk", "DM Sans", "Plus Jakarta Sans", "Work Sans", "Manrope",
    "Sora", "Outfit", "Figtree", "Albert Sans", "Bricolage Grotesque", "Onest", "Hanken Grotesk",
    "Schibsted Grotesk", "Instrument Sans", "Host Grotesk", "Geist", "Public Sans", "Libre Franklin",
    "Source Sans 3", "IBM Plex Sans", "Karla", "Rubik", "Archivo", "Red Hat Display", "Red Hat Text",
    "Commissioner", "Epilogue", "Lexend", "Be Vietnam Pro", "Readex Pro", "Golos Text",
    "Wix Madefor Display", "Wix Madefor Text", "Familjen Grotesk", "Darker Grotesque",
    "Radio Canada Big", "Rethink Sans", "Anuphan", "Switzer", "Spline Sans",
    # Geometric Sans
    "Jost", "Montserrat", "Poppins", "Raleway", "Josefin Sans", "Quicksand", "Nunito",
    "Urbanist", "Questrial", "Spartan", "League Spartan", "Prompt", "Tenor Sans", "Didact Gothic",
    "Poiret One", "Gruppo", "Syncopate", "Michroma", "Julius Sans One", "Cinzel Decorative",
    "Federo", "Comfortaa", "Varela Round", "Kumbh Sans", "Chivo", "Mulish", "Lato",
    # Condensed & Poster Display
    "Anton", "Bebas Neue", "Oswald", "Barlow Condensed", "Barlow Semi Condensed", "Archivo Narrow",
    "Archivo Black", "Big Shoulders Display", "Big Shoulders Inline Display", "Big Shoulders Stencil Display",
    "Antonio", "Fjalla One", "League Gothic", "Staatliches", "Pathway Gothic One", "Teko",
    "Saira Condensed", "Saira Extra Condensed", "Sofia Sans Condensed", "Sofia Sans Extra Condensed",
    "Roboto Condensed", "IBM Plex Sans Condensed", "Encode Sans Condensed", "Open Sans Condensed",
    "Yanone Kaffeesatz", "Six Caps", "BenchNine", "Wire One", "Amatic SC", "Tulpen One",
    "Francois One", "Squada One", "Russo One", "Black Ops One", "Righteous", "Passion One",
    "Bungee", "Bungee Inline", "Bungee Shade", "Alfa Slab One", "Chonburi", "Ultra",
    # Monospace & Archival Technical
    "IBM Plex Mono", "Space Mono", "JetBrains Mono", "Fira Code", "Roboto Mono", "DM Mono",
    "Inconsolata", "Source Code Pro", "Courier Prime", "Cutive Mono", "Share Tech Mono",
    "Major Mono Display", "Red Hat Mono", "Martian Mono", "Azeret Mono", "Spline Sans Mono",
    "Geist Mono", "Chivo Mono", "Fragment Mono", "Syne Mono", "Victor Mono", "Xanh Mono",
    "PT Mono", "Ubuntu Mono", "Anonymous Pro", "Overpass Mono", "B612 Mono", "Nova Mono",
    "Sono", "Sometype Mono", "Kode Mono",
    # Experimental, Avant-Garde, Brutalist & Variable Display
    "Syne", "Unbounded", "Climate Crisis", "Silkscreen", "Press Start 2P", "VT323",
    "Chakra Petch", "Oxanium", "Orbitron", "Audiowide", "Pixelify Sans", "Workbench",
    "Micro 5", "Rubik Mono One", "Rubik Glitch", "Rubik Pixels", "Nabla", "Foldit",
    "Kablammo", "Tilt Prism", "Tilt Warp", "Tourney", "Plaster", "Monoton", "Megrim",
    "Bungee Hairline", "Geo", "Keania One", "Wallpoet", "Turret Road", "Bruno Ace SC",
    "Michroma", "Syne Tactile", "DotGothic16", "Zen Dots", "Krona One", "Syncopate",
    "Shrikhand", "Modak", "Bagel Fat One", "Gasoek One", "Moirai One", "Jacquard 12",
    "Jacquard 24", "Coral Pixels", "Bytesized", "Doto", "Tiny5", "Jersey 10", "Jersey 25",
    "Special Elite", "Reenie Beanie", "Caveat", "Instrument Serif", "Pinyon Script", "Italianno",
    "Cormorant Unsc", "Cinzel", "UnifrakturMaguntia", "Pirata One", "Grenze Gotisch",
]


def _slugify_google_font(family: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", family.lower())


def _classify_typography_character(meta: dict[str, Any]) -> str:
    name = str(meta.get("family") or "").lower()
    cat = str(meta.get("category") or "").lower()
    axes = [a.get("tag", "") for a in (meta.get("axes") or []) if isinstance(a, dict)]
    tags: list[str] = []
    if cat:
        tags.append(cat.replace(" ", "_"))
    if axes:
        tags.append("variable_font")
    if any(k in name for k in ("condensed", "narrow", "compressed", "gothic", "anton", "bebas", "oswald", "shoulders", "caps", "staatliches")):
        tags.append("condensed")
    if any(k in name for k in ("grotesk", "grotesque", "inter", "archivo", "schibsted", "hanken", "familjen", "work sans")):
        tags.append("grotesk")
    if any(k in name for k in ("jost", "futura", "spartan", "montserrat", "poppins", "josefin", "geometric", "urbanist", "questrial")):
        tags.append("geometric")
    if any(k in name for k in ("mono", "code", "courier", "console", "typewriter")):
        tags.append("monospace")
    if any(k in name for k in ("serif", "garamond", "bodoni", "baskerville", "newsreader", "fraunces", "playfair", "cormorant", "literata", "spectral")):
        tags.append("editorial_serif")
    if any(k in name for k in ("syne", "unbounded", "pixel", "glitch", "prism", "warp", "monoton", "plaster", "climate", "silkscreen", "doto", "jacquard", "bungee", "nabla")):
        tags.append("experimental")
    return ", ".join(dict.fromkeys(tags)) or "sans_serif"


class GoogleFontsHarvester(BaseHarvester):
    source_platform = "google_fonts"
    display_name = "Google Fonts (OFL / Apache-2.0)"
    api_requirements = "No API key required (official metadata + github.com/google/fonts)"

    def _select_curated_families(self, catalog: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        by_name = {str(item.get("family", "")).lower(): item for item in catalog if item.get("family")}
        selected: list[dict[str, Any]] = []
        seen: set[str] = set()

        def _is_latin_usable(item: dict[str, Any]) -> bool:
            subsets = set(item.get("subsets") or [])
            return "latin" in subsets

        # 1. Add all hand-picked priority editorial families first
        for pname in PRIORITY_FAMILIES:
            key = pname.lower()
            if key in by_name and key not in seen and _is_latin_usable(by_name[key]):
                selected.append(by_name[key])
                seen.add(key)
            if len(selected) >= limit:
                return selected

        # 2. Fill remaining quota with balanced high-craft variable & category-diverse families
        # Sort by popularity (lower popularity rank = more widely vetted, plus variable font bonus)
        remaining = [
            item
            for item in catalog
            if str(item.get("family", "")).lower() not in seen
            and _is_latin_usable(item)
            and str(item.get("category", "")).lower() in ("serif", "sans serif", "display", "monospace")
        ]
        remaining.sort(
            key=lambda x: (
                0 if x.get("axes") else 1,
                int(x.get("popularity") or 9999),
            )
        )
        for item in remaining:
            if len(selected) >= limit:
                break
            selected.append(item)
            seen.add(str(item.get("family", "")).lower())
        return selected

    def _resolve_repo_license_and_ttf(self, family: str, axes: list[dict[str, Any]]) -> dict[str, Any] | None:
        slug = _slugify_google_font(family)
        # Check official google/fonts directories: ofl/ (95%+), apache/, ufl/
        for lic_dir, lic_file, lic_label in (
            ("ofl", "OFL.txt", "SIL Open Font License 1.1"),
            ("apache", "LICENSE.txt", "Apache-2.0"),
            ("ufl", "UFL.txt", "Ubuntu Font License"),
        ):
            lic_url = f"{GFONTS_RAW_BASE}/{lic_dir}/{slug}/{lic_file}"
            try:
                r = self.get_with_retry(lic_url, timeout=12, max_retries=2)
                if r.status_code == 200 and len(r.text) > 100:
                    # Also resolve actual TTF URL via official Google Fonts CSS2 API (TTF user-agent returns direct .ttf URL!)
                    css_resp = self.session.get(
                        GFONTS_CSS2_URL,
                        params={"family": family},
                        headers={"User-Agent": "Mozilla/5.0 (compatible; ArtfolioFontFetcher/1.0)"},
                        timeout=12,
                    )
                    ttf_urls = re.findall(r"url\((https://fonts\.gstatic\.com/[^)]+\.(?:ttf|otf))\)", css_resp.text)
                    return {
                        "slug": slug,
                        "license_dir": lic_dir,
                        "license_file": lic_file,
                        "license_label": lic_label,
                        "license_url": lic_url,
                        "license_text": r.text,
                        "ttf_url": ttf_urls[0] if ttf_urls else "",
                        "repo_url": f"https://github.com/google/fonts/tree/main/{lic_dir}/{slug}",
                    }
            except Exception:
                continue
        return None

    def _process_one_family(self, meta: dict[str, Any], download_binary: bool) -> dict[str, Any]:
        family = str(meta.get("family") or "").strip()
        slug = _slugify_google_font(family)
        record_id = f"gfont:{slug}"
        axes = meta.get("axes") or []

        resolved = self._resolve_repo_license_and_ttf(family, axes)
        if not resolved:
            return {"status": "rejected", "reason": "license_file_not_found_in_google_fonts_repo", "family": family}

        decision = evaluate_license(
            media_license_raw=resolved["license_label"],
            license_url=resolved["license_url"],
            metadata_license_raw=resolved["license_label"],
            designer=str(meta.get("designers") or ""),
            source_url=resolved["repo_url"],
            source_page_verified=True,
            asset_kind="font",
            evidence_extra={"github_license_url": resolved["license_url"], "license_dir": resolved["license_dir"]},
        )
        if not decision.is_production_usable:
            return {"status": "rejected", "reason": decision.rejection_reason or "license_rejected", "family": family}

        fam_dir = self.paths.fonts_dir / slug
        fam_dir.mkdir(parents=True, exist_ok=True)
        # Always save verified license file alongside font
        lic_path, lic_bytes, _ = self.storage.write_bytes_atomic(
            fam_dir / resolved["license_file"],
            resolved["license_text"].encode("utf-8"),
        )
        downloaded_files = 1
        downloaded_bytes = lic_bytes
        local_font_path = ""
        font_sha = ""
        font_bytes = 0

        if download_binary and resolved.get("ttf_url") and self.storage.can_store(5 * 1024 * 1024):
            ext = ".otf" if resolved["ttf_url"].lower().endswith(".otf") else ".ttf"
            safe_file = f"{slug}-Regular{ext}"
            try:
                saved, fsize, fsha = self.storage.download_file(
                    resolved["ttf_url"],
                    fam_dir / safe_file,
                    session=self.session,
                    max_bytes=8 * 1024 * 1024,
                    timeout=20,
                )
                local_font_path = str(saved)
                font_bytes = fsize
                font_sha = fsha
                downloaded_files += 1
                downloaded_bytes += fsize
            except Exception:
                pass

        designers = meta.get("designers") or []
        designer_str = ", ".join(designers) if isinstance(designers, list) else str(designers)
        typo_char = _classify_typography_character(meta)
        tags = [t.strip() for t in typo_char.split(",") if t.strip()] + ["google_fonts", decision.normalized_license.lower()]
        if axes:
            tags.extend([f"axis:{a.get('tag')}" for a in axes if isinstance(a, dict) and a.get("tag")])

        compat = map_compatible_families(
            design_category="font_family",
            design_movement="editorial_typography",
            title=family,
            tags=tags,
            typography_character=typo_char,
            custom_family_rules=self.custom_families,
        )
        quality = compute_quality_score(
            license_type=decision.normalized_license,
            has_designer=bool(designer_str),
            has_preview=bool(resolved.get("ttf_url")),
            has_local=bool(local_font_path),
            title=family,
            design_category="font_family",
        )
        source_url = f"https://fonts.google.com/specimen/{family.replace(' ', '+')}"
        rec = DesignAssetRecord(
            record_id=record_id,
            source_platform=self.source_platform,
            source_record_id=slug,
            title=family,
            designer=designer_str,
            source_url=source_url,
            original_image_url=resolved.get("ttf_url", ""),
            preview_url=source_url,
            local_file_path=local_font_path,
            license_type=decision.normalized_license,
            license_url=decision.license_url,
            metadata_license=decision.normalized_license,
            license_verified_at=decision.verified_at,
            license_evidence=decision.evidence,
            commercial_use=True,
            modifications_allowed=True,
            attribution_required=False,
            attribution_text="",
            license_status=decision.license_status,
            design_category="font_family",
            design_movement="editorial_typography",
            typography_character=typo_char,
            composition_features={
                "category": meta.get("category", ""),
                "axes": axes,
                "subsets": meta.get("subsets", []),
                "popularity": meta.get("popularity"),
                "license_file_local": str(lic_path),
            },
            file_size_bytes=font_bytes,
            content_hash=font_sha,
            normalized_url=normalize_url(source_url),
            dedup_signature=compute_dedup_signature(family, designer_str),
            quality_score=quality,
            usability_status="ready" if local_font_path else "metadata_only",
            compatible_families=compat,
            tags=list(dict.fromkeys(tags)),
            extra_metadata={
                "repo_url": resolved["repo_url"],
                "license_file_local": str(lic_path),
                "is_variable": bool(axes),
                "category": meta.get("category", ""),
            },
        )
        return {
            "status": "accepted",
            "record": rec,
            "downloaded_files": downloaded_files,
            "downloaded_bytes": downloaded_bytes,
        }

    def harvest(self, *, limit: int = 260, resume: bool = True, download_binaries: bool = True) -> SourceHarvestResult:
        t0 = time.perf_counter()
        result = SourceHarvestResult(
            source_platform=self.source_platform,
            display_name=self.display_name,
            api_requirements=self.api_requirements,
        )
        self._merge_prior_counters(result, resume=resume)

        try:
            resp = self.get_with_retry(GFONTS_META_URL, timeout=25)
            resp.raise_for_status()
            text = resp.text.lstrip()
            if text.startswith(")]}'"):
                text = text[4:]
            payload = json.loads(text)
            catalog = payload.get("familyMetadataList") or []
            selected = self._select_curated_families(catalog, limit=limit + 30)

            to_fetch: list[dict[str, Any]] = []
            for meta in selected:
                slug = _slugify_google_font(str(meta.get("family") or ""))
                rid = f"gfont:{slug}"
                if resume and rid in self.dedup.seen_record_ids:
                    result.duplicate_count += 1
                    continue
                to_fetch.append(meta)
                if len(to_fetch) >= limit:
                    break

            batch: list[DesignAssetRecord] = []
            # Use polite small thread pool (6 workers) to verify licenses & download TTFs quickly
            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = {pool.submit(self._process_one_family, m, download_binaries): m for m in to_fetch}
                for fut in as_completed(futs):
                    if self.should_stop():
                        result.connection_status = "stopped"
                        break
                    result.found_count += 1
                    try:
                        outcome = fut.result()
                    except Exception as exc:
                        result.rejected_count += 1
                        result.rejection_reasons[f"fetch_error:{type(exc).__name__}"] += 1
                        continue
                    if outcome["status"] == "accepted":
                        rec: DesignAssetRecord = outcome["record"]
                        batch.append(rec)
                        self.dedup.register(
                            record_id=rec.record_id,
                            image_url=rec.source_url,
                            content_hash=rec.content_hash,
                            dedup_signature=rec.dedup_signature,
                        )
                        result.accepted_count += 1
                        result.downloaded_files_count += int(outcome["downloaded_files"])
                        result.downloaded_bytes += int(outcome["downloaded_bytes"])
                        if len(batch) >= 25:
                            self._flush_batch(batch)
                    else:
                        result.rejected_count += 1
                        result.rejection_reasons[outcome.get("reason", "rejected")] += 1

            self._flush_batch(batch)
            result.notes = "Verified SIL OFL / Apache-2.0 / UFL license files directly from github.com/google/fonts and stored alongside TTF binaries."
            result.resume_cursor = {"selected_checked": len(selected)}
        except InterruptedError:
            result.connection_status = "stopped"
        except Exception as exc:
            result.connection_status = "error"
            result.last_error = f"{type(exc).__name__}: {exc}"

        result.elapsed_seconds = round(time.perf_counter() - t0, 2)
        self.db.upsert_source_status(result.to_status_dict())
        return result
