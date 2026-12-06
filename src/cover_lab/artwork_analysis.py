"""Visual artwork intelligence, multi-ROI saliency, pigment extraction, and foreground cutouts.

All processing runs locally via Pillow + NumPy + SciPy (zero heavy model downloads,
fast on MacBook Air M2). Never mutates original museum artwork files.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter, ImageOps
from scipy import ndimage

from src.artwork_intelligence import detect_smart_focus, trim_museum_scan_borders
from src.cover_lab.design_system import rgb_to_hex


@dataclass(frozen=True)
class ArtworkVisualProfile:
    width: int
    height: int
    aspect_ratio: float
    orientation: str  # "portrait" | "landscape" | "square"
    focal_xy: tuple[float, float]
    gaze_band_y: float
    roi_boxes_norm: tuple[tuple[float, float, float, float], ...]  # (x0, y0, x1, y1)
    calm_quadrant: str  # "top_left" | "top_right" | "bottom_left" | "bottom_right"
    calm_quadrant_luma: float
    mean_luminance: float
    contrast_std: float
    tonal_key: str  # "chiaroscuro" | "high_key" | "mid_balanced" | "low_contrast"
    temperature: str  # "warm" | "cool" | "neutral"
    saturation_mean: float
    pigment_swatches: tuple[str, ...]
    max_safe_zoom: float
    dhash: str
    border_trimmed: bool
    subject_foreground_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "aspect_ratio": self.aspect_ratio,
            "orientation": self.orientation,
            "focal_xy": list(self.focal_xy),
            "gaze_band_y": self.gaze_band_y,
            "roi_boxes_norm": [list(b) for b in self.roi_boxes_norm],
            "calm_quadrant": self.calm_quadrant,
            "calm_quadrant_luma": self.calm_quadrant_luma,
            "mean_luminance": self.mean_luminance,
            "contrast_std": self.contrast_std,
            "tonal_key": self.tonal_key,
            "temperature": self.temperature,
            "saturation_mean": self.saturation_mean,
            "pigment_swatches": list(self.pigment_swatches),
            "max_safe_zoom": self.max_safe_zoom,
            "dhash": self.dhash,
            "border_trimmed": self.border_trimmed,
            "subject_foreground_confidence": self.subject_foreground_confidence,
        }


def compute_dhash(image: Image.Image, hash_size: int = 8) -> str:
    """Compute a 64-bit difference hash (dHash) hex string."""
    gray = image.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    arr = np.asarray(gray, dtype=np.int16)
    diff = arr[:, 1:] > arr[:, :-1]
    bits = 0
    for val in diff.flatten():
        bits = (bits << 1) | int(bool(val))
    return f"{bits:016x}"


def dhash_similarity(hash_a: str, hash_b: str) -> float:
    """Return normalized similarity in [0, 1] between two 64-bit hex dHashes."""
    if not hash_a or not hash_b or len(hash_a) != len(hash_b):
        return 0.0
    try:
        xor = int(hash_a, 16) ^ int(hash_b, 16)
    except ValueError:
        return 0.0
    hamming = xor.bit_count()
    total_bits = len(hash_a) * 4
    return round(1.0 - (hamming / max(1, total_bits)), 4)


def extract_pigment_swatches(image: Image.Image, count: int = 5) -> tuple[str, ...]:
    """Extract distinct real pigment hex swatches via Pillow median-cut quantization."""
    small = image.convert("RGB").resize((120, 120), Image.Resampling.BILINEAR)
    quant = small.quantize(colors=max(8, count * 2), method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    counts = sorted(quant.getcolors() or [], reverse=True)
    swatches: list[tuple[int, int, int]] = []
    for _, idx in counts:
        base = idx * 3
        if base + 2 >= len(palette):
            continue
        rgb = (palette[base], palette[base + 1], palette[base + 2])
        # Keep colors sufficiently separated so swatch bar looks genuinely curated
        if all(
            abs(rgb[0] - s[0]) + abs(rgb[1] - s[1]) + abs(rgb[2] - s[2]) >= 52
            for s in swatches
        ):
            swatches.append(rgb)
        if len(swatches) >= count:
            break
    while len(swatches) < count and counts:
        idx = counts[min(len(swatches), len(counts) - 1)][1]
        base = idx * 3
        if base + 2 < len(palette):
            swatches.append((palette[base], palette[base + 1], palette[base + 2]))
        else:
            swatches.append((64, 60, 56))
    return tuple(rgb_to_hex(rgb) for rgb in swatches[:count])


def _extract_distinct_rois(image: Image.Image, n_rois: int = 4) -> tuple[tuple[float, float, float, float], ...]:
    """Find 4 distinct non-overlapping high-saliency detail boxes in normalized [0, 1] space."""
    small = image.convert("RGB").resize((96, 96), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32) / 255.0
    gray = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    sat = arr.max(axis=2) - arr.min(axis=2)
    energy = gx + gy + 0.35 * sat

    # Evaluate candidate 28x28 windows (~29% of each edge) across a grid
    win = 28
    half = win // 2
    candidates: list[tuple[float, int, int]] = []
    for cy in range(half + 2, 96 - half - 2, 6):
        for cx in range(half + 2, 96 - half - 2, 6):
            patch = energy[cy - half : cy + half, cx - half : cx + half]
            score = float(patch.mean() + 0.3 * patch.std())
            candidates.append((score, cx, cy))
    candidates.sort(reverse=True)

    picked: list[tuple[int, int]] = []
    for _, cx, cy in candidates:
        if all(abs(cx - px) >= 24 or abs(cy - py) >= 24 for px, py in picked):
            picked.append((cx, cy))
        if len(picked) >= n_rois:
            break

    # Deterministic fallback quadrants if artwork is ultra-minimal
    defaults = [(28, 30), (68, 28), (30, 68), (68, 68)]
    for dx, dy in defaults:
        if len(picked) >= n_rois:
            break
        picked.append((dx, dy))

    boxes: list[tuple[float, float, float, float]] = []
    for cx, cy in picked[:n_rois]:
        x0 = max(0.0, (cx - half) / 96.0)
        y0 = max(0.0, (cy - half) / 96.0)
        x1 = min(1.0, (cx + half) / 96.0)
        y1 = min(1.0, (cy + half) / 96.0)
        boxes.append((round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)))
    return tuple(boxes)


def _compute_subject_mask_internal(rgb_image: Image.Image) -> tuple[np.ndarray, float]:
    """Compute a soft foreground subject alpha mask in [0, 1] and confidence score.

    Uses border-sampled background color distance + gradient saliency + portrait/central prior
    followed by morphological cleanup and Gaussian feathering. Fast (~70-120ms) and offline.
    """
    small_w, small_h = 240, int(round(240 * rgb_image.height / max(1, rgb_image.width)))
    small_h = max(120, min(360, small_h))
    small = rgb_image.resize((small_w, small_h), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32) / 255.0

    # Sample background statistics from top, left, right border strips (avoiding bottom torso!)
    bw = max(8, small_w // 12)
    bh = max(8, small_h // 12)
    border_pixels = np.concatenate(
        [
            arr[:bh, :, :].reshape(-1, 3),
            arr[:, :bw, :].reshape(-1, 3),
            arr[:, -bw:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_med = np.median(border_pixels, axis=0)
    bg_std = np.std(border_pixels, axis=0) + 0.06
    bg_uniformity = float(np.clip(1.0 - np.mean(np.std(border_pixels, axis=0)) * 3.0, 0.0, 1.0))

    # Color distance from border background
    color_dist = np.sqrt(np.sum(((arr - bg_med) / bg_std) ** 2, axis=2))
    color_dist = np.clip(color_dist / (np.percentile(color_dist, 92) + 1e-4), 0.0, 1.0)

    # Edge energy
    gray = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    gx = ndimage.sobel(gray, axis=1)
    gy = ndimage.sobel(gray, axis=0)
    edges = np.hypot(gx, gy)
    edges = np.clip(edges / (np.percentile(edges, 95) + 1e-4), 0.0, 1.0)
    edges_smooth = ndimage.gaussian_filter(edges, sigma=5.0)

    # Spatial prior favoring center-to-lower foreground figure (portrait head & shoulders)
    yy, xx = np.mgrid[0:small_h, 0:small_w].astype(np.float32)
    xn = xx / max(1, small_w - 1)
    yn = yy / max(1, small_h - 1)
    prior = np.exp(-(((xn - 0.5) ** 2) / 0.16 + ((yn - 0.56) ** 2) / 0.28))

    score = (0.58 * color_dist + 0.27 * edges_smooth + 0.15 * prior) * (0.35 + 0.65 * prior)
    thresh = float(np.percentile(score, 62))
    binary = score > max(0.32, thresh)
    binary = ndimage.binary_closing(binary, iterations=3)
    binary = ndimage.binary_fill_holes(binary)
    binary = ndimage.binary_opening(binary, iterations=2)

    # Keep largest connected component touching center band
    labeled, n_comp = ndimage.label(binary)
    if n_comp > 0:
        sizes = ndimage.sum(binary, labeled, range(1, n_comp + 1))
        best_label = int(np.argmax(sizes)) + 1
        binary = labeled == best_label

    fg_ratio = float(binary.mean())
    # Good foreground figure occupies roughly 14%-62% of frame with reasonably clean backdrop
    if 0.12 <= fg_ratio <= 0.65:
        fg_score = 0.45 + 0.55 * bg_uniformity
    else:
        fg_score = 0.22 * bg_uniformity

    soft_mask = ndimage.gaussian_filter(binary.astype(np.float32), sigma=2.2)
    soft_mask = np.clip((soft_mask - 0.18) / 0.72, 0.0, 1.0)
    return soft_mask, round(float(np.clip(fg_score, 0.0, 1.0)), 3)


def analyze_artwork(image_path: Path | str) -> tuple[Image.Image, ArtworkVisualProfile]:
    """Load, safely border-trim, and deeply analyze a museum artwork image."""
    with Image.open(image_path) as raw:
        rgb = ImageOps.exif_transpose(raw).convert("RGB")

    trimmed, trim_meta = trim_museum_scan_borders(rgb)
    w, h = trimmed.size
    aspect = round(w / max(1, h), 3)
    orientation = "portrait" if aspect < 0.88 else "landscape" if aspect > 1.14 else "square"

    focal = detect_smart_focus(trimmed)
    rois = _extract_distinct_rois(trimmed, n_rois=4)

    small = trimmed.resize((120, 120), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32) / 255.0
    luma = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    mean_luma = float(luma.mean())
    std_luma = float(luma.std())

    if mean_luma < 0.34 and std_luma >= 0.16:
        tonal_key = "chiaroscuro"
    elif mean_luma > 0.62:
        tonal_key = "high_key"
    elif std_luma < 0.13:
        tonal_key = "low_contrast"
    else:
        tonal_key = "mid_balanced"

    warm_diff = float((arr[:, :, 0] - arr[:, :, 2]).mean())
    temperature = "warm" if warm_diff > 0.055 else "cool" if warm_diff < -0.04 else "neutral"
    sat = float((arr.max(axis=2) - arr.min(axis=2)).mean())

    # Estimate upper gaze band (top 20%..48% highest horizontal edge activity)
    gx = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1]))
    gy = np.abs(np.diff(luma, axis=0, prepend=luma[:1, :]))
    row_energy = (gx + gy).mean(axis=1)
    y_start, y_end = int(120 * 0.18), int(120 * 0.52)
    gaze_row = y_start + int(np.argmax(row_energy[y_start:y_end]))
    gaze_band_y = round(gaze_row / 120.0, 3)

    # Locate calmest low-entropy quadrant for clean overlay typography
    quads = {
        "top_left": (luma[:52, :56], (gx + gy)[:52, :56]),
        "top_right": (luma[:52, 64:], (gx + gy)[:52, 64:]),
        "bottom_left": (luma[68:, :56], (gx + gy)[68:, :56]),
        "bottom_right": (luma[68:, 64:], (gx + gy)[68:, 64:]),
    }
    best_q = min(quads.items(), key=lambda kv: float(kv[1][1].mean() + kv[1][0].std() * 0.5))
    calm_quadrant = best_q[0]
    calm_luma = round(float(best_q[1][0].mean()), 3)

    # Safe zoom based on actual resolution (preserve >= 480px detail source)
    short_edge = min(w, h)
    max_safe_zoom = round(max(1.0, min(3.2, short_edge / 540.0)), 2)

    _, fg_conf = _compute_subject_mask_internal(trimmed)

    profile = ArtworkVisualProfile(
        width=w,
        height=h,
        aspect_ratio=aspect,
        orientation=orientation,
        focal_xy=focal,
        gaze_band_y=gaze_band_y,
        roi_boxes_norm=rois,
        calm_quadrant=calm_quadrant,
        calm_quadrant_luma=calm_luma,
        mean_luminance=round(mean_luma, 3),
        contrast_std=round(std_luma, 3),
        tonal_key=tonal_key,
        temperature=temperature,
        saturation_mean=round(sat, 3),
        pigment_swatches=extract_pigment_swatches(trimmed, count=5),
        max_safe_zoom=max_safe_zoom,
        dhash=compute_dhash(trimmed),
        border_trimmed=bool(trim_meta.get("trimmed")),
        subject_foreground_confidence=fg_conf,
    )
    return trimmed, profile


def extract_subject_foreground_rgba(rgb_image: Image.Image) -> tuple[Image.Image, float]:
    """Return an RGBA foreground cutout image and confidence score for depth layering."""
    soft_mask, confidence = _compute_subject_mask_internal(rgb_image)
    alpha_img = Image.fromarray((soft_mask * 255).astype(np.uint8)).resize(
        rgb_image.size, Image.Resampling.BILINEAR
    )
    rgba = rgb_image.convert("RGBA")
    rgba.putalpha(alpha_img)
    return rgba, confidence


def apply_print_effect(
    rgb_image: Image.Image,
    effect: str,
    *,
    ink_dark_hex: str = "#141A3B",
    ink_light_hex: str = "#F2EDE2",
    accent_hex: str = "#C4251C",
) -> Image.Image:
    """Apply authentic non-destructive printmaking / graphic transforms locally via Pillow + NumPy."""
    if effect == "risograph_duotone":
        from src.cover_lab.design_system import hex_to_rgb

        gray = np.asarray(rgb_image.convert("L"), dtype=np.float32) / 255.0
        # Slight contrast S-curve for rich print separation
        t = np.clip((gray - 0.08) / 0.84, 0.0, 1.0)
        d_rgb = np.array(hex_to_rgb(ink_dark_hex), dtype=np.float32)
        l_rgb = np.array(hex_to_rgb(ink_light_hex), dtype=np.float32)
        a_rgb = np.array(hex_to_rgb(accent_hex), dtype=np.float32)

        # Two-ink duotone with midtone accent overprint & subtle 3px risograph registration shift
        base = l_rgb[None, None, :] * t[:, :, None] + d_rgb[None, None, :] * (1.0 - t[:, :, None])
        mid_mask = np.clip(1.0 - np.abs(t - 0.45) * 2.6, 0.0, 1.0) * 0.42
        shifted_mid = np.roll(mid_mask, shift=(3, 4), axis=(0, 1))
        blended = base * (1.0 - shifted_mid[:, :, None]) + a_rgb[None, None, :] * shifted_mid[:, :, None]

        # Subtle tactile paper grain
        rng = np.random.default_rng(42)
        grain = rng.normal(0.0, 5.5, size=blended.shape).astype(np.float32)
        out = np.clip(blended + grain, 0, 255).astype(np.uint8)
        return Image.fromarray(out)

    if effect == "halftone_screen":
        # Preserves artwork clarity while imposing crisp diagonal optical halftone screen
        w, h = rgb_image.size
        arr = np.asarray(rgb_image, dtype=np.float32) / 255.0
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        freq = max(6.0, min(w, h) / 72.0)
        # 45-degree rotated halftone dot screen
        u = (xx + yy) * (np.pi / freq)
        v = (xx - yy) * (np.pi / freq)
        screen = 0.5 * (np.sin(u) * np.sin(v) + 1.0)
        luma = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
        dots = (luma > (screen * 0.72 + 0.14)).astype(np.float32)
        # Blend 48% halftone ink with 52% original warm tonal artwork for Pinterest Slice 1 optical feel
        mixed = arr * 0.56 + (arr * (0.35 + 0.65 * dots[:, :, None])) * 0.44
        return Image.fromarray(np.clip(mixed * 255.0, 0, 255).astype(np.uint8))

    if effect == "archival_sepia_tint":
        gray = ImageOps.autocontrast(rgb_image.convert("L"), cutoff=2)
        g = np.asarray(gray, dtype=np.float32) / 255.0
        # Silver-gelatin monochrome with whisper of warm selenium tone
        r = np.clip(g * 1.02, 0.0, 1.0)
        gr = np.clip(g * 0.99, 0.0, 1.0)
        b = np.clip(g * 0.94, 0.0, 1.0)
        rgb = np.stack([r, gr, b], axis=2)
        return Image.fromarray((rgb * 255.0).astype(np.uint8))

    if effect == "frosted_vignette":
        blurred = rgb_image.filter(ImageFilter.GaussianBlur(radius=max(10, min(rgb_image.size) // 48)))
        return blurred

    return rgb_image
