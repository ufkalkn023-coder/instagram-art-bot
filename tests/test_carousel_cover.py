import pytest
from PIL import Image, ImageOps

from src import carousel_cover
from src.carousel_plan import CoverAsset, CoverMode, CoverScoreBreakdown


def _cover_asset(path, mode):
    breakdown = CoverScoreBreakdown(20, 30, 12, 9, 9, 4, 4)
    artwork = {
        "id": "aic_cover",
        "title": "SECRET COVER TITLE",
        "artist": "SECRET COVER ARTIST",
        "date": "1499",
        "museum": "SECRET COVER MUSEUM",
    }
    return CoverAsset(artwork, str(path), mode, breakdown.total, breakdown)


@pytest.mark.parametrize("mode", [CoverMode.FULL_ARTWORK, CoverMode.DETAIL_CROP])
def test_cover_renderer_supports_both_modes_at_exact_instagram_size(tmp_path, mode):
    source_path = tmp_path / "source.jpg"
    Image.new("RGB", (800, 500), (180, 80, 40)).save(source_path, "JPEG")
    output_path = tmp_path / f"cover-{mode.value}.jpg"

    result = carousel_cover.create_carousel_editorial_cover(
        cover=_cover_asset(source_path, mode),
        editorial_title="WINTER LIGHT",
        editorial_subtitle="Snow, silence and changing light across centuries.",
        micro_facts=("8 works · 5 collections", "Works from 1750–1912"),
        output_path=str(output_path),
    )

    assert result == str(output_path)
    with Image.open(output_path) as rendered:
        assert rendered.size == (1080, 1350)


def test_full_artwork_background_preserves_source_aspect_ratio():
    source = Image.new("RGB", (400, 200), "red")
    background = carousel_cover._cover_background(source, CoverMode.FULL_ARTWORK)

    # A 2:1 source fitted to 1080px is 1080x540, centered without distortion.
    expected = source.resize((1080, 540), Image.Resampling.LANCZOS)
    assert background.crop((0, 405, 1080, 945)).tobytes() == expected.tobytes()


def test_detail_crop_uses_aspect_preserving_center_crop():
    source = Image.new("RGB", (1600, 1000), "blue")
    background = carousel_cover._cover_background(source, CoverMode.DETAIL_CROP)
    expected = ImageOps.fit(
        source,
        (1080, 1350),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    )

    assert background.tobytes() == expected.tobytes()


def test_renderer_draws_editorial_copy_but_never_cover_identity(monkeypatch, tmp_path):
    source_path = tmp_path / "source.jpg"
    Image.new("RGB", (800, 1000), "navy").save(source_path, "JPEG")
    drawn_text = []
    original_text = carousel_cover.ImageDraw.ImageDraw.text

    def record_text(draw, xy, text, *args, **kwargs):
        drawn_text.append(str(text))
        return original_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(carousel_cover.ImageDraw.ImageDraw, "text", record_text)
    carousel_cover.create_carousel_editorial_cover(
        cover=_cover_asset(source_path, CoverMode.FULL_ARTWORK),
        editorial_title="A STUDY IN BLUE",
        editorial_subtitle="How painters used blue across different periods.",
        micro_facts=("8 works",),
        output_path=str(tmp_path / "cover.jpg"),
    )

    visible_copy = " ".join(drawn_text)
    assert "A STUDY IN BLUE" in visible_copy
    assert "ARTFOLIO" in visible_copy
    assert "SECRET COVER" not in visible_copy
    assert "1499" not in visible_copy


def test_cover_keeps_artwork_bright_above_the_editorial_block(tmp_path):
    source_path = tmp_path / "source.jpg"
    Image.new("RGB", (1080, 1350), (200, 200, 200)).save(source_path)
    output = carousel_cover.create_carousel_editorial_cover(
        cover=_cover_asset(source_path, CoverMode.FULL_ARTWORK),
        editorial_title="The Art of Stillness",
        editorial_subtitle="Selected by Artfolio.",
        output_path=str(tmp_path / "cover.jpg"),
    )
    with Image.open(output) as rendered:
        assert min(rendered.getpixel((540, 350))) >= 190
        assert max(rendered.getpixel((20, 1250))) < 100


def test_cover_preserves_mixed_case_title_and_fits_all_copy(monkeypatch, tmp_path):
    source_path = tmp_path / "source.jpg"
    Image.new("RGB", (1080, 1350), "navy").save(source_path)
    title = "The Changing Light of Gardens and Interiors Across European Collections"
    subtitle = "Selected from the Art Institute of Chicago and the Cleveland Museum of Art."
    facts = ("8 works", "8 artists", "Works from c. 1750–c. 1915")
    drawn = []
    original = carousel_cover.ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        bounds = draw.textbbox(xy, text, font=kwargs.get("font"), anchor=kwargs.get("anchor"))
        drawn.append((str(text), bounds))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(carousel_cover.ImageDraw.ImageDraw, "text", record)
    carousel_cover.create_carousel_editorial_cover(
        cover=_cover_asset(source_path, CoverMode.FULL_ARTWORK),
        editorial_title=title,
        editorial_subtitle=subtitle,
        micro_facts=facts,
        output_path=str(tmp_path / "cover.jpg"),
    )
    visible = " ".join(text for text, _ in drawn)
    assert title in visible
    assert subtitle in visible
    assert all(fact in visible for fact in facts)
    for text, (left, top, right, bottom) in drawn:
        assert 60 <= left < right <= 1020, text
        assert 60 <= top < bottom <= 1290, text
