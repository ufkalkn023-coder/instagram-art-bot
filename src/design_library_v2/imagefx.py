"""Deterministic image measurements and treatments for the poster covers (no model, no network).

``focus_point`` finds the busiest region, ``signal_for`` picks an accent colour from the
image's main colours, ``grayscale`` writes a derived JPEG into the render cache.
"""
from __future__ import annotations

import colorsys
import hashlib
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

DEFAULT_FX_CACHE = Path(__file__).resolve().parents[2] / "output" / "design_library_v2" / "fx"

# Flat signal colours for the poster concepts: (name, hex, text colour on it)
SIGNALS = [
    ("red", "#C62A22", "#FFFFFF"),
    ("cobalt", "#2443C4", "#FFFFFF"),
    ("chrome", "#F2C12E", "#141414"),
    ("green", "#0F7A55", "#FFFFFF"),
]


def _key(path: Path, *parts: object) -> str:
    h = hashlib.sha1(f"{Path(path).resolve()}|{Path(path).stat().st_mtime_ns}|{parts}".encode()).hexdigest()
    return h[:16]


def _thumb(path: Path, side: int = 256) -> Image.Image:
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((side, side))
        return im.copy()


def focus_point(path: Path) -> tuple[float, float]:
    """Centre of the busiest region (edge energy over a window), kept away from the borders.

    A cheap stand-in for "where the detail is": it favours faces, hands and lettering over
    empty sky or wall. Returns fractions of the image (0..1 from the top left).
    """
    g = np.asarray(_thumb(path, 320).convert("L"), dtype=np.float32)
    gx = np.abs(np.diff(g, axis=1))[:-1, :]
    gy = np.abs(np.diff(g, axis=0))[:, :-1]
    e = gx + gy
    h, w = e.shape
    k = max(8, min(h, w) // 4)
    ii = np.pad(e, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    win = ii[k:, k:] - ii[:-k, k:] - ii[k:, :-k] + ii[:-k, :-k]
    ys, xs = np.mgrid[0:win.shape[0], 0:win.shape[1]]
    cy, cx = (ys + k / 2) / h, (xs + k / 2) / w
    win = np.where((cx > 0.18) & (cx < 0.82) & (cy > 0.15) & (cy < 0.85), win, -1)
    y, x = np.unravel_index(int(np.argmax(win)), win.shape)
    return round(float((x + k / 2) / w), 3), round(float((y + k / 2) / h), 3)


def palette(path: Path, n: int = 5) -> list[tuple[str, float]]:
    """The ``n`` main colours of the image as (hex, share), largest share first."""
    im = _thumb(path, 200)
    q = im.quantize(colors=n, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()[: n * 3]
    counts = sorted(q.getcolors(), reverse=True)
    total = sum(c for c, _ in counts)
    out = []
    for c, idx in counts[:n]:
        r, g, b = pal[idx * 3: idx * 3 + 3]
        out.append((f"#{r:02X}{g:02X}{b:02X}", c / total))
    return out


def _hue_sat(hex_: str) -> tuple[float, float, float]:
    r, g, b = (int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, lum, s = colorsys.rgb_to_hls(r, g, b)
    return h, s, lum


def signal_for(path: Path) -> tuple[str, str, str]:
    """A signal colour far in hue from the work's most colourful main colour.

    Near-monochrome works (prints on toned paper, grisaille) get red. Otherwise one of the
    two signals farthest in hue, picked by a stable hash of the file name so a feed of warm
    paintings does not turn into one colour.
    """
    best = None
    for hex_, share in palette(path, 6):
        h, s, lum = _hue_sat(hex_)
        chroma = s * (1 - abs(2 * lum - 1))
        if best is None or chroma * share > best[0]:
            best = (chroma * share, h, chroma)
    if best is None or best[2] < 0.15:
        return SIGNALS[0]

    def dist(sig: tuple[str, str, str]) -> float:
        h, _, _ = _hue_sat(sig[1])
        d = abs(h - best[1])
        return min(d, 1 - d)
    top = sorted(SIGNALS, key=dist, reverse=True)[:2]
    return top[int(hashlib.sha1(Path(path).name.encode()).hexdigest(), 16) % 2]


def grayscale(path: Path, cache: Path = DEFAULT_FX_CACHE) -> Path:
    out = Path(cache) / f"gray_{_key(path)}.jpg"
    if not out.is_file():
        out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(path) as im:
            ImageOps.autocontrast(im.convert("L"), cutoff=1).convert("RGB").save(out, quality=92)
    return out
