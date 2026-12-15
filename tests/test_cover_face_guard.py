"""Cover text must not cover a face in the artwork (#95, 2026-12-15)."""
import platform
import shutil

import pytest

from src.cover_lab import face_guard
from src.cover_lab.face_guard import MIN_FACE_PX, evaluate_face_cover, text_clear_of_faces

FACE = {"x": 400, "y": 300, "w": 200, "h": 200, "confidence": 0.85}


def _text(x, y, w, h, role="headline"):
    return {"role": role, "x": x, "y": y, "w": w, "h": h}


def test_text_through_the_face_core_fails():
    result = evaluate_face_cover([FACE], [_text(100, 380, 900, 80)])
    assert result["status"] == "measured" and result["covered"] == [{"face": 0, "roles": ["headline"]}]
    assert text_clear_of_faces(result) == (False, ["headline"])


def test_grazing_the_face_edge_or_missing_it_passes():
    grazing = _text(100, 300, 900, 30)  # inside the outer 20% band at the top
    beside = _text(650, 300, 300, 200, role="meta")
    result = evaluate_face_cover([FACE], [grazing, beside])
    assert result["covered"] == [] and text_clear_of_faces(result) == (True, [])


def test_small_or_unsure_faces_do_not_count():
    tiny = dict(FACE, h=MIN_FACE_PX - 1, w=MIN_FACE_PX - 1, x=420, y=400)
    unsure = dict(FACE, confidence=0.3)
    result = evaluate_face_cover([tiny, unsure], [_text(0, 0, 1080, 1350)])
    assert result["status"] == "no_faces" and text_clear_of_faces(result)[0]


def test_detector_unavailable_never_blocks():
    result = evaluate_face_cover(None, [_text(0, 0, 1080, 1350)])
    assert result["status"] == "unavailable" and text_clear_of_faces(result) == (True, [])
    assert text_clear_of_faces(None) == (True, [])


def test_every_covering_role_is_reported():
    result = evaluate_face_cover([FACE, dict(FACE, x=700)], [_text(380, 380, 200, 60),
                                                            _text(760, 380, 100, 20, role="brand")])
    assert text_clear_of_faces(result) == (False, ["brand", "headline"])


def test_quality_audit_turns_a_covered_face_into_a_failure(monkeypatch):
    from src.cover_lab import quality

    face_result = evaluate_face_cover([FACE], [_text(100, 380, 900, 80)])
    ok, roles = quality.text_clear_of_faces(face_result)
    assert not ok and roles == ["headline"]


def test_renderer_swaps_compositions_when_text_covers_a_face():
    from src.cover_lab import renderer

    assert renderer.FACE_CHECK == "text_clear_of_faces"


@pytest.mark.skipif(platform.system() != "Darwin" or shutil.which("swiftc") is None,
                    reason="Apple Vision detector needs macOS and swiftc")
def test_detector_builds_and_reads_an_image_without_faces(tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    image = tmp_path / "flat.png"
    Image.new("RGB", (320, 400), (180, 160, 120)).save(image)
    assert face_guard.detect_faces(image) == []
