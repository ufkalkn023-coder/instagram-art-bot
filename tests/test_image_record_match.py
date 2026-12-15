"""Image vs record check (#114, 2026-12-15): speak only on clear evidence, abstain otherwise."""
import platform
import shutil

import pytest
from PIL import Image, ImageDraw

from src import image_record_match as irm
from src.image_record_match import check_artwork, expected_subjects, judge, package_mismatches


def _v(*labels, faces=0):
    return {"labels": [{"id": i, "confidence": c} for i, c in labels], "faces": faces}


def test_title_subjects():
    assert expected_subjects("Portrait of a Lady") == ["people"]
    assert expected_subjects("Vase of Flowers") == ["flowers"]
    assert expected_subjects("Two Poplars in the Alpilles near Saint-Remy") == []  # place names stay out
    assert set(expected_subjects("Horseman by a Harbor")) == {"ships", "horses"}


def test_named_subject_seen_or_face_found_matches():
    assert judge({"title": "Vase of Flowers"}, _v(("flower", 0.7)))["status"] == "match"
    assert judge({"title": "Portrait of a Man"}, _v(("outdoor", 0.6), faces=1))["status"] == "match"


def test_clear_content_without_the_subject_is_a_mismatch():
    verdict = judge({"title": "Ships in a Harbor"}, _v(("art", 0.4), ("dog", 0.8), ("animal", 0.8)))
    assert verdict["status"] == "mismatch" and verdict["reason"] == "subject_not_seen:ships"


def test_generic_or_unsure_labels_abstain():
    assert judge({"title": "Young Girl Reading"}, _v(("art", 0.95), ("painting", 0.95)))["status"] == "uncertain"
    assert judge({"title": "Young Girl Reading"}, _v(("art", 0.9), ("cave", 0.2)))["status"] == "uncertain"
    assert judge({"title": "Interior with a Table"}, _v(("dog", 0.9)))["status"] == "no_expectation"


def test_text_page_only_outside_manuscripts():
    page = _v(("document", 0.85), ("printed_page", 0.8), ("art", 0.05))
    assert judge({"title": "Landscape with Cows", "classification": "Painting"}, page)["reason"] == "text_page"
    assert judge({"title": "Manuscript of Hadith", "classification": "Codices"}, page)["status"] != "mismatch"
    illustrated = _v(("document", 0.8), ("art", 0.6), ("illustrations", 0.6))
    assert judge({"title": "A Battle", "classification": "Painting"}, illustrated)["status"] != "mismatch"


def test_blank_image_is_a_mismatch_and_missing_or_unreadable_never_blocks(tmp_path, monkeypatch):
    blank = tmp_path / "blank.jpg"
    Image.new("RGB", (400, 500), (200, 190, 170)).save(blank)
    assert check_artwork({"title": "Anything"}, blank) == {"status": "mismatch", "reason": "blank_image"}
    assert check_artwork({"title": "Anything"}, tmp_path / "missing.jpg")["status"] == "unavailable"
    work = tmp_path / "work.jpg"
    image = Image.new("RGB", (400, 500), "white")
    ImageDraw.Draw(image).rectangle((50, 50, 350, 450), fill="navy")
    image.save(work)
    monkeypatch.setattr(irm, "run_tool", lambda name, path: None)
    irm._vision.cache_clear()
    assert check_artwork({"title": "Portrait of a Man"}, work)["status"] == "unavailable"


def test_package_codes_name_the_work_and_reason(tmp_path, monkeypatch):
    work = tmp_path / "work.jpg"
    image = Image.new("RGB", (400, 500), "white")
    ImageDraw.Draw(image).ellipse((50, 50, 350, 450), fill="darkred")
    image.save(work)
    monkeypatch.setattr(irm, "run_tool", lambda name, path: _v(("dog", 0.9), ("animal", 0.9)))
    irm._vision.cache_clear()
    arts = [{"canonical_id": "nga_1", "title": "Still Life with Apples", "image_path": str(work)},
            {"canonical_id": "nga_2", "title": "A Hound Resting", "image_path": str(work)},
            {"canonical_id": "nga_3", "title": "No path here"}]
    assert package_mismatches(arts) == ["image_record_mismatch:nga_1:subject_not_seen:fruit"]


def test_gate_blocks_a_wrong_image(tmp_path, monkeypatch):
    from src.autonomous_gate import failure_category
    from tests.test_autonomous_gate import _gate, passing_manifest

    blank = tmp_path / "blank.jpg"
    Image.new("RGB", (400, 500), (90, 90, 90)).save(blank)
    manifest = passing_manifest()
    manifest["artworks"][0]["image_path"] = str(blank)
    failures = _gate(manifest).failures
    assert failures == ["image_record_mismatch:met_435844:blank_image"]
    assert failure_category(failures[0]) == "image"


@pytest.mark.skipif(platform.system() != "Darwin" or shutil.which("swiftc") is None,
                    reason="Apple Vision needs macOS and swiftc")
def test_vision_classifier_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    path = tmp_path / "shapes.png"
    image = Image.new("RGB", (512, 640), "white")
    ImageDraw.Draw(image).ellipse((100, 100, 400, 500), fill="orange")
    image.save(path)
    result = irm.run_tool("classify_image", path)
    assert isinstance(result, dict) and "labels" in result and "faces" in result
