# Twenty Camera Techniques & Motion Primitives Reference

## 1. Camera Technique Specification (`src/v3/camera-engine.ts`)
| Technique ID | Motion Formula | Easing (`d3-ease`) | Ideal Scene / Format |
| :--- | :--- | :--- | :--- |
| `slow-push-in` | `scale: 1.0 -> 1.18` toward primary ROI | `easeSinInOut` | `Cinematic Reveal`, `Cinematic Art Film` |
| `slow-pull-out` | `scale: 1.38 -> 1.0` from anchor ROI to full `innerBounds` | `easeCubicInOut` | `Closing Tableau`, `Subject Reveal` |
| `pan-horizontal` | Constant-latitude glide `fx: a -> b` at `scale >= 1.25` | `easeQuadInOut` | Handscrolls, panoramas (`met_49244`, `met_41468`) |
| `pan-vertical` | Vertical travel `fy: a -> b` for tall altarpieces/hanging scrolls | `easeQuadInOut` | Hanging scrolls (`met_40451`), tall portraits |
| `pan-diagonal` | Simultaneous `(fx, fy)` along primary composition diagonal | `easeCubicInOut` | Baroque/Mannerist diagonals (`met_436575`) |
| `orbit-2.5d` | Subtle `rotateY(-3.5deg -> +3.5deg)` + specular gallery falloff | `easeSinInOut` | `Museum Gallery Experience`, `Gallery Wall` |
| `focal-transition` | Smooth transfer `(fx1, fy1, s1) -> (fx2, fy2, s2)` with `28%` settle hold | `easeCubicOut` | `Artwork Detail Discovery` |
| `detail-to-detail` | Close-up A to close-up B via slight mid-arc zoom dip (`s - 0.12`) | `easePolyInOut(2.4)` | `Symbolism Exploration`, `Brushstroke Study` |
| `macro-explore` | Tight `scale: 1.75 -> maxSafeZoom` slow micro-scan over impasto/ink | `easeLinear` + soft ramps | `Macro Detail`, `Texture Study` |
| `subject-reveal` | Starts on secondary context ROI, reveals primary figure at `t=0.55` | `easeQuartInOut` | `Editorial Motion Essay`, `Visual Poetry` |
| `perspective-crop` | Aligns crop center with `vanishingPoint` and converges inward | `easeCubicInOut` | `Perspective Analysis` (`met_437244`) |
| `continuous-rig` | Multi-scene shared camera state passed seamlessly across cut | `easeSinInOut` | `Cinematic Art Film`, `Minimalist Presentation` |
| `match-move` | Matched velocity vector across dual artworks or before/after cut | `easeQuadInOut` | `Dual Artwork Comparison` |
| `static-tableau` | Zero transform (`scale = target`, `0` drift) — pure visual contemplation | Identity (`t`) | `Slow Observation`, `Museum Label`, `Color Palette` |
| `cinematic-accel` | Gentle stillness for `20%`, progressive acceleration into cut | `easeCubicIn` | Transition lead-out into macro detail |
| `cinematic-decel` | Brisk entry settling into long `40%` contemplative stillness | `easeExpOut` | Opening hook frame settle |
| `controlled-drift` | Ultra-subtle `1.5%` organic handheld/breathing float (`scale 1.06`) | `easeSinInOut` | `Archival Photograph`, `Visual Poetry` |
| `multi-point-path` | Catmull-Rom / piecewise smooth spline through 3 ROIs `(A -> B -> C)` | `d3-interpolateBasis` | `Composition Analysis`, `Artistic Technique` |
| `layered-parallax` | Foreground/midground/background planes move at `1.0x / 0.65x / 0.35x` | `easeSinInOut` | `2.5D Depth`, `Experimental Collage` |
| `depth-move` | Z-axis dolly through framed passe-partout aperture into canvas | `easeCubicInOut` | `Museum Gallery Experience` |

## 2. Clamping & Border-Safety Invariant
For any normalized viewport center `(cx, cy)` and zoom `z` inside `innerBounds (ix, iy, iw, ih)`:
- Visible normalized width `vw = iw / z`, height `vh = ih / z` (adjusted for stage vs image aspect ratio).
- Clamp `cx` to `[ix + vw / 2, ix + iw - vw / 2]` and `cy` to `[iy + vh / 2, iy + ih - vh / 2]`.
- Result: **zero black/background bars leak inside the artwork viewport** and **zero trimmed calibration bars ever enter the frame**.
