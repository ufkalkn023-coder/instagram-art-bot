"""Unit tests for local, explainable editorial story similarity detection."""

from __future__ import annotations

from src.editorial_story_similarity import (
    detect_story_similarity,
    normalize_draft,
)


def test_same_story_with_different_artworks_triggers_advisory_warning() -> None:
    """Case 1: Different artworks repeating the same editorial claim should warn without blocking."""
    new_draft = {
        "id": "draft-candlelight-2026-12",
        "title": "Why 17th-Century Painters Used a Single Candle to Stage Solitude",
        "topic": {
            "topic_id": "baroque_candlelight_solitude",
            "category": "mood_atmosphere",
            "format_type": "visual_question",
            "description_en": "How candlelight and deep shadow shape quiet domestic solitude.",
        },
        "story_summary": (
            "Painters used a single candle flame and deep shadow to turn quiet domestic "
            "interiors into intimate scenes of solitude."
        ),
        "artworks": [
            {"canonical_id": "aic_101", "artist": "Georges de La Tour"},
            {"canonical_id": "met_202", "artist": "Godfried Schalcken"},
        ],
    }
    past_drafts = [
        {
            "id": "draft-baroque-rooms-2026-11",
            "title": "Candlelight and Quiet Rooms in Baroque Painting",
            "topic": {
                "topic_id": "quiet_candlelit_interiors",
                "category": "mood_atmosphere",
                "format_type": "E",
                "description_en": "Baroque candlelit interiors using dark shadow for solitary intimacy.",
            },
            "story_summary": (
                "Baroque artists relied on candlelight, dark shadow, and quiet rooms "
                "to stage solitary domestic intimacy."
            ),
            "artworks": [
                {"canonical_id": "rijksmuseum_901", "artist": "Gerrit van Honthorst"},
                {"canonical_id": "cleveland_902", "artist": "Joseph Wright of Derby"},
            ],
        }
    ]

    report = detect_story_similarity(new_draft, past_drafts)

    assert report.advisory_only is True
    assert report.blocked is False
    assert report.has_warnings is True
    assert len(report.warnings) == 1

    match = report.warnings[0]
    assert match.draft_id == "draft-baroque-rooms-2026-11"
    assert match.warning is True
    assert match.match_type == "same_claim_different_artworks"
    assert match.shared_artwork_ids == ()
    assert match.signal_scores["artwork_overlap"] == 0.0
    assert match.signal_scores["story_summary"] >= 0.45
    assert {"candlelight", "interior", "shadow", "solitude"}.issubset(
        set(match.shared_concepts)
    )
    assert any("different artworks" in reason.lower() for reason in match.reasons)
    assert any("story claim concepts" in reason.lower() for reason in match.reasons)


def test_same_artwork_with_different_story_does_not_warn() -> None:
    """Case 2: Reusing the exact same artwork for a genuinely different story must not warn."""
    new_draft = {
        "id": "draft-vermeer-optics",
        "title": "How Vermeer Built Optical Depth With Camera Obscura Blur",
        "narrative_format": "detail_discovery",
        "topic": {
            "topic_id": "vermeer_optical_blur",
            "category": "technique",
            "description_en": "Lens-like specular highlights and foreground optical blur.",
        },
        "story_summary": (
            "Vermeer painted out-of-focus specular highlights and soft lens circles "
            "to construct optical depth across the foreground bread basket."
        ),
        "artworks": [
            {"canonical_id": "rijksmuseum_sk_a_2344", "artist": "Johannes Vermeer"}
        ],
    }
    past_drafts = [
        {
            "id": "draft-vermeer-textile-trade",
            "title": "The Delft Textile Trade Hidden in One Blue Apron",
            "narrative_format": "historical_context",
            "topic": {
                "topic_id": "delft_indigo_textiles",
                "category": "material_history",
                "description_en": "Imported indigo dye and guild wool commerce in Delft.",
            },
            "story_summary": (
                "Imported indigo dye and guild wool markets explain why a working maid's "
                "blue apron carried real economic weight in seventeenth-century Delft."
            ),
            "artworks": [
                {"canonical_id": "rijksmuseum_sk_a_2344", "artist": "Johannes Vermeer"}
            ],
        }
    ]

    report = detect_story_similarity(new_draft, past_drafts)

    assert report.advisory_only is True
    assert report.blocked is False
    assert report.has_warnings is False
    assert report.warnings == ()
    assert len(report.most_similar) == 1

    match = report.most_similar[0]
    assert match.warning is False
    assert match.shared_artwork_ids == ("rijksmuseum_sk_a_2344",)
    assert match.signal_scores["artwork_overlap"] == 1.0
    assert "shared_artwork_alone_not_a_warning" in match.suppressed_reasons


def test_same_artist_with_two_unrelated_topics_does_not_warn() -> None:
    """Case 3: Same artist across two unrelated topics must not produce a warning."""
    new_draft = {
        "id": "draft-monet-steam-rail",
        "title": "Monet's Obsession With Steam and Iron at Gare Saint-Lazare",
        "narrative_format": "historical_context",
        "topic": {
            "topic_id": "monet_industrial_railways",
            "category": "urban_modernity",
            "description_en": "Locomotives, coal smoke, and iron glass roofs in Paris.",
        },
        "story_summary": (
            "Claude Monet painted locomotives, billowing coal smoke, and iron glass roofs "
            "to capture the speed of industrial rail travel in Paris."
        ),
        "artworks": [
            {"canonical_id": "aic_16568", "artist": "Claude Monet"},
            {"canonical_id": "met_437133", "artist": "Claude Monet"},
        ],
    }
    past_drafts = [
        {
            "id": "draft-monet-cataract-vision",
            "title": "How Monet's Failing Cataract Eyesight Shifted His Giverny Palette",
            "narrative_format": "artist_discovery",
            "topic": {
                "topic_id": "monet_cataract_palette",
                "category": "artist_biography",
                "description_en": "Medical eyesight changes altering late garden pigments.",
            },
            "story_summary": (
                "Advancing cataracts yellowed Claude Monet's perception of white water lilies, "
                "pushing his late garden brushwork toward fiery reds and dense ochre."
            ),
            "artworks": [
                {"canonical_id": "met_437127", "artist": "Claude Monet"},
                {"canonical_id": "cleveland_1960_81", "artist": "Claude Monet"},
            ],
        }
    ]

    report = detect_story_similarity(new_draft, past_drafts)

    assert report.has_warnings is False
    assert report.blocked is False
    assert len(report.most_similar) == 1
    match = report.most_similar[0]
    assert match.shared_artists == ("claude monet",)
    assert match.shared_artwork_ids == ()
    assert match.signal_scores["story_summary"] < 0.20
    assert "shared_artist_alone_not_a_warning" in match.suppressed_reasons


def test_same_title_style_with_unrelated_narratives_does_not_match() -> None:
    """Two unrelated stories sharing a headline template must not be flagged."""
    new_draft = {
        "id": "draft-5-night",
        "title": "5 Paintings That Changed How We See Night",
        "narrative_format": "visual_collection",
        "story_summary": (
            "Renaissance astronomers and nocturne painters studied lunar craters, "
            "eclipse shadows, and starlit winter skies."
        ),
        "artwork_ids": ["met_1001", "aic_1002"],
    }
    past_drafts = [
        {
            "id": "draft-5-fashion",
            "title": "5 Paintings That Changed How We See Fashion",
            "narrative_format": "visual_collection",
            "story_summary": (
                "Court tailors used Venetian silk, metallic embroidery, and stiff lace "
                "collars to signal aristocratic rank in royal portraits."
            ),
            "artwork_ids": ["rijksmuseum_2001", "cleveland_2002"],
        },
        {
            "id": "draft-why-unfinished",
            "title": "Why Painters Left Unfinished Edges on Winter Landscapes",
            "narrative_format": "visual_question",
            "story_summary": (
                "Exposed linen margins and raw chalk underdrawing show how studio "
                "sketches stayed deliberately incomplete."
            ),
            "artwork_ids": ["smithsonian_3001"],
        },
    ]

    report = detect_story_similarity(new_draft, past_drafts)

    assert report.has_warnings is False
    assert report.warnings == ()
    fashion_match = next(m for m in report.most_similar if m.draft_id == "draft-5-fashion")
    assert fashion_match.warning is False
    assert fashion_match.signal_scores["title_substance"] == 0.0
    assert "title_style_similarity_without_story_overlap" in fashion_match.suppressed_reasons


def test_tolerates_legacy_partial_and_malformed_manifests() -> None:
    """Old manifests with missing fields, None values, legacy IDs, or caption-only text work safely."""
    new_draft = {
        "id": "studio-new-01",
        "theme_title": "Letters Held in Quiet Rooms",
        "copy_bundle": {
            "cover_headline": "Letters Held in Quiet Rooms",
            "opening_hook": "A folded letter turns a quiet domestic room into suspended drama.",
            "narrative_paragraph": (
                "Dutch interior painters used half-open letters and soft window light "
                "to suggest unseen correspondence and private emotion."
            ),
        },
        "artworks": [
            {
                "source": "aic",
                "source_id": "555",
                "artist_name": "Gabriel Metsu",
                "inclusion_reason_en": "A woman pauses beside a window while reading a folded letter.",
            }
        ],
    }

    legacy_manifest_matching = {
        "id": "legacy-2025-04",
        "theme_title": "Private Letters by the Window",
        "caption": (
            "Dutch interior scenes used folded letters and quiet window light to imply "
            "unseen correspondence and private emotion.\n\n"
            "1. Gerard ter Borch, Woman Reading a Letter (1662) - Rijksmuseum\n"
            "#artfolio #arthistory #dutchpainting"
        ),
        "artworks": [{"id": "artic_9999"}],  # legacy artic_ prefix normalized to aic_ via normalize_artwork_id
    }
    empty_legacy = {}
    none_fields_legacy = {
        "id": "legacy-nulls",
        "title": None,
        "topic": None,
        "artworks": None,
        "story_summary": None,
        "narrative_format": None,
    }
    brief_style = {
        "id": "brief-01",
        "title": "Bronze Casting in Renaissance Florence",
        "narrative": "comparison",
        "source_ids": ["met_111", "met_222"],
        "angle": "Lost-wax bronze furnaces demanded guild teamwork and precise alloy timing.",
        "notes": [
            {"id": "n1", "artwork_id": "met_111", "kind": "visual_note", "text": "Hollow bronze walls show wax channels."}
        ],
    }

    report = detect_story_similarity(
        new_draft,
        [
            new_draft,  # same id: excluded automatically
            "not-a-dict",  # malformed entry: safely skipped
            None,  # malformed entry: safely skipped
            legacy_manifest_matching,
            empty_legacy,
            none_fields_legacy,
            brief_style,
        ],
    )

    assert report.advisory_only is True
    assert report.blocked is False
    assert report.skipped_count == 3  # self + "not-a-dict" + None
    assert report.compared_count == 4
    assert report.has_warnings is True
    assert report.warnings[0].draft_id == "legacy-2025-04"
    assert report.warnings[0].match_type == "same_claim_different_artworks"

    # Verify legacy artwork ID normalization and JSON-serializable report payload.
    normalized_legacy = normalize_draft(legacy_manifest_matching)
    assert normalized_legacy.artwork_ids == ("aic_9999",)
    payload = report.to_dict()
    assert payload["blocked"] is False
    assert payload["advisory_only"] is True
    assert len(payload["warnings"]) == 1
