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


def test_slide_blocks_skip_decoration_and_slide_qa_reports_the_codes():
    texts = [{"t": "The Melon", "fs": 64, "deco": False}, {"t": "MANET", "fs": 200, "deco": True}]
    assert pl.slide_blocks(texts) == [{"text": "The Melon", "size": 64}]
    probe = {"size": [1080, 1350], "minFont": 30, "phone_legibility": {
        "status": "measured", "main_unreadable": ["The Melon"], "unreadable": []}}
    assert "phone_main_text_unreadable_at_360px" in qa_issues(probe)


@pytest.mark.skipif(platform.system() != "Darwin" or shutil.which("swiftc") is None,
                    reason="Apple Vision OCR needs macOS and swiftc")
def test_vision_reads_large_text_at_phone_size(tmp_path, monkeypatch):
    from PIL import ImageFont

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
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
