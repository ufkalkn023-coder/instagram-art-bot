# Artfolio Carousel-Only Simplification Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Simplify `instagram-art-bot-push` on top of `main` into a clean, single-format Instagram Carousel system with mobile editorial `4:5` design, a 1-page local browser studio, strict preflight/CI, and 4x/day GitHub Actions publishing via the existing Cloudflare R2 + Instagram Graph API infrastructure.

**Architecture:** Start from a fresh branch off `main` (`c383bce`), hard-delete out-of-scope subsystems (Story, Reels, Single Feed, A/B experiments, hourly Insights), port and adapt the mobile `4:5` editorial renderer and bounded English copy engine from `backup/oct-carousel-refinement` (`feb7646`), expose Generate/Review/Approve/Edit/Status through one loopback stdlib `http.server` studio UI, and keep the existing R2 media/queue + 6-hour GitHub Actions publisher with a pre-vetted safe fallback and permanent dated archive.

**Tech Stack:** Python 3.10+, Pillow 11.3, Pydantic 2.12, boto3/botocore (Cloudflare R2), google-genai (explicit opt-in), stdlib `http.server`, pytest, ruff, GitHub Actions.

**Spec:** `/Users/ufuk/.gemini/antigravity/brain/ea2301dc-fbf3-4076-aeae-b61bf2b3b5c6/artfolio-simplification-design.md`

## Global Constraints

- Active format is **Carousel only** (1 cover + 3–7 artworks per post, variable by theme).
- Viewer-facing copy is natural **English** with **zero em-dashes (`—`)** and strict AI-slop blocking.
- Inner slides contain **artwork title + short credit (`Artist, Title, Year`) only**; all narrative and full credits (`Artist, Title, Year, Medium, Museum`) live in the caption.
- Aspect ratio is **`4:5` (`1080×1350`)**, **uncropped (`contain`)** artwork geometry; keep authentic museum frames, trim only scanner borders/calibration bars.
- No slide numbers, no running headers, no closing CTA slide; `@artfolio.db` appears subtly on the cover only.
- Gemini runs **only** on explicit user opt-in during local generation (zero hidden/automatic API calls).
- Existing working Cloudflare R2 + Instagram Graph API upload/hosting path is preserved.
- Publishing cadence is **4 posts/day (every 6 hours)** with a **7-day approved buffer** and pre-vetted safe fallback only when the approved queue is empty.
- No new third-party dependencies in `requirements.in`; `requirements.lock` / `requirements-dev.lock` stay in sync; `ruff check` and `pytest -q` must pass in CI.

## Review Focus

1. **Extreme artwork aspect ratios (tall scrolls / wide panoramas):** Must never crop artwork or overlap text unreadably; `contain` bounds stay within `1080×1350` with readable mobile typography. (Pinned in Task 3)
2. **Copy & preflight leaks:** Em-dash (`—`), AI slop phrases, missing museum credits, or captions exceeding 2200 characters must be rejected both at copy validation and at pre-publish preflight. (Pinned in Task 4 & Task 5)
3. **Studio slide mutation consistency:** Removing or reordering a slide or toggling cover template/palette in the Local Studio must atomically re-render affected slides and re-align caption credit numbering. (Pinned in Task 6)
4. **Empty queue at scheduled slot:** When no approved post is ready, GitHub Actions must never publish an unapproved draft; it publishes only a pre-vetted `safe_fallback` package (or waits cleanly if none exists). (Pinned in Task 7)
5. **Transient Instagram API failure on publish:** Retrying up to 2 times must check idempotent publication state first so a partial success never double-posts. (Pinned in Task 7)

---

## File Structure Map

- **Keep & focus:**
  - `src/museums/` (Met, AIC, CMA, Rijksmuseum, Smithsonian, Europeana, NGA), `src/art_fetcher.py`, `src/museum_pool.py`, `src/rights_policy.py`, `src/quality_filter.py`, `src/models.py`, `src/history_tracker.py`
  - `src/r2_media.py`, `src/r2_feed_queue.py`, `src/publication_state.py`, `src/publication_reconciliation.py`, `src/instagram_poster.py`, `src/production_authorization.py`, `src/production_config.py`, `src/local_credentials.py`
  - `src/carousel_themes.py`, `src/carousel_sequence.py`, `src/carousel_caption.py`, `src/carousel_editorial.py`
  - `.github/workflows/ci.yml`, `.github/workflows/instagram_bot.yml`
- **Port & adapt from `backup/oct-carousel-refinement`:**
  - `AGENTS.md`, `.agents/`
  - `src/carousel_design.py` (adapt to 2–3 cover templates, light/dark toggle, title+short-credit-only inner slides, zero slide numbers/headers, overlay support)
  - `src/carousel_copy.py` (adapt to 3–6 word cover hook + caption-first narrative + strict de-slop)
- **Create (focused new modules):**
  - `src/carousel_preflight.py` — strict publish safety gate
  - `src/carousel_archive.py` — permanent dated archive for published carousel renders + metadata
  - `src/carousel_studio_server.py` + `scripts/studio.py` — single-page local browser studio (Generate, Review/Approve/Reject/Reorder/Theme-toggle, Status)
  - `IDEAS.md` — parking lot for future ideas (anti-sprawl governance)
- **Delete from codebase (preserved in git history & `backup/oct-carousel-refinement`):**
  - `src/story_*.py`, `scripts/preview_story.py`, `scripts/suggest_stories.py`, `tests/test_story_*.py`, `tests/fixtures/story_editor_harness.cjs`
  - `src/reel_*.py`, `scripts/produce_reel.py`, `scripts/publish_reel.py`, `scripts/reconcile_reels.py`, `.github/workflows/instagram_reels.yml`, `tests/test_reel_*.py`
  - `src/insights_*.py`, `src/instagram_insights.py`, `src/engagement_*.py`, `src/meta_business_export.py`, `src/editorial_experiments.py`, `src/feed_experiment_report.py`, `src/feed_weekly_report.py`, `src/feed_analytics.py`, `scripts/collect_insights.py`, `scripts/install_insights_launchd.py`, `scripts/audit_engagement_learning.py`, `scripts/backtest_engagement_learning.py`, `scripts/report_feed_analytics.py`, `scripts/report_feed_weekly.py`, `.github/workflows/instagram_insights.yml`, `.github/workflows/feed_weekly_report.yml`
  - `src/single_post_diversity.py`, `src/astra_*.py`, `src/neon_*.py`, `scripts/review_astra_pilot.py`, `pinterest_auth.py`, `highlights/`

---

### Task 1: Create Clean Working Branch and Bring Workspace Governance

**Files:**
- Restore from `backup/oct-carousel-refinement`: `AGENTS.md`, `.agents/`

**Interfaces:**
- Produces: Clean branch `refactor/artfolio-carousel-core` based on `main` (`c383bce`) with continuous learning and workspace rules active.

- [ ] **Step 1: Create branch from `main` and restore `AGENTS.md` + `.agents/`**

```bash
git checkout -b refactor/artfolio-carousel-core main
git checkout backup/oct-carousel-refinement -- AGENTS.md .agents/
```

- [ ] **Step 2: Verify baseline tooling**

Run: `python3 -m compileall -q main.py src scripts tests && ruff check main.py src scripts tests`
Expected: Exit code 0.

- [ ] **Step 3: Commit baseline governance**

```bash
git add AGENTS.md .agents/
git commit -m "chore: restore AGENTS.md and skills on clean main baseline"
```

---

### Task 2: Hard-Cut Out-of-Scope Modules (Story, Reels, Insights, Experiments, Single Feed, Pilots)

**Files:**
- Delete: Story (`src/story_*.py`), Reels (`src/reel_*.py`), Insights/Engagement/Experiments (`src/insights_*.py`, `src/instagram_insights.py`, `src/engagement_*.py`, `src/editorial_experiments.py`, `src/feed_experiment_report.py`, `src/feed_weekly_report.py`, `src/feed_analytics.py`, `src/meta_business_export.py`), Single Feed (`src/single_post_diversity.py`), Pilots (`src/astra_*.py`, `src/neon_*.py`), legacy (`pinterest_auth.py`, `highlights/`), and their corresponding scripts, workflows, and dead tests.
- Modify: `main.py`, `src/r2_feed_queue.py` (inline or move `parse_aware_timestamp` out of `insights_storage.py`), `src/feed_queue.py`, `src/feed_operations.py`, `src/feed_schedule.py` to remove broken imports to deleted modules.

**Interfaces:**
- Produces: A pure Carousel-focused codebase where `compileall`, `ruff check`, and all remaining core tests pass with zero dead imports.

- [ ] **Step 1: Move shared timestamp helper out of `src/insights_storage.py`**
  Move `parse_aware_timestamp` into `src/publication_state.py` (or `src/time_utils.py`) and update callers (`src/r2_feed_queue.py`, `src/feed_queue.py`, `src/feed_schedule.py`).

- [ ] **Step 2: Delete out-of-scope modules, scripts, workflows, and their obsolete tests**
  Remove Story, Reels, Insights/Engagement, A/B experiments, Single Feed, Astra/Neon pilots, `pinterest_auth.py`, and `highlights/`.

- [ ] **Step 3: Prune dead imports and CLI flags in `main.py` and core `src/` modules**
  Ensure `main.py` exposes only carousel generation, preflight, status, and scheduled publish paths.

- [ ] **Step 4: Run compile, lint, and test suite**

Run: `python3 -m compileall -q main.py src scripts tests && ruff check main.py src scripts tests && pytest -q`
Expected: All pass with 0 import errors and 0 lint warnings.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "refactor: remove story, reels, insights, experiments, and single-feed modules"
```

---

### Task 3: Port and Adapt Mobile `4:5` Editorial Carousel Design (`src/carousel_design.py`)

**Files:**
- Port & Modify: `src/carousel_design.py` (from `backup/oct-carousel-refinement`)
- Test: `tests/test_carousel_mobile_design.py`

**Interfaces:**
- Consumes: `assets/fonts/source-serif/SourceSerif4-Regular.otf`, `assets/fonts/source-sans/SourceSans3-Regular.otf`, artwork PIL images and metadata (`title`, `artist`, `year`).
- Produces:
  - `PaletteMode = Literal["light", "dark"]`
  - `CoverTemplate = Literal["hero_triptych", "single_editorial", "split_duo"]`
  - `render_cover_slide(artworks: Sequence[dict], headline: str, *, template: CoverTemplate, palette: PaletteMode, handle: str = "@artfolio.db") -> Image.Image`
  - `render_artwork_slide(artwork: dict, image: Image.Image, *, palette: PaletteMode) -> Image.Image`
  - `trim_scanner_borders(image: Image.Image) -> Image.Image` (strips grayscale calibration bars / digital scanner borders while preserving real museum frames)

- [ ] **Step 1: Write failing tests in `tests/test_carousel_mobile_design.py`**
  Test cases:
  - `test_all_three_cover_templates_render_exact_4_5_in_light_and_dark()` — verifies `(1080, 1350)` output, `@artfolio.db` present on cover, distinct pixel output across `hero_triptych`, `single_editorial`, `split_duo` and `light` vs `dark`.
  - `test_inner_slide_renders_title_and_short_credit_only_without_slide_numbers()` — verifies no `"01/"` / `"1 /"` or running header text is drawn, only `title` and `Artist, Year` short credit.
  - `test_extreme_aspect_ratios_never_crop_artwork()` — tests tall scroll (`400×2400`) and wide panorama (`2400×500`); asserts full artwork aspect ratio is preserved inside `contain` box within `1080×1350`.
  - `test_trim_scanner_borders_keeps_real_frame_strips_calibration_bar()` — verifies synthetic grayscale calibration strip is removed while dark wooden border is retained.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_carousel_mobile_design.py -v`
Expected: FAIL on new template/palette/inner-slide signatures.

- [ ] **Step 3: Port and implement `src/carousel_design.py`**
  Restore `src/carousel_design.py` from `backup/oct-carousel-refinement`, then implement the 3 cover templates (`hero_triptych`, `single_editorial`, `split_duo`), `light`/`dark` palette constants, title + short-credit-only inner slide layout (supporting clean editorial overlay when appropriate), zero slide numbers/headers, `@artfolio.db` cover-only signature, and `trim_scanner_borders`.

- [ ] **Step 4: Run tests and lint**

Run: `pytest tests/test_carousel_mobile_design.py -v && ruff check src/carousel_design.py tests/test_carousel_mobile_design.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/carousel_design.py tests/test_carousel_mobile_design.py
git commit -m "feat(carousel): add 4:5 mobile editorial design with 3 cover templates and light/dark palettes"
```

---

### Task 4: Port and Refine Bounded English Copy & Caption Engine (`src/carousel_copy.py`, `src/carousel_caption.py`)

**Files:**
- Port & Modify: `src/carousel_copy.py` (from `backup/oct-carousel-refinement`)
- Modify: `src/carousel_caption.py`
- Test: `tests/test_carousel_copy.py`, `tests/test_carousel_caption.py`

**Interfaces:**
- Consumes: Museum artwork records (`artist`, `title`, `year`, `medium`, `museum`, `description`), explicit `allow_gemini: bool = False`.
- Produces:
  - `CarouselCopyBundle(cover_headline: str, opening_hook: str, narrative_paragraph: str, closing_question: str | None, hashtags: list[str], seo_keywords: list[str])`
  - `validate_editorial_copy(bundle: CarouselCopyBundle, artworks: Sequence[dict]) -> list[str]` (returns list of violation codes; empty list means valid)
  - `format_carousel_caption(bundle: CarouselCopyBundle, artworks: Sequence[dict]) -> str` (builds hook + paragraph + ordered full credits `1. Artist, Title, Year, Medium, Museum` + optional calm question + 3–5 hashtags, strictly `<= 2200` chars)

- [ ] **Step 1: Write failing tests in `tests/test_carousel_copy.py` and `tests/test_carousel_caption.py`**
  Test cases:
  - `test_rejects_em_dash_and_ai_slop_phrases()` — asserts `—` (`\u2014`) and AI clichés (`timeless beauty`, `visual symphony`, `delve`, `tapestry`, etc.) fail validation.
  - `test_cover_headline_enforces_3_to_6_words()` — rejects 1-word or 10-word headlines.
  - `test_hashtags_bounded_3_to_5_and_caption_under_2200_chars()` — verifies ordered full museum credits match slide order exactly and total length `<= 2200`.
  - `test_gemini_never_called_without_explicit_opt_in()` — verifies `allow_gemini=False` never touches `google-genai`.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_carousel_copy.py tests/test_carousel_caption.py -v`
Expected: FAIL on new bundle/validation/caption contract.

- [ ] **Step 3: Implement `src/carousel_copy.py` and update `src/carousel_caption.py`**
  Port `src/carousel_copy.py` from `backup/oct-carousel-refinement`, enforce 3–6 word cover hook, caption-first narrative, zero em-dash + strict de-slop rules (aligning with `.agents/skills/ig-human/slop.json`), factual-grounding checks, 3–5 hashtags + natural SEO keywords, and ordered full credits.

- [ ] **Step 4: Run tests and lint**

Run: `pytest tests/test_carousel_copy.py tests/test_carousel_caption.py -v && ruff check src/carousel_copy.py src/carousel_caption.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/carousel_copy.py src/carousel_caption.py tests/test_carousel_copy.py tests/test_carousel_caption.py
git commit -m "feat(carousel): enforce caption-first English copy, zero em-dashes, and strict de-slop validation"
```

---

### Task 5: Curation Policy (3–7 Works), Strict Preflight Gate, and Permanent Dated Archive

**Files:**
- Create: `src/carousel_preflight.py`
- Create: `src/carousel_archive.py`
- Modify: `src/museum_pool.py`, `src/carousel_sequence.py`, `src/quality_filter.py`
- Test: `tests/test_carousel_preflight.py`, `tests/test_carousel_archive.py`

**Interfaces:**
- Consumes: Rendered slide paths (`Path`), caption string, artwork metadata, published history ledger (`history_tracker.py`).
- Produces:
  - `run_carousel_preflight(slide_paths: Sequence[Path], caption: str, artworks: Sequence[dict], published_ids: set[str]) -> PreflightResult` (checks: 4–8 total slides [1 cover + 3–7 works], exact `1080×1350` non-corrupt images, zero em-dash/AI slop, zero previously published artwork IDs, complete credits in slide order, caption `<= 2200` chars)
  - `archive_published_carousel(package_id: str, published_at: datetime, slide_paths: Sequence[Path], metadata: dict, archive_root: Path) -> Path` (writes immutable dated folder `data/archive/YYYY/MM/YYYY-MM-DD_<package_id>/` with all slides, `caption.txt`, and `metadata.json`)
  - Curation rules in `museum_pool.py` / `quality_filter.py`: 3–7 artworks per carousel, max 1–2 appearances per artist per month, zero artwork repeats, 50/50 recognized vs discovery target, unfiltered artworks, strict high-res minimum.

- [ ] **Step 1: Write failing tests in `tests/test_carousel_preflight.py` and `tests/test_carousel_archive.py`**
  Test cases:
  - `test_preflight_blocks_corrupt_image_and_wrong_aspect_ratio()`
  - `test_preflight_blocks_em_dash_duplicate_artwork_missing_credit_and_long_caption()`
  - `test_preflight_passes_valid_4_to_8_slide_package()`
  - `test_archive_persists_all_slides_caption_and_metadata_in_dated_folder()`

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_carousel_preflight.py tests/test_carousel_archive.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `src/carousel_preflight.py`, `src/carousel_archive.py`, and curation policy updates**

- [ ] **Step 4: Run tests and lint**

Run: `pytest tests/test_carousel_preflight.py tests/test_carousel_archive.py -v && ruff check src/carousel_preflight.py src/carousel_archive.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/carousel_preflight.py src/carousel_archive.py src/museum_pool.py src/carousel_sequence.py src/quality_filter.py tests/test_carousel_preflight.py tests/test_carousel_archive.py
git commit -m "feat(carousel): add strict publish preflight gate, permanent dated archive, and curation policy"
```

---

### Task 6: Build the 1-Page Local Browser Studio (`src/carousel_studio_server.py` + `scripts/studio.py`)

**Files:**
- Create: `src/carousel_studio_server.py`
- Create: `scripts/studio.py`
- Test: `tests/test_carousel_studio_server.py`

**Interfaces:**
- Consumes: `render_cover_slide`, `render_artwork_slide` (Task 3), `format_carousel_caption` (Task 4), `run_carousel_preflight` (Task 5), local/R2 queue state.
- Produces:
  - Loopback-only (`127.0.0.1`) stdlib `HTTPServer` with CSRF session token, Host header allowlist, and strict CSP.
  - Endpoints:
    - `GET /` — single-page review, generate, and status UI (swipe/click through slides, read caption, see preflight badge, see 7-day buffer & last publish status).
    - `POST /api/generate` — explicit-opt-in batch draft generation (supports `use_gemini: bool`, `count: int`).
    - `POST /api/packages/<id>/approve` — runs `run_carousel_preflight`; marks approved and syncable to R2 queue.
    - `POST /api/packages/<id>/reject` — rejects draft and generates a replacement draft.
    - `POST /api/packages/<id>/slides` — remove a single artwork/slide (keeping `>= 3` works) or reorder slides; re-renders cover if needed and regenerates ordered caption credits atomically.
    - `POST /api/packages/<id>/style` — toggle `cover_template` (`hero_triptych` / `single_editorial` / `split_duo`) or `palette` (`light` / `dark`) and re-render affected slides immediately.
    - `GET /api/status` — returns approved buffer count, next scheduled slot, last published post, and any error state.

- [ ] **Step 1: Write failing tests in `tests/test_carousel_studio_server.py`**
  Test cases:
  - `test_rejects_non_loopback_host_and_missing_csrf_token()`
  - `test_approve_runs_preflight_and_blocks_invalid_package()`
  - `test_remove_and_reorder_slide_updates_caption_credit_order_atomically()`
  - `test_toggle_style_rerenders_cover_and_slides_with_new_palette()`
  - `test_reject_generates_replacement_draft()`

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_carousel_studio_server.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `src/carousel_studio_server.py` and `scripts/studio.py`**
  Keep HTML/CSS/JS clean, self-contained, zero build step, responsive for reviewing `4:5` mobile slides at realistic phone scale.

- [ ] **Step 4: Run tests and lint**

Run: `pytest tests/test_carousel_studio_server.py -v && ruff check src/carousel_studio_server.py scripts/studio.py tests/test_carousel_studio_server.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/carousel_studio_server.py scripts/studio.py tests/test_carousel_studio_server.py
git commit -m "feat(studio): add 1-page local browser studio for carousel generation, review, and status"
```

---

### Task 7: Wire 4x/Day GitHub Actions Publisher, Safe Fallback, Idempotent Max-2 Retry, and Strict CI

**Files:**
- Modify: `main.py`, `src/instagram_poster.py`, `src/feed_operations.py`, `src/feed_schedule.py`, `src/r2_feed_queue.py`
- Modify: `.github/workflows/instagram_bot.yml`, `.github/workflows/ci.yml`
- Test: `tests/test_carousel_publish_pipeline.py`

**Interfaces:**
- Consumes: `run_carousel_preflight`, `archive_published_carousel` (Task 5), `R2PreparedFeedQueue`, `PublicationStateStore`, `InstagramPoster`.
- Produces:
  - Scheduled publish flow (`python main.py --publish-scheduled`):
    1. Checks 6-hour (4x/day) slot readiness via durable state.
    2. Claims next `approved` carousel from R2 queue; if none exists, claims a pre-vetted `safe_fallback` carousel (never an unapproved draft).
    3. Runs `run_carousel_preflight` before any Instagram API call.
    4. Publishes via existing R2 public URL + Instagram Graph API with idempotent state check and **at most 2 retries** on transient network/5xx errors; halts and emits error status if still failing.
    5. Archives published slides + metadata via `archive_published_carousel` and records simple status (`published` / `error`).
  - `ci.yml` runs lock-drift check, `compileall`, `ruff check`, and full `pytest -q` (no FFmpeg needed once Reels are removed).

- [ ] **Step 1: Write failing tests in `tests/test_carousel_publish_pipeline.py`**
  Test cases:
  - `test_empty_approved_queue_uses_safe_fallback_never_unapproved_draft()`
  - `test_transient_api_error_retries_at_most_twice_without_double_publish()`
  - `test_preflight_failure_aborts_before_instagram_api_call()`
  - `test_successful_publish_archives_slides_and_updates_status()`

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_carousel_publish_pipeline.py -v`
Expected: FAIL.

- [ ] **Step 3: Update `main.py`, `src/instagram_poster.py`, `src/feed_operations.py`, `.github/workflows/instagram_bot.yml`, and `.github/workflows/ci.yml`**

- [ ] **Step 4: Run full verification suite**

Run: `python3 -m compileall -q main.py src scripts tests && ruff check main.py src scripts tests && pytest -q`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add main.py src/instagram_poster.py src/feed_operations.py src/feed_schedule.py src/r2_feed_queue.py .github/workflows/instagram_bot.yml .github/workflows/ci.yml tests/test_carousel_publish_pipeline.py
git commit -m "feat(publish): align 4x/day carousel publisher with safe fallback, max-2 retry, and strict CI"
```

---

### Task 8: Finalize 1-Page Docs, `IDEAS.md`, Full Verification, and Audited Branch Cleanup

**Files:**
- Modify: `README.md` (clean 1-page guide: Setup, 3 commands [`studio`, `status`, `preflight`], Troubleshooting)
- Modify: `docs/TECHNICAL-REFERENCE.md` (updated single technical reference matching the simplified architecture)
- Create: `IDEAS.md` (single parking lot for future ideas; nothing enters code without explicit approval)
- Delete: redundant/stale docs superseded by the simplified system

**Interfaces:**
- Produces: Clean documentation, green full CI checks locally, and an exact list of merged/obsolete local branches presented to the user for explicit approval before deletion (`git branch -D` requires user confirmation).

- [ ] **Step 1: Rewrite `README.md`, update `docs/TECHNICAL-REFERENCE.md`, and create `IDEAS.md`**

- [ ] **Step 2: Run full end-to-end verification**

Run: `python3 -m compileall -q main.py src scripts tests && ruff check main.py src scripts tests && pytest -q`
Expected: All PASS, 0 warnings, 0 failures.

- [ ] **Step 3: Commit docs**

```bash
git add README.md docs/TECHNICAL-REFERENCE.md IDEAS.md
git commit -m "docs: simplify README to 1-page guide and add IDEAS.md backlog"
```

- [ ] **Step 4: Present branch-cleanup audit for user approval**
  List merged vs unmerged local branches (keeping `main`, `refactor/artfolio-carousel-core`, and `backup/oct-carousel-refinement`) and ask explicit approval before deleting obsolete branches or merging into `main`.
