# Global Skill Overrides & Responsibility Split

Artfolio's project specifications (`artfolio-reels/src/v2/design.ts`, `src/v2/schema.ts`, `src/reel_handoff.py`, and `artfolio-remotion-director`) **always override** conflicting defaults in generic global skills.

## 1. Global Skill Override Matrix

| Global Skill | Override / Skip in Artfolio | Keep & Apply |
| :--- | :--- | :--- |
| **`motion-graphics`** | Skip `scripts/promptible-gate.mjs`, `.promptible/research-brief.md`, and the 4:3 vs 9:16 intake gate. Artfolio's real gates are `src/reel_handoff.py`, `validateRenderableReelData`, `npm run qc`, `verify_reel_mp4.py`, and `npm run reels:verify-release`. | Authentic asset discipline — never redraw, fabricate, or distort supplied museum artworks. |
| **`cinematic-camera`** | Do **not** ask *"4:3 or 9:16, which background?"* — Artfolio is locked to `1080×1920` @ `30 fps` with `#F4F2ED` ivory / `#111417` charcoal editorial surfaces. | Continuous-scene camera mindset, unified focal timeline, and strict anti-neon / no-glow / no-glassmorphism ban. |
| **`review-animations`** | Skip web-UI-only rules (`<300ms` UI cap, hover-gating, `prefers-reduced-motion`, CSS-transition interruptibility). Museum-editorial Reels intentionally use unhurried settles (~30% of scene / up to `f18` at 30 fps via `getTargetHoldStartFrame`), readable holds, and smooth transitions. | Justified motion, responsive non-robotic easing, seamless cross-cut continuity, GPU-safe transforms, cohesion, and subtracting unnecessary motion. |
| **`short-form-video`** | Drop frantic 1–2s viral/hype jump-cut pacing and clickbait loops. | Single clear visual thesis per Reel, immediate frame-0 visual hook, and zero dead air. |
| **`caption-animation`** | No "Hormozi-style" bouncy karaoke text by default. `ReelComposition` does not render timed `ReelData.captions[]` automatically — captions are opt-in and require explicit SRT/VTT or verified rendered burn-in. | Phone-scale legibility and strict 9:16 safe-zone respect (`top:110, right:115, bottom:260, left:70`) when captions are requested. |
| **`beat-sync-editing` & `sound-effects`** | Opt-in only. Never ask for songs, BPM, or SFX on default music-free local deliveries (`--muted`), and never inject synthetic silence or fake AFM track IDs to bypass `artfolio-reels` AFM production checks. | Frame-accurate timing math (`(60/BPM)*fps`) and measured loudness/true-peak verification when audio/SFX is explicitly requested. |

## 2. Division of Responsibility: `artfolio-reels` vs `artfolio-remotion-director`

| Skill | Location | Owns |
| :--- | :--- | :--- |
| **`artfolio-reels`** | `instagram-art-bot-push/.agents/skills/artfolio-reels/` | Art Bot → Remotion handoff contract (`src/reel_handoff.py`, `src/reel_production.py`), global skill orchestration & conflict overrides (`references/overrides.md`), and portable QA scripts (`scripts/safe_zone_overlay.py`, `scripts/verify_reel_mp4.py`). |
| **`artfolio-remotion-director`** | `/Users/ufuk/Developer/artfolio-reels/.agents/skills/artfolio-remotion-director/` | Deep Remotion repo execution inside `artfolio-reels`: checkout map, Art Bot cover-to-Reel coordinate conversion (`references/camera-and-type.md`), monthly profile rehearsal, local `--muted` vs AFM render procedures (`references/render-and-qc.md`), and acceptance checklists. |

**Cross-repo rule:** When a task spans both repositories, apply both skills without duplicating work — `artfolio-reels` governs the handoff, global skill orchestration, and QA scripts, while `artfolio-remotion-director` governs Remotion internals and editorial acceptance.
