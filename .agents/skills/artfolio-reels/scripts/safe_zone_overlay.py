#!/usr/bin/env python3
"""Render Artfolio 9:16 safe-zone overlays onto QC stills or Remotion frames.

Reads PNG/JPG/WEBP images (or directories of images) and writes annotated
`<stem>-safezone.png` copies into `--output-dir` without modifying originals.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BASE_WIDTH = 1080
BASE_HEIGHT = 1920
DEFAULT_SAFE = (110, 115, 260, 70)  # top, right, bottom, left
SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    candidates = (
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/SFNSMono.ttf",
        "/Library/Fonts/Arial.ttf",
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _collect_images(inputs: list[str]) -> list[Path]:
    collected: list[Path] = []
    for raw in inputs:
        path = Path(raw).expanduser().resolve()
        if path.is_file():
            if path.suffix.lower() in SUPPORTED_SUFFIXES:
                collected.append(path)
            else:
                print(f"Skipping unsupported file: {path}", file=sys.stderr)
        elif path.is_dir():
            for child in sorted(path.iterdir()):
                if not child.is_file() or child.suffix.lower() not in SUPPORTED_SUFFIXES:
                    continue
                if child.name.endswith("-safezone.png") or child.name == "contact-sheet.png":
                    continue
                collected.append(child)
        else:
            raise FileNotFoundError(f"Input path does not exist: {path}")
    return collected


def _draw_pill_label(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
    *,
    fill: tuple[int, int, int, int] = (17, 20, 23, 215),
    text_color: tuple[int, int, int, int] = (244, 242, 237, 255),
    anchor: str = "lt",
) -> None:
    bbox = draw.textbbox(xy, text, font=font, anchor=anchor)
    pad_x, pad_y = 8, 4
    draw.rounded_rectangle(
        (bbox[0] - pad_x, bbox[1] - pad_y, bbox[2] + pad_x, bbox[3] + pad_y),
        radius=6,
        fill=fill,
    )
    draw.text(xy, text, font=font, fill=text_color, anchor=anchor)


def render_safe_zone_overlay(
    source_path: Path,
    output_dir: Path,
    *,
    top: int,
    right: int,
    bottom: int,
    left: int,
    draw_thirds: bool = False,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = (output_dir / f"{source_path.stem}-safezone.png").resolve()
    if destination == source_path.resolve():
        raise ValueError(f"Refusing to overwrite source image: {source_path}")

    with Image.open(source_path) as raw_img:
        base = raw_img.convert("RGBA")

    width, height = base.size
    scale_x = width / BASE_WIDTH
    scale_y = height / BASE_HEIGHT
    if (width, height) != (BASE_WIDTH, BASE_HEIGHT):
        print(
            f"Warning: {source_path.name} is {width}x{height} (expected {BASE_WIDTH}x{BASE_HEIGHT}); "
            "scaling safe-zone margins proportionally.",
            file=sys.stderr,
        )

    s_top = round(top * scale_y)
    s_bottom = round(bottom * scale_y)
    s_left = round(left * scale_x)
    s_right = round(right * scale_x)

    safe_x0 = s_left
    safe_y0 = s_top
    safe_x1 = max(safe_x0 + 1, width - s_right)
    safe_y1 = max(safe_y0 + 1, height - s_bottom)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")

    unsafe_fill = (220, 38, 38, 56)
    # Top & bottom full-width bands
    if s_top > 0:
        draw.rectangle((0, 0, width, safe_y0), fill=unsafe_fill)
    if s_bottom > 0:
        draw.rectangle((0, safe_y1, width, height), fill=unsafe_fill)
    # Inner left & right bands (avoid double-tinting corners)
    if s_left > 0:
        draw.rectangle((0, safe_y0, safe_x0, safe_y1), fill=unsafe_fill)
    if s_right > 0:
        draw.rectangle((safe_x1, safe_y0, width, safe_y1), fill=unsafe_fill)

    if draw_thirds:
        third_color = (244, 242, 237, 110)
        for frac in (1 / 3, 2 / 3):
            x = round(width * frac)
            y = round(height * frac)
            draw.line((x, 0, x, height), fill=third_color, width=1)
            draw.line((0, y, width, y), fill=third_color, width=1)

    # Dark outer shadow + crisp green safe-zone border for contrast on ivory & dark frames
    draw.rectangle((safe_x0 - 1, safe_y0 - 1, safe_x1 + 1, safe_y1 + 1), outline=(17, 20, 23, 220), width=5)
    draw.rectangle((safe_x0, safe_y0, safe_x1, safe_y1), outline=(34, 197, 94, 255), width=3)

    font_size = max(13, round(18 * min(scale_x, scale_y)))
    font = _load_font(font_size)

    _draw_pill_label(draw, (safe_x0 + 10, max(12, safe_y0 // 2)), f"TOP {top}", font, anchor="lm")
    _draw_pill_label(
        draw,
        (safe_x0 + 10, min(height - 12, safe_y1 + (height - safe_y1) // 2)),
        f"BOTTOM {bottom} (CAPTION / AUDIO)",
        font,
        anchor="lm",
    )
    _draw_pill_label(draw, (safe_x0 + 10, safe_y0 + 18), f"LEFT {left}", font, anchor="lt")
    _draw_pill_label(
        draw,
        (safe_x1 - 10, safe_y0 + 18),
        f"RIGHT {right} (IG UI)",
        font,
        anchor="rt",
    )
    safe_w = BASE_WIDTH - left - right
    safe_h = BASE_HEIGHT - top - bottom
    _draw_pill_label(
        draw,
        (safe_x1 - 10, safe_y1 - 18),
        f"SAFE {safe_w}x{safe_h}",
        font,
        fill=(22, 101, 52, 220),
        anchor="rb",
    )

    composed = Image.alpha_composite(base, overlay)
    composed.save(destination, "PNG")
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description="Overlay Artfolio 9:16 safe-zone guides onto QC stills.")
    parser.add_argument("inputs", nargs="+", help="Image file(s) or directory of stills")
    parser.add_argument("--output-dir", type=Path, default=Path("/tmp/artfolio-safe-zone-qa"))
    parser.add_argument("--top", type=int, default=DEFAULT_SAFE[0])
    parser.add_argument("--right", type=int, default=DEFAULT_SAFE[1])
    parser.add_argument("--bottom", type=int, default=DEFAULT_SAFE[2])
    parser.add_argument("--left", type=int, default=DEFAULT_SAFE[3])
    parser.add_argument("--thirds", action="store_true", help="Draw subtle rule-of-thirds guides")
    args = parser.parse_args()

    try:
        images = _collect_images(args.inputs)
    except FileNotFoundError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    if not images:
        print("Error: no supported PNG/JPG/WEBP images found.", file=sys.stderr)
        return 1

    out_dir = args.output_dir.expanduser().resolve()
    for image_path in images:
        out_path = render_safe_zone_overlay(
            image_path,
            out_dir,
            top=args.top,
            right=args.right,
            bottom=args.bottom,
            left=args.left,
            draw_thirds=args.thirds,
        )
        print(out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
