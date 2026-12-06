"""Regression tests for default automatic carousel preparation, reservation, and CLI boundaries."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
import pytest

import main
from scripts import prepare_feed_queue
from src import history_tracker
from src.automatic_editorial import prepare_automatic_editorial
from src.editorial_brief import EditorialBrief, EditorialNote
from src.feed_content import PreparedFeedContent
from src.models import CarouselExperimentMetadata
from tests.test_carousel_history import _experiment_metadata


def _make_source_artwork(tmp_path: Path, index: int) -> tuple[dict, str]:
    path = tmp_path / f"source-{index:02d}.jpg"
    image = Image.new("RGB", (1080, 1350), "ivory")
    draw = ImageDraw.Draw(image)
    for n in range(12):
        draw.rectangle((n * 60, n * 70, n * 60 + 260, n * 70 + 260), fill=(n * 18, 90, 150))
    image.save(path, format="JPEG", quality=92)
    artwork = {
        "id": f"aic_{100 + index}",
        "source": "aic",
        "title": f"Study {index}",
        "artist": f"Artist {index}",
        "date": "1885",
        "museum": "Art Institute of Chicago",
        "is_public_domain": True,
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        "license": "CC0",
        "local_image_path": str(path),
    }
    return artwork, str(path)


def _make_brief(sources, *, include_detail_focus: bool = False) -> EditorialBrief:
    notes = []
    for idx, source in enumerate(sources):
        focus = (0.1, 0.1, 0.7, 0.7) if (include_detail_focus and idx == 0) else None
        notes.append(
            EditorialNote(
                id=f"note-{idx + 1}",
                artwork_id=source.artwork.canonical_id,
                kind="visual_note",
                heading=f"Painted surface {idx + 1}",
                text=f"Observed brushwork and framing across study {idx + 1}.",
                focus=focus,
            )
        )
    return EditorialBrief(
        narrative="thematic_selection",
        title="Five studies in light",
        angle="Comparing brushwork across five museum studies",
        lead="Five museum works showing varied brushwork and framing.",
        source_ids=tuple(source.artwork.canonical_id for source in sources),
        notes=tuple(notes),
    )


@pytest.mark.parametrize("include_detail_focus", [False, True])
def test_automatic_editorial_five_featured_carousel_reserves_end_to_end(
    monkeypatch, tmp_path: Path, include_detail_focus: bool
):
    # 1 cover + 5 featured works = 6 total artworks (the minimum carousel boundary).
    items = [_make_source_artwork(tmp_path, i) for i in range(6)]
    artworks = tuple(item[0] for item in items)
    media_paths = tuple(item[1] for item in items)
    metadata = _experiment_metadata(featured_count=5)

    acquired = PreparedFeedContent(
        "carousel",
        artworks,
        media_paths,
        "Initial carousel caption",
        publication_metadata=metadata,
        theme_id="winter_light",
        theme_family="light",
        carousel_format="LIGHT_STUDY",
    )

    monkeypatch.setattr(
        "src.automatic_editorial.generate_automatic_brief",
        lambda sources, theme_title: _make_brief(sources, include_detail_focus=include_detail_focus),
    )

    content = prepare_automatic_editorial(acquired, tmp_path / "editorial")

    assert content.publication_format == "carousel"
    assert len(content.artworks) == 6
    assert len(content.media_paths) == 6
    assert content.publication_ids == tuple(a["id"] for a in artworks)
    validated = CarouselExperimentMetadata.model_validate(content.publication_metadata)
    assert validated.featured_count == 5

    # End-to-end reservation with durable history_tracker must succeed without metadata error.
    history = {"posted_artworks": [], "publications": []}
    uploads = []
    monkeypatch.setattr(history_tracker, "load_history_with_etag", lambda: (history, "etag-1"))
    monkeypatch.setattr(history_tracker, "_upload_history", lambda updated, etag: uploads.append((updated, etag)))
    monkeypatch.setattr(history_tracker, "_require_production_authorization", lambda *args, **kwargs: None)

    publication_id = history_tracker.reserve_carousel(
        dict(content.artworks[0]),
        [dict(art) for art in content.artworks[1:]],
        theme_id=content.theme_id,
        theme_family=content.theme_family,
        carousel_format=content.carousel_format,
        publication_metadata=content.publication_metadata,
    )

    assert publication_id
    assert len(history["posted_artworks"]) == 6
    assert history["posted_artworks"][0]["publication_role"] == "COVER"


def test_prepare_feed_queue_check_refill_defaults_to_automatic_and_detects_carousel_stock(
    monkeypatch, tmp_path: Path, capsys
):
    monkeypatch.delenv("ARTFOLIO_FEED_CONTENT_MODE", raising=False)
    sha = "a" * 40
    manifest = {
        "schema_version": 1,
        "packages": [
            {
                "id": "pkg-1",
                "state": "READY",
                "expires_at": datetime(2026, 12, 10, tzinfo=timezone.utc).isoformat(),
                "content": {
                    "content_kind": "legacy",
                    "publication_format": "carousel",
                },
            }
        ],
    }

    class FakeRemote:
        def __init__(self, directory):
            self.directory = directory

        def _read_manifest(self):
            return manifest, "etag-1"

    with (
        patch.object(prepare_feed_queue, "R2PreparedFeedQueue", FakeRemote),
        patch.object(
            prepare_feed_queue,
            "_refill_decision",
            return_value={"refill_needed": False, "reason": "READY_PRESENT"},
        ),
    ):
        rc = prepare_feed_queue.run(
            [
                "--directory",
                str(tmp_path / "queue"),
                "--r2",
                "--skip-keychain",
                "--check-refill",
                "--expected-sha",
                sha,
            ]
        )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["reason"] == "CAROUSEL_STOCK_PRESENT"
    assert payload["ready_carousel_count"] == 1
    assert payload["refill_needed"] is False


def test_main_rejects_removed_editorial_content_mode():
    with pytest.raises(SystemExit) as excinfo:
        main.main(["--dry-run", "--content-mode", "editorial"])
    assert excinfo.value.code == 2


def _stub_carousel_plan(monkeypatch, tmp_path: Path):
    """Stub selection/planning so only the render-vs-handoff branch is exercised."""
    from types import SimpleNamespace

    items = [_make_source_artwork(tmp_path, i) for i in range(6)]
    cover_art, featured = items[0][0], [item[0] for item in items[1:]]
    plan = SimpleNamespace(
        cover=SimpleNamespace(artwork=cover_art, local_image_path=cover_art["local_image_path"]),
        featured_artworks=featured,
        caption="Caption",
        theme=SimpleNamespace(
            id="winter_light",
            family=SimpleNamespace(value="light"),
            format=SimpleNamespace(value="LIGHT_STUDY"),
        ),
    )
    monkeypatch.setattr(main.history_tracker, "get_posted_ids", lambda: set())
    monkeypatch.setattr(main.history_tracker, "get_recent_carousel_theme_history", lambda: [])
    monkeypatch.setattr(main, "_get_grid_color_tone_for_run", lambda _dry_run: "warm")
    monkeypatch.setattr(main, "_preceding_post_distance_minutes", lambda _run_time: None)
    monkeypatch.setattr(main, "_select_carousel_artworks", lambda *_a, **_kw: object())
    monkeypatch.setattr(main, "_build_carousel_content_plan", lambda *_a, **_kw: plan)
    monkeypatch.setattr(main, "_carousel_publication_metadata", lambda *_a, **_kw: {})
    return plan, [item[1] for item in items]


def test_automatic_queue_preparation_skips_legacy_carousel_render(monkeypatch, tmp_path: Path):
    _plan, source_paths = _stub_carousel_plan(monkeypatch, tmp_path)
    monkeypatch.setattr(
        main, "_render_carousel_content",
        lambda *_a, **_kw: pytest.fail("legacy carousel render should be skipped"),
    )
    slot = tmp_path / "slot"
    slot.mkdir()

    acquired = prepare_feed_queue._prepare("carousel", slot, set(), automatic_editorial=True)

    assert list(acquired.media_paths) == source_paths
    assert list(slot.glob("carousel_*.jpg")) == []


def test_automatic_preparation_still_fails_closed_on_unreadable_cover(monkeypatch, tmp_path: Path):
    plan, _ = _stub_carousel_plan(monkeypatch, tmp_path)
    Path(plan.cover.local_image_path).write_bytes(b"not an image")
    monkeypatch.setattr(
        main, "_render_carousel_content",
        lambda *_a, **_kw: pytest.fail("legacy carousel render should be skipped"),
    )
    slot = tmp_path / "slot"
    slot.mkdir()

    from PIL import UnidentifiedImageError

    with pytest.raises(UnidentifiedImageError):
        prepare_feed_queue._prepare("carousel", slot, set(), automatic_editorial=True)
