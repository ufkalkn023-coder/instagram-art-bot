"""Thin adapter that lets the Carousel Studio render covers with the Cover Lab design system.

The Studio keeps its own artwork selection, copy, preflight, editorial gate, and approval
flow. This adapter only turns the Studio's already-selected, rights-verified cover artwork
into a Cover Lab cover (Creative Director + render engine + Design Library) and writes it as
the package's ``slide_01_cover.jpg``. Any failure is raised to the caller, which keeps the
legacy Pillow cover as the safe fallback.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image

logger = logging.getLogger(__name__)

COVER_ENGINE_COVER_LAB = "cover_lab"
COVER_ENGINE_LEGACY = "legacy"
SELECTION_KEYS = ("family_id", "composition_id", "palette_id", "typography_id", "headline_font")
_REQUIRED_MODULES = ("playwright", "scipy", "numpy")
MAX_COVER_OPTIONS = 6


COVER_EXPLORATION_ENV = "ARTFOLIO_COVER_EXPLORATION"
DEFAULT_COVER_EXPLORATION = 0.20


def cover_exploration_bonus() -> float:
    """Exploration cap for alternative covers; set ARTFOLIO_COVER_EXPLORATION=0 to turn it off."""
    raw = os.environ.get(COVER_EXPLORATION_ENV, "").strip()
    if not raw:
        return DEFAULT_COVER_EXPLORATION
    try:
        return max(0.0, min(0.65, float(raw)))
    except ValueError:
        return DEFAULT_COVER_EXPLORATION


def cover_lab_dependencies_missing() -> list[str]:
    """Return the Cover Lab runtime modules that are not importable in this interpreter."""
    return [name for name in _REQUIRED_MODULES if importlib.util.find_spec(name) is None]


def _first_text(art: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = art.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def studio_artwork_to_record(art: dict[str, Any]) -> Any:
    """Convert a Studio artwork dict into a Cover Lab ``ArtworkRecord``."""
    from src.cover_lab.artwork_bridge import ArtworkRecord

    image_path = _first_text(art, "image_path", "path")
    if not image_path or not Path(image_path).is_file():
        raise FileNotFoundError("Cover artwork has no readable local image.")
    return ArtworkRecord(
        canonical_id=_first_text(art, "canonical_id", "id", "artwork_id") or Path(image_path).stem,
        title=_first_text(art, "title"),
        artist=_first_text(art, "artist", "artist_display"),
        date_display=_first_text(art, "date", "date_text", "year"),
        museum=_first_text(art, "museum", "source", "institution"),
        museum_url=_first_text(art, "source_url", "artwork_url", "museum_url"),
        image_url=_first_text(art, "image_url"),
        local_path=Path(image_path),
        rights_status=_first_text(art, "rights_status"),
        medium=_first_text(art, "medium"),
        movement_style=_first_text(art, "movement", "style"),
    )


def _artwork_ids(artworks: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for art in artworks:
        for key in ("canonical_id", "id", "artwork_id"):
            value = art.get(key)
            if value and str(value).strip():
                ids.add(str(value).strip())
    return ids


class StudioCoverDesigner:
    """Renders Studio covers with Cover Lab while sharing its Second Brain and Design Library."""

    def __init__(self, cover_lab_service: Any = None, *, use_design_library: bool = True):
        self._service = cover_lab_service
        self.use_design_library = use_design_library

    @property
    def service(self) -> Any:
        if self._service is None:
            from src.cover_lab.studio_service import CoverLabService

            self._service = CoverLabService()
        return self._service

    def close(self) -> None:
        if self._service is not None:
            self._service.close()

    def catalog(self) -> dict[str, Any]:
        return self.service.list_catalog()

    def validate_selection(self, selection: dict[str, Any]) -> dict[str, str]:
        """Keep only known design-system ids; unknown ids are rejected, not silently dropped."""
        ds = self.service.ds
        known = {
            "family_id": ds.families,
            "composition_id": ds.compositions,
            "palette_id": ds.palettes,
            "typography_id": ds.typography_pairings,
        }
        clean: dict[str, str] = {}
        for key in SELECTION_KEYS:
            raw = selection.get(key)
            if raw is None or not str(raw).strip():
                continue
            value = str(raw).strip()
            if key == "headline_font":
                # Pinned design-library headline font: must exist and pass the sans-only pool rule.
                self.service.get_design_library_bridge().find_headline_font(value)
                clean[key] = value
                continue
            if value not in known[key]:
                raise ValueError(f"Unknown Cover Lab {key}: {value}")
            if key in {"family_id", "composition_id"} and not ds.is_selectable(value):
                raise ValueError(f"Cover Lab {key} {value} is disabled by owner decision (K2, 2026-12-09).")
            clean[key] = value
        comp_id = clean.get("composition_id")
        fam_id = clean.get("family_id")
        if comp_id and fam_id and ds.compositions[comp_id].family_id != fam_id:
            raise ValueError("composition_id does not belong to family_id.")
        return clean

    def render(
        self,
        *,
        cover_artwork: dict[str, Any],
        headline: str,
        topic: dict[str, Any] | None,
        inner_artworks: list[dict[str, Any]],
        output_jpg: Path,
        selection: dict[str, Any] | None = None,
        variation_index: int = 0,
        exclude_families: set[str] | None = None,
        record_history: bool = True,
        harmony_hex: str | None = None,
        exploration_bonus: float = 0.0,
    ) -> dict[str, Any]:
        """Render one Cover Lab cover to ``output_jpg`` and return its ``cover_design`` record."""
        started = time.perf_counter()
        pinned = self.validate_selection(selection or {})
        artwork = studio_artwork_to_record(cover_artwork)
        inner_ids = _artwork_ids(inner_artworks)
        if artwork.canonical_id in inner_ids:
            raise ValueError("The cover artwork cannot appear on an inner slide.")
        topic = topic or {}
        topic_title = str(topic.get("title_en") or headline or "").strip()
        description = str(topic.get("description_en") or topic.get("summary_en") or "").strip()
        with tempfile.TemporaryDirectory(prefix="studio_cover_lab_") as scratch:
            png_path = Path(scratch) / "cover.png"
            record = self.service.render_cover_for_artwork(
                artwork=artwork,
                topic_title=topic_title,
                headline=headline,
                description=description,
                topic_id=str(topic.get("id") or topic.get("topic_id") or ""),
                family_id=pinned.get("family_id"),
                composition_id=pinned.get("composition_id"),
                palette_id=pinned.get("palette_id"),
                typography_id=pinned.get("typography_id"),
                variation_index=variation_index,
                inner_slide_artwork_ids=inner_ids,
                exclude_families=exclude_families,
                use_design_library=self.use_design_library,
                output_png=png_path,
                record_history=record_history,
                history_source="carousel_studio",
                exclude_artwork_from_history=True,
                harmony_hex=harmony_hex,
                exploration_bonus=exploration_bonus,
                headline_font=pinned.get("headline_font"),
                # Curated and series topics may name a cover subtitle (e.g. the topic term
                # when the cover work is by a follower); otherwise the director derives one.
                kicker=str(topic.get("cover_kicker") or "").strip(),
            )
            output_jpg.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(png_path) as rendered:
                rendered.convert("RGB").save(output_jpg, format="JPEG", quality=93, optimize=True)
        qa = record.get("qa_report") or {}
        brief = record.get("brief") or {}
        return {
            "engine": COVER_ENGINE_COVER_LAB,
            "selection_mode": "manual" if pinned else "auto",
            "cover_id": record.get("cover_id"),
            "family_id": record.get("family_id"),
            "composition_id": record.get("composition_id"),
            "palette_id": record.get("palette_id"),
            "typography_id": record.get("typography_id"),
            "headline_font": record.get("headline_font"),
            "texture_id": record.get("texture_id"),
            "crop_mode": record.get("crop_mode"),
            "headline": record.get("headline"),
            "kicker": (record.get("brief") or {}).get("kicker"),
            "subline": (record.get("brief") or {}).get("subline"),
            "qa_passed": bool(record.get("qa_passed")),
            "qa_checks": qa.get("technical_checks") or {},
            "repair_attempts": record.get("repair_attempts"),
            "render_ms": int(round((time.perf_counter() - started) * 1000)),
            "rationale": brief.get("scoring_rationale") or {},
            "exploration_bonus": float(
                ((brief.get("scoring_rationale") or {}).get("composition_scores") or {}).get("exploration_bonus", 0.0)
            ),
            "differentiation_note": brief.get("differentiation_note") or "",
            "design_library_assets": [
                item.get("title")
                for item in ((record.get("design_library_enrichment") or {}).get("assets_used") or [])
                if isinstance(item, dict)
            ],
        }

    def render_options(
        self,
        *,
        cover_artwork: dict[str, Any],
        headline: str,
        topic: dict[str, Any] | None,
        inner_artworks: list[dict[str, Any]],
        target_dir: Path,
        count: int = 4,
        current_family: str | None = None,
        harmony_hex: str | None = None,
    ) -> list[dict[str, Any]]:
        """Render up to ``count`` alternative covers, each from a different design family.

        The Creative Director still ranks every option for this artwork and story; excluding
        already-shown families only forces the next best fitting family, never a random one.
        Options are previews and never enter the Second Brain history until chosen.
        """
        count = max(1, min(int(count), MAX_COVER_OPTIONS))
        target_dir.mkdir(parents=True, exist_ok=True)
        shown: set[str] = {current_family} if current_family else set()
        options: list[dict[str, Any]] = []
        for idx in range(count):
            option_id = f"opt-{idx + 1}"
            out = target_dir / f"{option_id}.jpg"
            try:
                design = self.render(
                    cover_artwork=cover_artwork,
                    headline=headline,
                    topic=topic,
                    inner_artworks=inner_artworks,
                    output_jpg=out,
                    variation_index=idx + 1,
                    exclude_families=set(shown),
                    record_history=False,
                    harmony_hex=harmony_hex,
                    # opt-1 stays the pure preference pick; later options may explore.
                    exploration_bonus=cover_exploration_bonus() if idx >= 1 else 0.0,
                )
            except Exception as error:  # keep other options usable
                logger.warning("cover_lab_option_failed index=%s error_type=%s", idx, type(error).__name__)
                continue
            design["option_id"] = option_id
            design["filename"] = out.name
            shown.add(str(design.get("family_id")))
            options.append(design)
        return options
