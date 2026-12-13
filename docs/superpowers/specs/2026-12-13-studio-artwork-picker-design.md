# Artfolio Studio app: artwork picker, on-demand library growth, Claude-written drafts

Date: 2026-12-13. Status: approved by the owner in conversation (three parts and approach A).

## Intent

The owner wants to build a carousel by hand from the Artfolio Studio desktop app without
waiting for the autopilot: pick a topic, pick the works they like from the publish_ready
library, and get a real Studio draft with one click. They also want to grow the library
on demand instead of waiting for the nightly job. Copy must be written by Claude through
the owner's claude.ai subscription, not by the Gemini API.

## Goals

1. **Artwork picker ("Eser seç" view):** choose a topic from the curatorial topic pool,
   see the publish_ready works that fit it as a grid, search by artist or museum, mark
   4 to 7 works and choose the cover work.
2. **One-click draft ("Taslak oluştur"):** Studio builds the draft from exactly those works
   without a model; the app then asks Claude (artifact `sample` capability, the owner's
   subscription) for the cover headline and the English caption and saves them through
   Studio's existing copy-edit path, which re-runs the publish gate and the caption fact
   check. The draft appears in "Taslaklar" at once; Claude's copy replaces the template
   copy about half a minute later.
3. **"Şimdi büyüt" button on the Büyüme tab:** runs the library promote step
   (research_only to publish_ready with the existing rules) for a duration the owner picks
   (20, 45 or 90 minutes), with a "Durdur" button, and shows the result. Disabled while the
   nightly job or another library job holds the lock.
0. **Faster promote (first step, owner decision 2026-12-13):** the 2026-12-13 nightly
   promote spent 10,759 s on 1,925 image requests (5.6 s each) although the per-host gap is
   0.5 s and the probe reads only a ranged header; 467 requests ended as transient failures
   with a 20 s timeout. Make promote spend its time on checks, not on waiting.

## Non-goals

- No approval, queueing or publishing from these flows. A draft made here is approved only
  through the existing Studio approval and publish gate.
- No change to the autopilot, its Gemini use, the brake, the publish gate rules or the
  diversity rules (`src/publish_diversity.py`).
- No new collection sources, no single-object add for non-Met museums, no bulk corrections.
- No Claude call from the Studio server or any unattended job.

## Anti-goals (failure even if it works)

- A draft built from works outside `archive_tier = 'publish_ready'` (owner rule 2026-12-11).
- Copy saved without going through the gate (em-dash check, editorial gate, fact check).
- Claude inventing facts: the prompt carries only the works' recorded data and verified
  facts, and the fact check must still pass.
- The manual promote run colliding with the nightly job or corrupting the production DB.
- Silent failures: every step shows its error in the app (toast + inline), never a
  half-finished state that looks finished.

## Constraints

- Python 3.10; Studio server changes ship as a tested PR from this branch; the main
  checkout stays on `main` (launchd jobs run from it). After merge, restart the service with
  `launchctl kickstart -k gui/$(id -u)/com.artfolio.studio`.
- The app talks to Studio only through curl with the CSRF token (existing `api()` helper),
  and reads files/DB read-only (`/usr/bin/sqlite3 -readonly`). Only the promote button
  writes to the DB, and it does so through the existing CLI, never through app SQL.
- Viewer-facing copy: natural English, zero em-dashes. App UI text: Turkish.
- Gemini monthly cap and `guarded_call` stay untouched; drafts here use `use_gemini: false`.
- Claude usage counts against the owner's subscription limits; handle `rate_limited` and
  `not_granted` without retry loops.

## Approaches considered (copy writing)

- **A. The app asks Claude via the artifact `sample` capability (chosen).** No model code
  in Studio, no API key, copy saved through the existing edit path so the gate re-runs.
  Trade-off: two-step (template copy first, Claude copy ~30 s later) and it works only while
  the app is open; the autopilot cannot use it.
- **B. Studio shells out to `claude -p` (Claude Code CLI).** Copy ready with the draft and
  reusable by the autopilot, but the always-on service would depend on a logged-in CLI
  session, fails silently when it expires, and puts the subscription behind an unattended
  job. Rejected.
- Gemini (status quo) was rejected by the owner for this flow.

## Design

### 0. Faster promote (own PR, before the rest)

- Measure first: add per-host counters to promote stats (requests, transient failures by
  kind, mean latency) and run a short promote on a DB copy (`collect_artwork_library.py
  copy`) to see which hosts fail and how long each failure costs. Record the baseline
  (checked per minute).
- Then, as the measurement supports: a shorter probe timeout; a per-run circuit breaker
  that skips a host after N consecutive transient failures (like the existing refused-host
  skip); and checking different hosts concurrently, each keeping its own politeness gap
  (`VERIFY_HOST_INTERVAL` / `DEFAULT_HOST_INTERVAL`), with SQLite writes kept on one thread.
- Unchanged: the selection query, the judge rules, allowlists, refused-host handling and
  what gets promoted. Same rows checked the same way give the same verdicts.
- Done when: tests cover the breaker and the concurrent path (fake probe, fake clock); a
  before/after run on a DB copy shows checked-per-minute and identical verdicts for rows
  checked in both runs. The nightly job uses the same code, so it speeds up too.

### 1. Studio server (PR on `feat/studio-artwork-picker`)

- `POST /api/generate` accepts `pinned_ids` (list of canonical ids, 4 to 7, order = slide
  order) and passes it to `service.generate_drafts`, which already supports it
  (`count=1` and a `topic_id` required). Add `cover_id` (must be one of `pinned_ids`):
  the selector puts it on the cover; if the existing pinned path already treats the first
  id as the cover, the app sends the cover first and `cover_id` only validates.
- Validation (400 with a clear message): every id exists and is `publish_ready`; no
  duplicates; count within 4 to 7; topic exists in the pool. A pinned id the selector
  rejects (rights, image, credit) fails the whole request; it is never silently replaced
  (the selector already refuses to fall back for pinned ids).
- `generate_drafts` with pinned ids still runs story similarity, preflight and the gate
  exactly as other drafts do; the response returns the new package id.
- Tests: pinned generate happy path, non-publish_ready id refused, duplicate/size refused,
  cover_id not in list refused, gate still recorded on the new package.

### 2. App: "Eser seç" view (artifact edit)

- New nav entry under a "Üret" section. Left: topic list from
  `data/curatorial_topic_pool.json` with readiness from `library_coverage.json`
  (verified_ready first; needs_research topics shown but marked). Middle: grid of
  candidate works. Right: the selection tray (ordered, drag or arrows to reorder, star for
  cover), count badge "5 / 4-7", "Taslak oluştur" button.
- Candidates: read-only SQL on `normalized_artworks` where `archive_tier='publish_ready'`,
  matched to the topic by its `selection_criteria` (search queries, artists) using the FTS
  table; plus a free search box (title, artist, museum). Thumbnails from the cached image
  path when present, else the museum image URL. The builder decides the exact matching
  query; the server's selector remains the final judge at generate time.
- Works already used in an approved or queued package are hidden from the grid and the
  search (owner decision 2026-12-13). Works of drafts and rejected/withdrawn packages stay
  visible (PR #71 made withdrawn works reusable).

### 3. App: one-click draft with Claude copy

1. Button disabled until 4 to 7 works and a cover are chosen and the Studio service is up.
2. `POST /api/generate {topic_id, pinned_ids, cover_id, use_gemini:false, count:1}`.
   On success switch to "Taslaklar" and select the new package (template copy visible,
   status line "Claude metni yazıyor…").
3. Read the package manifest; build the prompt from: topic title and description, each
   work's title, artist, date, museum, medium, description, and verified rows from
   `artwork_facts` (only `verification_status` verified values, with field names). Rules in
   the prompt: English, zero em-dashes, no fact not in the data, headline length limit
   matching Studio's field (120), caption structure like existing approved captions.
   Ask for JSON `{headline, caption}` via `sample.json`, `modelTier: "default"`.
4. Em-dash repair (owner decision 2026-12-13): if Claude's answer contains `—`, the app
   replaces it automatically (` — ` and `—` become `, `; doubled punctuation collapsed) and
   tells the owner in the status line that it did so. The repaired copy still goes through
   the gate below, which remains the real check.
5. Save with `POST /api/packages/{id}/regenerate {mode:"edit_copy", revision, headline,
   caption}`; show the gate result (passed, or the blocker messages including fact-check
   errors). Failure at any step leaves the draft with its template copy and a visible
   error and a "Claude'a yeniden yazdır" button on the draft's side panel.
6. Declare the `sample` capability on the artifact before publishing the code; if
   `claude.use("sample")` is null, hide the Claude step and say why.

### 4. App: "Şimdi büyüt"

- Button on the Büyüme tab with a 20 / 45 / 90 minute choice runs
  `.venv/bin/python scripts/collect_artwork_library.py promote --limit <high> --max-runtime <seconds> --backup`
  from the repo root (spawned, output streamed to a small log box). Time, not the row count,
  is the limit, so `--limit` is set high enough never to bind first.
- "Durdur" runs `collect_artwork_library.py stop` (the job finishes the current work and
  exits cleanly). A run that would cross 01:30 local time gets its runtime cut to end
  before it.
- Disabled when the library lock file exists (same control dir the CLI uses) or between
  01:30 and 08:00 local time (nightly window); the CLI's own lock is still the real guard.
- On exit: show promoted / checked / reject reasons from the command's output, then reload
  the Büyüme data. Non-zero exit shows the stderr tail.
- Confirm once before starting (chosen duration, "veritabanını yedekler").

## Left to the builder

- Exact topic-to-candidate SQL and ranking; thumbnail loading strategy.
- Whether `cover_id` needs server support or ordering suffices (read
  `curatorial_selector` pinned path).
- Prompt wording and the JSON schema details; how to show the gate result inline.
- Whether promote's output is parsed from stdout JSON or from the summary it writes.

## Verification (once, at the end)

- `pytest` for the new server tests plus the existing Studio suite.
- Manual run in the app (owner clicks; Claude has read-only screen access): pick a ready
  topic, choose 5 works, create a draft, see Claude copy saved and the gate result; run
  "Şimdi büyüt" outside the nightly window and see counts change in Büyüme.
- Production DB integrity: `collect_artwork_library.py integrity` after the promote run.
