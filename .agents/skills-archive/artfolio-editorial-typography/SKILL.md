---
name: artfolio-editorial-typography
description: >-
  Enforce Artfolio V3's measured typography, self-hosted font pairings, APCA perceptual contrast, kinetic text reveals, and zero-overflow layout across all 20 Reels formats. Use when styling headlines, museum plaques, quotes, footnotes, timelines, or verifying mobile legibility.
---

# Artfolio Editorial Typography (V3)

## 1. Trigger & Scope
Activate whenever creating or reviewing text components, font loading, title cards, museum labels, quotations, or text animations in Remotion.

## 2. Solved V2 Defects (Hard Invariants)
- **No `19px` unreadable labels:** Minimum label size at `1080×1920` is `24–26px` (`~8–8.7px` at 360px preview, uppercase with `+3.4px` tracking).
- **No `characters * 0.54` guessing & no `overflowWrap: "anywhere"`:** Measure every string deterministically with `@chenglou/pretext` (`prepare` + `layout`) / `@remotion/layout-utils` before rendering; never break words mid-syllable!
- **No OS-dependent font drift:** Load local self-hosted `@fontsource/source-serif-4`, `@fontsource/newsreader`, `@fontsource/source-sans-3`, `@fontsource/inter`, and bundled `Cinzel` (`public/fonts/`).
- **Mandatory APCA Contrast (`apca-w3`):** Every text block over artwork or solid ground must achieve `|Lc| >= 60` for body/metadata and `|Lc| >= 48` for large display serif (`>=56px`). Automatically adapt scrim opacity or switch text placement (`top` vs `bottom` vs dedicated `ivory`/`charcoal` margin) when raw image luminance conflicts.

## 3. Editorial Pairings & Kinetic Reveal Vocabulary
- **Pairings (from `design-tokens.json`):**
  - *Museum Classic:* `Source Serif 4` + `Source Sans 3`
  - *Literary Essay:* `Newsreader` (roman + italic contrast) + `Source Sans 3`
  - *Exhibition Poster / Timeline:* `Cinzel` or `Source Serif 4` + `Inter` (`fontVariantNumeric: "tabular-nums"`)
- **Deterministic Reveal Modes (`TextRevealMode`):**
  1. `mask-rise` — Overflow-clipped baseline rise (`translateY(108% → 0%)`, `d3.easeCubicOut`).
  2. `line-stagger` — Measured multi-line cascade (`4–6` frames offset per line).
  3. `clip-wipe` — Editorial horizontal/vertical `clipPath: inset(...)` reveal with `1px` rule lead.
  4. `optical-weight` — Restrained variable-weight / tracking settle (`wght 380 → 520` or letter-spacing settle).
  5. `editorial-fade` — Quiet museum plaque dissolve (`16` frames) when camera motion is the primary hero.

## 4. Runtime Transfer & Test Scenarios
- **Runtime target:** `src/v3/typography-engine.ts` + `src/v3/components/EditorialTypography.tsx`.
- **Banned Patterns:** Karaoke bounce/neon stroke, >3 lines of body copy in a single beat, truncating museum attribution with `...`.
- **Test Scenario:** Long German/Dutch/French museum credit + 14-word title fits inside `895px` safe width with `0` mid-word breaks, `0` safe-zone overflow, and `|Lc| >= 60`.
