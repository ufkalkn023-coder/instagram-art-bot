"""Contact sheet, Instagram profile grid simulation, and mobile legibility sheet builders."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from src.cover_lab.paths import CoverLabPaths, resolve_cover_lab_paths


def _load_ui_font(paths: CoverLabPaths, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        paths.legacy_fonts_dir / ("Inter-Bold.ttf" if bold else "Inter-Regular.ttf"),
        paths.fonts_dir / ("SpaceGrotesk-Variable.ttf" if bold else "SpaceMono-Regular.ttf"),
        Path("/System/Library/Fonts/HelveticaNeue.ttc"),
    ]
    for p in candidates:
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def center_crop_ratio(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    src_w, src_h = img.size
    target_ratio = target_w / max(1, target_h)
    src_ratio = src_w / max(1, src_h)
    if src_ratio > target_ratio:
        new_w = int(round(src_h * target_ratio))
        x0 = (src_w - new_w) // 2
        cropped = img.crop((x0, 0, x0 + new_w, src_h))
    else:
        new_h = int(round(src_w / target_ratio))
        y0 = (src_h - new_h) // 2
        cropped = img.crop((0, y0, src_w, y0 + new_h))
    return cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)


def build_contact_sheet(
    items: list[dict[str, Any]],
    output_path: Path,
    *,
    columns: int = 6,
    tile_w: int = 320,
    tile_h: int = 400,
    title: str = "Artfolio Cover Lab V1  |  Master Prototype Contact Sheet",
    paths: CoverLabPaths | None = None,
    subtitle: str | None = None,
) -> Path:
    """Render a crisp editorial contact sheet displaying all covers with family & metadata captions."""
    p = paths or resolve_cover_lab_paths()
    valid = [it for it in items if Path(str(it["png_path"])).is_file()]
    if not valid:
        raise ValueError("No valid PNG paths provided for contact sheet.")

    cols = max(1, min(columns, len(valid)))
    rows = math.ceil(len(valid) / cols)
    pad = 48
    gap_x = 28
    gap_y = 66
    header_h = 124
    total_w = pad * 2 + cols * tile_w + (cols - 1) * gap_x
    total_h = header_h + pad + rows * tile_h + (rows - 1) * gap_y + 72

    sheet = Image.new("RGB", (total_w, total_h), "#F2EFE9")
    draw = ImageDraw.Draw(sheet)

    h1 = _load_ui_font(p, 34, bold=True)
    h2 = _load_ui_font(p, 19, bold=False)
    lbl = _load_ui_font(p, 15, bold=True)
    sub = _load_ui_font(p, 13, bold=False)

    draw.text((pad, 36), title, fill="#141416", font=h1)
    draw.text(
        (pad, 82),
        subtitle
        or f"{len(valid)} unique covers across 9 Cover Design System V1 families  |  1080x1350 PNG  |  Zero Canva templates",
        fill="#57534C",
        font=h2,
    )

    for idx, item in enumerate(valid):
        r, c = divmod(idx, cols)
        x = pad + c * (tile_w + gap_x)
        y = header_h + r * (tile_h + gap_y)
        with Image.open(item["png_path"]) as im:
            thumb = im.convert("RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x, y))
        draw.rectangle([x, y, x + tile_w - 1, y + tile_h - 1], outline="#CFCAC0", width=1)

        label_line = item.get("label") or f"{idx + 1:02d} {item.get('family_id', '')}"
        comp_line = item.get("sublabel") or f"{item.get('headline', '')} · {item.get('artist', '')}"
        draw.text((x, y + tile_h + 8), label_line[:34], fill="#19191B", font=lbl)
        draw.text((x, y + tile_h + 29), comp_line[:38], fill="#5E5A53", font=sub)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path, format="PNG")
    return output_path


def build_instagram_grid_simulation(
    png_paths: list[Path],
    output_path: Path,
    *,
    paths: CoverLabPaths | None = None,
) -> Path:
    """Build dual phone mockups simulating @artfolio.db in both 3:4 (modern IG) and 1:1 profile grids."""
    p = paths or resolve_cover_lab_paths()
    tiles = [Path(x) for x in png_paths if Path(x).is_file()][:15]
    if not tiles:
        raise ValueError("No valid PNGs provided for Instagram grid simulation.")

    rows_3x4 = min(5, max(3, math.ceil(len(tiles) / 3)))
    cell_w = 210
    cell_h_34 = 280
    cell_h_11 = 210
    gap = 4
    phone_pad = 16
    header_h = 168

    phone_w = cell_w * 3 + gap * 2 + phone_pad * 2
    phone_h_left = header_h + rows_3x4 * cell_h_34 + (rows_3x4 - 1) * gap + 28
    phone_h_right = header_h + rows_3x4 * cell_h_11 + (rows_3x4 - 1) * gap + 28
    canvas_w = phone_w * 2 + 190
    canvas_h = max(phone_h_left, phone_h_right) + 210

    sheet = Image.new("RGB", (canvas_w, canvas_h), "#F2EFE9")
    draw = ImageDraw.Draw(sheet)

    h1 = _load_ui_font(p, 30, bold=True)
    h2 = _load_ui_font(p, 18, bold=False)
    pt = _load_ui_font(p, 19, bold=True)
    handle_f = _load_ui_font(p, 21, bold=True)
    bio_f = _load_ui_font(p, 15, bold=False)
    stat_f = _load_ui_font(p, 16, bold=True)

    draw.text((64, 38), "Artfolio (@artfolio.db)  |  Instagram Profile Grid Simulation", fill="#141416", font=h1)
    draw.text(
        (64, 78),
        f"Evaluating grid rhythm, tonal alternation, and crop resilience across {len(tiles)} Cover Lab V1 covers",
        fill="#58544E",
        font=h2,
    )

    def _draw_phone(ox: int, oy: int, label: str, ch: int) -> None:
        ph = header_h + rows_3x4 * ch + (rows_3x4 - 1) * gap + 28
        draw.text((ox, oy - 34), label, fill="#1E1E20", font=pt)
        draw.rounded_rectangle(
            [ox, oy, ox + phone_w, oy + ph],
            radius=30,
            fill="#FFFFFF",
            outline="#D4CFC5",
            width=2,
        )
        hx = ox + phone_pad + 14
        hy = oy + 24
        draw.ellipse([hx, hy + 10, hx + 72, hy + 82], fill="#7B1926")
        draw.text((hx + 24, hy + 32), "A", fill="#F6F2E9", font=_load_ui_font(p, 28, bold=True))
        draw.text((hx + 94, hy + 10), "artfolio.db", fill="#111111", font=handle_f)
        draw.text((hx + 94, hy + 42), "Independent art history & visual culture.", fill="#444444", font=bio_f)
        draw.text((hx + 94, hy + 66), "Curated public-domain museum archive.", fill="#777777", font=bio_f)
        draw.text((hx + 94, hy + 94), f"{len(tiles)} covers   |   9 design families", fill="#1B1B1D", font=stat_f)

        div_y = oy + header_h - 14
        draw.line([ox + 1, div_y, ox + phone_w - 1, div_y], fill="#EAEAEA", width=2)

        gx0 = ox + phone_pad
        gy0 = oy + header_h
        for i, tp in enumerate(tiles[: rows_3x4 * 3]):
            r, c = divmod(i, 3)
            cx = gx0 + c * (cell_w + gap)
            cy = gy0 + r * (ch + gap)
            with Image.open(tp) as im:
                cropped = center_crop_ratio(im.convert("RGB"), cell_w, ch)
            sheet.paste(cropped, (cx, cy))

    _draw_phone(64, 158, "Modern Instagram Profile Grid (3:4 crop)", cell_h_34)
    _draw_phone(64 + phone_w + 62, 158, "Classic Square Safe-Zone Check (1:1 crop)", cell_h_11)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path, format="PNG")
    return output_path


def build_mobile_legibility_sheet(
    items: list[dict[str, Any]],
    output_path: Path,
    *,
    paths: CoverLabPaths | None = None,
) -> Path:
    """Inspect representative covers from each family at real mobile feed (320x400) & 180px thumb scale."""
    p = paths or resolve_cover_lab_paths()
    picked = [it for it in items if Path(str(it["png_path"])).is_file()][:9]
    if not picked:
        raise ValueError("No valid PNGs provided for mobile legibility sheet.")

    pad = 44
    gap = 26
    fw, fh = 260, 325
    ts = 156
    cols = len(picked)
    w = pad * 2 + cols * fw + (cols - 1) * gap
    h = 720
    sheet = Image.new("RGB", (w, h), "#F4F1EB")
    draw = ImageDraw.Draw(sheet)

    h1 = _load_ui_font(p, 28, bold=True)
    lbl = _load_ui_font(p, 15, bold=True)
    sub = _load_ui_font(p, 13, bold=False)

    draw.text((pad, 32), "Artfolio Cover Lab V1  |  9-Family Mobile Feed (4:5) & Thumbnail (1:1) Audit", fill="#141416", font=h1)
    y_feed = 112
    y_thumb = 496

    for idx, it in enumerate(picked):
        x = pad + idx * (fw + gap)
        with Image.open(it["png_path"]) as im:
            rgb = im.convert("RGB")
            draw.text((x, y_feed - 26), str(it.get("family_id", ""))[:26], fill="#1D1D1F", font=lbl)
            sheet.paste(rgb.resize((fw, fh), Image.Resampling.LANCZOS), (x, y_feed))
            draw.rectangle([x, y_feed, x + fw - 1, y_feed + fh - 1], outline="#D4CFC5", width=1)
            tx = x + (fw - ts) // 2
            draw.text((tx, y_thumb - 22), "1:1 Thumb (156px)", fill="#646059", font=sub)
            sheet.paste(center_crop_ratio(rgb, ts, ts), (tx, y_thumb))
            draw.rectangle([tx, y_thumb, tx + ts - 1, y_thumb + ts - 1], outline="#D4CFC5", width=1)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path, format="PNG")
    return output_path
