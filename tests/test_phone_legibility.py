"""Phone legibility OCR check: main text at 360 px, every block at 540 px (#25, 2026-12-15)."""
import platform
import shutil

import pytest
from PIL import Image, ImageDraw

from src import phone_legibility as pl
from src.editorial_slides.engine import qa_issues


def _png(tmp_path):
    path = tmp_path / "slide.png"
    Image.new("RGB", (1080, 1350), "white").save(path)
    return path


def _fake_ocr(monkeypatch, by_width):
    monkeypatch.setattr(pl, "read_at_width", lambda image, width: by_width.get(width))


BLOCKS = [{"text": "The Melon", "size": 64}, {"text": "Edouard Manet, c. 1880", "size": 24}]


def test_words_fold_accents_and_drop_short_tokens():
    assert pl.words("Édouard Manet, c. 1880 · 01") == ["edouard", "manet", "1880"]


def test_one_misread_letter_is_allowed_in_longer_words_only():
    assert pl._readable(["left", "rome"], {"leit", "rome"})
    assert not pl._readable(["two", "apples"], {"tuo", "apples"})  # 3-letter words need an exact read
    assert not pl._readable(["apples"], {"appl"})  # two edits


def test_readable_slide_passes_and_reports_small_text(monkeypatch, tmp_path):
    _fake_ocr(monkeypatch, {360: {"the", "melon"}, 540: {"the", "melon", "edouard", "manet", "1880"}})
    result = pl.check_image(_png(tmp_path), BLOCKS)
    assert result["status"] == "measured" and result["passed"]
    assert result["small_at_360"] == ["Edouard Manet, c. 1880"]
    assert pl.failure_codes(result) == []


def test_main_text_must_read_at_360(monkeypatch, tmp_path):
    _fake_ocr(monkeypatch, {360: {"edouard"}, 540: {"the", "melon", "edouard", "manet", "1880"}})
    result = pl.check_image(_png(tmp_path), BLOCKS)
    assert result["main_unreadable"] == ["The Melon"]
    assert pl.failure_codes(result) == ["phone_main_text_unreadable_at_360px"]


def test_every_block_must_read_at_540(monkeypatch, tmp_path):
    _fake_ocr(monkeypatch, {360: {"the", "melon"}, 540: {"the", "melon"}})
    result = pl.check_image(_png(tmp_path), BLOCKS)
    assert pl.failure_codes(result) == ["phone_text_unreadable_at_540px"]


def test_marked_main_block_wins_over_font_size(monkeypatch, tmp_path):
    _fake_ocr(monkeypatch, {360: {"song", "that", "left", "rome"}, 540: {"song", "that", "left", "rome", "big"}})
    blocks = [{"text": "A song that left Rome", "size": 40, "main": True}, {"text": "BIG", "size": 90}]
    result = pl.check_image(_png(tmp_path), blocks)
    assert result["passed"] and result["small_at_360"] == ["BIG"]


def test_unavailable_ocr_or_no_text_never_blocks(monkeypatch, tmp_path):
    _fake_ocr(monkeypatch, {})
    assert pl.check_image(_png(tmp_path), BLOCKS)["status"] == "unavailable"
    assert pl.check_image(_png(tmp_path), [{"text": "01", "size": 30}])["status"] == "no_text"
    assert pl.failure_codes(None) == []


def _fake_ocr_by_orientation(monkeypatch, upright, turned):
    """Upright reads come from a portrait image, turned reads from the rotated landscape one."""
    calls = []

    def read(image, width):
        calls.append((image.width > image.height, width))
        return (turned if image.width > image.height else upright).get(width)

    monkeypatch.setattr(pl, "read_at_width", read)
    return calls


def test_vertical_headline_is_read_from_the_turned_image(monkeypatch, tmp_path):
    # A rotated headline (Cover Lab sg_vertical_axis) that Vision misses upright: the turned
    # image is shrunk to the same scale (1350 * 360 / 1080 = 450 px), not to 360 px.
    meta = {"edouard", "manet", "1880"}
    calls = _fake_ocr_by_orientation(monkeypatch, upright={360: set(), 540: meta},
                                     turned={450: {"the", "melon"}, 675: {"the", "melon"}})
    result = pl.check_image(_png(tmp_path), BLOCKS)
    assert result["passed"], result
    assert (True, 450) in calls and (True, 675) in calls


def test_upright_text_does_not_ocr_the_turned_image(monkeypatch, tmp_path):
    calls = _fake_ocr_by_orientation(
        monkeypatch, upright={360: {"the", "melon"}, 540: {"the", "melon", "edouard", "manet", "1880"}}, turned={})
    assert pl.check_image(_png(tmp_path), BLOCKS)["passed"]
    assert all(not landscape for landscape, _ in calls)


def test_text_unreadable_both_ways_still_fails(monkeypatch, tmp_path):
    _fake_ocr_by_orientation(monkeypatch, upright={360: set(), 540: set()}, turned={})
    result = pl.check_image(_png(tmp_path), BLOCKS)
    assert pl.failure_codes(result) == ["phone_main_text_unreadable_at_360px", "phone_text_unreadable_at_540px"]


def test_slide_blocks_skip_decoration_and_slide_qa_reports_the_codes():
    texts = [{"t": "The Melon", "fs": 64, "deco": False}, {"t": "MANET", "fs": 200, "deco": True}]
    assert pl.slide_blocks(texts) == [{"text": "The Melon", "size": 64}]
    probe = {"size": [1080, 1350], "minFont": 30, "phone_legibility": {
        "status": "measured", "main_unreadable": ["The Melon"], "unreadable": []}}
    assert "phone_main_text_unreadable_at_360px" in qa_issues(probe)


# These two use the helper in the user cache, like the cover tests. A second build of it shares the
# compiled-model cache of the first (macOS keys it by file name) and evicts it, which costs the next
# reader, a live job included, about 50 s.
@pytest.mark.skipif(platform.system() != "Darwin" or shutil.which("swiftc") is None,
                    reason="Apple Vision OCR needs macOS and swiftc")
def test_vision_reads_large_text_at_phone_size(tmp_path):
    from PIL import ImageFont

    path = tmp_path / "text.png"
    image = Image.new("RGB", (1080, 1350), "white")
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 110)
    except OSError:
        pytest.skip("Helvetica not available")
    ImageDraw.Draw(image).text((80, 500), "Silent rooms", fill="black", font=font)
    image.save(path)
    result = pl.check_image(path, [{"text": "Silent rooms", "size": 110}])
    assert result["status"] == "measured" and result["passed"], result


@pytest.mark.skipif(platform.system() != "Darwin" or shutil.which("swiftc") is None,
                    reason="Apple Vision OCR needs macOS and swiftc")
def test_vision_reads_a_vertical_headline_at_phone_size(tmp_path):
    from PIL import ImageFont

    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 110)
    except OSError:
        pytest.skip("Helvetica not available")
    band = Image.new("RGB", (1300, 160), "white")
    ImageDraw.Draw(band).text((20, 10), "Silent rooms", fill="black", font=font)
    image = Image.new("RGB", (1080, 1350), "white")
    image.paste(band.rotate(90, expand=True), (800, 20))  # reads bottom to top
    path = tmp_path / "vertical.png"
    image.save(path)
    result = pl.check_image(path, [{"text": "Silent rooms", "size": 110}])
    assert result["status"] == "measured" and result["passed"], result
