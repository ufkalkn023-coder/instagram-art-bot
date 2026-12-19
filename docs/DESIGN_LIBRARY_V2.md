# Design Library V2

Thirty covers and inner slides from the owner's canvas review of 2026-12-14, plus four poster
covers the owner picked on 2026-12-18, built as parametric HTML pages and rendered with the
editorial library's local-only Chromium page.

Code: `src/design_library_v2/`. Tests: `tests/test_design_library_v2.py`.
Design specs: `data/design_library_v2/specs/<curated key>.json`.

## Status: covers live as an experiment arm (2026-12-18)

Owner decision 2026-12-18: the fifteen covers (V01 to V15) run as the `v2` arm of a cover
experiment (`src/cover_experiment.py`, `ARTFOLIO_DESIGN_LIBRARY_V2=autopilot` in the autopilot
plist). Half of the curated specs (stable hash of the key) get a V2 cover after their copy is
applied; the other half keep the Studio cover. A V2 cover is used only when the post has the
records its design needs and the render passes V2 QA at 1080 x 1350; otherwise the Studio cover
stays (`v2_fallback`). The arm rides in the manifest (`cover_experiment`) and in the queue's
`publication_metadata`. The autonomous gate judges every package as before. Inner slides
(V16 to V30) stay off until the credit question below is solved.

Since 2026-12-19 the experiment offers six covers: V01, V04, V07, V10, V11 and V15. Seven show the
whole cover work with nothing over it (`WHOLE_WORK_V2_COVERS` in `src/contain_policy.py`, the
owner's contain-only rule of 2026-12-11). The seventh, V03, is out by the owner's choice
(`experiment=False`, 2026-12-19): the work is small and half the page is empty. V02, V05, V08, V09 and V14
crop the work, V06 and V13 cover part of it, and V12 can render without it. The gate refuses them
too. Before this, the gate accepted Cover Lab covers only and refused every V2 cover.

Poster covers (owner pick 2026-12-18): from a canvas of twelve spec-free concepts (V31 to V42)
the owner chose V37, V39, V40 and V42. They are registered with `experiment=False`, so the
dry run renders them but the cover experiment does not offer them. They join the experiment
only after the owner reads its first comparison and says so (flip the flag in `registry.py`).

Before the experiment (2026-12-14):

Owner decisions (2026-12-14):

1. All 30 designs join the system, but autopilot uses them only after the owner approves a
   dry-run report on real topics. Until then nothing in Studio, the autopilot, the gate or
   the queue calls this package.
2. The 46 OFL font files the designs need are installed in `assets/cover_lab/fonts`
   (listed in `FONT_MANIFEST.json`, licences in `licenses/`). Zen Old Mincho was left out
   (11 MB); the fan cover uses Gilda Display.
3. Topic-specific designs run only on data a person wrote and checked in a design spec.
   No model fills coordinates, terms or absent works.

## The designs

| id | name | role | data |
|---|---|---|---|
| V01 | Redacted headline | cover | spec `absent.redact`, `absent.note` |
| V02 | Before and after slider | cover | spec `absent.year` |
| V03 | Contents page | cover | records |
| V04 | Accession number | cover | records (accession plus two of medium, size, credit) |
| V05 | A dot for every year | cover | records (life years, 3 distinct years) |
| V06 | Tissue guard | cover | records |
| V07 | Footnoted headline | cover | records (life years) or spec `absent.footnote` |
| V08 | Strips of the set | cover | records (2 distinct years) or spec `statement` |
| V09 | Lookbook crop | cover | spec `lookbook` |
| V10 | Broadsheet | cover | caption with two prose paragraphs |
| V11 | Age numeral | cover | records (life years) |
| V12 | The empty frame | cover | spec `absent` with size |
| V13 | Field notebook | cover | spec `notes` |
| V14 | Fan print | cover | records (East Asian print) |
| V15 | Divider tabs | cover | records (3 to 7 year tabs) |
| V16 | Age at each work | inner, post | records (life years, 3 distinct years) |
| V17 | The road | inner, post | spec `route` |
| V18 | Station stamps | inner, post | spec `stamps` |
| V19 | Departure board | inner, post | records; labels over 14 letters need spec `board_labels` |
| V20 | Playbill | inner, work | spec `playbill` |
| V21 | Specimen label | inner, work | spec `specimen` |
| V22 | Find the detail | inner, work | spec `find` |
| V23 | Lights out | inner, work | spec `spotlight` |
| V24 | Three panels | inner, work | spec `panels` |
| V25 | Dictionary entry | inner, work | spec `glossary` |
| V26 | Turn your phone | inner, work | records (an inner work wider than 1.3:1) |
| V27 | Numbered pins | inner, work | spec `pins` |
| V28 | Two works | inner, post | spec `compare` |
| V29 | Size overlay | inner, post | spec `absent` size and `overlay.work` with museum size |
| V30 | Colophon | inner, post | records |
| V37 | Ruler | cover | records (cover size in cm); not in the experiment |
| V39 | Slice and table | cover | records (cover artist, date, and medium or size); not in the experiment |
| V40 | Loupe | cover | none beyond the cover; not in the experiment |
| V42 | Nine tiles | cover | none beyond the cover; not in the experiment |

The poster covers (`covers_poster.py`) also use values measured from the cover image
(`imagefx.py`): the busiest region (edge energy over a window, kept off the borders) for the
loupe, the slice and the coloured tile, and the main colours for the tile's accent. Nothing
is guessed by a model; a person-written `focal` in the design spec overrides the measurement.

"Records" means museum fields read by `records.py`: accession number, size in cm, medium,
credit line and the maker's life years, from `artwork_source_records` and the local AIC API
cache. A field a museum does not publish blocks the designs that need it; nothing is guessed.

`registry.missing(design_id, post)` says exactly what a post lacks for a design.

## QA

The poster covers' dry run of 2026-12-18 covered the 22 month-fill topics with local images
(V37 on 16, V39 on 18, V40 and V42 on 22) with no QA issue.

Every render is checked for size, em dashes, clipped fitted text and text contrast. Minimum
font size follows the existing rules: 17 px on covers (Cover Lab), 24 px on inner slides
(editorial library). The dry run of 2026-12-14 rendered every offered design on all 21
curated topics with no QA issue.

## Dry run

```bash
.venv/bin/python scripts/design_library_v2_dryrun.py
```

Output: `output/design_library_v2/dryrun/<date>/` with a contact sheet and `report.json` per
topic, plus `summary.md` (which design is offered on how many topics, and QA issues). The
script reads the knowledge DB read-only and fetches nothing. From a worktree it finds the
DB and image cache in the main checkout.

## Writing a design spec

A spec is optional and keyed by the curated spec's `key`. Every value must come from a
museum record or the owner-verified caption; record the source in `verified`. Image points
(`focus`, `point`, `points`, panel `focus`) are fractions of the image (0 to 1, from the top
left) checked by eye on the cached image. `data/design_library_v2/specs/hokusai-02.json` is
the reference: it fills every key.

## Going live (after owner approval)

Not built yet. Open points, in order:

1. Credits. The preflight expects one credit per slide in order (`Cover:` then `1.` to `N.`).
   Post-level slides (V03 style inner slides, V16 to V19, V28 to V30) show no single work,
   so the credit builder and preflight must skip them or credit them as a set.
2. Studio: choose a V2 cover through the cover adapter and insert V2 inner slides into the
   package, with a legacy fallback per slide as `editorial_inner.py` does.
3. Selection: one V2 cover per package at most, post-level slides capped, no design twice
   in a row across recent packages (the freshness rule of `editorial_slides.sequence`).
4. A flag (`ARTFOLIO_DESIGN_LIBRARY_V2=off|studio|autopilot`, default `off`) so the owner can
   turn autopilot use on and off without a deploy.
