"""Cover Lab Studio backend service orchestrating ideation, rendering, comparison, and Second Brain."""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.cover_lab.artwork_analysis import analyze_artwork
from src.cover_lab.artwork_bridge import ArtworkLibraryBridge, ArtworkRecord
from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.diversity import summarize_portfolio_diversity
from src.cover_lab.paths import CoverLabPaths, resolve_cover_lab_paths
from src.cover_lab.renderer import CoverRenderEngine
from src.cover_lab.second_brain import CoverLabSecondBrain
from src.cover_lab.sheets import build_contact_sheet, build_instagram_grid_simulation
from src.design_harvest.headline_fonts import locked_typography_keeps_headline


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _slug(text: str, max_len: int = 36) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
    return (s or "cover")[:max_len]


class CoverLabService:
    """High-level isolated service powering both Cover Lab Studio UI and batch CLI."""

    def __init__(
        self,
        *,
        paths: CoverLabPaths | None = None,
        design_system: CoverDesignSystem | None = None,
        second_brain: CoverLabSecondBrain | None = None,
        artwork_bridge: ArtworkLibraryBridge | None = None,
        output_dir: Path | None = None,
    ):
        self.paths = paths or resolve_cover_lab_paths()
        self.ds = design_system or CoverDesignSystem.load(self.paths.design_system_path)
        self.brain = second_brain or CoverLabSecondBrain(paths=self.paths)
        self.bridge = artwork_bridge or ArtworkLibraryBridge(paths=self.paths)
        self.director = CreativeDirector(self.ds)
        self.output_dir = (output_dir or (self.paths.lab_output_dir / "studio_runs")).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._engine: CoverRenderEngine | None = None
        self._design_engine: Any = None
        self._design_bridge: Any = None

    def get_design_harvest_engine(self) -> Any:
        if self._design_engine is None:
            from src.design_harvest.engine import DesignHarvestEngine
            from src.design_harvest.paths import resolve_design_library_paths

            dl_paths = resolve_design_library_paths(worktree_root=self.paths.worktree_root)
            self._design_engine = DesignHarvestEngine(paths=dl_paths)
        return self._design_engine

    def get_design_library_bridge(self) -> Any:
        if self._design_bridge is None:
            from src.design_harvest.cover_lab_bridge import DesignLibraryCoverBridge

            eng = self.get_design_harvest_engine()
            self._design_bridge = DesignLibraryCoverBridge(db=eng.db, paths=eng.paths)
        return self._design_bridge

    def _get_engine(self) -> CoverRenderEngine:
        if self._engine is None:
            self._engine = CoverRenderEngine(design_system=self.ds, paths=self.paths)
        return self._engine

    def close(self) -> None:
        if self._engine is not None:
            self._engine.close()
            self._engine = None

    def status(self) -> dict[str, Any]:
        covers = self.list_covers()
        profile = self.brain.compute_preference_profile()
        return {
            "design_system": self.ds.summary(),
            "library": self.bridge.stats(),
            "second_brain": profile.to_summary_dict(),
            "diversity": summarize_portfolio_diversity(covers, self.ds),
            "covers_count": len(covers),
            "ai_assisted_visual_enabled": False,
        }

    def list_catalog(self) -> dict[str, Any]:
        return {
            "families": [
                {
                    "id": f.id,
                    "name": f.name,
                    "tagline": f.tagline,
                    "compositions": [
                        {
                            "id": c.id,
                            "name": c.name,
                            "description": c.description,
                            "crop_mode": c.crop_mode,
                            "layering_mode": c.layering_mode,
                        }
                        for c in self.ds.compositions_for_family(f.id)
                    ],
                }
                for f in self.ds.families.values()
                if self.ds.is_selectable(f.id)
            ],
            "palettes": [
                {
                    "id": p.id,
                    "name": p.name,
                    "ground": p.ground,
                    "ink": p.ink,
                    "accent": p.accent,
                    "luminance_mode": p.luminance_mode,
                    "color_family": p.color_family,
                    "apca_ink_on_ground": p.apca_ink_on_ground,
                }
                for p in self.ds.palettes.values()
            ],
            "typography_pairings": [
                {
                    "id": t.id,
                    "name": t.name,
                    "display_family": t.display_family,
                    "accent_family": t.accent_family,
                    "meta_family": t.meta_family,
                    "license": t.license,
                }
                for t in self.ds.typography_pairings.values()
            ],
        }

    def search_artworks(self, query: str = "", artist: str = "", limit: int = 16) -> list[dict[str, Any]]:
        rows = self.bridge.search(query=query, artist=artist, local_only=False, limit=limit)
        return [r.to_dict() for r in rows]

    def _resolve_artwork(
        self,
        *,
        topic_title: str,
        description: str = "",
        artist: str = "",
        artwork_id: str = "",
        exclude_ids: set[str] | None = None,
        prefer_local: bool = False,
    ) -> ArtworkRecord:
        excluded = set(exclude_ids or set())
        if artwork_id:
            found = self.bridge.get_by_id(artwork_id)
            if found is None or not found.rights_verified:
                raise ValueError(
                    f"Requested artwork '{artwork_id}' was not found or is not rights-verified."
                )
            self.bridge.ensure_local_image(found)
            return found

        candidates = self.bridge.search(
            query=f"{topic_title} {description}".strip(),
            artist=artist,
            exclude_ids=excluded,
            local_only=prefer_local,
            limit=12,
        )
        if not candidates:
            candidates = self.bridge.search(
                query="",
                artist=artist,
                exclude_ids=excluded,
                local_only=True,
                limit=12,
            )
        if not candidates:
            candidates = self.bridge.search(query="", local_only=True, limit=12)

        for cand in candidates:
            try:
                self.bridge.ensure_local_image(cand)
                return cand
            except Exception:
                continue
        raise RuntimeError(f"Could not acquire a verified local museum image for topic: {topic_title}")

    def generate_cover(
        self,
        *,
        topic_title: str = "",
        headline: str = "",
        description: str = "",
        artist: str = "",
        artwork_id: str = "",
        family_id: str | None = None,
        composition_id: str | None = None,
        palette_id: str | None = None,
        typography_id: str | None = None,
        auto_topic: bool = False,
        variation_index: int = 0,
        inner_slide_artwork_ids: set[str] | None = None,
        prefer_local: bool = False,
        exclude_families: set[str] | None = None,
        exclude_compositions: set[str] | None = None,
        exclude_palettes: set[str] | None = None,
        use_design_library: bool = False,
    ) -> dict[str, Any]:
        topic_id = ""
        if auto_topic or not topic_title.strip():
            used = {str(c.get("brief", {}).get("topic_id") or "") for c in self.brain.recent_covers(40)}
            picked = self.bridge.pick_auto_topic(used_topic_ids=used, seed=len(self.brain.state["covers"]) + variation_index)
            topic_id = str(picked.get("topic_id") or "")
            topic_title = str(picked.get("title_en") or "Quiet Light and Form")
            if not description:
                description = str(picked.get("description_en") or "")

        recent = self.brain.recent_covers(20)
        prefs = self.brain.compute_preference_profile()
        recent_art_ids = {str(c.get("artwork_id") or "") for c in recent[-8:] if c.get("artwork_id")}
        exclude_ids = set(inner_slide_artwork_ids or set()) | (
            set() if artwork_id else (recent_art_ids | set(prefs.recent_editorial_artworks))
        )

        artwork = self._resolve_artwork(
            topic_title=topic_title,
            description=description,
            artist=artist,
            artwork_id=artwork_id,
            exclude_ids=exclude_ids,
            prefer_local=prefer_local,
        )
        return self.render_cover_for_artwork(
            artwork=artwork,
            topic_title=topic_title,
            headline=headline,
            description=description,
            topic_id=topic_id,
            family_id=family_id,
            composition_id=composition_id,
            palette_id=palette_id,
            typography_id=typography_id,
            variation_index=variation_index,
            inner_slide_artwork_ids=inner_slide_artwork_ids,
            exclude_families=exclude_families,
            exclude_compositions=exclude_compositions,
            exclude_palettes=exclude_palettes,
            use_design_library=use_design_library,
            recent=recent,
            prefs=prefs,
        )

    def render_cover_for_artwork(
        self,
        *,
        artwork: ArtworkRecord,
        topic_title: str,
        headline: str = "",
        description: str = "",
        topic_id: str = "",
        family_id: str | None = None,
        composition_id: str | None = None,
        palette_id: str | None = None,
        typography_id: str | None = None,
        variation_index: int = 0,
        inner_slide_artwork_ids: set[str] | None = None,
        exclude_families: set[str] | None = None,
        exclude_compositions: set[str] | None = None,
        exclude_palettes: set[str] | None = None,
        use_design_library: bool = False,
        recent: list[dict[str, Any]] | None = None,
        prefs: Any = None,
        output_png: Path | None = None,
        record_history: bool = True,
        history_source: str = "cover_lab",
        exclude_artwork_from_history: bool = False,
        harmony_hex: str | None = None,
        exploration_bonus: float = 0.0,
        headline_font: str | None = None,
        kicker: str = "",
    ) -> dict[str, Any]:
        """Direct and render one cover for an already-resolved, rights-verified local artwork.

        Shared by the standalone Cover Lab flow and the Carousel Studio production flow.
        ``record_history=False`` renders without touching the Second Brain history (used for
        alternative previews so unchosen options never skew the diversity memory).
        """
        if recent is None:
            recent = self.brain.recent_covers(20)
        if exclude_artwork_from_history:
            # A producer re-drawing its own cover must not be judged against that cover's
            # earlier versions (artwork reuse / visual-novelty would reject every re-render).
            recent = [c for c in recent if c.get("artwork_id") != artwork.canonical_id]
        if prefs is None:
            prefs = self.brain.compute_preference_profile()

        trimmed, vis_profile = analyze_artwork(artwork.local_path)

        brief = self.director.direct(
            topic_title=topic_title,
            artwork=artwork,
            visual_profile=vis_profile,
            description=description,
            headline_override=headline,
            topic_id=topic_id,
            forced_family_id=family_id or None,
            forced_composition_id=composition_id or None,
            forced_palette_id=palette_id or None,
            forced_typography_id=typography_id or None,
            preference_profile=prefs,
            recent_covers=recent,
            inner_slide_artwork_ids=inner_slide_artwork_ids,
            variation_index=variation_index,
            exclude_families=exclude_families,
            exclude_compositions=exclude_compositions,
            exclude_palettes=exclude_palettes,
            harmony_hex=harmony_hex,
            exploration_bonus=exploration_bonus,
            kicker=kicker,
        )

        cover_id = f"cov-{uuid.uuid4().hex[:8]}"
        filename = f"{cover_id}_{_slug(brief.family_id, 18)}_{_slug(brief.headline, 24)}.png"
        out_png = Path(output_png) if output_png is not None else self.output_dir / filename

        enrichment = None
        if use_design_library:
            try:
                pal_spec = self.ds.palettes[brief.palette_id]
                enrichment = self.get_design_library_bridge().pick_enrichment(
                    family_id=brief.family_id,
                    composition_id=brief.composition_id,
                    ground_hex=pal_spec.ground,
                    seed=f"{cover_id}|{brief.headline}",
                    variation_index=variation_index,
                    pinned_font_title=headline_font,
                )
            except Exception:
                if headline_font:
                    raise  # a pinned package font must never be swapped silently
                enrichment = None

        result = self._get_engine().render(
            brief=brief,
            artwork=artwork,
            output_png=out_png,
            visual_profile=vis_profile,
            trimmed_image=trimmed,
            recent_covers=recent,
            inner_slide_artwork_ids=inner_slide_artwork_ids,
            save_html=False,
            enrichment=enrichment,
            # A manually pinned composition is kept; occlusion repair then stays in-layout.
            allow_composition_swap=not composition_id,
        )
        # Occlusion repair may move to the family's next composition; record what rendered.
        brief = result.brief
        if enrichment is not None and record_history:
            try:
                self.get_design_library_bridge().record_cover_usage(
                    cover_id=cover_id,
                    headline=brief.headline,
                    family_id=brief.family_id,
                    enrichment=enrichment,
                )
            except Exception:
                pass

        record = {
            "cover_id": cover_id,
            "created_at": _utc_now(),
            "topic_title": topic_title,
            "headline": brief.headline,
            "family_id": brief.family_id,
            "composition_id": brief.composition_id,
            "palette_id": brief.palette_id,
            "typography_id": brief.typography_id,
            "texture_id": brief.texture_id,
            "crop_mode": brief.crop_mode,
            "headline_pattern": brief.headline_pattern,
            "artwork_id": artwork.canonical_id,
            "artist": artwork.artist,
            "artwork_title": artwork.title,
            "museum": artwork.museum,
            "dhash": result.qa_report.rendered_dhash or vis_profile.dhash,
            "render_ms": result.render_ms,
            "repair_attempts": result.repair_attempts,
            "qa_passed": result.qa_report.technical_passed,
            "qa_report": result.qa_report.to_dict(),
            "dom_metrics": result.dom_metrics,
            "output_png": str(out_png),
            "filename": filename,
            "brief": brief.to_dict(),
            "artwork": artwork.to_dict(),
            "visual_profile": vis_profile.to_dict(),
            "design_library_enrichment": enrichment.to_dict() if enrichment is not None else None,
            # Font that actually sets the headline; typography-locked compositions keep their own.
            "headline_font": (
                enrichment.font_asset.get("title")
                if enrichment is not None and enrichment.font_asset
                and not locked_typography_keeps_headline(
                    self.ds.compositions[brief.composition_id], self.ds.typography_pairings[brief.typography_id]
                )
                else None
            ),
        }
        # Save sidecar metadata JSON alongside PNG
        out_png.with_suffix(".json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        record["source"] = history_source
        if record_history:
            self.brain.record_generated_cover(
                record,
                autosave=True,
                replace_artwork_id=artwork.canonical_id if exclude_artwork_from_history else None,
            )
            record["feedback"] = self.brain.get_feedback_for_cover(cover_id)
        return record

    def generate_options_for_topic(
        self,
        *,
        topic_title: str,
        headline: str = "",
        description: str = "",
        artist: str = "",
        artwork_id: str = "",
        count: int = 4,
        prefer_local: bool = False,
    ) -> list[dict[str, Any]]:
        """Generate `count` genuinely divergent cover options for the same topic."""
        used_fams: set[str] = set()
        used_comps: set[str] = set()
        used_pals: set[str] = set()
        # Lock artwork across multi-option comparison if specified, or resolve once so options compare pure design direction
        art = self._resolve_artwork(
            topic_title=topic_title,
            description=description,
            artist=artist,
            artwork_id=artwork_id,
            prefer_local=prefer_local,
        )
        out: list[dict[str, Any]] = []
        for idx in range(max(1, min(6, count))):
            rec = self.generate_cover(
                topic_title=topic_title,
                headline=headline,
                description=description,
                artwork_id=art.canonical_id,
                variation_index=idx,
                exclude_families=used_fams,
                exclude_compositions=used_comps,
                exclude_palettes=used_pals,
            )
            used_fams.add(rec["family_id"])
            used_comps.add(rec["composition_id"])
            used_pals.add(rec["palette_id"])
            out.append(rec)
        return out

    def generate_batch(self, *, count: int = 4, prefer_local: bool = True) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for idx in range(max(1, min(12, count))):
            results.append(
                self.generate_cover(auto_topic=True, variation_index=idx, prefer_local=prefer_local)
            )
        return results

    def regenerate_cover(self, cover_id: str, *, family_id: str | None = None, palette_id: str | None = None) -> dict[str, Any]:
        existing = self.get_cover(cover_id)
        if existing is None:
            raise KeyError(f"Unknown cover_id: {cover_id}")
        return self.generate_cover(
            topic_title=str(existing.get("topic_title") or existing.get("headline") or ""),
            headline=str(existing.get("headline") or ""),
            artwork_id=str(existing.get("artwork_id") or ""),
            family_id=family_id,
            palette_id=palette_id,
            variation_index=int(time.time()) % 97,
            exclude_compositions={str(existing.get("composition_id") or "")} if not family_id else None,
        )

    def submit_feedback(
        self,
        *,
        cover_id: str,
        vote: str | None = None,
        rating: int | None = None,
        favorite: bool | None = None,
        note: str = "",
        problem_tag: str = "",
    ) -> dict[str, Any]:
        cover = self.get_cover(cover_id)
        if cover is None:
            raise KeyError(f"Unknown cover_id: {cover_id}")
        fb = self.brain.record_feedback(
            cover_id=cover_id,
            vote=vote,
            rating=rating,
            favorite=favorite,
            note=note,
            problem_tag=problem_tag,
            cover_meta=cover,
            autosave=True,
        )
        return {
            "recorded": fb,
            "cover_feedback": self.brain.get_feedback_for_cover(cover_id),
            "second_brain": self.brain.compute_preference_profile().to_summary_dict(),
        }

    def retract_feedback(self, cover_id: str) -> dict[str, Any]:
        if self.get_cover(cover_id) is None:
            raise KeyError(f"Unknown cover_id: {cover_id}")
        event = self.brain.retract_feedback(cover_id)
        return {
            "retracted": event,
            "cover_feedback": self.brain.get_feedback_for_cover(cover_id),
            "second_brain": self.brain.compute_preference_profile().to_summary_dict(),
        }

    def list_covers(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        # Include covers from Second Brain state and any prototype JSON sidecars in output_dir / prototypes
        for entry in reversed(self.brain.state.get("covers", [])):
            cid = str(entry.get("cover_id") or "")
            png = Path(str(entry.get("output_png") or ""))
            if not cid or cid in seen or not png.is_file():
                continue
            seen.add(cid)
            sidecar = png.with_suffix(".json")
            full = dict(entry)
            if sidecar.is_file():
                try:
                    full = json.loads(sidecar.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
            full["feedback"] = self.brain.get_feedback_for_cover(cid)
            items.append(full)

        # Also surface prototypes from output/cover_lab/prototypes and experimental_v2/covers if present
        for extra_dir in (
            self.paths.lab_output_dir / "experimental_v2" / "covers",
            self.paths.lab_output_dir / "prototypes",
        ):
            if extra_dir.is_dir():
                for meta_file in sorted(extra_dir.glob("*.json")):
                    try:
                        data = json.loads(meta_file.read_text(encoding="utf-8"))
                        cid = str(data.get("cover_id") or meta_file.stem)
                        png = Path(str(data.get("output_png") or meta_file.with_suffix(".png")))
                        if cid in seen or not png.is_file():
                            continue
                        seen.add(cid)
                        data["cover_id"] = cid
                        data["output_png"] = str(png)
                        data["feedback"] = self.brain.get_feedback_for_cover(cid)
                        items.append(data)
                    except (OSError, ValueError):
                        continue
        return items

    def get_cover(self, cover_id: str) -> dict[str, Any] | None:
        for item in self.list_covers():
            if item.get("cover_id") == cover_id:
                return item
        return None

    def resolve_cover_png(self, cover_id: str) -> Path | None:
        rec = self.get_cover(cover_id)
        if not rec:
            return None
        p = Path(str(rec.get("output_png") or "")).resolve()
        if not p.is_file() or p.suffix.lower() != ".png":
            return None
        allowed_roots = (
            self.output_dir.resolve(),
            (self.paths.lab_output_dir / "prototypes").resolve(),
            (self.paths.lab_output_dir / "experimental_v2" / "covers").resolve(),
        )
        if not any(p.is_relative_to(root) for root in allowed_roots):
            return None
        return p

    def render_live_grid_preview(self) -> Path:
        covers = self.list_covers()
        paths = [Path(c["output_png"]) for c in covers[:15] if Path(c["output_png"]).is_file()]
        out = self.output_dir / "_live_instagram_grid.png"
        return build_instagram_grid_simulation(paths, out, paths=self.paths)

    def render_live_contact_sheet(self) -> Path:
        covers = self.list_covers()
        items = [
            {
                "png_path": c["output_png"],
                "family_id": c.get("family_id", ""),
                "composition_id": c.get("composition_id", ""),
                "headline": c.get("headline", ""),
                "artist": c.get("artist", ""),
            }
            for c in covers[:36]
        ]
        out = self.output_dir / "_live_contact_sheet.png"
        return build_contact_sheet(items, out, paths=self.paths)
