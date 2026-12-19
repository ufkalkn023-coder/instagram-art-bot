"""File-backed CarouselStudioService: package state, generation, and review actions."""

from __future__ import annotations

import copy
import functools
import hashlib
import io
import json
import os
import shutil
import logging
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4


from src.carousel_caption import format_carousel_caption
from src.carousel_copy import (
    CarouselCopyBundle,
    build_carousel_copy_bundle,
    build_curatorial_caption_bundle,
)
from src.carousel_design import (
    ARTFOLIO_COVER_PALETTES,
    PALETTES,
    VALID_COVER_TEMPLATES,
    VALID_SLIDE_STYLES,
    CoverTemplate,
    PaletteMode,
    SlideStyle,
    render_cover_slide,
)
from src.carousel_policy import MAX_TOTAL_SLIDES
from src.carousel_preflight import MIN_CAROUSEL_ARTWORKS, run_carousel_preflight
from src.cover_headline_editor import (
    CoverAlignmentError,
    generate_cover_headline,
    review_cover_alignment,
    sync_headline_grounding_to_selection,
)
from src.curatorial_selector import suggest_replacement_artwork
from src.curatorial_topics import V2_COVER_FAMILIES, discover_topics
from src.editorial_preference_suggestions import suggest_editorial_preferences
from src.editorial_quality_gate import evaluate_editorial_quality
from src.editorial_story_similarity import detect_story_similarity
from src.grid_preview import render_instagram_grid
from src.model_usage import active_guard, default_guard, use_guard
from src.production_metrics import stage
from src.caption_fact_check import check_caption_facts
from src.publish_gate import (
    MIN_OVERRIDE_REASON_CHARS,
    approval_blockers,
    approvability,
    evaluate_publish_gate,
    gate_rule_version,
    review_state,
    stale_gate_results,
    stamp_rule_version,
)
from src.studio.review_feedback import StudioReviewFeedback, normalize_rejection_reasons
from src.studio.cover_lab_adapter import (
    COVER_ENGINE_COVER_LAB,
    COVER_ENGINE_LEGACY,
    SELECTION_KEYS,
    cover_lab_dependencies_missing,
)
from src.studio.common import (
    BUFFER_TARGET_DAYS,
    MAX_GENERATE_COUNT,
    PREVIOUS_COVER_FILENAME,
    DraftGenerator,
    LocalArtworksProvider,
    OnApproveCallback,
    OnWithdrawCallback,
    PublishedIdsProvider,
    ReplacementProvider,
    StudioError,
    _call_with_supported_kwargs,
    _utc_now_iso,
    _validate_package_id,
    _validate_slide_filename,
)
from src.studio.timeline_slide import append_timeline_slide, manifest_info_slides
from src.studio.rendering import (
    _cover_kwargs_from_topic,
    _render_slides_into,
    _review_cover_style,
    _validate_cover_image_file,
)
from src.studio.storage import (
    _atomic_write_json,
    _bundle_from_dict,
    _bundle_to_dict,
    _cover_snapshot_from_manifest,
    _normalize_artwork_metadata,
    _preflight_to_dict,
    _require_matching_revision,
    _stage_file_copy,
)

logger = logging.getLogger(__name__)
COVER_OPTIONS_DIRNAME = "cover_options"
COVER_OPTIONS_INDEX = "options.json"



def _inner_slides_after_legacy_rerender(
    previous: dict[str, Any], render_inner_indices: set[int] | None, artwork_count: int
) -> dict[str, Any] | None:
    """Keep the inner-slide record truthful when the library flag is off for a re-render."""
    if render_inner_indices is None:
        return None  # every inner slide is legacy again: no record, as before the library
    if not render_inner_indices:
        return previous
    record = copy.deepcopy(previous)
    for entry in record.get("slides", []):
        if entry.get("index") in render_inner_indices and entry.get("index", 0) <= artwork_count:
            entry.update(engine="legacy", design_id=None, qa_issues=[], attempts=[], fallback_reason="flag_off")
    return record


RECENT_INNER_PACKAGES = 6


def _recent_inner_designs(manifests: Sequence[Mapping[str, Any]], *, limit: int = RECENT_INNER_PACKAGES) -> dict[str, int]:
    """Design use in the latest non-rejected packages with library inner slides (freshness hint)."""
    with_inner = [
        m for m in manifests
        if isinstance(m.get("inner_slides"), dict) and m.get("status") != "rejected"
    ]
    with_inner.sort(key=lambda m: str(m.get("created_at") or ""), reverse=True)
    counts: dict[str, int] = {}
    for m in with_inner[:limit]:
        for slide in m["inner_slides"].get("slides", []):
            design = slide.get("design_id") if isinstance(slide, dict) else None
            if design:
                counts[design] = counts.get(design, 0) + 1
    return counts


def _inner_palette_hex(name: str | None) -> str | None:
    """Background hex of the inner-slide palette, used as a cover harmony hint (or None)."""
    from src.carousel_design import PALETTES_V2

    palette = PALETTES_V2.get(name) if name else None  # type: ignore[call-overload]
    if palette is None:
        return None
    r, g, b = palette.background
    return f"#{r:02X}{g:02X}{b:02X}"



def _model_budgeted(method):
    """Run a Studio action under the shared model budget (ledger, monthly cap, call limits).

    Reuses an active guard (AutonomousProducer); otherwise a fresh guard per action on the
    shared default ledger, so the Studio "Gemini metni kullan" path can never call a model
    outside the budget protection.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if active_guard() is not None:
            return method(self, *args, **kwargs)
        with use_guard(default_guard()):
            return method(self, *args, **kwargs)

    return wrapper


DECISION_ORIGINS = frozenset({"user", "autopilot"})


def _start_model_package() -> None:
    guard = active_guard()
    if guard is not None:
        guard.start_package()


def _mark_manual_copy(manifest: dict[str, Any], fields: list[str]) -> None:
    """Hand-written viewer copy is never ready until approval re-validates it."""
    manifest["manual_copy"] = {"edited_at": _utc_now_iso(), "fields": fields, "revalidated": False}


def _record_model_copy(manifest: dict[str, Any], *, used_model: bool, requested: bool, fallback: str | None) -> None:
    """A caption regeneration replaces earlier copy; keep the model audit truthful."""
    manifest.pop("manual_copy", None)
    audit = manifest.get("selection_audit")
    if not isinstance(audit, dict):
        audit = {}
        manifest["selection_audit"] = audit
    model = dict(audit.get("model") or {})
    model.update({
        "requested": requested,
        "used": used_model,
        "provider": "existing_gemini" if requested else None,
        "fallback_reason": None if used_model else (fallback or "model_not_used"),
    })
    audit["model"] = model
    audit["copy_origin"] = "existing_gemini" if used_model else "offline_template"

# A hand-picked draft (Artfolio Studio app): cover plus inner works.
def used_artwork_ids(packages: Iterable[Mapping[str, Any]]) -> set[str]:
    """Works a new package may not reuse: every work of a draft or approved package, cover included.

    The spec writer reads the same set, so a pinned spec never names a work that generate()
    would refuse (422 pinned_selection_failed stops the whole autopilot run).
    """
    seen: set[str] = set()
    for pkg in packages:
        if pkg.get("status") not in {"draft", "approved"}:
            continue
        items = list(pkg.get("artworks") or [])
        if isinstance(pkg.get("cover_artwork"), dict):
            items.append(pkg["cover_artwork"])
        for art in items:
            for key in ("id", "canonical_id", "artwork_id"):
                if art.get(key) and str(art[key]).strip():
                    seen.add(str(art[key]).strip())
    return seen


def manifest_artwork_ids(studio_dir: Path | str) -> set[str]:
    """used_artwork_ids() over the manifests on disk, without starting a StudioService."""
    found = []
    for path in sorted((Path(studio_dir) / "packages").glob("*/manifest.json")):
        try:
            found.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return used_artwork_ids(found)


PINNED_MIN = 4
PINNED_MAX = MAX_TOTAL_SLIDES  # cover + featured works, the Instagram API carousel ceiling

class CarouselStudioService:
    """File-backed state and atomic operations for the local Carousel Studio."""

    def __init__(
        self,
        studio_dir: Path | str,
        *,
        draft_generator: DraftGenerator | None = None,
        published_ids_provider: PublishedIdsProvider | None = None,
        on_approve: OnApproveCallback | None = None,
        on_withdraw: OnWithdrawCallback | None = None,
        replacement_provider: ReplacementProvider | None = None,
        local_artworks_provider: LocalArtworksProvider | None = None,
        next_scheduled_slot: str | None = None,
        last_published: dict[str, Any] | None = None,
        error_state: str | None = None,
        buffer_target: int = BUFFER_TARGET_DAYS,
        cover_designer: Any | None = None,
        review_feedback: StudioReviewFeedback | None = None,
    ):
        self.studio_dir = Path(studio_dir).resolve()
        self.packages_dir = self.studio_dir / "packages"
        self.packages_dir.mkdir(parents=True, exist_ok=True)
        self._draft_generator = draft_generator
        self._published_ids_provider = published_ids_provider or (lambda: set())
        self._on_approve = on_approve
        self._on_withdraw = on_withdraw
        self._replacement_provider = replacement_provider
        self._local_artworks_provider = local_artworks_provider
        self._next_scheduled_slot = next_scheduled_slot
        self._last_published = copy.deepcopy(last_published)
        self._error_state = error_state
        self.buffer_target = buffer_target
        self._cover_designer = cover_designer
        self._review_feedback = review_feedback
        self._lock = threading.RLock()
        self._list_cache: tuple[tuple[Any, ...], list[dict[str, Any]]] | None = None

    def release_render_resources(self) -> None:
        """Close long-lived render resources (Cover Lab browser); reopened lazily on demand."""
        close = getattr(self._cover_designer, "close", None)
        if callable(close):
            close()

    # ------------------------------------------------------------------ Cover Lab
    def _apply_cover_design(
        self,
        cover_path: Path,
        *,
        cover_artwork: dict[str, Any] | None,
        headline: str,
        topic: dict[str, Any] | None,
        artworks: list[dict[str, Any]],
        request: dict[str, Any] | None,
        inner_palette: str | None = None,
    ) -> dict[str, Any] | None:
        """Overwrite the legacy cover at ``cover_path`` with a Cover Lab cover when requested.

        Returns the ``cover_design`` manifest record, or ``None`` when no designer is wired
        (old behaviour). The legacy Pillow cover already on disk is the safe fallback: it is
        only replaced after Cover Lab has fully rendered and passed technical QA.
        """
        if self._cover_designer is None:
            return None
        engine = str((request or {}).get("engine") or COVER_ENGINE_COVER_LAB)
        if engine == COVER_ENGINE_LEGACY:
            return {"engine": COVER_ENGINE_LEGACY, "selection_mode": "manual"}
        if cover_artwork is None:
            return {
                "engine": COVER_ENGINE_LEGACY,
                "fallback_reason": "Cover Lab needs a separate cover artwork; legacy cover kept.",
            }
        selection = {k: (request or {}).get(k) for k in SELECTION_KEYS if (request or {}).get(k)}
        staged = cover_path.with_name(f".cover_lab_{uuid4().hex[:8]}.jpg")
        try:
            # A kept design can fail QA for a new headline (e.g. a single-word last line after
            # edit_copy). The legacy cover crops the work and never passes the contain policy, so
            # first retry in the same family with the composition free (the renderer may use the
            # family's other compositions), then with no selection at all.
            attempts = [selection]
            if selection.get("composition_id"):
                attempts.append({k: v for k, v in selection.items() if k != "composition_id"})
            if selection:
                attempts.append({})
            for index, attempt in enumerate(attempts):
                design = self._cover_designer.render(
                    cover_artwork=cover_artwork,
                    headline=headline,
                    topic=topic,
                    inner_artworks=artworks,
                    output_jpg=staged,
                    selection=attempt,
                    harmony_hex=_inner_palette_hex(inner_palette),
                )
                if design.get("qa_passed"):
                    if index:
                        design["selection_retry"] = {"requested": dict(selection), "used": dict(attempt)}
                    break
            if not design.get("qa_passed"):
                failed = sorted(k for k, ok in (design.get("qa_checks") or {}).items() if not ok)
                raise RuntimeError("Cover Lab technical QA failed: " + ", ".join(failed))
            staged.replace(cover_path)
            return design
        except Exception as error:
            logger.warning("cover_lab_render_fallback error_type=%s", type(error).__name__)
            fallback: dict[str, Any] = {
                "engine": COVER_ENGINE_LEGACY,
                "fallback_reason": f"{type(error).__name__}: {str(error)[:240]}",
            }
            if selection:
                fallback["requested_selection"] = selection
            return fallback
        finally:
            staged.unlink(missing_ok=True)

    def cover_design_status(self) -> dict[str, Any]:
        missing = cover_lab_dependencies_missing()
        return {
            "enabled": self._cover_designer is not None and not missing,
            "configured": self._cover_designer is not None,
            "missing_dependencies": missing,
        }

    def cover_design_catalog(self) -> dict[str, Any]:
        if self._cover_designer is None:
            raise StudioError(503, "Cover Lab is not enabled for this Studio.")
        return self._cover_designer.catalog()

    def _cover_options_dir(self, package_id: str) -> Path:
        return self._package_dir(package_id) / COVER_OPTIONS_DIRNAME

    def generate_cover_options(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._cover_designer is None:
            raise StudioError(503, "Cover Lab is not enabled for this Studio.")
        raw_count = payload.get("count", 4)
        if type(raw_count) is not int or not (1 <= raw_count <= 6):
            raise StudioError(400, "count must be an integer between 1 and 6.")
        with self._lock:
            manifest = self._load_manifest(package_id)
            if manifest.get("status") != "draft":
                raise StudioError(409, "Kapak alternatifleri yalnızca taslaklar için üretilebilir.")
            cover_artwork = manifest.get("cover_artwork")
            if not isinstance(cover_artwork, dict):
                raise StudioError(409, "Bu taslakta ayrı bir kapak eseri yok; Cover Lab kullanılamaz.")
            bundle = manifest.get("copy_bundle") or {}
            headline = str(bundle.get("cover_headline") or manifest.get("theme_title") or "")
            current = manifest.get("cover_design") or {}
            options_dir = self._cover_options_dir(package_id)
            tmp_dir = options_dir.with_name(f".{COVER_OPTIONS_DIRNAME}_tmp_{uuid4().hex[:8]}")
            try:
                options = self._cover_designer.render_options(
                    cover_artwork=cover_artwork,
                    headline=headline,
                    topic=manifest.get("topic") if isinstance(manifest.get("topic"), dict) else None,
                    inner_artworks=list(manifest.get("artworks", [])),
                    target_dir=tmp_dir,
                    count=raw_count,
                    current_family=str(current.get("family_id") or "") or None,
                    harmony_hex=_inner_palette_hex(str(manifest.get("palette") or "") or None),
                )
                index = {"revision": manifest.get("revision", 1), "options": options}
                _atomic_write_json(tmp_dir / COVER_OPTIONS_INDEX, index)
                if options_dir.exists():
                    shutil.rmtree(options_dir)
                tmp_dir.rename(options_dir)
            finally:
                if tmp_dir.exists():
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            return self._public_cover_options(package_id, index)

    def _public_cover_options(self, package_id: str, index: dict[str, Any]) -> dict[str, Any]:
        stamp = uuid4().hex[:6]
        options = []
        for opt in index.get("options", []):
            item = dict(opt)
            item["url"] = f"/api/packages/{package_id}/cover-options/{opt['filename']}?v={stamp}"
            options.append(item)
        return {"revision": index.get("revision"), "options": options}

    def _load_cover_options(self, package_id: str) -> dict[str, Any]:
        index_path = self._cover_options_dir(package_id) / COVER_OPTIONS_INDEX
        if not index_path.is_file():
            raise StudioError(404, "Bu taslak için kapak alternatifi yok.")
        return json.loads(index_path.read_text(encoding="utf-8"))

    def get_cover_option_path(self, package_id: str, filename: str) -> Path:
        _validate_slide_filename(filename)
        path = self._cover_options_dir(package_id) / filename
        if not path.is_file():
            raise StudioError(404, "Kapak alternatifi bulunamadı.")
        return path

    def select_cover_option(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        option_id = str(payload.get("option_id") or "").strip()
        with self._lock:
            index = self._load_cover_options(package_id)
            option = next((o for o in index.get("options", []) if o.get("option_id") == option_id), None)
            if option is None:
                raise StudioError(404, "Kapak alternatifi bulunamadı.")
            request = {"engine": COVER_ENGINE_COVER_LAB}
            request.update({k: option.get(k) for k in SELECTION_KEYS if option.get(k)})
            return self.update_style(
                package_id,
                {"cover_design": request, **({"revision": payload["revision"]} if "revision" in payload else {})},
            )

    def _package_dir(self, package_id: str) -> Path:
        safe_id = _validate_package_id(package_id)
        return self.packages_dir / safe_id

    def package_slides_dir(self, package_id: str) -> Path:
        return self._package_dir(package_id) / "slides"

    def _manifest_path(self, package_id: str) -> Path:
        return self._package_dir(package_id) / "manifest.json"

    def _load_manifest(self, package_id: str) -> dict[str, Any]:
        manifest = self._manifest_path(package_id)
        if not manifest.is_file():
            raise StudioError(404, f"Package not found: {package_id}")
        return json.loads(manifest.read_text(encoding="utf-8"))

    def _published_ids(self) -> set[str]:
        return {str(pid).strip() for pid in self._published_ids_provider() if str(pid).strip()}

    def _previous_cover_path(
        self,
        package_id: str,
        entry: dict[str, Any] | None = None,
    ) -> Path | None:
        pkg_dir = self._package_dir(package_id).resolve()
        if entry is not None:
            raw_name = entry.get("filename")
            if raw_name is not None and raw_name != PREVIOUS_COVER_FILENAME:
                return None
        candidate = (pkg_dir / PREVIOUS_COVER_FILENAME).resolve()
        if candidate.parent != pkg_dir:
            return None
        return candidate

    def _load_all_manifests(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not self.packages_dir.exists():
            return items
        for child in sorted(self.packages_dir.iterdir()):
            manifest = child / "manifest.json"
            if child.is_dir() and manifest.is_file():
                try:
                    raw = json.loads(manifest.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(raw, dict):
                    items.append(raw)
        return items

    def _evaluate_story_similarity(
        self,
        manifest: Mapping[str, Any],
        *,
        past_manifests: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        candidates = (
            self._load_all_manifests()
            if past_manifests is None
            else past_manifests
        )
        eligible_past = [
            item
            for item in candidates
            if isinstance(item, Mapping) and item.get("status") != "rejected"
        ]
        report = detect_story_similarity(manifest, eligible_past)
        return report.to_dict()

    def _public_package(
        self,
        pkg: dict[str, Any],
        *,
        all_manifests: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        result = copy.deepcopy(pkg)
        pkg_id = result["id"]
        result["gate_rule_status"] = {"rule_version": gate_rule_version(), "stale": stale_gate_results(pkg)}
        result["approvability"] = approvability(pkg)
        version = result.get("revision", 1)
        result["slide_urls"] = [
            f"/api/packages/{pkg_id}/slides/{name}?v={version}"
            for name in result.get("slides", [])
        ]
        result.setdefault("slide_style", "auto")
        cover_lab_active = (pkg.get("cover_design") or {}).get("engine") == COVER_ENGINE_COVER_LAB
        if not cover_lab_active and (alternative := _review_cover_style(pkg)):
            template, palette = alternative
            result["review_cover"] = {
                "template": template,
                "palette": palette,
                "url": f"/api/packages/{pkg_id}/review-cover?v={version}",
            }
        prev = result.pop("previous_cover", None)
        if pkg.get("status") == "draft" and isinstance(prev, dict):
            prev_template = prev.get("cover_template")
            prev_path = self._previous_cover_path(pkg_id, prev)
            if (
                isinstance(prev_template, str)
                and prev_template in VALID_COVER_TEMPLATES
                and prev_path is not None
                and prev_path.is_file()
            ):
                result["previous_cover"] = {
                    "cover_template": prev_template,
                    "cover_palette": str(prev.get("cover_palette") or result.get("palette") or "light"),
                    "cover_headline": str(prev.get("cover_headline") or ""),
                    "revision": prev.get("revision"),
                    "saved_at": prev.get("saved_at"),
                    "url": f"/api/packages/{pkg_id}/previous-cover?v={version}",
                }
                prev_design = prev.get("cover_design")
                if isinstance(prev_design, dict) and prev_design.get("engine") == COVER_ENGINE_COVER_LAB:
                    result["previous_cover"]["cover_design_family"] = prev_design.get("family_id")
        result["story_similarity"] = self._evaluate_story_similarity(
            pkg,
            past_manifests=all_manifests,
        )
        # Fresh on every read so edited copy is checked before approval (offline, cheap).
        result["caption_fact_check"] = check_caption_facts(pkg).to_dict()
        saved_review = result.pop("cover_alignment", None)
        if saved_review:
            try:
                fingerprint, _ = self._cover_alignment_input(pkg)
            except (StudioError, OSError):
                fingerprint = None
            if fingerprint == saved_review["fingerprint"]:
                result["cover_alignment"] = saved_review["report"]
            else:
                result["cover_alignment_stale"] = True
        if isinstance(result.get("cover_headline_editor"), dict):
            current_headline = str(
                (result.get("copy_bundle") or {}).get("cover_headline")
                or result.get("theme_title")
                or ""
            )
            result["cover_headline_editor"] = sync_headline_grounding_to_selection(
                result["cover_headline_editor"],
                result.get("artworks", []),
                cover_artwork=result.get("cover_artwork"),
                current_headline=current_headline,
            )
        return result

    def get_previous_cover(self, package_id: str) -> bytes:
        with self._lock:
            package = self._load_manifest(package_id)
            if package.get("status") != "draft":
                raise StudioError(404, "No previous cover is available.")
            prev = package.get("previous_cover")
            if not isinstance(prev, dict):
                raise StudioError(404, "No previous cover is available.")
            prev_path = self._previous_cover_path(package_id, prev)
            if prev_path is None or not prev_path.is_file():
                raise StudioError(404, "No previous cover is available.")
            return prev_path.read_bytes()

    def render_review_cover(self, package_id: str) -> bytes:
        with self._lock:
            package = self._load_manifest(package_id)
            style = _review_cover_style(package)
            if style is None:
                raise StudioError(404, "No review cover is available.")
            template, palette = style
            bundle = _bundle_from_dict(package["copy_bundle"])
            image = render_cover_slide(
                [package["cover_artwork"]],
                bundle.cover_headline or package["theme_title"],
                template=template,
                palette=palette,
                handle=package.get("handle") or "@artfolio.db",
            )
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=92, optimize=True)
            return output.getvalue()

    def _evaluate_editorial_quality(
        self,
        manifest: dict[str, Any],
        slide_paths: list[Path],
        *,
        preflight_passed: bool,
    ) -> dict[str, Any] | None:
        topic = manifest.get("topic")
        if not isinstance(topic, dict) or not topic:
            # Without a topic there is no story to check the works against; such a
            # package can be reviewed but never reaches publishable status.
            return {
                "passed": False,
                "ready_for_publish": False,
                "score": 0,
                "editorial_score": 0,
                "technical_score": 0,
                "checks": {"topic_defined": False},
                "blocking_reasons": [
                    "topic_defined: Package has no curatorial topic, so artwork relevance cannot be verified / "
                    "Paketin konusu yok; eserlerin konuyla iliskisi dogrulanamaz."
                ],
                "warnings": [],
                "artwork_relevance": [],
                "rule_version": gate_rule_version(),
            }
        cover_artwork = manifest.get("cover_artwork")
        report = evaluate_editorial_quality(
            topic=topic,
            artworks=manifest.get("artworks", []),
            caption_en=str(manifest.get("caption") or ""),
            cover_family=str(manifest.get("cover_template") or "hero_triptych"),
            palette=str(manifest.get("cover_palette") or manifest.get("palette") or "light"),
            cover_headline=(manifest.get("copy_bundle") or {}).get("cover_headline"),
            # The subtitle the reader sees: Cover Lab renders the topic kicker on the cover.
            cover_subtitle=((manifest.get("copy_bundle") or {}).get("cover_subtitle")
                            or (manifest.get("cover_design") or {}).get("kicker")),
            cover_artwork=cover_artwork if isinstance(cover_artwork, dict) else None,
            slide_paths=slide_paths,
            technical_preflight_passed=preflight_passed,
            selection_audit=manifest.get("selection_audit") if isinstance(manifest.get("selection_audit"), dict) else None,
        )
        return stamp_rule_version(report.to_dict())

    def list_topics(
        self,
        *,
        category: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        if type(limit) is not int or not (1 <= limit <= 200):
            raise StudioError(400, "limit must be an integer between 1 and 200.")
        local_artworks = self._local_artworks_provider() if self._local_artworks_provider else []
        raw_topics = discover_topics(local_artworks, category=category or None, limit=limit)
        formatted: list[dict[str, Any]] = []
        for topic in raw_topics:
            item = dict(topic)
            item.setdefault("topic_id", "")
            item.setdefault("title_en", "")
            item.setdefault("title_tr", item.get("title_en", ""))
            item.setdefault("category", "")
            item.setdefault("description_en", "")
            item.setdefault("description_tr", "")
            item.setdefault("editorial_score", 0)
            item.setdefault("verification_status", "needs_verification")
            item.setdefault("cover_family", "editorial_split")
            item.setdefault("palette", "warm_ivory")
            item.setdefault("estimated_slides", 6)
            item.setdefault("potential_sources", [])
            formatted.append(item)
        return formatted

    def render_grid_preview(self, *, cols: int = 3, rows: int = 3) -> bytes:
        with self._lock:
            packages = [p for p in self.list_packages() if p.get("status") != "rejected"]
            cover_paths: list[Path] = []
            for pkg in packages:
                slides = pkg.get("slides") or []
                if not slides:
                    continue
                candidate = self.package_slides_dir(pkg["id"]) / slides[0]
                if candidate.is_file():
                    cover_paths.append(candidate)
                if len(cover_paths) >= cols * rows:
                    break
            grid_image = render_instagram_grid(cover_paths, cols=cols, rows=rows)
            buf = io.BytesIO()
            grid_image.save(buf, format="JPEG", quality=90, optimize=True)
            return buf.getvalue()

    def _packages_signature(self) -> tuple[Any, ...]:
        """Cheap fingerprint of every manifest (name, mtime, size) plus the gate rule version."""
        entries: list[tuple[str, int, int]] = []
        if self.packages_dir.exists():
            for child in sorted(self.packages_dir.iterdir()):
                try:
                    stat = (child / "manifest.json").stat()
                except OSError:
                    continue
                entries.append((child.name, stat.st_mtime_ns, stat.st_size))
        return (gate_rule_version(), tuple(entries))

    def list_packages(self) -> list[dict[str, Any]]:
        # Story similarity compares every package with every other one, so the
        # list is rebuilt only when a manifest changes on disk.
        with self._lock:
            signature = self._packages_signature()
            if self._list_cache is not None and self._list_cache[0] == signature:
                return copy.deepcopy(self._list_cache[1])
            items = self._build_package_list()
            self._list_cache = (signature, items)
            return copy.deepcopy(items)

    def _build_package_list(self) -> list[dict[str, Any]]:
        with self._lock:
            manifests = self._load_all_manifests()
            items: list[dict[str, Any]] = []
            for raw in manifests:
                try:
                    items.append(self._public_package(raw, all_manifests=manifests))
                except (KeyError, TypeError, ValueError):
                    continue
            items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
            return items

    def get_package(self, package_id: str) -> dict[str, Any]:
        with self._lock:
            return self._public_package(self._load_manifest(package_id))

    def get_slide_path(self, package_id: str, filename: str) -> Path:
        safe_id = _validate_package_id(package_id)
        safe_name = _validate_slide_filename(filename)
        slides_dir = self.package_slides_dir(safe_id).resolve()
        candidate = (slides_dir / safe_name).resolve()
        if candidate.parent != slides_dir or not candidate.is_file():
            raise StudioError(404, "Slide image not found.")
        return candidate

    def get_preference_suggestions(self) -> dict[str, Any]:
        with self._lock:
            return suggest_editorial_preferences(self.packages_dir).to_dict()

    def _cover_alignment_input(self, manifest: dict[str, Any]) -> tuple[str, list[Path]]:
        paths = [self.get_slide_path(manifest["id"], name) for name in manifest["slides"]]
        content = {
            "headline": (manifest.get("copy_bundle") or {}).get("cover_headline")
            or manifest.get("theme_title"),
            "topic": manifest.get("topic"),
            "cover_artwork": manifest.get("cover_artwork"),
            "artworks": manifest.get("artworks"),
            "renders": [(path.name, path.stat().st_mtime_ns) for path in paths],
        }
        fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        return fingerprint, paths

    @_model_budgeted
    def assess_cover_alignment(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("use_gemini") is not True:
            raise StudioError(400, "Editoryal inceleme için Gemini kullanımı gerekli.")
        with self._lock:
            manifest = self._load_manifest(package_id)
            revision = manifest.get("revision", 1)
            if manifest.get("status") != "draft" or payload.get("revision") != revision:
                raise StudioError(409, "Taslak değişti. İnceleme ekranını yenileyin.")
            fingerprint, paths = self._cover_alignment_input(manifest)
            if (manifest.get("cover_alignment") or {}).get("fingerprint") == fingerprint:
                return self._public_package(manifest)
            headline = (manifest.get("copy_bundle") or {}).get("cover_headline") or manifest.get("theme_title") or ""
            try:
                report = review_cover_alignment(
                    headline,
                    manifest.get("topic") or {},
                    manifest.get("artworks") or [],
                    paths,
                    cover_artwork=manifest.get("cover_artwork"),
                )
            except CoverAlignmentError as exc:
                raise StudioError(422, str(exc)) from exc
            manifest["cover_alignment"] = {"fingerprint": fingerprint, "report": report}
            manifest["updated_at"] = _utc_now_iso()
            manifest["revision"] = revision + 1
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            packages = self.list_packages()
            approved = [p for p in packages if p.get("status") == "approved"]
            drafts = [p for p in packages if p.get("status") == "draft"]
            rejected = [p for p in packages if p.get("status") == "rejected"]
            return {
                "approved_count": len(approved),
                "buffer_target": self.buffer_target,
                "draft_count": len(drafts),
                "rejected_count": len(rejected),
                "next_scheduled_slot": self._next_scheduled_slot,
                "last_published": copy.deepcopy(self._last_published),
                "error": self._error_state,
                "packages": packages,
                "preference_suggestions": self.get_preference_suggestions(),
                "cover_design": self.cover_design_status(),
            }

    def _create_draft_package(
        self,
        *,
        use_gemini: bool,
        theme_title: str = "",
        topic_id: str | None = None,
        cover_template: CoverTemplate | None = None,
        palette: PaletteMode | None = None,
        slide_style: SlideStyle = "auto",
        exclude_ids: set[str] | None = None,
        pinned_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if self._draft_generator is None:
            raise StudioError(
                503,
                "No draft generator is configured. Start the studio with a draft generator.",
            )
        if cover_template is not None and cover_template not in VALID_COVER_TEMPLATES:
            raise StudioError(400, f"Unsupported cover template: {cover_template}")
        if palette is not None and palette not in PALETTES:
            raise StudioError(400, f"Unsupported palette: {palette}")
        if slide_style not in VALID_SLIDE_STYLES:
            raise StudioError(400, f"Unsupported slide_style: {slide_style}")

        raw = _call_with_supported_kwargs(
            self._draft_generator,
            use_gemini=use_gemini,
            theme_title=theme_title,
            topic_id=topic_id,
            exclude_ids=set(exclude_ids or ()),
            **({"pinned_ids": list(pinned_ids)} if pinned_ids else {}),
        )
        artworks = [_normalize_artwork_metadata(dict(a)) for a in raw.get("artworks", [])]
        if not artworks:
            raise StudioError(500, "Draft generator returned zero artworks.")

        resolved_cover = str(
            cover_template or raw.get("cover_template") or raw.get("cover_family") or "hero_triptych"
        )
        resolved_palette = str(palette or raw.get("palette") or "light")
        resolved_slide_style = str(raw.get("slide_style") or slide_style or "auto")
        if resolved_cover not in VALID_COVER_TEMPLATES:
            raise StudioError(400, f"Unsupported cover template: {resolved_cover}")
        if resolved_palette not in PALETTES:
            raise StudioError(400, f"Unsupported palette: {resolved_palette}")
        if resolved_slide_style not in VALID_SLIDE_STYLES:
            raise StudioError(400, f"Unsupported slide_style: {resolved_slide_style}")

        topic = raw.get("topic") if isinstance(raw.get("topic"), dict) else None
        resolved_theme = str(
            raw.get("theme_title")
            or (topic.get("title_en") if topic else "")
            or theme_title
            or "Works from Museum Collections"
        )
        title_tr = str(raw.get("title_tr") or (topic.get("title_tr") if topic else "") or "")
        caption_tr = str(raw.get("caption_tr") or "")

        raw_bundle = raw.get("copy_bundle")
        cover_artwork = raw.get("cover_artwork")
        raw_headline_editor = raw.get("cover_headline_editor")
        headline_editor: dict[str, Any] | None = (
            copy.deepcopy(raw_headline_editor)
            if isinstance(raw_headline_editor, dict)
            else None
        )
        if headline_editor is None and use_gemini and raw_bundle is None:
            headline_editor = generate_cover_headline(
                topic,
                artworks,
                cover_artwork=cover_artwork,
                allow_gemini=True,
            )

        if isinstance(raw_bundle, CarouselCopyBundle):
            bundle = raw_bundle
        elif isinstance(raw_bundle, dict):
            bundle = _bundle_from_dict(raw_bundle)
        elif topic is not None:
            copy_result = build_curatorial_caption_bundle(
                topic,
                artworks,
                allow_gemini=use_gemini,
                headline_editor=headline_editor,
            )
            bundle = copy_result.bundle
            if not caption_tr:
                caption_tr = copy_result.caption_tr
            if not title_tr:
                title_tr = copy_result.title_tr
        else:
            bundle = build_carousel_copy_bundle(
                artworks,
                theme_title=resolved_theme,
                allow_gemini=use_gemini,
            )

        if headline_editor is not None and raw_bundle is None:
            if (
                headline_editor.get("status") == "grounded"
                and str(headline_editor.get("headline_en") or "").strip()
            ):
                bundle = replace(bundle, cover_headline=str(headline_editor["headline_en"]).strip())
        if headline_editor is not None:
            headline_editor = sync_headline_grounding_to_selection(
                headline_editor,
                artworks,
                cover_artwork=cover_artwork,
                current_headline=bundle.cover_headline or resolved_theme,
            )
        handle = str(raw.get("handle") or "@artfolio.db")
        package_id = f"pkg-{uuid4().hex[:8]}"
        pkg_dir = self._package_dir(package_id)
        slides_dir = pkg_dir / "slides"
        tmp_slides = pkg_dir / f".slides_tmp_{uuid4().hex[:8]}"

        inner_slides: dict[str, Any] = {}
        try:
            with stage("slide_render"):
                slide_names = _render_slides_into(
                    artworks,
                    headline=bundle.cover_headline or resolved_theme,
                    cover_template=resolved_cover,  # type: ignore[arg-type]
                    palette=resolved_palette,  # type: ignore[arg-type]
                    handle=handle,
                    target_dir=tmp_slides,
                    slide_style=resolved_slide_style,  # type: ignore[arg-type]
                    topic=topic,
                    cover_artwork=cover_artwork,
                    inner_slides_out=inner_slides,
                    recent_inner_designs=_recent_inner_designs(self._load_all_manifests()),
                )
            with stage("cover_render"):
                cover_design = self._apply_cover_design(
                    tmp_slides / slide_names[0],
                    cover_artwork=cover_artwork,
                    headline=bundle.cover_headline or resolved_theme,
                    topic=topic,
                    artworks=artworks,
                    request=raw.get("cover_design") if isinstance(raw.get("cover_design"), dict) else None,
                    inner_palette=str(resolved_palette or "") or None,
                )
            caption = str(raw.get("caption") or format_carousel_caption(bundle, artworks))
            with stage("timeline_slide"):  # #99: last slide for single-artist topics, when it qualifies
                timeline_record = append_timeline_slide(
                    slide_names, tmp_slides, topic=topic, cover_artwork=cover_artwork,
                    artworks=artworks, caption=caption,
                )
            staged_paths = [tmp_slides / name for name in slide_names]
            with stage("technical_qa"):
                preflight = run_carousel_preflight(
                    staged_paths,
                    caption,
                    artworks,
                    self._published_ids(),
                    cover_artwork=cover_artwork,
                )
            now = _utc_now_iso()
            manifest: dict[str, Any] = {
                "id": package_id,
                "status": "draft",
                "theme_title": resolved_theme,
                "title_tr": title_tr,
                "cover_template": resolved_cover,
                "palette": resolved_palette,
                "slide_style": resolved_slide_style,
                "handle": handle,
                "artworks": artworks,
                "copy_bundle": _bundle_to_dict(bundle),
                "caption": caption,
                "caption_tr": caption_tr,
                "slides": slide_names,
                "preflight": _preflight_to_dict(preflight),
                "use_gemini": use_gemini,
                "sync_ready": False,
                "created_at": now,
                "updated_at": now,
                "approved_at": None,
                "replaced_by": None,
                "revision": 1,
            }
            if cover_artwork is not None:
                manifest["cover_artwork"] = cover_artwork
            if cover_design is not None:
                manifest["cover_design"] = cover_design
            if inner_slides:
                manifest["inner_slides"] = inner_slides
            manifest["timeline_slide"] = {k: v for k, v in timeline_record.items() if k in ("added", "reason")}
            if timeline_record.get("added"):
                manifest["info_slides"] = manifest_info_slides(timeline_record)
            if headline_editor is not None:
                manifest["cover_headline_editor"] = headline_editor
            if isinstance(raw.get("selection_audit"), dict):
                manifest["selection_audit"] = copy.deepcopy(raw["selection_audit"])
            if isinstance(raw.get("research_context"), dict):
                manifest["research_context"] = copy.deepcopy(raw["research_context"])
            if isinstance(raw.get("library_origin"), str) and raw["library_origin"].strip():
                manifest["library_origin"] = raw["library_origin"].strip()
            else:
                origins = {
                    str(item.get("library_origin") or "").strip()
                    for item in ([cover_artwork, *artworks] if cover_artwork is not None else artworks)
                    if isinstance(item, dict) and str(item.get("library_origin") or "").strip()
                }
                if len(origins) == 1:
                    manifest["library_origin"] = next(iter(origins))
                elif len(origins) > 1:
                    manifest["library_origin"] = "mixed"
            if topic is not None:
                manifest["topic"] = copy.deepcopy(topic)
            with stage("editorial_qa"):
                editorial = self._evaluate_editorial_quality(
                    manifest,
                    staged_paths,
                    preflight_passed=preflight.passed,
                )
                if editorial is not None:
                    manifest["editorial_quality"] = editorial
                existing_manifests = self._load_all_manifests()
                manifest["story_similarity"] = self._evaluate_story_similarity(
                    manifest,
                    past_manifests=existing_manifests,
                )
            tmp_slides.rename(slides_dir)
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest, all_manifests=existing_manifests)
        except Exception:
            if pkg_dir.exists():
                shutil.rmtree(pkg_dir, ignore_errors=True)
            raise

    @_model_budgeted
    def generate_drafts(
        self,
        *,
        count: int = 1,
        use_gemini: bool = False,
        theme_title: str = "",
        topic_id: str | None = None,
        cover_template: CoverTemplate | None = None,
        palette: PaletteMode | None = None,
        slide_style: SlideStyle = "auto",
        pinned_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if not isinstance(use_gemini, bool):
            raise StudioError(400, "use_gemini must be a boolean.")
        if type(count) is not int or not (1 <= count <= MAX_GENERATE_COUNT):
            raise StudioError(400, f"count must be an integer between 1 and {MAX_GENERATE_COUNT}.")
        if pinned_ids is not None:
            if count != 1 or not topic_id:
                raise StudioError(400, "pinned_ids needs count=1 and a topic_id.")
            if not PINNED_MIN <= len(pinned_ids) <= PINNED_MAX:
                raise StudioError(400, f"pinned_ids must name {PINNED_MIN} to {PINNED_MAX} works.")
            dupes = sorted({aid for aid in pinned_ids if pinned_ids.count(aid) > 1})
            if dupes:
                raise StudioError(400, f"pinned_ids repeats a work: {', '.join(dupes)}")
        with self._lock:
            seen_ids = used_artwork_ids(self.list_packages())
            generated: list[dict[str, Any]] = []
            for _ in range(count):
                _start_model_package()
                pkg = self._create_draft_package(
                    use_gemini=use_gemini,
                    theme_title=theme_title,
                    topic_id=topic_id,
                    cover_template=cover_template,
                    palette=palette,
                    slide_style=slide_style,
                    exclude_ids=set(seen_ids),
                    pinned_ids=pinned_ids,
                )
                generated.append(pkg)
                gen_items = list(pkg.get("artworks", []))
                if isinstance(pkg.get("cover_artwork"), dict):
                    gen_items.append(pkg["cover_artwork"])
                for art in gen_items:
                    for key in ("id", "canonical_id", "artwork_id"):
                        if art.get(key) and str(art[key]).strip():
                            seen_ids.add(str(art[key]).strip())
            return generated

    def _commit_package_files(
        self,
        package_id: str,
        *,
        tmp_slides: Path,
        updated: dict[str, Any],
        tmp_prev_cover: Path | None = None,
    ) -> None:
        pkg_dir = self._package_dir(package_id)
        slides_dir = pkg_dir / "slides"
        backup_slides = pkg_dir / f".slides_bak_{uuid4().hex[:8]}"
        prev_cover_path = pkg_dir / PREVIOUS_COVER_FILENAME
        backup_prev_cover = pkg_dir / f".previous_cover_bak_{uuid4().hex[:8]}.jpg"
        moved_slides_backup = False
        moved_prev_backup = False
        replaced_slides = False
        replaced_prev_cover = False

        try:
            if slides_dir.exists():
                slides_dir.rename(backup_slides)
                moved_slides_backup = True
            if tmp_prev_cover is not None and prev_cover_path.exists():
                prev_cover_path.rename(backup_prev_cover)
                moved_prev_backup = True

            tmp_slides.rename(slides_dir)
            replaced_slides = True
            if tmp_prev_cover is not None:
                tmp_prev_cover.rename(prev_cover_path)
                replaced_prev_cover = True
            _atomic_write_json(self._manifest_path(package_id), updated)
        except Exception:
            if replaced_slides and slides_dir.exists():
                shutil.rmtree(slides_dir, ignore_errors=True)
            if moved_slides_backup and backup_slides.exists():
                backup_slides.rename(slides_dir)
            if replaced_prev_cover and prev_cover_path.exists():
                prev_cover_path.unlink(missing_ok=True)
            if moved_prev_backup and backup_prev_cover.exists():
                backup_prev_cover.rename(prev_cover_path)
            raise
        finally:
            if backup_slides.exists():
                shutil.rmtree(backup_slides, ignore_errors=True)
            if backup_prev_cover.exists():
                backup_prev_cover.unlink(missing_ok=True)

    def _atomic_rerender_package(
        self,
        package_id: str,
        *,
        artworks: list[dict[str, Any]],
        cover_template: CoverTemplate,
        palette: PaletteMode,
        bundle: CarouselCopyBundle,
        manifest: dict[str, Any],
        slide_style: SlideStyle | None = None,
        caption_override: str | None = None,
        caption_tr_override: str | None = None,
        theme_title_override: str | None = None,
        render_cover: bool = True,
        render_inner_indices: set[int] | None = None,
        skip_slide_render: bool = False,
        per_slide_styles: dict[int, SlideStyle] | None = None,
        cover_palette_override: PaletteMode | None = None,
        record_previous_cover: bool = False,
        cover_design_request: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pkg_dir = self._package_dir(package_id)
        slides_dir = pkg_dir / "slides"
        effective_slide_style: SlideStyle = (
            slide_style
            if slide_style is not None
            else str(manifest.get("slide_style") or "auto")  # type: ignore[assignment]
        )
        topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else None
        cover_palette = cover_palette_override or manifest.get("cover_palette")
        if cover_template in ARTFOLIO_COVER_PALETTES:
            allowed = ARTFOLIO_COVER_PALETTES[cover_template]
            if cover_palette not in allowed:
                cover_palette = palette if palette in allowed else allowed[0]
        elif render_cover and not skip_slide_render:
            cover_palette = (
                cover_palette_override
                if cover_palette_override and cover_palette_override != palette
                else None
            )
        caption = (
            caption_override
            if caption_override is not None
            else format_carousel_caption(bundle, artworks)
        )

        if skip_slide_render:
            slide_names = list(manifest.get("slides", []))
            staged_paths = [slides_dir / name for name in slide_names]
            preflight = run_carousel_preflight(
                staged_paths,
                caption,
                artworks,
                self._published_ids(),
                cover_artwork=manifest.get("cover_artwork"),
            )
            updated = copy.deepcopy(manifest)
            updated["artworks"] = artworks
            updated["cover_template"] = cover_template
            updated["palette"] = palette
            if cover_palette:
                updated["cover_palette"] = cover_palette
            else:
                updated.pop("cover_palette", None)
            updated["slide_style"] = effective_slide_style
            updated["copy_bundle"] = _bundle_to_dict(bundle)
            updated["caption"] = caption
            if caption_tr_override is not None:
                updated["caption_tr"] = caption_tr_override
            if theme_title_override is not None:
                updated["theme_title"] = theme_title_override
            if isinstance(updated.get("cover_headline_editor"), dict):
                updated["cover_headline_editor"] = sync_headline_grounding_to_selection(
                    updated["cover_headline_editor"],
                    artworks,
                    cover_artwork=updated.get("cover_artwork"),
                    current_headline=bundle.cover_headline or str(updated.get("theme_title") or ""),
                )
            updated["preflight"] = _preflight_to_dict(preflight)
            editorial = self._evaluate_editorial_quality(
                updated,
                staged_paths,
                preflight_passed=preflight.passed,
            )
            if editorial is not None:
                updated["editorial_quality"] = editorial
            updated["story_similarity"] = self._evaluate_story_similarity(updated)
            updated["updated_at"] = _utc_now_iso()
            updated["revision"] = int(manifest.get("revision", 1)) + 1
            if updated.get("status") == "approved":
                updated["status"] = "draft"
                updated["sync_ready"] = False
                updated["approved_at"] = None
            _atomic_write_json(self._manifest_path(package_id), updated)
            return self._public_package(updated)

        tmp_slides = pkg_dir / f".slides_tmp_{uuid4().hex[:8]}"
        tmp_prev_cover: Path | None = None
        inner_slides: dict[str, Any] = {}
        previous_inner = manifest.get("inner_slides") if isinstance(manifest.get("inner_slides"), dict) else None

        try:
            slide_names = _render_slides_into(
                artworks,
                headline=bundle.cover_headline or str(manifest.get("theme_title") or ""),
                cover_template=cover_template,
                palette=palette,
                handle=str(manifest.get("handle") or "@artfolio.db"),
                target_dir=tmp_slides,
                slide_style=effective_slide_style,
                topic=topic,
                cover_artwork=manifest.get("cover_artwork"),
                cover_palette=cover_palette,
                existing_slides_dir=slides_dir if slides_dir.exists() else None,
                render_cover=render_cover,
                render_inner_indices=render_inner_indices,
                per_slide_styles=per_slide_styles,
                inner_slides_out=inner_slides,
                previous_inner_slides=previous_inner,
                recent_inner_designs=_recent_inner_designs(
                    [m for m in self._load_all_manifests() if m.get("id") != package_id]
                ),
            )
            cover_design: dict[str, Any] | None = None
            if render_cover:
                request = cover_design_request
                current_design = manifest.get("cover_design")
                if request is None and isinstance(current_design, dict):
                    # Keep the chosen look stable across headline/slide edits: pin its ids.
                    request = {"engine": current_design.get("engine")}
                    if current_design.get("engine") == COVER_ENGINE_COVER_LAB:
                        request.update({k: current_design.get(k) for k in SELECTION_KEYS})
                    elif isinstance(current_design.get("requested_selection"), dict):
                        request = {"engine": COVER_ENGINE_COVER_LAB, **current_design["requested_selection"]}
                    elif current_design.get("fallback_reason"):
                        request = {"engine": COVER_ENGINE_COVER_LAB}
                if request is not None or "cover_design" in manifest:
                    cover_design = self._apply_cover_design(
                        tmp_slides / slide_names[0],
                        cover_artwork=manifest.get("cover_artwork"),
                        headline=bundle.cover_headline or str(manifest.get("theme_title") or ""),
                        topic=topic,
                        artworks=artworks,
                        request=request,
                        inner_palette=str(manifest.get("palette") or "") or None,
                    )
            # #99: the timeline is re-rendered with the slides, so a changed selection updates it.
            timeline_record = append_timeline_slide(
                slide_names, tmp_slides, topic=topic, cover_artwork=manifest.get("cover_artwork"),
                artworks=artworks, caption=caption,
            )
            staged_paths = [tmp_slides / name for name in slide_names]
            preflight = run_carousel_preflight(
                staged_paths,
                caption,
                artworks,
                self._published_ids(),
                cover_artwork=manifest.get("cover_artwork"),
            )

            updated = copy.deepcopy(manifest)
            if record_previous_cover and render_cover and manifest.get("status") == "draft":
                existing_slides = manifest.get("slides") or []
                current_cover_name = existing_slides[0] if existing_slides else "slide_01_cover.jpg"
                current_cover_path = slides_dir / current_cover_name
                if current_cover_path.is_file():
                    tmp_prev_cover = pkg_dir / f".previous_cover_tmp_{uuid4().hex[:8]}.jpg"
                    _stage_file_copy(current_cover_path, tmp_prev_cover)
                    updated["previous_cover"] = _cover_snapshot_from_manifest(manifest)

            updated["artworks"] = artworks
            updated["cover_template"] = cover_template
            updated["palette"] = palette
            updated["timeline_slide"] = {k: v for k, v in timeline_record.items() if k in ("added", "reason")}
            if timeline_record.get("added"):
                updated["info_slides"] = manifest_info_slides(timeline_record)
            else:
                updated.pop("info_slides", None)
            if cover_palette:
                updated["cover_palette"] = cover_palette
            else:
                updated.pop("cover_palette", None)
            if cover_design is not None:
                updated["cover_design"] = cover_design
            if inner_slides:
                updated["inner_slides"] = inner_slides
            elif previous_inner is not None:
                # flag turned off since the last render: legacy slides replaced the library ones
                updated["inner_slides"] = _inner_slides_after_legacy_rerender(
                    previous_inner, render_inner_indices, len(artworks)
                )
                if updated["inner_slides"] is None:
                    updated.pop("inner_slides")
            updated["slide_style"] = effective_slide_style
            updated["copy_bundle"] = _bundle_to_dict(bundle)
            updated["caption"] = caption
            if caption_tr_override is not None:
                updated["caption_tr"] = caption_tr_override
            if theme_title_override is not None:
                updated["theme_title"] = theme_title_override
            if isinstance(updated.get("cover_headline_editor"), dict):
                updated["cover_headline_editor"] = sync_headline_grounding_to_selection(
                    updated["cover_headline_editor"],
                    artworks,
                    cover_artwork=updated.get("cover_artwork"),
                    current_headline=bundle.cover_headline or str(updated.get("theme_title") or ""),
                )
            updated["slides"] = slide_names
            updated["preflight"] = _preflight_to_dict(preflight)
            editorial = self._evaluate_editorial_quality(
                updated,
                staged_paths,
                preflight_passed=preflight.passed,
            )
            if editorial is not None:
                updated["editorial_quality"] = editorial
            updated["story_similarity"] = self._evaluate_story_similarity(updated)
            updated["updated_at"] = _utc_now_iso()
            updated["revision"] = int(manifest.get("revision", 1)) + 1
            if updated.get("status") == "approved":
                updated["status"] = "draft"
                updated["sync_ready"] = False
                updated["approved_at"] = None

            self._commit_package_files(
                package_id,
                tmp_slides=tmp_slides,
                updated=updated,
                tmp_prev_cover=tmp_prev_cover,
            )

            return self._public_package(updated)
        finally:
            if tmp_slides.exists():
                shutil.rmtree(tmp_slides, ignore_errors=True)
            if tmp_prev_cover is not None and tmp_prev_cover.exists():
                tmp_prev_cover.unlink(missing_ok=True)

    def undo_cover(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            if manifest.get("status") != "draft":
                raise StudioError(409, "Taslak değişti. İnceleme ekranını yenileyin.")
            _require_matching_revision(manifest, payload, required=True)

            prev = manifest.get("previous_cover")
            if not isinstance(prev, dict):
                raise StudioError(404, "Geri alınacak önceki kapak bulunamadı.")

            restored_template = str(prev.get("cover_template") or "")
            if restored_template not in VALID_COVER_TEMPLATES:
                raise StudioError(422, "Önceki kapak şablonu geçersiz. Mevcut kapak korundu.")

            raw_restored_palette = prev.get("cover_palette")
            restored_cover_palette: str | None = (
                str(raw_restored_palette) if raw_restored_palette is not None else None
            )
            if restored_cover_palette is not None and restored_cover_palette not in PALETTES:
                raise StudioError(422, "Önceki kapak paleti geçersiz. Mevcut kapak korundu.")
            if restored_template in ARTFOLIO_COVER_PALETTES:
                allowed = ARTFOLIO_COVER_PALETTES[restored_template]
                if restored_cover_palette not in allowed:
                    fallback_palette = str(manifest.get("palette") or "")
                    restored_cover_palette = (
                        fallback_palette if fallback_palette in allowed else allowed[0]
                    )

            prev_cover_path = self._previous_cover_path(package_id, prev)
            if prev_cover_path is None:
                raise StudioError(422, "Önceki kapak yolu geçersiz. Mevcut kapak korundu.")
            _validate_cover_image_file(prev_cover_path)

            slides_dir = self.package_slides_dir(package_id)
            slide_names = list(manifest.get("slides") or [])
            if not slide_names:
                raise StudioError(409, "Taslakta geçerli kapak slaytı bulunamadı.")
            cover_name = slide_names[0]
            current_cover_path = slides_dir / cover_name
            if not current_cover_path.is_file():
                raise StudioError(409, "Mevcut kapak görseli bulunamadı.")

            pkg_dir = self._package_dir(package_id)
            tmp_slides = pkg_dir / f".slides_tmp_{uuid4().hex[:8]}"
            tmp_prev_cover = pkg_dir / f".previous_cover_tmp_{uuid4().hex[:8]}.jpg"

            try:
                tmp_slides.mkdir(parents=True, exist_ok=True)
                shutil.copy2(prev_cover_path, tmp_slides / cover_name)
                for inner_name in slide_names[1:]:
                    src_inner = slides_dir / inner_name
                    if not src_inner.is_file():
                        raise StudioError(409, f"İç slayt bulunamadı: {inner_name}")
                    shutil.copy2(src_inner, tmp_slides / inner_name)

                _stage_file_copy(current_cover_path, tmp_prev_cover)

                updated = copy.deepcopy(manifest)
                updated["cover_template"] = restored_template
                current_inner_palette = str(updated.get("palette") or "light")
                if restored_cover_palette is not None and (
                    restored_template in ARTFOLIO_COVER_PALETTES
                    or restored_cover_palette != current_inner_palette
                    or bool(prev.get("has_cover_palette"))
                ):
                    updated["cover_palette"] = restored_cover_palette
                else:
                    updated.pop("cover_palette", None)

                restored_headline = str(prev.get("cover_headline") or "").strip()
                current_bundle = updated.get("copy_bundle")
                if restored_headline and isinstance(current_bundle, dict):
                    old_headline = str(current_bundle.get("cover_headline") or "")
                    if restored_headline != old_headline:
                        current_bundle["cover_headline"] = restored_headline
                        restored_theme_title = str(prev.get("theme_title") or "").strip()
                        if restored_theme_title:
                            updated["theme_title"] = restored_theme_title

                if isinstance(prev.get("cover_design"), dict):
                    updated["cover_design"] = copy.deepcopy(prev["cover_design"])
                elif "cover_design" in updated:
                    updated["cover_design"] = {"engine": COVER_ENGINE_LEGACY, "selection_mode": "manual"}

                if "has_cover_artwork" in prev:
                    if prev.get("has_cover_artwork") and isinstance(prev.get("cover_artwork"), dict):
                        updated["cover_artwork"] = copy.deepcopy(prev["cover_artwork"])
                    elif not prev.get("has_cover_artwork"):
                        updated.pop("cover_artwork", None)

                if "has_cover_headline_editor" in prev:
                    if prev.get("has_cover_headline_editor") and isinstance(
                        prev.get("cover_headline_editor"), dict
                    ):
                        updated["cover_headline_editor"] = sync_headline_grounding_to_selection(
                            prev["cover_headline_editor"],
                            updated.get("artworks", []),
                            cover_artwork=updated.get("cover_artwork"),
                            current_headline=str(
                                (updated.get("copy_bundle") or {}).get("cover_headline")
                                or updated.get("theme_title")
                                or ""
                            ),
                        )
                    elif not prev.get("has_cover_headline_editor"):
                        updated.pop("cover_headline_editor", None)
                elif isinstance(updated.get("cover_headline_editor"), dict):
                    updated["cover_headline_editor"] = sync_headline_grounding_to_selection(
                        updated["cover_headline_editor"],
                        updated.get("artworks", []),
                        cover_artwork=updated.get("cover_artwork"),
                        current_headline=str(
                            (updated.get("copy_bundle") or {}).get("cover_headline")
                            or updated.get("theme_title")
                            or ""
                        ),
                    )

                updated["previous_cover"] = _cover_snapshot_from_manifest(manifest)

                staged_paths = [tmp_slides / name for name in slide_names]
                preflight = run_carousel_preflight(
                    staged_paths,
                    str(updated.get("caption") or ""),
                    updated.get("artworks", []),
                    self._published_ids(),
                    cover_artwork=updated.get("cover_artwork"),
                )
                updated["preflight"] = _preflight_to_dict(preflight)
                editorial = self._evaluate_editorial_quality(
                    updated,
                    staged_paths,
                    preflight_passed=preflight.passed,
                )
                if editorial is not None:
                    updated["editorial_quality"] = editorial
                updated["updated_at"] = _utc_now_iso()
                updated["revision"] = int(manifest.get("revision", 1)) + 1

                self._commit_package_files(
                    package_id,
                    tmp_slides=tmp_slides,
                    updated=updated,
                    tmp_prev_cover=tmp_prev_cover,
                )

                return self._public_package(updated)
            finally:
                if tmp_slides.exists():
                    shutil.rmtree(tmp_slides, ignore_errors=True)
                if tmp_prev_cover.exists():
                    tmp_prev_cover.unlink(missing_ok=True)

    def update_review_note(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        scope = payload.get("scope")
        note = payload.get("note", "")
        if scope not in (None, "cover", "artworks", "topic") or not isinstance(note, str) or len(note) > 500:
            raise StudioError(400, "Geçersiz düzeltme notu.")
        with self._lock:
            manifest = self._load_manifest(package_id)
            if manifest.get("status") != "draft" or payload.get("revision") != manifest.get("revision", 1):
                raise StudioError(409, "Taslak değişti. İnceleme ekranını yenileyin.")
            if scope is None:
                manifest.pop("review_note", None)
            else:
                manifest["review_note"] = {"scope": scope, "note": note.strip()}
            manifest["updated_at"] = _utc_now_iso()
            manifest["revision"] = int(manifest.get("revision", 1)) + 1
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def override_review(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Owner override of the judge's review request, with a written reason (round 4)."""
        reason = payload.get("reason")
        if not isinstance(reason, str) or len(reason.strip()) < MIN_OVERRIDE_REASON_CHARS or len(reason) > 500:
            raise StudioError(400, f"Gerekçe en az {MIN_OVERRIDE_REASON_CHARS} karakter olmalı.")
        with self._lock:
            manifest = self._load_manifest(package_id)
            if manifest.get("status") != "draft":
                raise StudioError(409, "Yalnızca taslak paketin incelemesi geçilebilir.")
            flags = review_state(manifest)
            if not flags["needs_human_review"]:
                raise StudioError(409, "Bu paket için inceleme istenmiyor.")
            manifest["review_override"] = {"reason": reason.strip(), "review_reasons": flags["reasons"],
                                           "at": _utc_now_iso(), "origin": "user"}
            manifest["updated_at"] = _utc_now_iso()
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def mark_superseded(self, package_id: str, new_package_id: str) -> dict[str, Any]:
        """Mark an old draft "replaced by <new id>" (round 4 task 7). Nothing is deleted."""
        if package_id == new_package_id:
            raise StudioError(400, "Bir paket kendisinin yerine geçemez.")
        with self._lock:
            self._load_manifest(new_package_id)  # the replacement must exist
            manifest = self._load_manifest(package_id)
            if manifest.get("status") != "draft":
                raise StudioError(409, "Yalnızca taslak paket eski olarak işaretlenebilir.")
            manifest["superseded_by"] = {"package_id": new_package_id, "at": _utc_now_iso(),
                                         "label": f"yerine yenisi geldi: {new_package_id}"}
            manifest["sync_ready"] = False
            manifest["updated_at"] = _utc_now_iso()
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def recheck_package(self, package_id: str) -> dict[str, Any]:
        """Recompute preflight, editorial gate and publish gate with the current rules (round 4).

        One click from Studio for a stale result. No model call, no copy change, no approval.
        """
        from src.autonomous_gate import copy_review_promoted
        from src.carousel_copy import style_judged_by_review

        with self._lock, style_judged_by_review(copy_review_promoted(self._load_manifest(package_id))):
            manifest = self._load_manifest(package_id)
            slides_dir = self.package_slides_dir(package_id)
            slide_paths = [slides_dir / name for name in manifest.get("slides", [])]
            preflight = run_carousel_preflight(
                slide_paths,
                str(manifest.get("caption") or ""),
                manifest.get("artworks", []),
                self._published_ids(),
                cover_artwork=manifest.get("cover_artwork"),
            )
            manifest["preflight"] = _preflight_to_dict(preflight)
            editorial = self._evaluate_editorial_quality(manifest, slide_paths, preflight_passed=preflight.passed)
            if editorial is not None:
                manifest["editorial_quality"] = editorial
            gate = evaluate_publish_gate(manifest)
            manifest["publish_gate"] = stamp_rule_version({**gate, "checked_at": _utc_now_iso()})
            manifest["updated_at"] = _utc_now_iso()
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def approve_package(self, package_id: str, *, origin: str = "user") -> dict[str, Any]:
        """Approve after a fresh preflight, editorial gate, publish gate and approval blockers.

        ``origin="autopilot"`` (owner decision 2026-12-11) records an autonomous decision:
        the same checks apply, but it never feeds the Second Brain or editorial memory,
        which learn the owner's taste only from the owner's own decisions.
        """
        if origin not in DECISION_ORIGINS:
            raise StudioError(400, "Unsupported decision origin.")
        from src.autonomous_gate import copy_review_promoted
        from src.carousel_copy import style_judged_by_review

        with self._lock, style_judged_by_review(copy_review_promoted(self._load_manifest(package_id))):
            manifest = self._load_manifest(package_id)
            # Round 4: a replaced draft, or a result computed with other rules (stale, fixed
            # by recheck), is refused before anything is recomputed.
            early = [b for b in approval_blockers(manifest) if b["code"] in ("superseded", "stale_gate_result")]
            if early:
                status = approvability(manifest)
                raise StudioError(
                    409,
                    early[0]["message"],
                    payload={"error": early[0]["message"], "approvability": status,
                             "stale": stale_gate_results(manifest)},
                )
            slides_dir = self.package_slides_dir(package_id)
            slide_paths = [slides_dir / name for name in manifest.get("slides", [])]
            preflight = run_carousel_preflight(
                slide_paths,
                str(manifest.get("caption") or ""),
                manifest.get("artworks", []),
                self._published_ids(),
                cover_artwork=manifest.get("cover_artwork"),
            )
            preflight_dict = _preflight_to_dict(preflight)
            manifest["preflight"] = preflight_dict
            editorial = self._evaluate_editorial_quality(
                manifest,
                slide_paths,
                preflight_passed=preflight.passed,
            )
            if editorial is not None:
                manifest["editorial_quality"] = editorial
            manifest["updated_at"] = _utc_now_iso()

            if not preflight.passed:
                manifest["sync_ready"] = False
                _atomic_write_json(self._manifest_path(package_id), manifest)
                err_payload: dict[str, Any] = {
                    "error": "Preflight validation failed.",
                    "preflight": preflight_dict,
                    "violations": list(preflight.errors),
                }
                if editorial is not None:
                    err_payload["editorial_quality"] = editorial
                raise StudioError(
                    422,
                    "Preflight validation failed.",
                    payload=err_payload,
                )

            if editorial is not None and not editorial["passed"]:
                manifest["sync_ready"] = False
                _atomic_write_json(self._manifest_path(package_id), manifest)
                raise StudioError(
                    422,
                    "Editorial quality gate failed.",
                    payload={
                        "error": "Editorial quality gate failed.",
                        "preflight": preflight_dict,
                        "editorial_quality": editorial,
                        "violations": list(editorial.get("blocking_reasons") or []),
                    },
                )

            # Publish-queue gate (owner decision 2026-12-07): recomputed from the fresh
            # preflight and editorial results above, never from stored status labels.
            gate = evaluate_publish_gate(manifest)
            manifest["publish_gate"] = stamp_rule_version({**gate, "checked_at": _utc_now_iso()})
            if not gate["passed"]:
                manifest["sync_ready"] = False
                _atomic_write_json(self._manifest_path(package_id), manifest)
                raise StudioError(
                    422,
                    "Publish gate blocked this package.",
                    payload={
                        "error": "Publish gate blocked this package.",
                        "publish_gate": manifest["publish_gate"],
                        "violations": [f"editorial_status:{status}" for status in gate["blocking_statuses"]]
                        + [f"caption_fact:{f['code']}:{f['lang']}: {f['detail']}"
                           for f in gate["caption_fact_check"]["errors"]]
                        + [f"cover_claim:{c['kind']}:{c['term']}" for c in gate["cover_fact_check"]["errors"]]
                        + [f"em_dash:{d['field']}" for d in gate["viewer_text_dashes"]],
                    },
                )
            # Round 4: the gate passing is not enough; the judge's review and other approval
            # blockers must be clear (or overridden by the owner with a written reason).
            status = approvability(manifest, manifest["publish_gate"])
            if not status["approvable"]:
                manifest["sync_ready"] = False
                _atomic_write_json(self._manifest_path(package_id), manifest)
                raise StudioError(
                    409,
                    status["blockers"][0]["message"],
                    payload={"error": status["blockers"][0]["message"], "approvability": status,
                             "publish_gate": manifest["publish_gate"]},
                )
            if isinstance(manifest.get("manual_copy"), dict):
                manifest["manual_copy"]["revalidated"] = True
                manifest["manual_copy"]["revalidated_at"] = manifest["publish_gate"]["checked_at"]

            manifest["status"] = "approved"
            manifest["sync_ready"] = True
            manifest["approved_at"] = _utc_now_iso()
            if self._on_approve is not None:
                self._on_approve(copy.deepcopy(manifest), self._package_dir(package_id))
            manifest["review_decision"] = {
                "decision": "approved",
                "origin": origin,
                "at": manifest["approved_at"],
                "effects": (self._apply_review_effects(manifest, "approved") if origin == "user"
                            else {"skipped": "autonomous_decision"}),
            }
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def _apply_review_effects(
        self, manifest: dict[str, Any], decision: str, *, reasons: list[str] | None = None, note: str = ""
    ) -> dict[str, Any]:
        if self._review_feedback is None:
            return {"second_brain": "not_configured", "editorial_memory": "not_configured"}
        try:
            return self._review_feedback.record_package_decision(
                manifest, decision, reasons=reasons, note=note
            )
        except Exception as error:  # the decision itself must still be stored
            logger.warning("studio_review_effects_failed error_type=%s", type(error).__name__)
            return {"error": type(error).__name__}

    def record_cover_feedback(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Explicit like/dislike of the package's cover design (vote null retracts)."""
        vote = payload.get("vote")
        note = payload.get("note", "")
        if vote not in (None, "like", "dislike") or not isinstance(note, str) or len(note) > 500:
            raise StudioError(400, "Geçersiz kapak geri bildirimi.")
        with self._lock:
            manifest = self._load_manifest(package_id)
            if self._review_feedback is None:
                raise StudioError(503, "Second Brain bağlantısı yapılandırılmadı.")
            result = self._review_feedback.record_cover_vote(manifest, vote, note=note.strip())
            if not result.get("recorded"):
                raise StudioError(409, "Bu paketin Cover Lab kapağı yok; tasarım geri bildirimi kaydedilemedi.")
            if vote is None:
                manifest.pop("cover_feedback", None)
            else:
                manifest["cover_feedback"] = {
                    "vote": vote, "note": note.strip(), "origin": "user",
                    "cover_id": result.get("cover_id"), "at": _utc_now_iso(),
                }
            manifest["updated_at"] = _utc_now_iso()
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return self._public_package(manifest)

    def annotate_autopilot(self, package_id: str, record: dict[str, Any]) -> dict[str, Any]:
        """Attach the autopilot record (gate result, curated copy source) to a manifest."""
        with self._lock:
            manifest = self._load_manifest(package_id)
            manifest["autopilot"] = copy.deepcopy(record)
            if record.get("curated_copy"):
                manifest["autopilot_curated_copy"] = copy.deepcopy(record["curated_copy"])
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return manifest

    def load_manifest(self, package_id: str) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._load_manifest(package_id))

    def apply_cover_experiment(self, package_id: str, spec: dict[str, Any], *,
                               recent_designs: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
        """Cover experiment arm for an autopilot draft (src/cover_experiment.py, owner 2026-12-18).

        ``control`` keeps the Studio cover. ``v2`` replaces the cover slide with a Design Library
        V2 cover when one renders and passes its QA; otherwise the Studio cover stays and the arm
        is ``v2_fallback``. The record goes to ``cover_experiment`` on the manifest; the gate is
        recomputed by the caller's recheck. Drafts only.
        """
        from src import cover_experiment

        arm = cover_experiment.arm_for(str(spec.get("key") or package_id))
        record: dict[str, Any] = {"experiment": cover_experiment.EXPERIMENT, "arm": arm}
        with self._lock:
            manifest = self._load_manifest(package_id)
            if manifest.get("status") != "draft":
                raise StudioError(409, "Only a draft can join the cover experiment.")
            slides = list(manifest.get("slides") or [])
            if arm == "v2" and slides:
                cover_path = self.package_slides_dir(package_id) / slides[0]
                staged = cover_path.with_name(f".v2_cover_{uuid4().hex[:8]}.jpg")
                try:
                    result = cover_experiment.render_v2_cover(spec, staged, recent_designs=recent_designs)
                    if result.get("applied"):
                        staged.replace(cover_path)
                        record["design_id"] = result["design_id"]
                        manifest["cover_design"] = {"engine": cover_experiment.ENGINE,
                                                    "design_id": result["design_id"],
                                                    "qa_passed": True,  # applied only after V2 QA
                                                    "headline": result.get("headline"),
                                                    "subline": result.get("subline"),
                                                    "replaced": manifest.get("cover_design")}
                    else:
                        record["arm"] = "v2_fallback"
                        record["fallback"] = {k: v for k, v in result.items() if k != "applied"}
                finally:
                    staged.unlink(missing_ok=True)
            manifest["cover_experiment"] = record
            manifest["updated_at"] = _utc_now_iso()
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return copy.deepcopy(record)

    def annotate_production(self, package_id: str, production: dict[str, Any]) -> dict[str, Any]:
        """Attach the autonomous production record (stages, readiness) to a package manifest."""
        with self._lock:
            manifest = self._load_manifest(package_id)
            manifest["production"] = copy.deepcopy(production)
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return manifest

    @_model_budgeted
    def reject_package(
        self,
        package_id: str,
        *,
        use_gemini: bool = False,
        reasons: Any = None,
        note: Any = "",
        replace: bool = True,
        origin: str = "user",
    ) -> dict[str, Any]:
        if not isinstance(use_gemini, bool) or not isinstance(replace, bool):
            raise StudioError(400, "use_gemini and replace must be booleans.")
        if origin not in DECISION_ORIGINS:
            raise StudioError(400, "Unsupported decision origin.")
        if not isinstance(note, str) or len(note) > 500:
            raise StudioError(400, "Geçersiz ret notu.")
        try:
            reason_list = normalize_rejection_reasons(reasons)
        except ValueError as error:
            raise StudioError(400, str(error)) from error
        with self._lock:
            manifest = self._load_manifest(package_id)
            withdrawal = self._withdraw_approved_from_queue(package_id, manifest)
            replacement: dict[str, Any] | None = None
            if replace:
                excluded = {str(a.get("id") or "") for a in manifest.get("artworks", []) if a.get("id")}
                replacement = self._create_draft_package(
                    use_gemini=use_gemini,
                    cover_template=manifest.get("cover_template", "hero_triptych"),
                    palette=manifest.get("palette", "light"),
                    slide_style=manifest.get("slide_style", "auto"),
                    exclude_ids=excluded,
                )
            manifest["status"] = "rejected"
            manifest["sync_ready"] = False
            if withdrawal is not None:
                manifest["queue_withdrawal"] = withdrawal
            manifest["replaced_by"] = replacement["id"] if replacement else None
            manifest["updated_at"] = _utc_now_iso()
            manifest["review_decision"] = {
                "decision": "rejected",
                "origin": origin,
                "reasons": reason_list,
                "note": note.strip(),
                "at": manifest["updated_at"],
                "effects": (
                    self._apply_review_effects(manifest, "rejected", reasons=reason_list, note=note.strip())
                    if origin == "user" else {"skipped": "autonomous_decision"}
                ),
            }
            _atomic_write_json(self._manifest_path(package_id), manifest)
            return {
                "rejected": self._public_package(manifest),
                "replacement": replacement,
            }

    def _withdraw_approved_from_queue(self, package_id: str, manifest: dict[str, Any]) -> dict[str, Any] | None:
        """Take an approved package out of the feed queue before it may be marked rejected.

        Drafts were never queued, so they return ``None`` and reject behaves as before. For an
        approved package the queue withdrawal must succeed first; any failure propagates and
        the manifest stays ``approved``. After a successful withdrawal the manifest records it
        (still approved, no longer sync-ready), so a later step failing (for example the
        replacement draft) leaves an honest state and a retry is a queue no-op.
        """
        if manifest.get("status") != "approved":
            return None
        if self._on_withdraw is None:
            raise StudioError(
                409,
                "Approved package cannot be rejected: queue withdrawal is not configured for this Studio.",
            )
        result = self._on_withdraw(copy.deepcopy(manifest))
        withdrawal = {**(result or {}), "at": _utc_now_iso()}
        manifest["queue_withdrawal"] = withdrawal
        manifest["sync_ready"] = False
        manifest["updated_at"] = withdrawal["at"]
        _atomic_write_json(self._manifest_path(package_id), manifest)
        return withdrawal

    def _resolve_artwork_index(self, artworks: list[dict[str, Any]], payload: dict[str, Any], verb: str) -> int:
        if "artwork_id" in payload:
            target_id = str(payload["artwork_id"])
            match_idx = next(
                (i for i, a in enumerate(artworks) if str(a.get("id")) == target_id),
                None,
            )
            if match_idx is None:
                raise StudioError(404, f"Artwork not found in package: {target_id}")
            return match_idx
        if "index" in payload:
            idx = payload["index"]
            if type(idx) is not int or not (0 <= idx < len(artworks)):
                raise StudioError(400, "Invalid artwork index.")
            return idx
        raise StudioError(400, f"{verb} requires artwork_id or index.")

    def _find_replacement_artwork(
        self,
        manifest: dict[str, Any],
        artworks: list[dict[str, Any]],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        explicit = payload.get("replacement")
        if isinstance(explicit, dict) and explicit:
            return _normalize_artwork_metadata(explicit)

        current_ids = {
            str(a.get(k)).strip()
            for a in artworks
            for k in ("id", "canonical_id", "artwork_id")
            if a.get(k) and str(a.get(k)).strip()
        }
        excluded_ids = set(self._published_ids())
        topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else {
            "topic_id": manifest.get("id", "studio_topic"),
            "title_en": manifest.get("theme_title", ""),
        }

        if self._replacement_provider is not None:
            candidate = _call_with_supported_kwargs(
                self._replacement_provider,
                topic=topic,
                current_ids=current_ids,
                excluded_ids=excluded_ids,
                package=manifest,
            )
            if isinstance(candidate, dict) and candidate:
                return _normalize_artwork_metadata(candidate)

        if self._local_artworks_provider is not None:
            candidates = self._local_artworks_provider()
            suggested = suggest_replacement_artwork(
                topic,
                current_ids=current_ids,
                candidates=candidates,
                excluded_ids=excluded_ids,
            )
            if isinstance(suggested, dict) and suggested:
                return _normalize_artwork_metadata(suggested)

        raise StudioError(404, "No matching replacement artwork available for this topic.")

    def update_slides(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            artworks: list[dict[str, Any]] = copy.deepcopy(manifest.get("artworks", []))
            action = str(payload.get("action") or "").strip().lower()

            if action == "remove":
                match_idx = self._resolve_artwork_index(artworks, payload, "Remove")
                new_artworks = artworks[:match_idx] + artworks[match_idx + 1 :]
                if len(new_artworks) < MIN_CAROUSEL_ARTWORKS:
                    raise StudioError(
                        400,
                        f"At least {MIN_CAROUSEL_ARTWORKS} artworks are required in a carousel.",
                    )
            elif action == "reorder":
                if "order" in payload:
                    order = payload["order"]
                    if not isinstance(order, list) or len(order) != len(artworks):
                        raise StudioError(400, "Reorder requires a full list of artwork IDs.")
                    by_id = {str(a.get("id")): a for a in artworks}
                    order_ids = [str(item) for item in order]
                    if len(set(order_ids)) != len(artworks) or set(order_ids) != set(by_id.keys()):
                        raise StudioError(400, "Reorder list must match current package artwork IDs.")
                    new_artworks = [by_id[aid] for aid in order_ids]
                elif "from_index" in payload and "to_index" in payload:
                    from_idx = payload["from_index"]
                    to_idx = payload["to_index"]
                    if (
                        type(from_idx) is not int
                        or type(to_idx) is not int
                        or not (0 <= from_idx < len(artworks))
                        or not (0 <= to_idx < len(artworks))
                    ):
                        raise StudioError(400, "Invalid reorder indices.")
                    new_artworks = list(artworks)
                    moved = new_artworks.pop(from_idx)
                    new_artworks.insert(to_idx, moved)
                else:
                    raise StudioError(400, "Reorder requires order or from_index/to_index.")
            elif action == "replace":
                target_idx = self._resolve_artwork_index(artworks, payload, "Replace")
                replacement = self._find_replacement_artwork(manifest, artworks, payload)
                new_artworks = list(artworks)
                new_artworks[target_idx] = replacement
            else:
                raise StudioError(
                    400,
                    "Unsupported slide action; expected 'remove', 'reorder', or 'replace'.",
                )

            bundle = _bundle_from_dict(manifest["copy_bundle"])
            return self._atomic_rerender_package(
                package_id,
                artworks=new_artworks,
                cover_template=manifest.get("cover_template", "hero_triptych"),
                palette=manifest.get("palette", "light"),
                bundle=bundle,
                manifest=manifest,
            )

    def update_style(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            _require_matching_revision(manifest, payload, required=False)
            raw_cover = (
                payload["cover_template"]
                if "cover_template" in payload and payload["cover_template"] is not None
                else payload.get("cover_family")
            )
            has_template = raw_cover is not None
            has_palette = "palette" in payload and payload["palette"] is not None
            has_slide_style = "slide_style" in payload and payload["slide_style"] is not None
            has_headline = "cover_headline" in payload and payload["cover_headline"] is not None
            has_caption = "caption" in payload and payload["caption"] is not None
            has_caption_tr = "caption_tr" in payload and payload["caption_tr"] is not None
            cover_design_request: dict[str, Any] | None = None
            if payload.get("cover_design") is not None:
                cover_design_request = self._validate_cover_design_request(payload["cover_design"])
            has_cover_design = cover_design_request is not None

            if not (
                has_template or has_palette or has_slide_style or has_headline
                or has_caption or has_caption_tr or has_cover_design
            ):
                raise StudioError(
                    400,
                    "Provide cover_template, palette, slide_style, cover_headline, or caption.",
                )

            prev_cover = str(manifest.get("cover_template", "hero_triptych"))
            prev_palette = str(manifest.get("palette", "light"))
            prev_slide_style = str(manifest.get("slide_style", "auto"))

            cover_template = str(raw_cover) if has_template else prev_cover
            palette = str(payload["palette"]) if has_palette else prev_palette
            slide_style = str(payload["slide_style"]) if has_slide_style else prev_slide_style

            if cover_template not in VALID_COVER_TEMPLATES:
                raise StudioError(400, f"Unsupported cover_template: {cover_template}")
            if palette not in PALETTES:
                raise StudioError(400, f"Unsupported palette: {palette}")
            if slide_style not in VALID_SLIDE_STYLES:
                raise StudioError(400, f"Unsupported slide_style: {slide_style}")

            bundle = _bundle_from_dict(manifest["copy_bundle"])
            theme_title_override: str | None = None
            if has_headline:
                new_headline = str(payload["cover_headline"]).strip()
                if not new_headline:
                    raise StudioError(400, "cover_headline cannot be empty.")
                bundle = replace(bundle, cover_headline=new_headline)
                theme_title_override = new_headline

            caption_override: str | None = None
            if has_caption:
                caption_override = str(payload["caption"])
            elif manifest.get("caption") and not has_headline:
                caption_override = str(manifest["caption"])

            caption_tr_override = str(payload["caption_tr"]) if has_caption_tr else None

            palette_changed = palette != prev_palette
            cover_changed = palette_changed or cover_template != prev_cover or has_headline or has_cover_design
            inner_changed = palette_changed or slide_style != prev_slide_style
            skip_slide_render = not cover_changed and not inner_changed
            render_inner_indices: set[int] | None = None if inner_changed else set()

            if has_caption or has_headline:
                # The edited copy is stored by the rerender below; flag it first so a
                # failed rerender cannot leave edited copy without the re-validation flag.
                _mark_manual_copy(manifest, [k for k, on in (("headline", has_headline), ("caption", has_caption)) if on])
            return self._atomic_rerender_package(
                package_id,
                artworks=copy.deepcopy(manifest.get("artworks", [])),
                cover_template=cover_template,  # type: ignore[arg-type]
                palette=palette,  # type: ignore[arg-type]
                slide_style=slide_style,  # type: ignore[arg-type]
                bundle=bundle,
                manifest=manifest,
                caption_override=caption_override,
                caption_tr_override=caption_tr_override,
                theme_title_override=theme_title_override,
                render_cover=cover_changed,
                render_inner_indices=render_inner_indices,
                skip_slide_render=skip_slide_render,
                cover_palette_override=palette if palette_changed else None,
                record_previous_cover=cover_changed,
                cover_design_request=cover_design_request,
            )

    def _validate_cover_design_request(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise StudioError(400, "cover_design must be an object.")
        engine = str(raw.get("engine") or COVER_ENGINE_COVER_LAB)
        if engine not in (COVER_ENGINE_COVER_LAB, COVER_ENGINE_LEGACY):
            raise StudioError(400, f"Unsupported cover engine: {engine}")
        if engine == COVER_ENGINE_LEGACY:
            return {"engine": engine}
        if self._cover_designer is None:
            raise StudioError(503, "Cover Lab is not enabled for this Studio.")
        try:
            selection = self._cover_designer.validate_selection(raw)
        except ValueError as error:
            raise StudioError(400, str(error)) from error
        return {"engine": engine, **selection}

    @_model_budgeted
    def regenerate_package(self, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest(package_id)
            mode = str(payload.get("mode") or "").strip().lower()
            artworks: list[dict[str, Any]] = copy.deepcopy(manifest.get("artworks", []))
            bundle = _bundle_from_dict(manifest["copy_bundle"])
            current_cover = str(manifest.get("cover_template", "hero_triptych"))
            current_palette = str(manifest.get("palette", "light"))
            current_slide_style = str(manifest.get("slide_style", "auto"))

            if mode == "select_review_cover":
                style = _review_cover_style(manifest)
                if style is None:
                    raise StudioError(409, "Kapak seçenekleri değişti. Taslağı yenileyin.")
                _require_matching_revision(
                    manifest,
                    payload,
                    required=True,
                    message="Kapak seçenekleri değişti. Taslağı yenileyin.",
                )
                template, cover_palette = style
                return self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=template,
                    palette=current_palette,
                    bundle=bundle,
                    manifest=manifest,
                    caption_override=str(manifest.get("caption") or ""),
                    render_inner_indices=set(),
                    cover_palette_override=cover_palette,
                    record_previous_cover=True,
                )

            if mode == "edit_copy":
                _require_matching_revision(manifest, payload, required=True)
                headline = payload.get("headline")
                caption = payload.get("caption")
                caption_tr = payload.get("caption_tr")
                for value, limit in ((headline, 90), (caption, 2200), (caption_tr, 2200)):
                    if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > limit):
                        raise StudioError(400, "Geçersiz başlık veya caption.")
                if any("\u2014" in str(v or "") for v in (headline, caption)):
                    raise StudioError(400, "İzleyici metninde uzun tire (—) kullanılamaz.")
                new_headline = headline.strip() if isinstance(headline, str) else None
                headline_changed = bool(new_headline) and new_headline != bundle.cover_headline
                edited_bundle = replace(bundle, cover_headline=new_headline) if headline_changed else bundle
                result = self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=current_cover,  # type: ignore[arg-type]
                    palette=current_palette,  # type: ignore[arg-type]
                    slide_style=current_slide_style,  # type: ignore[arg-type]
                    bundle=edited_bundle,
                    manifest=manifest,
                    caption_override=caption.strip() if isinstance(caption, str) else str(manifest.get("caption") or ""),
                    caption_tr_override=caption_tr.strip() if isinstance(caption_tr, str) else None,
                    render_cover=headline_changed,
                    render_inner_indices=set(),
                    record_previous_cover=headline_changed,
                )
                edited = self._load_manifest(package_id)
                edited.setdefault("user_edits", []).append({
                    "at": _utc_now_iso(),
                    "fields": [k for k in ("headline", "caption", "caption_tr") if payload.get(k) is not None],
                    "origin": "user",
                })
                viewer_fields = [k for k in ("headline", "caption") if payload.get(k) is not None]
                if viewer_fields:
                    _mark_manual_copy(edited, viewer_fields)
                _atomic_write_json(self._manifest_path(package_id), edited)
                result["user_edits"] = edited["user_edits"]
                if "manual_copy" in edited:
                    result["manual_copy"] = edited["manual_copy"]
                return result

            if mode == "cover_only":
                _require_matching_revision(manifest, payload, required=False)
                raw_cover = payload.get("cover_template") or payload.get("cover_family")
                if raw_cover is not None:
                    next_cover = str(raw_cover)
                else:
                    if manifest.get("cover_artwork") and current_cover in ARTFOLIO_COVER_PALETTES:
                        next_cover = current_cover
                    elif current_cover in V2_COVER_FAMILIES:
                        next_idx = (V2_COVER_FAMILIES.index(current_cover) + 1) % len(V2_COVER_FAMILIES)
                        next_cover = V2_COVER_FAMILIES[next_idx]
                    else:
                        next_cover = V2_COVER_FAMILIES[0]
                if next_cover not in VALID_COVER_TEMPLATES:
                    raise StudioError(400, f"Unsupported cover_template: {next_cover}")
                return self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=next_cover,  # type: ignore[arg-type]
                    palette=current_palette,  # type: ignore[arg-type]
                    slide_style=current_slide_style,  # type: ignore[arg-type]
                    bundle=bundle,
                    manifest=manifest,
                    caption_override=str(manifest.get("caption") or ""),
                    render_cover=True,
                    render_inner_indices=set(),
                    record_previous_cover=True,
                )

            if mode == "caption_only":
                use_gemini = payload.get("use_gemini", False)
                if not isinstance(use_gemini, bool):
                    raise StudioError(400, "use_gemini must be a boolean.")
                topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else {
                    "topic_id": manifest.get("id", "studio_topic"),
                    "title_en": manifest.get("theme_title", "Works from Museum Collections"),
                    "title_tr": manifest.get("title_tr") or manifest.get("theme_title", ""),
                    "category": "visual_collection",
                    "format_type": "A",
                    "description_en": manifest.get("theme_title", ""),
                    "description_tr": manifest.get("title_tr") or "",
                }
                caption_result = build_curatorial_caption_bundle(
                    topic,
                    artworks,
                    allow_gemini=use_gemini,
                    headline_editor=manifest.get("cover_headline_editor"),
                )
                result = self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=current_cover,  # type: ignore[arg-type]
                    palette=current_palette,  # type: ignore[arg-type]
                    slide_style=current_slide_style,  # type: ignore[arg-type]
                    bundle=replace(caption_result.bundle, cover_headline=bundle.cover_headline),
                    manifest=manifest,
                    caption_override=caption_result.caption_en,
                    caption_tr_override=caption_result.caption_tr,
                    skip_slide_render=True,
                )
                regenerated = self._load_manifest(package_id)
                _record_model_copy(
                    regenerated,
                    used_model=bool(caption_result.used_gemini),
                    requested=use_gemini,
                    fallback=caption_result.model_fallback_reason,
                )
                _atomic_write_json(self._manifest_path(package_id), regenerated)
                return self._public_package(regenerated)

            if mode == "single_slide":
                slide_index = payload.get("slide_index")
                if type(slide_index) is not int or not (1 <= slide_index <= len(artworks)):
                    raise StudioError(
                        400,
                        f"slide_index must be an integer between 1 and {len(artworks)}.",
                    )
                req_style = str(payload.get("slide_style") or current_slide_style)
                if req_style not in VALID_SLIDE_STYLES:
                    raise StudioError(400, f"Unsupported slide_style: {req_style}")
                return self._atomic_rerender_package(
                    package_id,
                    artworks=artworks,
                    cover_template=current_cover,  # type: ignore[arg-type]
                    palette=current_palette,  # type: ignore[arg-type]
                    slide_style=current_slide_style,  # type: ignore[arg-type]
                    bundle=bundle,
                    manifest=manifest,
                    caption_override=str(manifest.get("caption") or ""),
                    render_cover=False,
                    render_inner_indices={slide_index},
                    per_slide_styles={slide_index: req_style},  # type: ignore[dict-item]
                )

            if mode == "alt_covers":
                if _review_cover_style(manifest):
                    return {"package_id": package_id, "alternatives": []}
                candidates = [fam for fam in V2_COVER_FAMILIES if fam != current_cover]
                chosen_families = candidates[:3]
                slides_dir = self.package_slides_dir(package_id)
                slides_dir.mkdir(parents=True, exist_ok=True)
                topic = manifest.get("topic") if isinstance(manifest.get("topic"), dict) else None
                cover_kwargs = _cover_kwargs_from_topic(topic)
                headline = bundle.cover_headline or str(manifest.get("theme_title") or "")
                handle = str(manifest.get("handle") or "@artfolio.db")
                alt_ver = uuid4().hex[:6]
                alternatives: list[dict[str, str]] = []
                for idx, fam in enumerate(chosen_families, start=1):
                    fname = f"alt_cover_{idx}.jpg"
                    target_path = slides_dir / fname
                    tmp_path = slides_dir / f".{fname}.{uuid4().hex[:6]}.tmp"
                    try:
                        img = render_cover_slide(
                            artworks,
                            headline,
                            template=fam,  # type: ignore[arg-type]
                            palette=current_palette,  # type: ignore[arg-type]
                            handle=handle,
                            **cover_kwargs,
                        )
                        img.save(tmp_path, format="JPEG", quality=92, optimize=True)
                        os.replace(tmp_path, target_path)
                    finally:
                        if tmp_path.exists():
                            tmp_path.unlink(missing_ok=True)
                    alternatives.append(
                        {
                            "cover_template": fam,
                            "filename": fname,
                            "url": f"/api/packages/{package_id}/slides/{fname}?v={alt_ver}",
                        }
                    )
                return {
                    "package_id": package_id,
                    "alternatives": alternatives,
                }

            raise StudioError(
                400,
                "Unsupported regenerate mode; expected 'cover_only', 'caption_only', 'single_slide', 'alt_covers', or 'edit_copy'.",
            )
