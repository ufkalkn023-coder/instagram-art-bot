# Artfolio Technical Reference

This repository runs a single-format **Instagram Carousel** pipeline: museum curation, `4:5` mobile editorial rendering, bounded English copy generation, local browser review, Cloudflare R2 staging/state, strict preflight gating, 4x/day GitHub Actions publishing, and permanent dated archiving.

## Architecture Overview

```text
Museum APIs (Met, AIC, CMA, Rijksmuseum, Smithsonian, Europeana)
  -> Curation & Quality Gates (3-7 works, high-res, strict public domain, zero repeats)
  -> 4:5 Mobile Renderer (src/carousel_design.py: 3 cover templates, light/dark, contain)
  -> Caption-First Copy Engine (src/carousel_copy.py + src/carousel_caption.py)
  -> Local 1-Page Studio (scripts/studio.py -> approve / reject / reorder / style)
  -> Private R2 State & Prepared Queue (approved -> safe_fallback)
  -> Strict Preflight Gate (src/carousel_preflight.py)
  -> Scheduled 4x/Day Publisher (main.py --publish-scheduled + Instagram Graph API)
  -> Permanent Dated Archive (src/carousel_archive.py) + Status Ledger
```

## 4:5 Mobile Editorial Design (`src/carousel_design.py`)

- **Canvas:** Exact `1080x1350` (`4:5` vertical portrait) with `64px` margins.
- **Fonts:** Self-hosted `assets/fonts/source-serif/SourceSerif4-Regular.otf` and `assets/fonts/source-sans/SourceSans3-Regular.otf`.
- **Palettes (`PaletteMode`):** `light` (warm paper `(246, 241, 232)` / ink `(38, 36, 32)`) and `dark` (`(28, 25, 22)` / `(244, 239, 230)`).
- **Cover templates (`CoverTemplate`):** `hero_triptych`, `single_editorial`, and `split_duo`. The `@artfolio.db` handle appears subtly on the cover only.
- **Inner slides:** Uncropped `contain` geometry inside `1080x1350` so tall scrolls and wide panoramas never crop. `trim_scanner_borders()` strips grayscale calibration bars and digital scanner borders while preserving authentic museum frames.
- **Slide text hygiene:** Inner slides display artwork title and short credit (`Artist, Year`) only. No slide numbers, no running headers, and no closing CTA slide.

## Caption-First Copy & Validation (`src/carousel_copy.py`, `src/carousel_caption.py`)

- **Cover headline:** Enforces 3 to 6 words.
- **Caption structure:** Opening hook (`<= 180` chars) + narrative paragraph + ordered full museum credits (`1. Artist, Title, Year, Medium, Museum`) + optional calm closing question + 3 to 5 hashtags (`#tag`), strictly `<= 2200` total characters.
- **Zero em-dashes & strict de-slop:** `validate_editorial_copy()` and `find_em_dash_or_slop_violations()` block em-dashes (`\u2014`), invisible watermark characters, URLs, ungrounded biographical/date claims, and AI-slop phrases/structures aligned with `.agents/skills/ig-human/slop.json`.
- **Explicit Gemini opt-in:** `google-genai` is never called implicitly. Locally, Gemini runs only when `allow_gemini=True` / `use_gemini=True` is explicitly requested (with `GOOGLE_GEMINI_API_KEY` set). In GitHub Actions, `GOOGLE_GEMINI_API_KEY` is passed only when repository variable `ARTFOLIO_GEMINI_ENABLED == 'true'`.

## Curation Policy (`src/museum_pool.py`, `src/quality_filter.py`, `src/carousel_sequence.py`)

- **Works per carousel:** 3 to 7 artworks (`MIN_CAROUSEL_ARTWORKS = 3`, `MAX_CAROUSEL_ARTWORKS = 7`), producing 4 to 8 slides including the cover.
- **Artist & repeat bounds:** Zero repeat artwork IDs against durable history (`history_tracker`), and at most 2 appearances per artist per month (`MAX_ARTIST_APPEARANCES_PER_MONTH = 2`).
- **Balance & quality:** 50/50 recognized vs discovery target (`RECOGNIZED_TARGET_RATIO = 0.50`), unfiltered artwork images, and strict high-resolution minimum (`MIN_CAROUSEL_HIGH_RES_SHORT_EDGE = 1080`).
- **Rights policy:** Production requires `ARTFOLIO_RIGHTS_POLICY=strict_public_domain`.
- **Museum adapters (`src/museums/`):** Metropolitan Museum of Art (Met), Art Institute of Chicago (AIC), Cleveland Museum of Art (CMA), Rijksmuseum, Smithsonian, and Europeana.

## Strict Publish Preflight Gate (`src/carousel_preflight.py`)

`run_carousel_preflight(slide_paths, caption, artworks, published_ids)` blocks local approval and scheduled publication if any of the following fail:

1. Slide count is outside `4-8` (`3-7` artworks).
2. Any slide image is missing, corrupt, or not `1080x1350`.
3. Caption is empty, exceeds `2200` characters, or contains em-dashes, AI slop, or invisible watermark characters.
4. Any artwork ID already exists in `published_ids`.
5. Ordered full museum credits (`artist`, `title`, `year`, `medium`, `museum`) are incomplete or out of sync with the inner slide order.

## Local 1-Page Browser Studio (`scripts/studio.py`, `src/studio/`)

The implementation lives in the `src/studio/` package (`common`, `storage`, `rendering`, `service`, `html`, `security`, `server`). `src/carousel_studio_server.py` is a backward-compatible facade that re-exports the old names; attribute patches on it are forwarded to the package modules.

Launch with:

```bash
python scripts/studio.py [--port 38145] [--studio-dir data/studio] [--history-path data/history.json] [--open]
```

- **Security:** Binds strictly to `127.0.0.1` (default port `38145`), validates loopback `Host` headers, enforces CSP, and requires a per-session CSRF token on all `POST` endpoints.
- **Endpoints:**
  - `GET /`: Single-page UI for generation, slide preview, caption reading, preflight status, and 7-day buffer status (`BUFFER_TARGET_DAYS = 7`).
  - `GET /api/status`: Approved buffer count, buffer target, last published summary, and status.
  - `GET /api/packages` & `GET /api/packages/<id>` & `GET /api/packages/<id>/slides/<filename>`: Package manifests and slide image assets.
  - `POST /api/generate`: Generates draft carousels (supports `count`, `use_gemini`, `theme_title`, `cover_template`, `palette`).
  - `POST /api/packages/<id>/approve`: Runs `run_carousel_preflight()` and marks valid packages `approved`.
  - `POST /api/packages/<id>/reject`: Rejects a draft and generates a replacement draft.
  - `POST /api/packages/<id>/slides`: Removes a slide (preserving `>= 3` artworks) or reorders slides, atomically re-rendering slides and re-aligning ordered caption credits.
  - `POST /api/packages/<id>/style`: Updates `cover_template` or `palette` and re-renders affected slides immediately.

## R2 Media, Prepared Queue & Safe Fallback

- **Durable state (`src/publication_state.py`):** Uses a private R2 bucket (`CLOUDFLARE_STATE_R2_BUCKET_NAME`, separate from media bucket and without destructive expiration lifecycle rules) storing `publication_safety_state.v2.json` and `publication_receipts.v2.json` via ETag CAS (`IfMatch`). See [docs/r2-integration-verification.md](r2-integration-verification.md) for conditional-write verification.
- **Media staging (`src/r2_media.py`):** Uploads slide JPEGs to `CLOUDFLARE_R2_BUCKET_NAME` and serves them to Instagram via `CLOUDFLARE_R2_PUBLIC_URL`.
- **Queue claim order (`src/feed_queue.py`, `src/r2_feed_queue.py`):** `claim_approved_or_fallback()` claims the next `approved` carousel first. When no approved carousel is ready, it falls back only to a pre-vetted `safe_fallback` package (never an unapproved draft). If neither exists, `--publish-scheduled` records `waiting` and exits cleanly without calling Instagram.

## 4x/Day Publishing, Retries & Schedule Control

- **Workflow (`.github/workflows/instagram_bot.yml`):** Triggers hourly (`cron: "17 * * * *"`) and on manual `workflow_dispatch` (`confirm_publish=PUBLISH_TO_INSTAGRAM` + `authorization_id`). Reruns (`GITHUB_RUN_ATTEMPT != 1`) are blocked immediately.
- **4x/day cadence (`src/feed_schedule.py`, `scripts/manage_feed_schedule.py`):** `six_hourly_utc17` allows four nominal slots per day at **03:17, 09:17, 15:17, and 21:17 Europe/Istanbul**. The hourly cron tolerates GitHub Actions schedule delays without allowing catch-up bursts.
- **Scheduled publish execution (`main.py --publish-scheduled`):**
  1. Verifies configuration, preflight, authorization freshness (`<= 60` min), schedule admission, and reconciliation (`--reconcile-publications`).
  2. Claims `approved` or `safe_fallback` carousel from the queue.
  3. Runs `run_carousel_preflight()` before any Instagram API call.
  4. Publishes via `_publish_carousel_with_idempotent_retry()` with `MAX_TRANSIENT_RETRIES = 2` (up to 3 total attempts) on transient `429`/`5xx`/network errors, checking `history_tracker.has_conflicting_publication_state()` before any retry so partial or ambiguous publishes never double-post.
  5. Finalizes the queue claim immediately after confirmed publication, archives slides/caption/metadata, and records status.
- **Schedule CLI (`scripts/manage_feed_schedule.py`):**
  - Read-only: `inspect`, `status [--expected-sha SHA] [--github-output] [--github-summary]`.
  - Operator CAS mutations (require `--apply --expected-generation N`): `arm`, `enable-continuous --cadence six_hourly_utc17`, `pause`, `revoke`, `acknowledge`.

## Permanent Dated Archive & Publish Status

- **Archive (`src/carousel_archive.py`):** `archive_published_carousel()` atomically writes an immutable dated directory `<archive_root>/YYYY/MM/YYYY-MM-DD_<package_id>/` (default `data/archive/`, overridable via `ARTFOLIO_ARCHIVE_DIR`) containing `slide_01.jpg..slide_NN.jpg`, `caption.txt`, and `metadata.json`.
- **Status (`src/feed_operations.py`):** `record_carousel_publish_status()` atomically writes `data/publish_status.json` (or `ARTFOLIO_PUBLISH_STATUS_PATH`) with `status` (`published`, `error`, or `waiting`), timestamps, `package_id`, `publication_id`, `media_id`, `archive_dir`, and `error`.

## CI Checks (`.github/workflows/ci.yml`)

Every push/PR to `main` runs on Python 3.10 with `requirements-dev.lock` (`--require-hashes`):

```bash
./scripts/compile_requirements.sh
git diff --exit-code -- requirements.lock requirements-dev.lock
python3 -m compileall -q main.py src scripts tests
python3 -m ruff check main.py src scripts tests
pytest -q -n auto  # one pytest-xdist worker per CPU core
```

`pytest.ini` configures `pythonpath = .`, so `PYTHONPATH=.` is not needed. FFmpeg is not required.

<a id="environment-variables"></a>
## Environment Variables

| Variable | Required | Purpose |
| --- | --- | --- |
| `INSTAGRAM_ACCOUNT_ID` | Production | Instagram Business/Creator account ID |
| `INSTAGRAM_ACCESS_TOKEN` | Production & reconciliation | Meta Graph API access token (Actions maps `INSTAGRAM_PUBLICATION_ACCESS_TOKEN`) |
| `INSTAGRAM_GRAPH_API_VERSION` | Optional | Overrides Graph API version (default `v27.0`; on 2026-12-13 Meta answered v22.0 and v25.0 requests as v26.0) |
| `ARTFOLIO_RIGHTS_POLICY` | Production | Must be `strict_public_domain` in production |
| `CLOUDFLARE_R2_ACCOUNT_ID` | Production & R2 | Cloudflare R2 account ID |
| `CLOUDFLARE_R2_ACCESS_KEY_ID` | Production & R2 | Media bucket access key ID |
| `CLOUDFLARE_R2_SECRET_ACCESS_KEY` | Production & R2 | Media bucket secret access key |
| `CLOUDFLARE_R2_BUCKET_NAME` | Production & R2 | Expiring media bucket name |
| `CLOUDFLARE_R2_PUBLIC_URL` | Production & R2 | Public HTTPS base URL for staged carousel images |
| `CLOUDFLARE_STATE_R2_BUCKET_NAME` | Production | Separate private durable-state bucket (no object expiration rule) |
| `CLOUDFLARE_STATE_R2_ACCESS_KEY_ID` | Production | Scoped state-bucket access key ID (distinct from media key) |
| `CLOUDFLARE_STATE_R2_SECRET_ACCESS_KEY` | Production | Scoped state-bucket secret access key |
| `CLOUDFLARE_R2_CONTROL_PLANE_ACCESS_KEY_ID` / `_SECRET_ACCESS_KEY` | Bootstrap audit only | Optional read-only bucket lifecycle audit credentials (`control-plane-s3`) |
| `ARTFOLIO_PRODUCTION_SCHEDULE_ENABLED` | Scheduled Actions | Repository variable (`true`) enabling scheduled runs |
| `ARTFOLIO_FEED_QUEUE_ENABLED` | Scheduled Actions | Repository variable (`true`) for the daily read-only stock check (`prepare_feed_queue.yml`); the publisher always reads the private R2 queue |
| `ARTFOLIO_FEED_CONTENT_MODE` | Optional | Stock check only: `automatic` (default) reports the carousel stock, `legacy` the raw refill decision |
| `ARTFOLIO_FEED_VARIETY_ENABLED` | Optional | Enables feed variety scoring when `true` |
| `ARTFOLIO_GEMINI_ENABLED` | Actions opt-in | Must be `true` for Actions to inject `GOOGLE_GEMINI_API_KEY` |
| `GOOGLE_GEMINI_API_KEY` | Optional (opt-in) | Used only when Gemini generation is explicitly requested |
| `SMITHSONIAN_API_KEY` | Optional | Enables Smithsonian Open Access museum adapter |
| `EUROPEANA_API_KEY` | Optional | Enables Europeana museum adapter |
| `ARTFOLIO_SELECTION_SEED` | Optional | Deterministic selection seed (falls back to `GITHUB_RUN_ID`) |
| `ARTFOLIO_ARCHIVE_DIR` | Optional | Overrides permanent archive root (default `data/archive`) |
| `ARTFOLIO_PUBLISH_STATUS_PATH` | Optional | Overrides simple publish status JSON path (default `data/publish_status.json`) |
| `ARTFOLIO_MANUAL_AUTHORIZATION_ID` / `_ISSUED_AT` | Manual dispatch | Fresh UUIDv4 + timestamp matching `workflow_dispatch` input |
