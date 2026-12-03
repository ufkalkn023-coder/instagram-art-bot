---
name: artfolio-motion-cinematography
description: >-
  Choreograph Artfolio V3 camera paths (20 techniques), motion design language, deterministic roughjs/SVG analytical diagrams, transitions, and optional 2.5D/3D gallery staging. Use when designing scene motion, camera framing, focal transitions, or analytical overlays in Remotion.
---

# Artfolio Motion & Cinematography (V3)

Communicate with the user in Turkish; author any on-screen labels or diagram callouts in natural English.

## 1. Trigger & Scope
Activate when planning or implementing camera movement, focal-point transitions, easing curves, analytical SVG/Rough.js overlays, scene transitions, or 2.5D/3D gallery staging in `artfolio-reels-v3`.

## 2. Core Cinematography Principles
1. **Artwork Integrity First:** Respect `innerBounds` (never expose trimmed calibration bars or scanner edges) and `maxSafeZoom` (`min(2.6, sourceShortestPx / 960)`). Never stretch aspect ratio or apply neon/cyberpunk/glitch shaders.
2. **Motivated Camera Only:** Every move must reveal a visual relationship or guide the eye between concrete ROIs. Alternate moving shots with intentional `static-tableau` holds so the viewer can actually read brushwork and composition.
3. **Deterministic Frame Math:** Every transform, easing curve (`d3-ease`), `roughjs` diagram (`seed` integer), and grain phase must be a pure function of `useCurrentFrame()` and `fps` (`30`). Never use CSS `@keyframes`, `requestAnimationFrame`, or `Math.random()`.

## 3. Twenty V3 Camera Techniques (`CameraTechniqueId`)
`slow-push-in`, `slow-pull-out`, `pan-horizontal`, `pan-vertical`, `pan-diagonal`, `orbit-2.5d`, `focal-transition`, `detail-to-detail`, `macro-explore`, `subject-reveal`, `perspective-crop`, `continuous-rig`, `match-move`, `static-tableau`, `cinematic-accel`, `cinematic-decel`, `controlled-drift`, `multi-point-path`, `layered-parallax`, `depth-move`.
See [references/camera-and-motion-20.md](./references/camera-and-motion-20.md) for exact mathematical curves, durations, and safe-crop equations.

## 4. Analytical Overlays & Optional 2.5D/3D Policy
- **Analytical Overlays (`Composition Diagram`, `Perspective Guide`, `Symbolism Annotation`):** Draw crisp hairline SVG paths or deterministic `roughjs` architectural strokes (`strokeWidth: 2–3px`, muted gold/ivory/charcoal ink) synchronized via `stroke-dashoffset`. Keep artwork unobscured after a brief callout.
- **2.5D Depth & 3D Virtual Gallery (`@remotion/three` / CSS 3D perspective):** Hardware-gated to `premium` and `experimental` render profiles on M2 Air (`16 GB RAM`). Tilt angles strictly `<= 7 deg`; automatic clean 2D fallback in `draft`/`standard` profiles.

## 5. Banned Anti-Patterns
- Zooming past `maxSafeZoom` into blurry upscaled pixels.
- Frantic `< 1.5s` whip-pans, bounce/elastic springs on paintings, or unmotivated perpetual motion on every single scene.
- Exposing museum color-calibration strips during pans or pull-outs.

## 6. Runtime Transfer & Relations
- **Runtime target:** `src/v3/camera-engine.ts`, `src/v3/motion-engine.ts`, `src/v3/components/ArtworkStage.tsx`, `src/v3/components/Gallery3DStage.tsx`.
- **Upstream:** Consumes `ArtworkIntelligenceReport` (`innerBounds`, `focalRegions`, `compositionLines`) and `CreativeBrief`.
- **Downstream:** Verified by `artfolio-quality-critic` (border-leak check, motion-to-hold balance, frame determinism).
- **Test Scenario:** On panoramic `met_49244` (`r=1.97`) and handscroll `met_41468` (`innerBounds` trimmed), `pan-horizontal` + `detail-to-detail` traverses right-to-left literati reading order with zero out-of-bounds pixels and zero calibration-bar leakage.
