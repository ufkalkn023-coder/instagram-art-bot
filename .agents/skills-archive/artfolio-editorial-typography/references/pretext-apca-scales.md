# Pretext Measurement, APCA Contrast & Kinetic Type Reference

## 1. Deterministic Text Measurement Contract
- **Node Planning & QA:** Measure exact glyph advances from bundled `.otf`/`.ttf` font files (`public/fonts/`) via `opentype.js` + deterministic greedy/balanced line breaking.
- **Browser / Remotion Render:** Use `@chenglou/pretext` (`prepare` / `layout`) and `react-wrap-balancer` inside bounded safe-zone containers (`maxWidth <= 895px`).
- **Hard Floor:** `label >= 26px`, `footnote >= 22px`, `metadata >= 24px` at `1080×1920`. V2's unreadable `19px` uppercase labels and `overflowWrap: "anywhere"` mid-word hyphenless splits are permanently banned.

## 2. APCA (`apca-w3`) Contrast Gate
- Body & metadata copy: `|Lc| >= 60`
- Display & hook serif (`>= 48px`): `|Lc| >= 48`
- Uppercase tracked labels (`>= 26px`): `|Lc| >= 55`
- When text sits over an artwork scrim, measure `|Lc|` against the actual sampled scrim-composited background luminance; automatically deepen scrim alpha (`0.76 -> 0.88`) or switch to solid editorial card if below threshold.

## 3. Kinetic Reveal Vocabulary (Restrained Museum Motion)
1. `mask-rise` — Line-by-line vertical clip mask (`translateY(105% -> 0%)`, `16–22` frames, `easeCubicOut`).
2. `line-stagger` — Staggered `4`-frame multi-line reveal with opacity + `10px` lift.
3. `clip-wipe` — Horizontal editorial rule + `inset()` reveal for exhibition posters and timelines.
4. `optical-weight` — Subtle letter-spacing settle (`+0.03em -> target`) + opacity fade for classical titles (`Cinzel` / `Source Serif 4`).
5. `editorial-fade` — Quiet `14`-frame opacity dissolve for contemplative slow-cinema captions.
