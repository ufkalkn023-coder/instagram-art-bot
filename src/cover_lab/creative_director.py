"""Story-driven AI Creative Director for Artfolio Cover Lab.

Operates strictly BEFORE rendering to produce an auditable, structured CreativeBrief.
Core principles:
- Decisions derive from story theme, emotional register, artwork visual properties,
  Second Brain preference weights, and multi-axis diversity—NEVER from rigid
  artist-to-family stereotypes.
- Natural English viewer-facing copy with zero em-dashes or AI-slop clichés.
- Runs 100% locally with zero paid API calls by default.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from src.cover_lab.artwork_analysis import ArtworkVisualProfile
from src.cover_lab.artwork_bridge import ArtworkRecord
from src.cover_lab.design_system import (
    CompositionSpec,
    CoverDesignSystem,
    PaletteSpec,
    TypographyPairing,
    color_distance_lab_approx,
)
from src.cover_lab.diversity import (
    classify_headline_pattern,
    evaluate_candidate_diversity,
)
from src.cover_lab.second_brain import PreferenceProfile

_BANNED_SLOP_RE = re.compile(
    r"\b(?:timeless masterpiece|window into the past|closer look|hidden secrets|breathtaking beauty|visual journey)\b",
    re.IGNORECASE,
)

_EMOTION_KEYWORDS: dict[str, tuple[str, list[str], str]] = {
    # keyword -> (emotion_label, mood_tags, visual_metaphor)
    "solitude": ("quiet solitude", ["quiet", "stillness", "melancholic", "poetic"], "An uncrowded threshold or luminous margin that lets absence speak."),
    "alone": ("quiet solitude", ["quiet", "stillness", "melancholic", "intimate"], "A solitary figure framed by generous architectural negative space."),
    "silence": ("hushed stillness", ["stillness", "quiet", "minimal", "poetic"], "Measured emptiness and pale paper intervals echoing an empty room."),
    "quiet": ("contemplative stillness", ["quiet", "stillness", "scholarly", "intimate"], "Wide cotton-paper breathing room cradling a calm visual plane."),
    "gaze": ("psychological tension", ["psychological", "mysterious", "intimate", "forensic"], "An isolated horizontal slit or close-up locking directly onto the viewer's eyes."),
    "eyes": ("piercing gaze", ["psychological", "mysterious", "forensic", "intimate"], "Extreme macro framing that withholds the face except its gaze."),
    "portrait": ("human presence", ["intimate", "psychological", "bold", "editorial"], "Layered typographic depth separating subject silhouette from editorial space."),
    "shadow": ("dramatic contrast", ["dramatic", "chiaroscuro", "cinematic", "philosophical"], "A sharp seam dividing dark shadow plane from illuminated pigment."),
    "light": ("radiant clarity", ["luminous", "poetic", "architectural", "warm"], "Geometric light rays and pale sky negative space opening around the canvas."),
    "sun": ("warm radiance", ["luminous", "warm", "vivid", "nostalgic"], "Sunlit chromatic field echoing Mediterranean or Nordic window warmth."),
    "night": ("nocturnal atmosphere", ["cinematic", "mysterious", "melancholic", "dramatic"], "Widescreen nocturne framing floating in deep Prussian or obsidian air."),
    "dusk": ("twilight suspension", ["cinematic", "melancholic", "nostalgic", "reflective"], "Low-horizon letterbox crop suspended between warm light and evening dark."),
    "color": ("chromatic intensity", ["vivid", "conceptual", "analytical", "modern"], "Extracted real pigment swatches paired with optical color geometry."),
    "colour": ("chromatic intensity", ["vivid", "conceptual", "analytical", "modern"], "Extracted real pigment swatches paired with optical color geometry."),
    "red": ("passionate urgency", ["vivid", "bold", "dramatic", "energetic"], "A commanding vermilion or oxblood plane creating instant chromatic tension."),
    "blue": ("cool depth", ["reflective", "modern", "conceptual", "melancholic"], "Klein cobalt or slate field framing a razor-sharp visual aperture."),
    "gold": ("ornamental tension", ["warm", "tactile", "curatorial", "editorial"], "Material detail fragments isolating surface craft without cliché gold gradients."),
    "beauty": ("aesthetic inquiry", ["poetic", "philosophical", "curatorial", "sensual"], "Unexpected crop rhythm questioning classical perfection through close observation."),
    "mirror": ("visual reflection", ["reflective", "architectural", "modern", "conceptual"], "Dual-plane knockout typography reflecting dark ink into chalk-white across the image edge."),
    "water": ("fluid reflection", ["reflective", "architectural", "luminous", "poetic"], "Intersecting planes where typography cuts across horizon and reflection."),
    "sea": ("vast horizon", ["cinematic", "reflective", "luminous", "dramatic"], "Horizontal expanse anchored by crisp editorial margins and coastal pigments."),
    "storm": ("elemental energy", ["dramatic", "urgent", "kinetic", "experimental"], "High-contrast print texture and bold poster scale matching turbulent brushwork."),
    "fire": ("incandescent drama", ["urgent", "bold", "dramatic", "energetic"], "Brutalist typographic heat paired with a disciplined archival frame."),
    "winter": ("crisp austerity", ["quiet", "stillness", "melancholic", "minimal"], "Nordic plaster tones and clean negative space evoking winter air."),
    "snow": ("crisp austerity", ["quiet", "stillness", "minimal", "poetic"], "Pale mineral ground framing a stark winter fragment."),
    "hands": ("tactile gesture", ["forensic", "intimate", "observational", "tactile"], "Tight anatomical fragment elevating a secondary gesture into the cover thesis."),
    "flower": ("botanical fragility", ["tactile", "vivid", "observational", "poetic"], "Vertical specimen strips and saturated gallery fields framing fleeting bloom."),
    "window": ("threshold of looking", ["architectural", "poetic", "stillness", "symbolic"], "An architectural aperture masking the painting as a room viewed from outside."),
    "room": ("domestic interior", ["quiet", "architectural", "stillness", "intimate"], "Measured interior geometry where wall space becomes editorial margin."),
    "rebel": ("defiant energy", ["provocative", "rebellious", "bold", "experimental"], "Signal bar intervention or stacked grotesque display cutting across convention."),
    "dark": ("unsettling gravity", ["psychological", "uncanny", "dramatic", "provocative"], "Stark tonal contrast and printmaker grain rather than generic dark overlays."),
    "myth": ("theatrical narrative", ["dramatic", "timeless", "cinematic", "symbolic"], "Criterion-style archival spine framing classical drama like auteur cinema."),
    "motion": ("kinetic rhythm", ["kinetic", "modern", "experimental", "energetic"], "Stepped architectural slices or layered type conveying physical velocity."),
    "city": ("urban tempo", ["modern", "architectural", "editorial", "bold"], "Swiss grid geometry and condensed poster display evoking metropolitan rhythm."),
    "venice": ("architectural mirror", ["architectural", "reflective", "luminous", "curatorial"], "Intersection of stone, sky, and water mirrored through dual-plane typography."),
    "japan": ("woodblock precision", ["tactile", "minimal", "archival", "poetic"], "Vertical print proportions and delicate ink restraint honoring ukiyo-e composition."),
    "wave": ("sculptural force", ["kinetic", "bold", "architectural", "vivid"], "Dynamic diagonal balance and bold chromatic contrast echoing woodblock motion."),
}

_ITALIC_CONNECTORS: frozenset[str] = frozenset(
    {"as", "a", "an", "of", "in", "the", "to", "for", "with", "without", "behind", "beyond", "under", "on", "at", "by", "from", "into"}
)
# Words that open a new phrase: a layer split right before one never cuts a noun phrase.
_PHRASE_OPENERS: frozenset[str] = _ITALIC_CONNECTORS | frozenset(
    {"and", "or", "but", "nor", "vs", "versus", "across", "after", "before", "between", "beneath", "over",
     "through", "toward", "towards", "against", "among", "around", "during", "like", "than", "where",
     "when", "while", "near", "inside", "outside", "above", "below", "along", "within", "until"}
)
# First words of two-word prepositions ("out of", "because of", "instead of"): no phrase starts
# between them.
_COMPOUND_PREPOSITION_HEADS: frozenset[str] = frozenset(
    {"out", "because", "instead", "ahead", "apart", "away", "up", "off", "next", "close"}
)


@dataclass
class CreativeBrief:
    topic_id: str
    topic_title: str
    headline: str
    headline_lines: list[str]
    italic_connector: str
    subline: str
    kicker: str
    story_core: str
    target_emotion: str
    viewer_hook: str
    visual_metaphor: str
    family_id: str
    composition_id: str
    palette_id: str
    typography_id: str
    texture_id: str
    crop_mode: str
    layering_mode: str
    generation_method: str
    negative_space_plan: str
    effects_plan: str
    differentiation_note: str
    headline_pattern: str
    artwork_id: str
    artist: str
    artwork_title: str
    artwork_date: str
    museum: str
    second_brain_influence: dict[str, Any] = field(default_factory=dict)
    scoring_rationale: dict[str, Any] = field(default_factory=dict)
    is_ai_generated_visual: bool = False
    source_provenance: str = "verified_museum_open_access"

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic_id": self.topic_id,
            "topic_title": self.topic_title,
            "headline": self.headline,
            "headline_lines": list(self.headline_lines),
            "italic_connector": self.italic_connector,
            "subline": self.subline,
            "kicker": self.kicker,
            "story_core": self.story_core,
            "target_emotion": self.target_emotion,
            "viewer_hook": self.viewer_hook,
            "visual_metaphor": self.visual_metaphor,
            "family_id": self.family_id,
            "composition_id": self.composition_id,
            "palette_id": self.palette_id,
            "typography_id": self.typography_id,
            "texture_id": self.texture_id,
            "crop_mode": self.crop_mode,
            "layering_mode": self.layering_mode,
            "generation_method": self.generation_method,
            "negative_space_plan": self.negative_space_plan,
            "effects_plan": self.effects_plan,
            "differentiation_note": self.differentiation_note,
            "headline_pattern": self.headline_pattern,
            "artwork_id": self.artwork_id,
            "artist": self.artist,
            "artwork_title": self.artwork_title,
            "artwork_date": self.artwork_date,
            "museum": self.museum,
            "second_brain_influence": dict(self.second_brain_influence),
            "scoring_rationale": dict(self.scoring_rationale),
            "is_ai_generated_visual": self.is_ai_generated_visual,
            "source_provenance": self.source_provenance,
        }


def sanitize_editorial_headline(raw: str) -> str:
    """Enforce natural English, zero em-dashes, zero decorative dashes, concise length."""
    text = str(raw or "").strip()
    text = text.replace("—", ", ").replace("–", ", ")
    text = re.sub(r"^\s*[-*•]+\s*", "", text)
    text = re.sub(r"\s+-\s+", ", ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;:")
    if _BANNED_SLOP_RE.search(text):
        text = _BANNED_SLOP_RE.sub("", text).strip(" ,;:")
        text = re.sub(r"\s+", " ", text)
    words = text.split()
    if len(words) > 8:
        text = " ".join(words[:8]).rstrip(",;:")
    if not text:
        text = "Quiet Light and Form"
    return text


def cover_credit_line(artist: str, date_display: str) -> str:
    """Cover footer credit: viewer artist name and a date range without dashes as punctuation.

    The headline sanitizer turned "1633\u201334" into "1633, 34". The museum's uncertainty
    mark ("Monogrammist JDC(?)") stays verbatim (owner decision K1, 2026-12-09).
    """
    from src.artwork_metadata import display_artist_name

    name = display_artist_name(artist).strip()
    date = re.sub(r"\s*[\u2013\u2014-]\s*", "-", " ".join(str(date_display or "").split()))
    return ", ".join(part for part in (name, date) if part)


def split_headline_for_layers(headline: str) -> tuple[list[str], str]:
    """Split a headline into dramatic top/bottom display anchors plus optional italic connector.

    Example: 'Water as a Mirror' -> (['Water', 'Mirror'], 'as a')
             'The Weight of Silence' -> (['The Weight', 'Silence'], 'of')
             'Before the Storm Breaks' -> (['Before the', 'Storm Breaks'], '')
    """
    words = headline.strip().split()
    if len(words) <= 1:
        return ([headline.strip()], "")
    if len(words) == 2:
        return ([words[0], words[1]], "")

    # Look for 1-2 middle connector words for Prototype B bridge rhythm
    if len(words) == 4 and words[1].lower() in _ITALIC_CONNECTORS and words[2].lower() in _ITALIC_CONNECTORS:
        return ([words[0], words[3]], f"{words[1].lower()} {words[2].lower()}")
    if len(words) == 3 and words[1].lower() in _ITALIC_CONNECTORS:
        return ([words[0], words[2]], words[1].lower())
    if len(words) >= 4:
        for idx in range(1, len(words) - 1):
            # "Women Reading: A Quiet Obsession": the word after a colon opens a subtitle;
            # pulling it out as a lowercase connector broke the phrase (Phase 8 cover).
            if words[idx - 1].endswith((":", ";")):
                continue
            if words[idx].lower() in _ITALIC_CONNECTORS:
                left = " ".join(words[:idx])
                right = " ".join(words[idx + 1 :])
                if len(left) <= 16 and len(right) <= 16:
                    return ([left, right], words[idx].lower())

    # Balanced fallback split that never leaves a display line hanging on a connector
    # ("SOCRATES AND / Ancient Philosophers" reads as a broken phrase).
    weak_end = _ITALIC_CONNECTORS | {"and", "or", "but", "nor"}
    best_idx, best_cost = len(words) // 2, float("inf")
    for idx in range(1, len(words)):
        left, right = " ".join(words[:idx]), " ".join(words[idx:])
        cost = abs(len(left) - len(right))
        if words[idx - 1].lower() in weak_end:
            cost += 1000
        if words[idx].lower() in {"and", "or", "but"}:
            cost -= 12  # a line opening on "and ..." keeps both noun phrases whole
        if words[idx - 1].endswith((":", ";")):
            cost -= 20  # break after a title colon, never inside the subtitle
        # Between two content words the break may cut a noun phrase in half ("PEARLS FROM
        # QUIET / Rooms to Theater Boxes", round 4b). The same penalty on every such break
        # keeps the balanced choice when the headline has no phrase boundary at all.
        opens_phrase = (words[idx].lower() in _PHRASE_OPENERS
                        and words[idx - 1].lower() not in _COMPOUND_PREPOSITION_HEADS)  # "Out / of Frame"
        if not (words[idx - 1].endswith((",", ":", ";")) or opens_phrase):
            cost += 30
        if cost < best_cost:
            best_idx, best_cost = idx, cost
    return ([" ".join(words[:best_idx]), " ".join(words[best_idx:])], "")


def _extract_story_signals(topic_title: str, description: str, artwork: ArtworkRecord) -> dict[str, Any]:
    blob = f"{topic_title} {description} {artwork.title} {artwork.movement_style} {' '.join(artwork.subjects)}".lower()
    moods: list[str] = []
    emotion = "curatorial curiosity"
    metaphor = "Precise visual framing that reveals the thesis before a single slide is turned."

    matched_keys: list[str] = []
    for kw, (emo, kw_moods, meta) in _EMOTION_KEYWORDS.items():
        if kw in blob:
            if not matched_keys:
                emotion = emo
                metaphor = meta
            matched_keys.append(kw)
            for m in kw_moods:
                if m not in moods:
                    moods.append(m)

    if not moods:
        moods = ["editorial", "curatorial", "modern", "poetic"]

    story_core = description.strip() if description.strip() else f"Visual essay exploring {topic_title} through {artwork.artist}'s {artwork.title}."
    story_core = story_core.replace("—", ", ").replace("–", "-")

    hook = f"An unexpected visual frame around {artwork.title} that invites close looking into {topic_title.lower()}."
    return {
        "moods": moods[:8],
        "emotion": emotion,
        "metaphor": metaphor,
        "story_core": story_core,
        "viewer_hook": hook,
        "matched_keywords": matched_keys,
    }


_FRAGMENTING_CROPS = frozenset({"multi_roi_4", "multi_slit_4", "ribbon_5", "vertical_strips_3"})
# Crops that cut the work into four or more slivers or magnify one region: in Studio review
# these most often lost the artwork's meaning (muddy macro smears, empty dark collage cells).
_DETAIL_LOSS_CROPS = frozenset({"multi_roi_4", "multi_slit_4", "ribbon_5", "macro_zoom_2x", "macro_gaze_slit"})
_MACRO_CROPS = frozenset({"macro_zoom_2x", "macro_gaze_slit"})
_CENTERED_CROPS = frozenset({"focal_center", "portrait_focus", "square_focal", "focal_window"})
_WHOLE_PLATE_CROPS = frozenset({"uncropped_plate", "balanced_plate", "vertical_plate", "landscape_plate"})


def visual_density_fit(comp: CompositionSpec, profile: ArtworkVisualProfile) -> tuple[float, dict[str, float]]:
    """Score how well a composition treats the artwork's density, negative space, and focus.

    * Busy, high-contrast, saturated works need breathing room: favour generous negative
      space and avoid slicing them into collages that turn into visual noise.
    * Flat, low-contrast works have little detail to magnify: avoid macro crops, favour
      whole-plate presentation.
    * A focal point near the edge is easily cut by tight centred crops.
    * A calm, clean quadrant can carry typography, so low-negative-space layouts are safe.
    """
    parts: dict[str, float] = {}
    if comp.crop_mode in _DETAIL_LOSS_CROPS:
        parts["detail_loss_risk"] = -0.2
    busy = profile.contrast_std >= 0.2 and profile.saturation_mean >= 0.22
    flat = profile.tonal_key == "low_contrast" or profile.contrast_std < 0.12
    if busy:
        parts["busy_room"] = 0.16 if comp.negative_space_ratio >= 0.5 else 0.0
        if comp.crop_mode in _FRAGMENTING_CROPS:
            parts["busy_fragmenting"] = -0.22
    if flat:
        if comp.crop_mode in _MACRO_CROPS:
            parts["flat_macro"] = -0.2
        elif comp.crop_mode in _DETAIL_LOSS_CROPS:
            parts["flat_fragmenting"] = -0.15
        if comp.crop_mode in _WHOLE_PLATE_CROPS:
            parts["flat_whole_plate"] = 0.1
    fx, fy = profile.focal_xy
    if comp.crop_mode in _CENTERED_CROPS and (min(fx, 1 - fx) < 0.2 or min(fy, 1 - fy) < 0.15):
        parts["edge_focus_tight_crop"] = -0.14
    if comp.negative_space_ratio < 0.3 and profile.calm_quadrant_luma > 0 and not busy:
        parts["calm_zone_for_type"] = 0.06
    return round(sum(parts.values()), 3), parts


def suitability_fit(comp: CompositionSpec, profile: ArtworkVisualProfile, headline: str) -> tuple[float, dict[str, float]]:
    """Score a composition's declared ``suitability`` rules against this artwork and headline.

    Rules live in the design-system JSON per composition, so each family states where it works
    and where it fails (e.g. a colour field needs a saturated palette, a horizon strip needs a
    landscape). Missing rules score zero, so V1 compositions are unaffected.
    """
    rules = comp.suitability or {}
    parts: dict[str, float] = {}
    orient = rules.get("prefer_orientation")
    if orient:
        parts["orientation"] = 0.18 if profile.orientation in orient else -0.32
    if profile.orientation in (rules.get("avoid_orientation") or []):
        parts["orientation_avoided"] = -0.8
    ar = float(getattr(profile, "aspect_ratio", 1.0) or 1.0)
    if rules.get("min_aspect") is not None and ar < float(rules["min_aspect"]):
        parts["too_tall_for_crop"] = -0.7
    if rules.get("max_aspect") is not None and ar > float(rules["max_aspect"]):
        parts["too_wide_for_crop"] = -0.7
    min_sat = rules.get("min_saturation")
    if min_sat is not None and profile.saturation_mean < float(min_sat):
        parts["low_saturation"] = -0.5
    if profile.tonal_key in (rules.get("avoid_tonal_keys") or []):
        parts["tonal_key_avoided"] = -0.4
    if profile.tonal_key in (rules.get("prefer_tonal_keys") or []):
        parts["tonal_key_preferred"] = 0.15
    max_chars = rules.get("max_headline_chars")
    if max_chars is not None and len(headline) > int(max_chars):
        parts["headline_too_long"] = -0.45
    min_zoom = rules.get("min_safe_zoom")
    if min_zoom is not None and profile.max_safe_zoom < float(min_zoom):
        parts["resolution_too_low"] = -0.6
    if rules.get("avoid_busy") and profile.contrast_std >= 0.2 and profile.saturation_mean >= 0.22:
        parts["busy_artwork"] = -0.3
    return round(sum(parts.values()), 3), parts


EXPLORATION_FIT_MARGIN = 0.12


def _apply_exploration(
    scored: list[tuple[float, CompositionSpec, dict[str, Any]]],
    prefs: PreferenceProfile,
    bonus_cap: float,
) -> list[tuple[float, CompositionSpec, dict[str, Any]]]:
    """Give unseen, well-fitting compositions a bounded chance against preference favourites."""
    leader_reasons = scored[0][2]
    leader_fit = float(leader_reasons["_fit"])
    leader_sb = float(leader_reasons["_sb"])
    out: list[tuple[float, CompositionSpec, dict[str, Any]]] = []
    for score, comp, reasons in scored:
        unseen = comp.id not in prefs.composition_weights
        fit = float(reasons["_fit"])
        if (
            unseen
            and float(reasons.get("visual_fit", 0.0)) >= 0.0
            and fit >= leader_fit - EXPLORATION_FIT_MARGIN
        ):
            bonus = min(bonus_cap, max(0.0, leader_sb - float(reasons["_sb"])))
            if bonus > 0:
                score += bonus
                reasons["exploration_bonus"] = round(bonus, 3)
        out.append((score, comp, reasons))
    out.sort(key=lambda item: -item[0])
    return out


def _deterministic_jitter(seed_text: str, candidate_id: str) -> float:
    h = hashlib.sha256(f"{seed_text}::{candidate_id}".encode("utf-8")).digest()
    return (int.from_bytes(h[:4], "big") / 0xFFFFFFFF) * 0.14


class CreativeDirector:
    """Story-driven, Second-Brain-aware creative direction engine."""

    def __init__(self, design_system: CoverDesignSystem):
        self.ds = design_system

    def direct(
        self,
        *,
        topic_title: str,
        artwork: ArtworkRecord,
        visual_profile: ArtworkVisualProfile,
        description: str = "",
        headline_override: str = "",
        topic_id: str = "",
        kicker: str = "",
        forced_family_id: str | None = None,
        forced_composition_id: str | None = None,
        forced_palette_id: str | None = None,
        forced_typography_id: str | None = None,
        preference_profile: PreferenceProfile | None = None,
        recent_covers: list[dict[str, Any]] | None = None,
        inner_slide_artwork_ids: set[str] | None = None,
        variation_index: int = 0,
        exclude_families: set[str] | None = None,
        exclude_compositions: set[str] | None = None,
        exclude_palettes: set[str] | None = None,
        harmony_hex: str | None = None,
        exploration_bonus: float = 0.0,
    ) -> CreativeBrief:
        """Rank compositions for one cover and return the brief.

        ``exploration_bonus`` (default 0, i.e. off) lets a composition with no feedback history
        cancel up to that much of the leader's Second Brain head start, but only when its
        preference-free fit is within ``EXPLORATION_FIT_MARGIN`` of the leader's and its visual
        fit is not negative. It never adds preference weight and never beats a better fit.
        """
        prefs = preference_profile or PreferenceProfile()
        history = recent_covers or []
        headline = sanitize_editorial_headline(headline_override or topic_title)
        headline_lines, italic_conn = split_headline_for_layers(headline)
        headline_words = len(headline.split())
        headline_pattern = classify_headline_pattern(headline)
        signals = _extract_story_signals(topic_title, description, artwork)
        story_moods = set(signals["moods"])

        seed_key = f"{topic_id or topic_title}|{artwork.canonical_id}|{variation_index}"

        # 1. Rank all candidate compositions (honoring forced overrides if specified)
        # Disabled families (owner decision K2) are never candidates, even when forced.
        comp_candidates = self.ds.selectable_compositions()
        if (
            forced_composition_id
            and forced_composition_id in self.ds.compositions
            and self.ds.is_selectable(forced_composition_id)
        ):
            comp_candidates = [self.ds.compositions[forced_composition_id]]
        elif forced_family_id and forced_family_id in self.ds.families and self.ds.is_selectable(forced_family_id):
            comp_candidates = self.ds.compositions_for_family(forced_family_id)
        else:
            if exclude_families:
                filtered = [c for c in comp_candidates if c.family_id not in exclude_families]
                if filtered:
                    comp_candidates = filtered
            if exclude_compositions:
                filtered = [c for c in comp_candidates if c.id not in exclude_compositions]
                if filtered:
                    comp_candidates = filtered

        scored_comps: list[tuple[float, CompositionSpec, dict[str, Any]]] = []
        for comp in comp_candidates:
            fam = self.ds.families[comp.family_id]
            score = 1.0
            reasons: dict[str, float] = {}

            # Story mood alignment (never artist-name hardcoding!)
            mood_hits = len(story_moods & (set(comp.emotional_affinities) | set(fam.preferred_moods)))
            mood_pts = min(0.75, mood_hits * 0.22)
            score += mood_pts
            reasons["story_mood_match"] = round(mood_pts, 3)

            # Visual artwork suitability (resolution, aspect, foreground cutout confidence, tonal key)
            vis_pts = 0.0
            if comp.requires_high_res_zoom:
                if visual_profile.max_safe_zoom >= 1.65:
                    vis_pts += 0.24
                elif visual_profile.max_safe_zoom < 1.25:
                    vis_pts -= 0.75
            if comp.preferred_aspect != "any":
                if comp.preferred_aspect == visual_profile.orientation:
                    vis_pts += 0.24
                else:
                    vis_pts -= 0.14
            if comp.layering_mode == "subject_depth_sandwich":
                if visual_profile.subject_foreground_confidence >= 0.45:
                    vis_pts += 0.32
                else:
                    vis_pts -= 0.40
            if comp.id == "ce_chiaroscuro_stage" and visual_profile.tonal_key == "chiaroscuro":
                vis_pts += 0.30
            if comp.id == "ce_daylight_poster" and visual_profile.tonal_key in ("high_key", "mid_balanced"):
                vis_pts += 0.24
            if comp.id == "lt_dual_knockout_bridge" and italic_conn:
                vis_pts += 0.22
            density_pts, density_parts = visual_density_fit(comp, visual_profile)
            vis_pts += density_pts
            suit_pts, suit_parts = suitability_fit(comp, visual_profile, headline)
            vis_pts += suit_pts
            if suit_parts:
                reasons["suitability_signals"] = suit_parts  # type: ignore[assignment]
            reasons["density_fit"] = density_pts
            if density_parts:
                reasons["density_signals"] = density_parts  # type: ignore[assignment]
            score += vis_pts
            reasons["visual_fit"] = round(vis_pts, 3)

            # Headline word-count suitability
            w_min, w_max = comp.preferred_headline_words
            if w_min <= headline_words <= w_max:
                score += 0.16
            else:
                score -= 0.18

            # Second Brain preference weights (real measurable influence!)
            sb_fam = prefs.family_weights.get(comp.family_id, 0.0)
            sb_comp = prefs.composition_weights.get(comp.id, 0.0)
            sb_pts = sb_fam * 1.15 + sb_comp * 1.25
            if "avoid_crowded_collage" in prefs.rejected_patterns and comp.crop_mode in ("multi_roi_4", "multi_slit_4"):
                sb_pts -= 0.55
            score += sb_pts
            reasons["second_brain_weight"] = round(sb_pts, 3)

            # Diversity check against recent history
            div = evaluate_candidate_diversity(
                design_system=self.ds,
                recent_covers=history,
                family_id=comp.family_id,
                composition_id=comp.id,
                palette_id=comp.default_palette_ids[0],
                typography_id=comp.default_typography_ids[0],
                crop_mode=comp.crop_mode,
                headline_pattern=headline_pattern,
                artwork_id=artwork.canonical_id,
                artwork_dhash=visual_profile.dhash,
                inner_slide_artwork_ids=inner_slide_artwork_ids,
            )
            score += div.net_adjustment * 0.85
            reasons["diversity_adjustment"] = round(div.net_adjustment * 0.85, 3)

            jitter = _deterministic_jitter(seed_key, comp.id)
            score += jitter
            reasons["_fit"] = score - sb_pts - jitter  # preference-free fit, used by exploration
            reasons["_sb"] = sb_pts
            scored_comps.append((score, comp, reasons))

        scored_comps.sort(key=lambda item: -item[0])
        if exploration_bonus > 0 and len(scored_comps) > 1:
            scored_comps = _apply_exploration(scored_comps, prefs, exploration_bonus)
        for _, _, item_reasons in scored_comps:
            item_reasons.pop("_fit", None)
            item_reasons.pop("_sb", None)
        chosen_comp = scored_comps[0][1]
        comp_rationale = scored_comps[0][2]

        # 2. Choose palette harmonizing with story mood, artwork color counterpoint, Second Brain, and diversity
        if forced_palette_id and forced_palette_id in self.ds.palettes:
            chosen_palette = self.ds.palettes[forced_palette_id]
        else:
            chosen_palette = self._select_palette(
                comp=chosen_comp,
                story_moods=story_moods,
                visual_profile=visual_profile,
                prefs=prefs,
                history=history,
                seed_key=seed_key,
                exclude_palettes=exclude_palettes or set(),
                harmony_hex=harmony_hex,
            )

        # 3. Choose SIL OFL typography pairing
        if forced_typography_id and forced_typography_id in self.ds.typography_pairings:
            chosen_typo = self.ds.typography_pairings[forced_typography_id]
        else:
            chosen_typo = self._select_typography(
                comp=chosen_comp,
                story_moods=story_moods,
                prefs=prefs,
                history=history,
                seed_key=seed_key,
            )

        # Final diversity verification with exact chosen palette & typography
        final_div = evaluate_candidate_diversity(
            design_system=self.ds,
            recent_covers=history,
            family_id=chosen_comp.family_id,
            composition_id=chosen_comp.id,
            palette_id=chosen_palette.id,
            typography_id=chosen_typo.id,
            crop_mode=chosen_comp.crop_mode,
            headline_pattern=headline_pattern,
            artwork_id=artwork.canonical_id,
            artwork_dhash=visual_profile.dhash,
            inner_slide_artwork_ids=inner_slide_artwork_ids,
        )

        # Craft concise editorial kicker & subline (zero em-dashes)
        clean_kicker = sanitize_editorial_headline(
            kicker or self._derive_kicker(chosen_comp.family_id, artwork)
        )
        subline = cover_credit_line(artwork.artist, artwork.date_display)
        if not subline:
            subline = artwork.museum

        neg_plan = (
            f"Target ~{int(chosen_comp.negative_space_ratio * 100)}% deliberate negative space "
            f"using {chosen_palette.name} ({chosen_palette.ground}) so artwork and typography breathe."
        )
        tex_obj = self.ds.textures[chosen_comp.texture_default]
        effects_plan = f"{tex_obj['name']} ({chosen_comp.texture_default}) + {chosen_comp.layering_mode} layering."

        sb_influence = {
            "family_weight": prefs.family_weights.get(chosen_comp.family_id, 0.0),
            "composition_weight": prefs.composition_weights.get(chosen_comp.id, 0.0),
            "palette_weight": prefs.palette_weights.get(chosen_palette.id, 0.0),
            "typography_weight": prefs.typography_weights.get(chosen_typo.id, 0.0),
            "active_cl_rules": len(prefs.continuous_learning_rules),
            "rejected_patterns_honored": list(prefs.rejected_patterns),
        }

        return CreativeBrief(
            topic_id=topic_id or re.sub(r"[^a-z0-9]+", "_", topic_title.lower()).strip("_")[:48],
            topic_title=topic_title,
            headline=headline,
            headline_lines=headline_lines,
            italic_connector=italic_conn,
            subline=subline,
            kicker=clean_kicker,
            story_core=signals["story_core"],
            target_emotion=signals["emotion"],
            viewer_hook=signals["viewer_hook"],
            visual_metaphor=signals["metaphor"],
            family_id=chosen_comp.family_id,
            composition_id=chosen_comp.id,
            palette_id=chosen_palette.id,
            typography_id=chosen_typo.id,
            texture_id=chosen_comp.texture_default,
            crop_mode=chosen_comp.crop_mode,
            layering_mode=chosen_comp.layering_mode,
            generation_method=chosen_comp.generation_method,
            negative_space_plan=neg_plan,
            effects_plan=effects_plan,
            differentiation_note=final_div.differentiation_note,
            headline_pattern=headline_pattern,
            artwork_id=artwork.canonical_id,
            artist=artwork.artist,
            artwork_title=artwork.title,
            artwork_date=artwork.date_display,
            museum=artwork.museum,
            second_brain_influence=sb_influence,
            scoring_rationale={
                "composition_scores": comp_rationale,
                "diversity": final_div.to_dict(),
                "artwork_tonal_key": visual_profile.tonal_key,
                "artwork_temperature": visual_profile.temperature,
                "artwork_safe_zoom": visual_profile.max_safe_zoom,
            },
            is_ai_generated_visual=False,
            source_provenance=f"{artwork.museum} ({artwork.rights_status})",
        )

    def _select_palette(
        self,
        *,
        comp: CompositionSpec,
        story_moods: set[str],
        visual_profile: ArtworkVisualProfile,
        prefs: PreferenceProfile,
        history: list[dict[str, Any]],
        seed_key: str,
        exclude_palettes: set[str],
        harmony_hex: str | None = None,
    ) -> PaletteSpec:
        recent_pals = [str(c.get("palette_id") or "") for c in history[-5:]]
        last_pal = self.ds.palettes.get(recent_pals[-1]) if recent_pals else None
        primary_swatch = visual_profile.pigment_swatches[0] if visual_profile.pigment_swatches else "#66605A"

        best_score = -999.0
        best_pal = self.ds.palettes[comp.default_palette_ids[0]]

        allowed_modes = set((comp.params or {}).get("palette_modes") or [])
        for pal in self.ds.palettes.values():
            if pal.id in exclude_palettes:
                continue
            if allowed_modes and pal.luminance_mode not in allowed_modes:
                continue
            score = 0.0
            if pal.id in comp.default_palette_ids:
                score += 0.45
            mood_hits = len(story_moods & set(pal.moods))
            score += min(0.55, mood_hits * 0.18)

            # Chromatic counterpoint: prefer clear separation between painting dominant tone and canvas ground
            dist = color_distance_lab_approx(pal.ground, primary_swatch)
            if 0.28 <= dist <= 0.85:
                score += 0.25
            elif dist < 0.14:
                score -= 0.22  # Painting would sink flatly into ground

            # Prevent "dark artwork always gets dark background" stereotype
            if visual_profile.tonal_key == "chiaroscuro" and pal.luminance_mode in ("light", "vivid"):
                score += 0.14
            if "avoid_excessive_dark_ground" in prefs.rejected_patterns and pal.luminance_mode == "dark":
                score -= 0.55

            # Carousel harmony: lean toward grounds close to the inner slides' background.
            # Kept below the diversity penalties so it never forces a repeat.
            if harmony_hex:
                h_dist = color_distance_lab_approx(pal.ground, harmony_hex)
                if h_dist < 0.12:
                    score += 0.30
                elif h_dist < 0.25:
                    score += 0.15

            # Second Brain learned palette preference
            score += prefs.palette_weights.get(pal.id, 0.0) * 1.1

            # Diversity penalties
            if recent_pals and pal.id == recent_pals[-1]:
                score -= 1.0
            elif pal.id in recent_pals:
                score -= 0.55
            if last_pal and pal.color_family == last_pal.color_family:
                score -= 0.35

            score += _deterministic_jitter(seed_key, f"pal:{pal.id}")
            if score > best_score:
                best_score = score
                best_pal = pal
        return best_pal

    def _select_typography(
        self,
        *,
        comp: CompositionSpec,
        story_moods: set[str],
        prefs: PreferenceProfile,
        history: list[dict[str, Any]],
        seed_key: str,
    ) -> TypographyPairing:
        recent_typos = [str(c.get("typography_id") or "") for c in history[-4:]]
        best_score = -999.0
        best_typo = self.ds.typography_pairings[comp.default_typography_ids[0]]

        locked = bool((comp.params or {}).get("typography_lock"))
        for typo in self.ds.typography_pairings.values():
            # A locked composition's structure depends on its type (a Swiss grid needs a
            # grotesk), so it keeps one type voice: only its default pairings compete.
            if locked and typo.id not in comp.default_typography_ids:
                continue
            score = 0.0
            if typo.id in comp.default_typography_ids:
                score += 0.50
            if comp.family_id in typo.recommended_families:
                score += 0.25
            score += min(0.45, len(story_moods & set(typo.moods)) * 0.15)
            score += prefs.typography_weights.get(typo.id, 0.0) * 1.05
            if recent_typos and typo.id == recent_typos[-1]:
                score -= 0.65
            elif typo.id in recent_typos:
                score -= 0.30
            score += _deterministic_jitter(seed_key, f"typ:{typo.id}")
            if score > best_score:
                best_score = score
                best_typo = typo
        return best_typo

    def _derive_kicker(self, family_id: str, artwork: ArtworkRecord) -> str:
        mapping = {
            "layered_typography": "VISUAL STUDY",
            "cinematic_editorial": "CURATED FRAME",
            "color_block": "GALLERY EDITION",
            "quiet_editorial": "MONOGRAPH PLATE",
            "fragment_detail": "CLOSE LOOKING",
            "bold_statement": "EDITORIAL THESIS",
            "conceptual_editorial": "OPTICAL ESSAY",
            "experimental_graphic": "PRINT EDITION",
            "archival_spine": "ARCHIVE DOSSIER",
            "swiss_grid": "VISUAL INDEX",
            "museum_catalogue": "CATALOGUE PLATE",
            "color_field": "COLOR STUDY",
            "archival_collage": "FROM THE FILE",
        }
        return mapping.get(family_id, "ARTFOLIO EDITION")

    def direct_multiple_options(
        self,
        *,
        topic_title: str,
        artwork: ArtworkRecord,
        visual_profile: ArtworkVisualProfile,
        count: int = 4,
        description: str = "",
        headline_override: str = "",
        topic_id: str = "",
        preference_profile: PreferenceProfile | None = None,
        recent_covers: list[dict[str, Any]] | None = None,
        exploration_bonus: float = 0.0,
    ) -> list[CreativeBrief]:
        """Generate `count` genuinely divergent creative briefs for the exact same topic."""
        briefs: list[CreativeBrief] = []
        used_families: set[str] = set()
        used_compositions: set[str] = set()
        used_palettes: set[str] = set()
        rolling_history = list(recent_covers or [])

        for idx in range(max(1, min(9, count))):
            brief = self.direct(
                topic_title=topic_title,
                artwork=artwork,
                visual_profile=visual_profile,
                description=description,
                headline_override=headline_override,
                topic_id=topic_id,
                preference_profile=preference_profile,
                recent_covers=rolling_history,
                variation_index=idx,
                exclude_families=used_families,
                exclude_compositions=used_compositions,
                exclude_palettes=used_palettes,
                exploration_bonus=exploration_bonus if idx >= 1 else 0.0,
            )
            briefs.append(brief)
            used_families.add(brief.family_id)
            used_compositions.add(brief.composition_id)
            used_palettes.add(brief.palette_id)
            rolling_history.append(
                {
                    "family_id": brief.family_id,
                    "composition_id": brief.composition_id,
                    "palette_id": brief.palette_id,
                    "typography_id": brief.typography_id,
                    "crop_mode": brief.crop_mode,
                    "headline_pattern": brief.headline_pattern,
                }
            )
        return briefs
