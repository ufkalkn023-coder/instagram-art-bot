from src.feed_content import PreparedFeedContent, artwork_alt_text


def _art(index, **extra):
    return {"id": f"art-{index}", "title": f"Work {index}", "artist": "Jan Steen", "date": "1663", **extra}


def test_composite_cover_gets_package_alt_text_and_slides_get_artwork_text():
    content = PreparedFeedContent(
        publication_format="carousel",
        artworks=(_art(1, alt_text="Stored description."), _art(2), _art(3, museum="Rijksmuseum")),
        media_paths=("cover.jpg", "1.jpg", "2.jpg", "3.jpg"),
        caption="caption",
        alt_text="Cover with three genre scenes.",
    )
    assert content.slide_alt_texts() == (
        "Cover with three genre scenes.",
        "Stored description.",
        "'Work 2' by Jan Steen, 1663.",
        "'Work 3' by Jan Steen, 1663, Rijksmuseum.",
    )


def test_legacy_cover_aligns_one_text_per_artwork():
    artworks = tuple(_art(index) for index in range(4))
    content = PreparedFeedContent(
        publication_format="carousel",
        artworks=artworks,
        media_paths=tuple(f"{index}.jpg" for index in range(4)),
        caption="caption",
    )
    assert len(content.slide_alt_texts()) == len(content.media_paths)


def test_artwork_without_title_has_no_alt_text():
    assert artwork_alt_text({"id": "x"}) is None


def test_composite_cover_without_stored_text_gets_hook_and_works():
    content = PreparedFeedContent(
        publication_format="carousel",
        artworks=(_art(1), _art(2, artist=""), _art(3)),
        media_paths=("cover.jpg", "1.jpg", "2.jpg", "3.jpg"),
        caption="Steen fills a room with noise. More text.\n\nCredits",
    )
    assert content.slide_alt_texts()[0] == ("Steen fills a room with noise. Cover slide of an art history carousel; "
                                            "the slides show 'Work 1' by Jan Steen; 'Work 2'; 'Work 3' by Jan Steen.")


def test_cover_alt_text_stays_within_metas_limit():
    from src.feed_content import COVER_ALT_MAX_CHARS, cover_alt_text

    text = cover_alt_text("Hook.", [{"title": "T" * 300, "artist": "A"} for _ in range(5)])
    assert len(text) <= COVER_ALT_MAX_CHARS and text.endswith("…")
    assert cover_alt_text("Hook.", [{"id": "x"}]) is None
