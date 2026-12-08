"""Pixel analysis for slide designs: palette, luminance, calm areas and detail crops.

Everything here reads the museum image and never writes back to it. Detail crops are
plain rectangular cuts of the original pixels saved to a cache directory.
"""
from __future__ import annotations

import colorsys
import hashlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

Image.MAX_IMAGE_PIXELS = None

INK = (17, 17, 19)
PAPER = (244, 239, 230)


# ---------------------------------------------------------------- colour helpers
def luminance(rgb) -> float:
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a, b) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def hexc(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, round(c)))) for c in rgb)


def rgb_of(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def mix(a, b, t: float):
    return tuple(a[i] * (1 - t) + b[i] * t for i in range(3))


def ink_on(rgb) -> str:
    """Light paper ink or near-black ink, whichever reads better on rgb."""
    return hexc(PAPER) if contrast(rgb, PAPER) >= contrast(rgb, INK) else hexc(INK)


def ensure_contrast(fg: str, bg: str, minimum: float) -> str:
    if contrast(rgb_of(fg), rgb_of(bg)) >= minimum:
        return fg
    return "#111317" if luminance(rgb_of(bg)) > 0.35 else "#f4f0e8"


# ---------------------------------------------------------------- image loading
@lru_cache(maxsize=96)
def _thumb(path: str, side: int, mode: str) -> Image.Image:
    im = Image.open(path).convert(mode)
    im.thumbnail((side, side))
    return im


@lru_cache(maxsize=96)
def _size(path: str) -> tuple[int, int]:
    with Image.open(path) as im:
        return im.size


# ---------------------------------------------------------------- whole-work analysis
@lru_cache(maxsize=96)
def analyze(path: str | Path) -> dict:
    """Palette, luminance, accent, edge density, temperature and band energies."""
    path = str(path)
    w0, h0 = _size(path)
    small = _thumb(path, 220, "RGB")
    q = small.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()[:24]
    counts = sorted(q.getcolors(), reverse=True)
    total = sum(c for c, _ in counts)
    colours = []
    for c, idx in counts:
        rgb = tuple(pal[idx * 3: idx * 3 + 3])
        hue, light, sat = colorsys.rgb_to_hls(*(x / 255 for x in rgb))
        colours.append({"rgb": rgb, "share": c / total, "lum": luminance(rgb), "sat": sat, "hue": hue})
    arr = np.asarray(small, dtype=np.float32)
    lum = float((arr @ [0.2126, 0.7152, 0.0722]).mean() / 255)
    darkest = min(colours, key=lambda c: c["lum"])["rgb"]
    lightest = max(colours, key=lambda c: c["lum"])["rgb"]
    vivid = [c for c in colours if c["sat"] > 0.28 and 0.04 < c["lum"] < 0.6 and c["share"] > 0.03]
    accent = max(vivid, key=lambda c: c["sat"] * (c["share"] ** 0.3))["rgb"] if vivid else None
    g = np.asarray(small.convert("L"), dtype=np.float32)
    edges = np.abs(np.diff(g, axis=0))[:, :-1] + np.abs(np.diff(g, axis=1))[:-1, :]
    hh, ww = edges.shape
    third = lambda a: float(a.mean() / 255)  # noqa: E731
    mean_r, mean_b = float(arr[..., 0].mean()), float(arr[..., 2].mean())
    temperature = "warm" if mean_r - mean_b > 14 else ("cool" if mean_b - mean_r > 10 else "neutral")
    hsv = np.asarray(small.convert("HSV"), dtype=np.float32) / 255
    return {
        "aspect": w0 / h0,
        "w": w0,
        "h": h0,
        "lum": lum,
        "colors": colours,
        "darkest": darkest,
        "lightest": lightest,
        "accent": accent,
        "density": float(edges.mean() / 255),
        "saturation": float(hsv[..., 1].mean()),
        "temperature": temperature,
        "top_energy": third(edges[: hh // 3]),
        "bottom_energy": third(edges[2 * hh // 3:]),
        "left_energy": third(edges[:, : ww // 3]),
        "right_energy": third(edges[:, 2 * ww // 3:]),
    }


def quiet_corner(path: str | Path) -> str:
    """'left' or 'right': the bottom corner with less visual detail."""
    g = np.asarray(_thumb(str(path), 200, "L"), dtype=np.float32)
    h, w = g.shape
    e = np.abs(np.diff(g, axis=1))
    bl = e[int(h * 0.7):, : int(w * 0.5)].mean()
    br = e[int(h * 0.7):, int(w * 0.5):].mean()
    return "left" if bl <= br else "right"


def busy_edge(path: str | Path) -> str:
    """'top' or 'bottom': which horizontal band of the work is calmer (safe for type overlap)."""
    g = np.asarray(_thumb(str(path), 200, "L"), dtype=np.float32)
    h = g.shape[0]
    e = np.abs(np.diff(g, axis=1))
    return "top" if e[: int(h * 0.18)].mean() <= e[int(h * 0.82):].mean() else "bottom"


def diverse_palette(path: str | Path, n: int = 6) -> list[tuple[int, int, int]]:
    """n visually distinct colours of the work (greedy farthest-point over 16 median-cut colours)."""
    im = _thumb(str(path), 200, "RGB")
    q = im.quantize(colors=16, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()[:48]
    total = sum(k for k, _ in q.getcolors())
    cols = [(c / total, tuple(pal[i * 3: i * 3 + 3])) for c, i in q.getcolors()]
    cols = sorted((x for x in cols if x[0] > 0.004), reverse=True)
    pick = [cols[0][1]]
    while len(pick) < min(n, len(cols)):
        best = max(
            (c for _, c in cols if c not in pick),
            key=lambda c: min(sum((c[i] - p[i]) ** 2 for i in range(3)) for p in pick),
        )
        pick.append(best)
    return sorted(pick, key=luminance)


# ---------------------------------------------------------------- detail selection
MEANINGFUL_ENERGY_RATIO = 1.15
MEANINGFUL_LUM_STD = 0.06
MEANINGFUL_MAX_FLAT = 0.35
MAX_DETAIL_UPSCALE = 4.0  # beyond this a crop looks visibly soft on a 1080 px slide
EDGE_MARGIN = 0.12


@dataclass(frozen=True)
class DetailPick:
    """A rectangular window of the work (normalised x0, y0, x1, y1) plus why it is worth showing."""

    box: tuple[float, float, float, float]
    energy_ratio: float
    lum_std: float
    flat_share: float
    source_px: int
    upscale: float
    meaningful: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def _score_maps(path: str):
    rgb = _thumb(path, 280, "RGB").filter(ImageFilter.GaussianBlur(1.2))
    a = np.asarray(rgb, dtype=np.float32)
    g = a @ [0.2126, 0.7152, 0.0722]
    e = np.zeros_like(g)
    e[:-1, :] += np.abs(np.diff(g, axis=0))
    e[:, :-1] += np.abs(np.diff(g, axis=1))
    # colour distinctness: distance from the work's mean colour (a figure against its ground)
    d = np.sqrt(((a - a.reshape(-1, 3).mean(0)) ** 2).sum(-1))
    en = e / (e.mean() + 1e-6)
    dn = d / (d.mean() + 1e-6)
    return g / 255, e, 0.7 * en + 0.3 * dn


def _window(cw_frac: float, aspect: float, w: int, h: int) -> tuple[int, int]:
    side = cw_frac * min(w, h * aspect) if aspect >= 1 else cw_frac * min(w, h)
    cw = int(side if aspect >= 1 else side * aspect)
    ch = int(cw / aspect)
    return max(8, min(cw, w - 2)), max(8, min(ch, h - 2))


@lru_cache(maxsize=256)
def _ranked_windows(path: str, frac: float, aspect: float) -> tuple:
    lum, energy, score = _score_maps(path)
    h, w = score.shape
    cw, ch = _window(frac, aspect, w, h)
    ii = np.pad(score.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    mx, my = int(w * EDGE_MARGIN), int(h * EDGE_MARGIN)
    cand = []
    for y in range(my, max(my + 1, h - ch - my), 2):
        for x in range(mx, max(mx + 1, w - cw - mx), 2):
            if x + cw > w or y + ch > h:
                continue
            s = ii[y + ch, x + cw] - ii[y, x + cw] - ii[y + ch, x] + ii[y, x]
            cand.append((float(s), x, y))
    if not cand:  # tiny or extreme image: centred window
        cand = [(0.0, max(0, (w - cw) // 2), max(0, (h - ch) // 2))]
    cand.sort(reverse=True)
    picked = []
    for s, x, y in cand:
        if all(abs(x - px) > cw * 0.8 or abs(y - py) > ch * 0.8 for _, px, py in picked):
            picked.append((s, x, y))
        if len(picked) >= 4:
            break
    return tuple(picked), cw, ch, w, h


def pick_detail(
    path: str | Path,
    frac: float = 0.36,
    rank: int = 0,
    aspect: float = 1.0,
    display: tuple[int, int] | None = None,
) -> DetailPick:
    """Most informative window of the work and a verdict on whether it is worth a detail slide.

    The window must hold more structure than the work on average (edges plus colour that
    stands out from the ground), carry tonal variation, avoid flat sky, mount or varnish, and
    come from enough source pixels to stay sharp at slide size.
    """
    path = str(path)
    picked, cw, ch, w, h = _ranked_windows(path, round(frac, 3), round(aspect, 3))
    _, x, y = picked[min(rank, len(picked) - 1)]
    box = (x / w, y / h, (x + cw) / w, (y + ch) / h)
    lum, energy, _ = _score_maps(path)
    win_e = energy[y: y + ch, x: x + cw]
    win_l = lum[y: y + ch, x: x + cw]
    ratio = float(win_e.mean() / (energy.mean() + 1e-6))
    lum_std = float(win_l.std())
    gy, gx = 6, 6
    cells = [
        win_e[i * ch // gy: (i + 1) * ch // gy, j * cw // gx: (j + 1) * cw // gx].mean()
        for i in range(gy)
        for j in range(gx)
    ]
    flat = float(np.mean([c < 0.35 * energy.mean() for c in cells]))
    w0, h0 = _size(path)
    src_w, src_h = (box[2] - box[0]) * w0, (box[3] - box[1]) * h0
    source_px = int(min(src_w, src_h))
    if display is None:
        display = (1080, round(1080 / aspect)) if aspect >= 1 else (round(1350 * aspect), 1350)
    upscale = max(display[0] / max(src_w, 1), display[1] / max(src_h, 1))
    reasons = []
    if ratio < MEANINGFUL_ENERGY_RATIO:
        reasons.append("detail_not_richer_than_whole")
    if lum_std < MEANINGFUL_LUM_STD:
        reasons.append("detail_tonally_flat")
    if flat > MEANINGFUL_MAX_FLAT:
        reasons.append("detail_mostly_empty")
    if upscale > MAX_DETAIL_UPSCALE:
        reasons.append("detail_low_resolution")
    return DetailPick(
        box=box,
        energy_ratio=round(ratio, 3),
        lum_std=round(lum_std, 3),
        flat_share=round(flat, 3),
        source_px=source_px,
        upscale=round(upscale, 2),
        meaningful=not reasons,
        reasons=tuple(reasons),
    )


def detail_box(path: str | Path, frac: float = 0.36, rank: int = 0, aspect: float = 1.0) -> tuple:
    return pick_detail(path, frac=frac, rank=rank, aspect=aspect).box


def crop_file(path: str | Path, box: tuple, cache_dir: Path, max_side: int = 1600) -> Path:
    """Write a plain rectangular cut of the original pixels (no generation, no retouching)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{Path(path).resolve()}|{box}|{max_side}".encode()).hexdigest()[:16]
    out = cache_dir / f"crop_{key}.jpg"
    if not out.exists():
        im = Image.open(path).convert("RGB")
        x0, y0, x1, y1 = box
        c = im.crop((int(x0 * im.width), int(y0 * im.height), int(x1 * im.width), int(y1 * im.height)))
        c.thumbnail((max_side, max_side), Image.LANCZOS)
        c.save(out, quality=92)
    return out


def fit_box(aspect: float, bw: float, bh: float) -> tuple[float, float]:
    """Largest (w, h) with the given aspect that fits inside bw x bh."""
    if bw / bh > aspect:
        return bh * aspect, bh
    return bw, bw / aspect
