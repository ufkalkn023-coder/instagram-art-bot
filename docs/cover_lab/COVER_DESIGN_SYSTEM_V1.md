# Artfolio Cover Design System V1

Machine-readable source of truth: [`data/cover_lab/design_system_v1.json`](../../data/cover_lab/design_system_v1.json)
Runtime loader & APCA contrast engine: [`src/cover_lab/design_system.py`](../../src/cover_lab/design_system.py)

## Overview

Cover Design System V1 powers Artfolio Cover Lab directly at runtime. Every design family, composition geometry, APCA-verified color palette, commercially licensed SIL OFL typography pairing, texture preset, masking technique, and graphic component is executed by the Creative Director, HTML/CSS/SVG/Pillow Renderer, Diversity Engine, and Quality Gate.

## System Inventory

- **9 Design Families:**
  1. `layered_typography` — Intersecting z-depth planes, dual-plane knockout (`prototype_b_layered_type.png` lineage), figure-foreground sandwich, seam split bleed, glyph aperture mask.
  2. `cinematic_editorial` — Widescreen 2.39:1 letterbox, sunlit daylight cinema poster, natural shadow chiaroscuro stage, auteur billing strip.
  3. `color_block` — Saturated chromatic field with surgical aperture, horizon curtain color sweep, Swiss 3-zone grid, multi-chromatic specimen strips.
  4. `quiet_editorial` — Museum monograph centered plate, asymmetric margin monograph, bordered Cool Jazz specimen card, double-rule literary folio.
  5. `fragment_detail` — Macro gaze horizontal slit, 4-ROI asymmetric detail collage (`prototype_c` lineage), 3-strip vertical specimen, extreme macro canvas intimacy.
  6. `bold_statement` — Brutalist stacked poster wall, electric signal bar portrait intervention, Swiss stepped poster cut, monumental type wall & window.
  7. `conceptual_editorial` — Chromatic optical SVG diagram + pigment swatch proof, architectural arch/oculus aperture, mono-vs-color contrast split, curatorial thesis plate.
  8. `experimental_graphic` — Two-ink risograph overprint, optical halftone dot screen macro, frosted glass periphery with crystalline focus, architectural 5-ribbon displacement.
  9. `archival_spine` — 90-degree Criterion vertical spine poster, museum exhibition dossier card, 2x2 archival contact sheet, twin arched specimen diptych.
- **36 Distinct Compositions** (4 per family, each backed by its own dedicated layout engine in `src/cover_lab/renderer.py`).
- **30 Curated Editorial Palettes** — Every palette mathematically verified via APCA-W3 (`|Lc| >= 60` for primary ink on ground, `|Lc| >= 48` for muted metadata on ground).
- **16 SIL Open Font License 1.1 Typography Pairings** — 24 local font files bundled in `assets/cover_lab/fonts/` plus existing repository OFL fonts (`Inter`, `Source Serif 4`, `Source Sans 3`). Zero OS-only font drift.
- **12 Reusable Graphic Components**, **8 Texture & Print Presets**, and **8 Masking/Layering Techniques**.
- **4 Cover Generation Methods:** `original_artwork`, `graphic_led`, `conceptual`, and an architecture-ready, disabled-by-default `ai_assisted_optional` contract with strict provenance labeling.

## Output & Editorial Contracts

- Canvas: `1080 × 1350 px` (`4:5`), lossless sRGB `PNG`.
- Safe zones tracked for both modern Instagram `3:4` profile grids and classic `1:1` center crops.
- Viewer-facing language: natural English only, zero em-dashes (`—`) or decorative dashes, 2–8 words preferred.
- Artwork exclusivity: the cover artwork ID is recorded so downstream carousel builders never repeat it inside inner slides.
