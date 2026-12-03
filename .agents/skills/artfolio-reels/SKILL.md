---
name: artfolio-reels
description: >-
  Orchestrate Artfolio Reels handoffs and production bridges between Art Bot
  (src/reel_handoff.py, src/reel_production.py) and sibling Remotion repos. Use
  when exporting verified handoffs, running Art Bot reel production scripts, or
  running local safe-zone / MP4 verification scripts.
---

# Artfolio Reels Bridge

Communicate with the user in Turkish. Viewer-facing copy must be natural English with zero em-dashes (`—`).
For V3/V4 Remotion composition, art direction, and Visual Critic QA inside `/Users/ufuk/Developer/artfolio-reels-v3`, activate `artfolio-remotion-director` and `artfolio-quality-critic`. For conflict overrides, see [references/overrides.md](./references/overrides.md).

## 1. Hard Artfolio Standards

- **Canvas & Safe Zone (9:16):** `1080 × 1920`, `30 fps`, H.264 bt709 MP4. Keep all text, credits, and focal points inside `top: 110, right: 115, bottom: 260, left: 70` px.
- **Audio Policy:** Silent-first MP4s by default. **Never use AFM audio**; music is added manually by the user unless explicitly instructed otherwise.
- **Visual & Fact Discipline:** Restrained museum-editorial aesthetic (no neon/glow/cyberpunk). Separate visible observation from museum-verified historical facts; never truncate museum credits.

## 2. Art Bot Handoff & Production Contract

- **`src/reel_handoff.py` (`export_reel_handoff`):** Writes fail-closed JSON to `output/reel-handoffs/<safe_canonical_id>.json` and copies verified assets to `output/reel-handoffs/assets/`.
  - `rightsStatus` MUST equal `"CONFIRMED_PUBLIC_DOMAIN"`; placeholder metadata or dimension mismatches fail closed (`ReelHandoffExportError`).
  - Omit `sourceUrl` (prevent credential leaks); never overwrite conflicting handoff files.
- **`src/reel_production.py` (`produce_verified_reel_release`):** Stages handoff JSON and runs render -> package -> deep release verification in fail-closed order.
- **Permission Boundary:** Local ideation, preview, QC, or rendering NEVER authorizes live Instagram publishing (`produce_and_publish_reel`), `data/reel-production-history.json` mutation, R2 uploads, or paid Gemini calls without explicit user approval.

## 3. Local QA Scripts

```bash
# Safe-zone overlay on QC stills (copies only, never overwrites originals)
python3 .agents/skills/artfolio-reels/scripts/safe_zone_overlay.py <still-or-qc-dir> --output-dir /tmp/artfolio-safe-zone-qa --thirds

# Technical MP4 verification (silent-first default)
python3 .agents/skills/artfolio-reels/scripts/verify_reel_mp4.py <reel.mp4> --audio-mode none --deep
```
