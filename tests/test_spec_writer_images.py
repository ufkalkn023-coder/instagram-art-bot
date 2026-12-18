"""Candidate images: museums in parallel, one museum's images one at a time (owner 2026-12-18)."""
import threading
import time
from pathlib import Path

from PIL import Image

from src.spec_writer import attach_images


def _fake_source(tmp_path: Path, active: dict, peak: dict, lock: threading.Lock):
    src = tmp_path / "src.jpg"
    Image.new("RGB", (40, 40), (120, 80, 40)).save(src)

    def local_image(card):
        museum = card["canonical_id"].split("_")[0]
        with lock:
            active[museum] = active.get(museum, 0) + 1
            peak["same"] = max(peak.get("same", 0), active[museum])
            peak["all"] = max(peak.get("all", 0), sum(active.values()))
        time.sleep(0.05)
        with lock:
            active[museum] -= 1
        return None if card["canonical_id"] == "met_9" else src
    return local_image


def test_museums_run_in_parallel_but_one_museum_never_twice_at_once(tmp_path):
    active, peak, lock = {}, {}, threading.Lock()
    cards = [{"canonical_id": f"{m}_{i}"} for m in ("aic", "nga", "met", "cleveland") for i in range(3)]
    cards.append({"canonical_id": "met_9"})
    brief = {"candidates": cards}
    found = attach_images(brief, tmp_path / "images", _fake_source(tmp_path, active, peak, lock))
    assert found == 12 and peak["same"] == 1 and peak["all"] > 1
    assert next(c for c in cards if c["canonical_id"] == "met_9")["image_file"] == ""
    assert all(Path(c["image_file"]).is_file() for c in cards if c["canonical_id"] != "met_9")


def test_one_worker_is_sequential(tmp_path):
    active, peak, lock = {}, {}, threading.Lock()
    brief = {"candidates": [{"canonical_id": f"{m}_1"} for m in ("aic", "nga")]}
    assert attach_images(brief, tmp_path / "images", _fake_source(tmp_path, active, peak, lock), workers=1) == 2
    assert peak["all"] == 1
