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
