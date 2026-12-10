"""Unit tests for the shared Carousel and Reel editorial research packet builder."""

from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest

from src.editorial_research_packet import (
    DEFAULT_POOL_INDEX_PATH,
    DEFAULT_VERIFIED_EXAMPLE_ID,
    EditorialInterpretation,
    VisibleDetail,
    build_carousel_proposal,
    build_editorial_research_packet,
    build_format_proposals,
    build_reel_proposal,
    build_verified_artfolio_example,
    load_pool_artwork_record,
    main,
)
from src.models import NormalizedArtwork


def _sample_normalized_artwork(**overrides) -> NormalizedArtwork:
    base = {
        "source": "rijksmuseum",
        "source_id": "SK-A-2704",
        "title": "The Nieuwe Haarlemse Sluis on the Singel",
        "artist_name": "Matthijs Maris",
        "creation_date": "1871",
        "medium": "oil on canvas",
        "dimensions": "height 46.5 cm; width 35 cm",
        "museum_name": "Rijksmuseum, Amsterdam",
        "museum_url": "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-2704--613a6767aa74623eb08e9ab57b06c2bf",
        "image_url": "https://iiif.micr.io/pxLmH/full/,2560/0/default.jpg",
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        "rights_text": "Rijksmuseum Open Data Public Domain",
        "is_public_domain": True,
        "license": None,
        "description": (
            "Beneath this city view is a landscape with a ferry; probably an oil sketch "
            "Jacob had left behind. The bright green brushstrokes in the brown foreground "
            "at the right are from the overgrown bank underneath."
        ),
    }
    base.update(overrides)
    return NormalizedArtwork(**base)


def test_build_packet_is_read_only_and_separates_all_layers_and_sources():
    raw_record = {
        "canonical_id": "rijksmuseum_SK-A-2704",
        "source": "rijksmuseum",
        "title": "The Nieuwe Haarlemse Sluis on the Singel",
        "artist": "Matthijs Maris",
        "date": "1871",
        "institution": "Rijksmuseum, Amsterdam",
        "medium": "oil on canvas",
        "dimensions_cm": "height 46.5 cm; width 35 cm",
        "museum_url": "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-2704--613a6767aa74623eb08e9ab57b06c2bf",
        "image_url": "https://iiif.micr.io/pxLmH/full/,2560/0/default.jpg",
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        "rights_basis": "CONFIRMED_PUBLIC_DOMAIN",
        "description": "Beneath this city view is a landscape with a ferry.",
    }
    snapshot = copy.deepcopy(raw_record)

    packet = build_editorial_research_packet(
        raw_record,
        visible_details=(
            VisibleDetail(
                id="green_bank_right",
                heading="Green brushstrokes in the lower right",
                observation="Pale green strokes emerge through the brown foreground beside the boat.",
                focus=(0.52, 0.72, 0.98, 0.98),
                location_hint="lower right foreground",
            ),
        ),
        editorial_interpretations=(
            EditorialInterpretation(
                id="layered_canvas_reading",
                claim="The visible green strokes turn the brown foreground into proof of an earlier composition.",
                grounded_in=("green_bank_right", "curatorial_note"),
            ),
        ),
    )

    assert raw_record == snapshot
    assert packet.museum_facts.canonical_id == "rijksmuseum_SK-A-2704"
    assert packet.museum_facts.curatorial_note == "Beneath this city view is a landscape with a ferry."
    assert len(packet.visible_details) == 1
    assert len(packet.editorial_interpretations) == 1
    assert packet.editorial_interpretations[0].is_editorial_interpretation is True
    assert packet.sources.image_url == "https://iiif.micr.io/pxLmH/full/,2560/0/default.jpg"
    assert (
        packet.sources.museum_record_url
        == "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-2704--613a6767aa74623eb08e9ab57b06c2bf"
    )
    assert packet.sources.rights_status == "CONFIRMED_PUBLIC_DOMAIN"
    assert packet.sources.rights_source == "CONFIRMED_PUBLIC_DOMAIN"
    assert packet.sources.license is None
    assert packet.sources.rights_verified is True
    assert packet.sources.missing_fields == ("license",)
    assert packet.manual_review_required is True
    assert packet.publication_ready is False


def test_missing_sources_and_licenses_are_never_fabricated():
    minimal_record = {
        "canonical_id": "met_437180",
        "source": "met",
        "title": "The Rebuke of Adam and Eve",
        "artist": "Charles Joseph Natoire",
    }

    packet = build_editorial_research_packet(minimal_record)

    assert packet.sources.image_url is None
    assert packet.sources.museum_record_url is None
    assert packet.sources.rights_status is None
    assert packet.sources.rights_source is None
    assert packet.sources.license is None
    assert packet.sources.rights_verified is False
    assert packet.sources.missing_fields == (
        "image_url",
        "museum_record_url",
        "rights_status",
        "rights_source",
        "license",
    )
    assert packet.museum_facts.curatorial_note is None


def test_normalized_artwork_respects_strict_rights_policy():
    restricted = _sample_normalized_artwork(
        is_public_domain=False,
        rights_status="CONFIRMED_PUBLIC_DOMAIN",
    )
    packet = build_editorial_research_packet(restricted)
    assert packet.sources.rights_verified is False

    confirmed = _sample_normalized_artwork(license="CC0 1.0")
    confirmed_packet = build_editorial_research_packet(confirmed)
    assert confirmed_packet.sources.rights_verified is True
    assert confirmed_packet.sources.license == "CC0 1.0"
    assert confirmed_packet.sources.missing_fields == ()


def test_rejects_conflated_urls_invalid_scheme_em_dash_and_unknown_grounding():
    artwork = _sample_normalized_artwork()

    with pytest.raises(ValueError, match="stored separately"):
        build_editorial_research_packet(
            artwork,
            image_url="https://www.rijksmuseum.nl/nl/collectie/object/SK-A-2704",
            museum_record_url="https://www.rijksmuseum.nl/nl/collectie/object/SK-A-2704",
        )

    with pytest.raises(ValueError, match="valid HTTPS URL"):
        build_editorial_research_packet(artwork, image_url="http://example.com/image.jpg")

    with pytest.raises(ValueError, match="em-dashes"):
        VisibleDetail(
            id="bad_dash",
            heading="Green paint — lower right",
            observation="Muted green strokes show through the brown foreground.",
        )

    with pytest.raises(ValueError, match="stock hook or unsupported intention"):
        EditorialInterpretation(
            id="bad_intent",
            claim="The artist intended to hide a landscape under the canal view.",
        )

    with pytest.raises(ValueError, match="unknown grounding"):
        build_editorial_research_packet(
            artwork,
            editorial_interpretations=(
                EditorialInterpretation(
                    id="ungrounded",
                    claim="The pale bridge holds the upper half of the composition together.",
                    grounded_in=("nonexistent_detail",),
                ),
            ),
        )


def test_carousel_visual_comparison_and_reel_single_detail_from_same_packet():
    primary_packet = build_editorial_research_packet(
        _sample_normalized_artwork(),
        visible_details=(
            VisibleDetail(
                id="green_bank_right",
                heading="Green paint under brown quay",
                observation="Pale green strokes sit inside the warm brown paint along the lower right.",
                focus=(0.52, 0.72, 0.98, 0.98),
            ),
        ),
        editorial_interpretations=(
            EditorialInterpretation(
                id="surface_history",
                claim="Comparing the visible underpaint against the finished canal view exposes two stages of work.",
                grounded_in=("green_bank_right", "curatorial_note"),
            ),
        ),
    )
    companion_packet = build_editorial_research_packet(
        {
            "canonical_id": "rijksmuseum_SK-A-3093",
            "source": "rijksmuseum",
            "title": "Autumn Landscape",
            "artist": "Johan Hendrik Weissenbruch",
            "date": "c. 1875 to c. 1903",
            "institution": "Rijksmuseum, Amsterdam",
            "museum_url": "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-3093--e970539d014545c6029ba1958af578a9",
            "image_url": "https://iiif.micr.io/HTuyN/full/2560,/0/default.jpg",
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
            "rights_basis": "CONFIRMED_PUBLIC_DOMAIN",
            "description": "In Autumn Landscape the paint layers were applied wet-on-wet.",
        },
        visible_details=(
            VisibleDetail(
                id="wet_sky",
                heading="Wet-on-wet grey horizon",
                observation="Soft grey brushstrokes blend directly into the low horizon line across the polder.",
            ),
        ),
    )

    dual = build_format_proposals(
        primary_packet,
        companion_packet=companion_packet,
        comparison_aspect="layered paint surfaces",
        reel_detail_id="green_bank_right",
    )

    assert dual.carousel.mode == "visual_comparison"
    assert dual.carousel.companion_artwork_ids == ("rijksmuseum_SK-A-3093",)
    assert any(slide.role == "comparison" for slide in dual.carousel.slides)
    assert dual.carousel.manual_review_required is True
    assert dual.carousel.publication_ready is False

    assert dual.reel.mode == "single_detail_story"
    assert dual.reel.focus_detail_id == "green_bank_right"
    assert dual.reel.estimated_duration_seconds >= 20.0
    assert dual.reel.audio_mode == "silent_manual_music"
    assert dual.reel.safe_zone_px == {"top": 110, "right": 115, "bottom": 260, "left": 70}
    assert [beat.role for beat in dual.reel.beats] == [
        "detail_hook",
        "visual_evidence",
        "museum_context",
        "full_reveal",
        "provenance_card",
    ]


def test_format_proposal_guardrails_reject_insufficient_evidence():
    empty_packet = build_editorial_research_packet(
        {
            "canonical_id": "met_437180",
            "source": "met",
            "title": "The Rebuke of Adam and Eve",
        }
    )

    with pytest.raises(ValueError, match="visible detail or curatorial note"):
        build_carousel_proposal(empty_packet)

    with pytest.raises(ValueError, match="at least one visible detail"):
        build_reel_proposal(empty_packet)


def test_verified_artfolio_example_loads_local_pool_and_produces_both_formats():
    assert DEFAULT_POOL_INDEX_PATH.exists()
    raw_record = load_pool_artwork_record(DEFAULT_POOL_INDEX_PATH, DEFAULT_VERIFIED_EXAMPLE_ID)
    assert raw_record["canonical_id"] == "rijksmuseum_SK-A-2704"

    example = build_verified_artfolio_example(DEFAULT_POOL_INDEX_PATH)

    assert example.packet.museum_facts.canonical_id == "rijksmuseum_SK-A-2704"
    assert example.packet.sources.rights_verified is True
    assert example.packet.sources.license is None
    assert "license" in example.packet.sources.missing_fields
    assert example.packet.sources.image_url != example.packet.sources.museum_record_url

    assert example.carousel.mode == "slide_sequence"
    assert len(example.carousel.slides) == 8
    assert example.reel.mode == "single_detail_story"
    assert example.reel.focus_detail_id == "green_underpaint_right"
    assert example.reel.estimated_duration_seconds == 24.5

    for slide in example.carousel.slides:
        assert "\u2014" not in slide.headline
        assert "\u2014" not in slide.body
    for beat in example.reel.beats:
        assert "\u2014" not in beat.on_screen_text


def test_cli_builds_packet_from_local_pool_selection(capsys):
    exit_code = main(
        [
            "--input",
            str(DEFAULT_POOL_INDEX_PATH),
            "--artwork-id",
            DEFAULT_VERIFIED_EXAMPLE_ID,
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert payload["schema_version"] == "artfolio-research-packet-v1"
    assert payload["museum_facts"]["canonical_id"] == "rijksmuseum_SK-A-2704"
    sources = payload["sources"]
    assert sources["museum_record_url"].startswith("https://www.rijksmuseum.nl/")
    assert sources["image_url"].startswith("https://iiif.micr.io/")
    assert sources["museum_record_url"] != sources["image_url"]
    assert sources["rights_status"] == "CONFIRMED_PUBLIC_DOMAIN"
    assert sources["rights_source"] == "CONFIRMED_PUBLIC_DOMAIN"
    assert sources["license"] is None
    assert sources["missing_fields"] == ["license"]
    assert payload["manual_review_required"] is True
    assert payload["publication_ready"] is False


def test_cli_example_and_subprocess_end_to_end():
    proc = subprocess.run(
        [sys.executable, "-m", "src.editorial_research_packet", "--example"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)

    assert payload["packet"]["museum_facts"]["canonical_id"] == "rijksmuseum_SK-A-2704"
    assert payload["packet"]["sources"]["license"] is None
    assert payload["packet"]["sources"]["missing_fields"] == ["license"]
    assert payload["carousel"]["mode"] == "slide_sequence"
    assert payload["reel"]["mode"] == "single_detail_story"
    assert payload["reel"]["audio_mode"] == "silent_manual_music"


def test_cli_custom_local_selection_with_proposals_and_output_file(tmp_path):
    selection_path = tmp_path / "selection.json"
    output_path = tmp_path / "packet_out.json"
    selection_payload = {
        "artwork": {
            "canonical_id": "rijksmuseum_SK-A-2704",
            "source": "rijksmuseum",
            "title": "The Nieuwe Haarlemse Sluis on the Singel",
            "artist": "Matthijs Maris",
            "date": "1871",
            "institution": "Rijksmuseum, Amsterdam",
            "museum_record_url": "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-2704",
            "image_url": "https://iiif.micr.io/pxLmH/full/,2560/0/default.jpg",
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
            "description": "Beneath this city view is a landscape with a ferry.",
        },
        "companion_artwork": {
            "canonical_id": "rijksmuseum_SK-A-3093",
            "source": "rijksmuseum",
            "title": "Autumn Landscape",
            "artist": "Johan Hendrik Weissenbruch",
            "institution": "Rijksmuseum, Amsterdam",
            "museum_url": "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-3093",
            "image_url": "https://iiif.micr.io/HTuyN/full/2560,/0/default.jpg",
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
            "description": "In Autumn Landscape the paint layers were applied wet-on-wet.",
        },
        "visible_details": [
            {
                "id": "green_bank_right",
                "heading": "Green brushstrokes in the lower right",
                "observation": "Pale green strokes emerge through the brown foreground beside the boat.",
                "focus": [0.52, 0.72, 0.98, 0.98],
            }
        ],
        "comparison_aspect": "layered paint surfaces",
    }
    raw_input = json.dumps(selection_payload, indent=2)
    selection_path.write_text(raw_input, encoding="utf-8")

    exit_code = main(
        [
            "--input",
            str(selection_path),
            "--with-proposals",
            "--output",
            str(output_path),
        ]
    )
    assert exit_code == 0
    assert selection_path.read_text(encoding="utf-8") == raw_input

    result = json.loads(output_path.read_text(encoding="utf-8"))
    sources = result["packet"]["sources"]
    assert sources["museum_record_url"] == "https://www.rijksmuseum.nl/nl/collectie/object/SK-A-2704"
    assert sources["image_url"] == "https://iiif.micr.io/pxLmH/full/,2560/0/default.jpg"
    assert sources["rights_status"] == "CONFIRMED_PUBLIC_DOMAIN"
    assert sources["rights_source"] is None
    assert sources["license"] is None
    assert sources["missing_fields"] == ["rights_source", "license"]
    assert result["carousel"]["mode"] == "visual_comparison"
    assert result["carousel"]["companion_artwork_ids"] == ["rijksmuseum_SK-A-3093"]
    assert result["reel"]["focus_detail_id"] == "green_bank_right"


def test_cli_reports_clear_errors_for_ambiguous_or_missing_input(capsys, tmp_path):
    exit_ambiguous = main(["--input", str(DEFAULT_POOL_INDEX_PATH)])
    assert exit_ambiguous == 2
    assert "pass --artwork-id" in capsys.readouterr().err

    exit_unknown = main(
        [
            "--input",
            str(DEFAULT_POOL_INDEX_PATH),
            "--artwork-id",
            "nonexistent_999",
        ]
    )
    assert exit_unknown == 2
    assert "not found" in capsys.readouterr().err

    exit_missing_file = main(["--input", str(tmp_path / "does_not_exist.json")])
    assert exit_missing_file == 2
    assert "Input file not found" in capsys.readouterr().err
