"""Read-only production gates for the versioned durable publication state."""

from types import SimpleNamespace
from pathlib import Path

import pytest

import main
from scripts.bootstrap_publication_recovery import build_candidate
from src import history_tracker, instagram_poster, production_config, publication_state
from src.production_config import ProductionConfigurationError
from tests.test_feed_schedule_runtime import SCHEDULED
from tests.test_publication_state import safety_candidate, store_for
from tests.test_receipt_timestamp_compat import recovered_receipt


def _configure(monkeypatch, *, public_url="https://media.example"):
    values = {
        "INSTAGRAM_ACCOUNT_ID": "account-1",
        "INSTAGRAM_ACCESS_TOKEN": "token",
        "CLOUDFLARE_R2_ACCOUNT_ID": "account",
        "CLOUDFLARE_R2_ACCESS_KEY_ID": "media-key",
        "CLOUDFLARE_R2_SECRET_ACCESS_KEY": "media-secret",
        "CLOUDFLARE_R2_BUCKET_NAME": "media",
        "CLOUDFLARE_STATE_R2_ACCESS_KEY_ID": "state-key",
        "CLOUDFLARE_STATE_R2_SECRET_ACCESS_KEY": "state-secret",
        "CLOUDFLARE_STATE_R2_BUCKET_NAME": "state",
        "CLOUDFLARE_R2_PUBLIC_URL": public_url,
        "ARTFOLIO_RIGHTS_POLICY": "strict_public_domain",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(instagram_poster, "validate_instagram_account_access", lambda *_: None)


def _fake_store(monkeypatch, *, safety=None, safety_present=True, receipts=True):
    state = publication_state.validate_safety_state(safety or safety_candidate())
    calls = []
    class Store:
        def load_safety(self):
            calls.append("safety-read")
            if not safety_present:
                raise publication_state.StateValidationError(
                    "RECOVERY_STATE_NOT_BOOTSTRAPPED: publication_safety_state.v2.json"
                )
            return state, '"etag"'
        def load_receipts(self):
            calls.append("receipts-read")
            if not receipts:
                raise publication_state.StateValidationError("Receipt ledger missing")
            return SimpleNamespace(generation=1, records=[]), '"receipt-etag"'
    monkeypatch.setattr(publication_state, "PublicationStateStore", Store)
    monkeypatch.setattr(
        publication_state,
        "validate_state_bucket_lifecycle",
        lambda _store: pytest.fail("runtime requested bucket lifecycle configuration"),
    )
    return calls


def test_preflight_reads_both_durable_objects_without_mutation(monkeypatch):
    _configure(monkeypatch)
    calls = _fake_store(monkeypatch)
    monkeypatch.setattr(history_tracker, "_upload_history", lambda *_: pytest.fail("preflight wrote state"))
    assert production_config.validate_carousel_production_preflight() == {"gemini": "disabled"}
    assert calls == ["safety-read", "receipts-read"]


def test_preflight_accepts_recovered_compact_offset_receipt_without_mutation(monkeypatch):
    _configure(monkeypatch)
    receipts = publication_state.seal({
        "schema_version": 2, "generation": 1, "source_artifact": "test-recovery",
        "source_sha256": "a" * 64, "record_count": 1,
        "records": [recovered_receipt("2026-08-24T14:39:56+0000")],
    })
    store, client = store_for(safety_candidate(), receipts)
    monkeypatch.setattr(publication_state, "PublicationStateStore", lambda: store)
    assert production_config.validate_carousel_production_preflight() == {"gemini": "disabled"}
    assert client.puts == 0


def test_preflight_accepts_all_authoritative_recovered_receipts(monkeypatch):
    evidence = Path.home() / "Documents/UfukOS/900-Archive/Agent-Logs/Codex/carousel-history-recovery"
    if not evidence.exists():
        pytest.skip("external forensic artifacts unavailable")
    safety, receipts, report = build_candidate(evidence)
    assert report["publication_receipts"] == 68
    _configure(monkeypatch)
    store, client = store_for(safety, receipts)
    monkeypatch.setattr(publication_state, "PublicationStateStore", lambda: store)
    assert production_config.validate_carousel_production_preflight() == {"gemini": "disabled"}
    assert client.puts == 0


def test_preflight_reports_unbootstrapped_state_before_instagram_or_mutation(monkeypatch):
    _configure(monkeypatch)
    calls = _fake_store(monkeypatch, safety_present=False)
    monkeypatch.setattr(
        instagram_poster, "validate_instagram_account_access",
        lambda *_: pytest.fail("missing state reached Instagram"),
    )
    with pytest.raises(publication_state.StateValidationError, match="RECOVERY_STATE_NOT_BOOTSTRAPPED"):
        production_config.validate_carousel_production_preflight()
    assert calls == ["safety-read"]


def test_preflight_normalizes_instagram_credentials(monkeypatch):
    _configure(monkeypatch)
    _fake_store(monkeypatch)
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", " account-1 ")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", " token ")
    seen = []
    monkeypatch.setattr(instagram_poster, "validate_instagram_account_access",
                        lambda account, token: seen.append((account, token)))
    production_config.validate_carousel_production_preflight()
    assert seen == [("account-1", "token")]


def test_preflight_rejects_missing_receipts(monkeypatch):
    _configure(monkeypatch)
    _fake_store(monkeypatch, receipts=False)
    with pytest.raises(publication_state.StateValidationError, match="ledger missing"):
        production_config.validate_carousel_production_preflight()


def test_preflight_rejects_missing_state_config(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.delenv("CLOUDFLARE_STATE_R2_BUCKET_NAME")
    with pytest.raises(ProductionConfigurationError, match="CLOUDFLARE_STATE_R2_BUCKET_NAME"):
        production_config.validate_carousel_production_preflight()


def test_preflight_rejects_same_media_and_state_bucket(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setenv("CLOUDFLARE_STATE_R2_BUCKET_NAME", "media")
    with pytest.raises(ProductionConfigurationError, match="differ from media bucket"):
        production_config.validate_carousel_production_preflight()


@pytest.mark.parametrize("url", ["http://media.example", "https://user:pass@media.example", "https://media.example/?token=secret", "https://media.example/#", "https://bad host.example", "https://localhost"])
def test_preflight_rejects_unsafe_public_url_before_state_read(monkeypatch, url):
    _configure(monkeypatch, public_url=url)
    monkeypatch.setattr(publication_state, "PublicationStateStore",
                        lambda: pytest.fail("invalid URL reached durable state"))
    with pytest.raises(ProductionConfigurationError, match="CLOUDFLARE_R2_PUBLIC_URL"):
        production_config.validate_carousel_production_preflight()


def test_preflight_rejects_unresolved_live_ambiguity(monkeypatch):
    _configure(monkeypatch)
    state = safety_candidate()
    state["active_publication_state"]["posted_artworks"].append({
        "id": "aic_999999", "publication_id": "unit-1", "status": "AMBIGUOUS",
        "reserved_at": "2026-09-23T12:00:00Z", "ambiguity_reason": "unknown",
    })
    _fake_store(monkeypatch, safety=publication_state.seal(state))
    with pytest.raises(ProductionConfigurationError, match="STOP_AUTOMATED_PRODUCTION: unresolved_ambiguous"):
        production_config.validate_carousel_production_preflight()


def test_legacy_history_is_not_a_production_fallback(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.delenv("CLOUDFLARE_STATE_R2_BUCKET_NAME")
    monkeypatch.delenv("CLOUDFLARE_STATE_R2_ACCESS_KEY_ID")
    monkeypatch.delenv("CLOUDFLARE_STATE_R2_SECRET_ACCESS_KEY")
    with pytest.raises(publication_state.StateValidationError, match="Durable-state configuration"):
        history_tracker.load_history_with_etag()
    with pytest.raises(publication_state.StateValidationError, match="Legacy history writes are disabled"):
        history_tracker._upload_history({"posted_artworks": []}, '"etag"')


def test_cli_preflight_exits_before_reconciliation_and_claim(monkeypatch):
    monkeypatch.setattr(main, "validate_carousel_production_preflight", lambda: {"gemini": "disabled"})
    monkeypatch.setattr(
        main.publication_reconciliation,
        "reconcile_publications",
        lambda **_kwargs: pytest.fail("preflight reconciled"),
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: pytest.fail("preflight claimed a package"),
    )

    assert main.main(["--preflight-carousel"]) == 0


def test_production_preflight_failure_stops_before_reconciliation(monkeypatch):
    monkeypatch.setattr(main, "load_workflow_authorization", lambda: object())
    monkeypatch.setattr(
        main,
        "validate_carousel_production_preflight",
        lambda: (_ for _ in ()).throw(ProductionConfigurationError("R2 unavailable")),
    )
    monkeypatch.setattr(
        main.publication_reconciliation,
        "reconcile_publications",
        lambda **_kwargs: pytest.fail("failed preflight reconciled"),
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: pytest.fail("failed preflight claimed a package"),
    )

    assert main.main(SCHEDULED) == 1


@pytest.mark.parametrize("errors,cleanup_failures", [(1, 0), (0, 1)], ids=["errors", "cleanup_failures"])
def test_reconciliation_errors_stop_new_carousel_publication(monkeypatch, errors, cleanup_failures):
    reconciled = []
    monkeypatch.setattr(main, "validate_carousel_production_preflight", lambda: {})
    monkeypatch.setattr(main, "load_workflow_authorization", lambda: object())
    monkeypatch.setattr(
        main.publication_reconciliation,
        "reconcile_publications",
        lambda **_kwargs: reconciled.append(1) or SimpleNamespace(
            inspected=1,
            confirmed_published=0,
            confirmed_not_published=0,
            still_ambiguous=0,
            errors=errors,
            cleanup_inspected=cleanup_failures,
            cleanup_deleted=0,
            cleanup_failures=cleanup_failures,
        ),
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: pytest.fail("reconciliation error reached the publisher"),
    )

    assert main.main(SCHEDULED) == 1
    assert reconciled == [1]  # stopped by the reconciliation result, not by an earlier gate


# ---------------------------------------------------------------------------
# Strict carousel package preflight gate tests (Task 5)
# ---------------------------------------------------------------------------


def _make_slide_image(path: Path, size: tuple[int, int] = (1080, 1350)) -> Path:
    from PIL import Image

    img = Image.new("RGB", size, color=(240, 236, 228))
    img.save(path, format="JPEG", quality=92)
    return path


def _sample_artworks(count: int = 3) -> list[dict]:
    records = [
        {
            "artwork_id": "rijks_sk_a_2344",
            "artist": "Johannes Vermeer",
            "title": "The Milkmaid",
            "year": "c. 1660",
            "medium": "Oil on canvas",
            "museum": "Rijksmuseum",
        },
        {
            "artwork_id": "ng_835",
            "artist": "Pieter de Hooch",
            "title": "A Courtyard in Delft",
            "year": "1658",
            "medium": "Oil on canvas",
            "museum": "National Gallery",
        },
        {
            "artwork_id": "rijks_sk_c_5",
            "artist": "Rembrandt van Rijn",
            "title": "The Night Watch",
            "year": "1642",
            "medium": "Oil on canvas",
            "museum": "Rijksmuseum",
        },
        {
            "artwork_id": "met_436524",
            "artist": "Vincent van Gogh",
            "title": "Wheat Field with Cypresses",
            "year": "1889",
            "medium": "Oil on canvas",
            "museum": "Metropolitan Museum of Art",
        },
        {
            "artwork_id": "aic_27992",
            "artist": "Georges Seurat",
            "title": "A Sunday on La Grande Jatte",
            "year": "1884",
            "medium": "Oil on canvas",
            "museum": "Art Institute of Chicago",
        },
        {
            "artwork_id": "cma_1947_196",
            "artist": "Claude Monet",
            "title": "Water Lilies",
            "year": "1915",
            "medium": "Oil on canvas",
            "museum": "Cleveland Museum of Art",
        },
        {
            "artwork_id": "met_437879",
            "artist": "Edgar Degas",
            "title": "The Dance Class",
            "year": "1874",
            "medium": "Oil on canvas",
            "museum": "Metropolitan Museum of Art",
        },
    ]
    return records[:count]


def _valid_caption(artworks: list[dict]) -> str:
    credits = "\n".join(
        f"{idx}. {a['artist']}, {a['title']}, {a['year']}, {a['medium']}, {a['museum']}"
        for idx, a in enumerate(artworks, start=1)
    )
    return (
        f"{len(artworks)} museum works gathered for close visual study.\n\n"
        "Each slide shows the full composition so brushwork and framing remain clear.\n\n"
        f"{credits}\n\n"
        "Which work holds your attention longest?\n\n"
        "#ArtHistory #MuseumArt #OilPainting"
    )


def test_preflight_blocks_corrupt_image_and_wrong_aspect_ratio(tmp_path):
    from src.carousel_preflight import run_carousel_preflight

    artworks = _sample_artworks(3)
    caption = _valid_caption(artworks)

    corrupt_slide = tmp_path / "slide_02.jpg"
    corrupt_slide.write_bytes(b"not-a-valid-jpeg-payload")
    wrong_ratio_slide = _make_slide_image(tmp_path / "slide_03.jpg", size=(1080, 1080))
    slides = [
        _make_slide_image(tmp_path / "slide_01.jpg", size=(1080, 1350)),
        corrupt_slide,
        wrong_ratio_slide,
        _make_slide_image(tmp_path / "slide_04.jpg", size=(1080, 1350)),
    ]

    result = run_carousel_preflight(slides, caption, artworks, published_ids=set())

    assert result.passed is False
    assert any("corrupt" in err for err in result.errors)
    assert any("1080x1080" in err or "dimensions" in err for err in result.errors)


def test_preflight_blocks_em_dash_duplicate_artwork_missing_credit_and_long_caption(tmp_path):
    from src.carousel_preflight import run_carousel_preflight

    artworks = _sample_artworks(3)
    slides = [
        _make_slide_image(tmp_path / f"slide_{idx:02d}.jpg")
        for idx in range(1, 5)
    ]

    # 1. Em-dash & AI slop
    bad_caption = _valid_caption(artworks).replace("close visual study", "a breathtaking masterpiece \u2014 truly iconic")
    res_copy = run_carousel_preflight(slides, bad_caption, artworks, published_ids=set())
    assert res_copy.passed is False
    assert any("em_dash" in err for err in res_copy.errors)
    assert any("ai_slop" in err for err in res_copy.errors)

    # 2. Previously published artwork ID
    res_pub = run_carousel_preflight(
        slides,
        _valid_caption(artworks),
        artworks,
        published_ids={"rijks_sk_a_2344"},
    )
    assert res_pub.passed is False
    assert any("rijks_sk_a_2344" in err for err in res_pub.errors)

    # 3. Duplicate artwork ID within the same carousel
    dup_artworks = [artworks[0], artworks[0], artworks[2]]
    res_dup = run_carousel_preflight(slides, _valid_caption(dup_artworks), dup_artworks, published_ids=set())
    assert res_dup.passed is False
    assert any("duplicate" in err for err in res_dup.errors)

    # 4. Missing credit / out-of-order credits
    swapped_caption = _valid_caption([artworks[1], artworks[0], artworks[2]])
    res_order = run_carousel_preflight(slides, swapped_caption, artworks, published_ids=set())
    assert res_order.passed is False
    assert any("credit" in err for err in res_order.errors)

    missing_museum_caption = _valid_caption(artworks).replace("National Gallery", "")
    res_missing = run_carousel_preflight(slides, missing_museum_caption, artworks, published_ids=set())
    assert res_missing.passed is False
    assert any("credit" in err for err in res_missing.errors)

    # 5. Caption exceeding 2200 chars
    long_caption = _valid_caption(artworks) + "\n\n" + ("word " * 500)
    assert len(long_caption) > 2200
    res_long = run_carousel_preflight(slides, long_caption, artworks, published_ids=set())
    assert res_long.passed is False
    assert any("2200" in err or "long" in err for err in res_long.errors)


@pytest.mark.parametrize("artwork_count", [3, 5, 7])
def test_preflight_passes_valid_4_to_8_slide_package(tmp_path, artwork_count):
    from src.carousel_preflight import run_carousel_preflight

    artworks = _sample_artworks(artwork_count)
    slides = [
        _make_slide_image(tmp_path / f"slide_{idx:02d}.jpg", size=(1080, 1350))
        for idx in range(1, artwork_count + 2)
    ]
    caption = _valid_caption(artworks)

    result = run_carousel_preflight(slides, caption, artworks, published_ids={"other_999"})

    assert result.passed is True
    assert result.errors == ()
    assert result.slide_count == artwork_count + 1
    assert result.artwork_count == artwork_count


def test_preflight_blocks_out_of_range_slide_counts(tmp_path):
    from src.carousel_preflight import run_carousel_preflight

    # Too few: 2 artworks (3 slides)
    too_few_artworks = _sample_artworks(2)
    too_few_slides = [_make_slide_image(tmp_path / f"few_{i}.jpg") for i in range(3)]
    res_few = run_carousel_preflight(
        too_few_slides, _valid_caption(too_few_artworks), too_few_artworks, published_ids=set()
    )
    assert res_few.passed is False
    assert any("count" in err for err in res_few.errors)

    # Too many: 10 artworks (11 slides), above the Instagram API's 10 carousel items
    extra = [{"artwork_id": f"extra_{i}", "artist": "Paul Cezanne", "title": f"Mont Sainte-Victoire {i}",
              "year": "1902", "medium": "Oil on canvas", "museum": "Philadelphia Museum of Art"} for i in range(3)]
    ten_artworks = _sample_artworks(7) + extra
    eleven_slides = [_make_slide_image(tmp_path / f"many_{i}.jpg") for i in range(11)]
    res_many = run_carousel_preflight(
        eleven_slides, _valid_caption(ten_artworks), ten_artworks, published_ids=set()
    )
    assert res_many.passed is False
    assert any("count" in err for err in res_many.errors)


def test_preflight_scopes_slop_away_from_credits_while_checking_surface_safety(tmp_path):
    from src.carousel_preflight import run_carousel_preflight

    artworks = _sample_artworks(3)
    artworks[0]["medium"] = "Silk and wool tapestry"
    artworks[1]["title"] = "Masterpiece of Woven Light"
    slides = [_make_slide_image(tmp_path / f"tap_{i}.jpg") for i in range(4)]

    # Authentic museum medium/title containing 'Tapestry' / 'Masterpiece' in credits passes!
    clean_caption = _valid_caption(artworks)
    clean_res = run_carousel_preflight(slides, clean_caption, artworks, published_ids=set())
    assert clean_res.passed is True, clean_res.errors

    # Slop in prose or hashtags still fails!
    prose_slop_caption = clean_caption.replace(
        "close visual study", "a tapestry of quiet light"
    )
    prose_res = run_carousel_preflight(slides, prose_slop_caption, artworks, published_ids=set())
    assert prose_res.passed is False
    assert any("ai_slop:tapestry" in err for err in prose_res.errors)

    # Em-dash or URL inside credits still fails!
    credit_emdash_caption = clean_caption.replace(
        "Oil on canvas, National Gallery", "Oil on canvas \u2014 National Gallery"
    )
    credit_emdash_res = run_carousel_preflight(
        slides, credit_emdash_caption, artworks, published_ids=set()
    )
    assert credit_emdash_res.passed is False
    assert "em_dash_forbidden" in credit_emdash_res.errors

    credit_url_caption = clean_caption.replace(
        "National Gallery", "National Gallery https://example.org"
    )
    credit_url_res = run_carousel_preflight(
        slides, credit_url_caption, artworks, published_ids=set()
    )
    assert credit_url_res.passed is False
    assert "url_in_copy" in credit_url_res.errors


def test_preflight_checks_all_id_keys_and_anchors_credits_block(tmp_path):
    from src.carousel_preflight import run_carousel_preflight

    slides = [_make_slide_image(tmp_path / f"multi_{i}.jpg") for i in range(4)]
    artworks = _sample_artworks(3)
    artworks[0]["canonical_id"] = "met_published_canonical"
    artworks[0]["id"] = "met_alias_id"

    res_pub = run_carousel_preflight(
        slides,
        _valid_caption(artworks),
        artworks,
        published_ids={"met_published_canonical"},
    )
    assert res_pub.passed is False
    assert "already_published_artwork:met_published_canonical" in res_pub.errors

    # Duplicate canonical_id on another artwork whose artwork_id differs
    dup_artworks = _sample_artworks(3)
    dup_artworks[0]["canonical_id"] = "met_shared_id"
    dup_artworks[2]["canonical_id"] = "met_shared_id"
    res_dup = run_carousel_preflight(
        slides, _valid_caption(dup_artworks), dup_artworks, published_ids=set()
    )
    assert res_dup.passed is False
    assert "duplicate_artwork_in_carousel:met_shared_id" in res_dup.errors

    # Anchored credit scan: prose mentioning artwork 1's title/artist must not satisfy missing credit 1
    base = _sample_artworks(3)
    misleading_caption = (
        "Johannes Vermeer painted The Milkmaid in c. 1660, Oil on canvas, Rijksmuseum.\n\n"
        "1. Wrong Artist, Missing Work, 1660, Oil on canvas, Rijksmuseum\n"
        "2. Pieter de Hooch, A Courtyard in Delft, 1658, Oil on canvas, National Gallery\n"
        "3. Rembrandt van Rijn, The Night Watch, 1642, Oil on canvas, Rijksmuseum\n\n"
        "#ArtHistory #MuseumArt #OilPainting"
    )
    res_anchored = run_carousel_preflight(slides, misleading_caption, base, published_ids=set())
    assert res_anchored.passed is False
    assert "missing_or_out_of_order_credit:1:title" in res_anchored.errors

    # Prose-only caption with no numbered 1..N block must fail
    no_numbers_caption = (
        "Johannes Vermeer The Milkmaid c. 1660 Oil on canvas Rijksmuseum. "
        "Pieter de Hooch A Courtyard in Delft 1658 Oil on canvas National Gallery. "
        "Rembrandt van Rijn The Night Watch 1642 Oil on canvas Rijksmuseum.\n\n"
        "#ArtHistory #MuseumArt #OilPainting"
    )
    res_no_numbers = run_carousel_preflight(slides, no_numbers_caption, base, published_ids=set())
    assert res_no_numbers.passed is False
    assert "missing_or_out_of_order_credit:1:title" in res_no_numbers.errors

