# Claude spec writer (nightly launchd job) - design

Status: draft for owner approval, 2026-12-14.

## Intent

The Feed moves to four posts a day (branch `feat/four-posts-daily`). That needs about 28
packages a week. The owner wants every caption, every piece of artwork research and every
line of copy written with the owner's existing Claude subscription, not Gemini (owner
decision 2026-12-14). Today the curated specs in `data/autopilot/curated/` are written by
hand in Claude sessions, and Gemini is the fallback when they run out.

This job makes curated specs a steady, unattended supply. Every night a Claude Code run on
the production Mac writes the next few specs. The autopilot packages them as it does today.
The owner only reads the daily report.

## Goals

- Keep approved stock at or above 7 days at four posts a day, without the owner.
- Same quality bar as the hand-written specs: publish_ready works only, facts from museum
  records or `artwork_facts`, natural English, zero em-dashes, house credits.
- No Gemini calls anywhere in Feed production.
- Problems show up in the daily report: not logged in, usage limit reached, nothing written,
  specs rejected.

## Non-goals

- No change to the autonomous gate, the Studio publish gate, the brake or the diversity rules.
- No new topics: the job picks from the existing eligible pool (658 eligible, 637 unused on
  2026-12-14). Growing the pool is a separate decision.
- No new design families or slide formats.

## Anti-goals (a failure even if it runs)

- A spec that states something no record supports.
- A run that trips the brake because Claude wrote a spec the gate would reject.
- A job that eats the owner's daytime 5-hour limit.
- A job that commits, pushes, deploys or calls a paid API.

## Constraints

- Runs on the production Mac: the library DB and Keychain exist only there.
- Uses the `claude` CLI (2.1.337, `~/.local/bin/claude`) logged in with the owner's Max plan.
  Measured cost: 20 specs on 2026-12-13 used at most about 1.8% of the weekly limit, so 28 a
  week is about 2.5%.
- The main checkout stays on `main` (other launchd jobs run from it). The job never switches
  branches and never commits.
- Python 3.10, `.venv`.
- Headless Claude has no one to ask: every tool it may use must be on an explicit allow list.

## Approaches

1. **launchd job running `claude -p` (chosen by the owner).** Runs at night like the other
   Artfolio jobs, even with the Claude app closed. Trade-off: the owner sees it only through
   logs and the daily report.
2. Claude app scheduled task. Visible, steerable session, but needs the app open.
3. Cloud schedule. Ruled out: no access to the local library DB or the Keychain.

## Design

### Flow, once a night (04:10 Istanbul, 01:10 UTC)

1. **Decide whether to run** (`scripts/spec_writer.py plan`). Read the R2 queue stock
   (`stock_status`, four posts a day) and count pending specs. Target: stock plus pending
   specs covers 10 days (40 packages). If it is already covered, record `skipped_stock_ok`
   and stop. Otherwise the quota for tonight is `min(missing, 6)`.
2. **Prepare briefs** (`scripts/spec_writer.py prepare`). This step is deterministic, with no
   model. For each slot it picks one topic in the same way the autopilot rotation would:
   eligible (`rotation_eligible`), not used in the last 90 days, not already in a spec, lane
   rotation, museum/type shares (`src/publish_diversity.py`). For each topic it writes a
   brief file under `data/autopilot/spec_briefs/<date>/<topic_id>.json` with:
   - topic record (title, angle, research brief if any);
   - 12 to 20 candidate works, all `archive_tier = 'publish_ready'`, with museum record URLs
     and image URLs;
   - every `artwork_facts` row for those works (value, source, source_ref);
   - the house rules: an excerpt of the `artfolio-carousel-editorial` skill.
3. **Write specs** (`claude -p --model opus --effort medium`, owner decision 2026-12-14).
   One run per night. The prompt is a short fixed file,
   `ops/spec_writer/prompt.md`. For each brief, Claude:
   - picks 4 to 9 works and their order;
   - may open the museum record URLs in the brief (WebFetch limited to those hosts) to confirm
     or add facts;
   - writes `headline`, `cover_kicker`, the caption (house structure, credits, hashtags) and
     `verified` (what was checked);
   - writes the spec to `data/autopilot/spec_drafts/<key>.json`, never to `curated/`.
   Allowed tools: Read, Write limited to `spec_drafts/`, WebFetch limited to museum hosts
   from the briefs, and `scripts/spec_writer.py check` through Bash, so the writer can test its own drafts
   against the code floor before it finishes. No other Bash, no git.
4. **Check** in two layers. A draft reaches the autopilot only when both pass.
   - **4a. Code floor** (`scripts/spec_writer.py check`, no model). This runs the same
     functions the autopilot gate uses: `text_failures`, `rights_failures`,
     `repetition_failures`. It also confirms that the pinned IDs exist and are
     publish_ready, that the credit block matches `with_house_credits`, that the topic is
     still eligible and unused, and that each pinned image URL answers one HEAD request. It
     stays because the autopilot gate is code: a draft that fails it would fail there and
     count toward the brake.
   - **4b. Opus review** (`claude -p --model opus --effort medium`, a separate run that does
     not see the writer's session; owner decision 2026-12-14). It runs only on drafts that
     passed 4a. For each draft the reviewer reads the brief and the draft and checks:
     - every factual statement in the caption and headline is supported by an
       `artwork_facts` row or a museum record page from the brief (it may fetch those
       pages);
     - the works fit the topic, and the order tells the story the caption tells;
     - the copy meets the `artfolio-carousel-editorial` standard (natural English, no
       clichés, a concrete opening that names the topic).
     It does not rewrite. It writes a verdict file per draft: `promote`, or `reject` with
     the claim or line at fault.
   Promoted drafts move to `data/autopilot/curated/auto/`. Rejected ones go to
   `spec_drafts/rejected/` with the reasons from 4a or 4b, and their topic goes back to the
   pool for a later night.
5. **Record** the run in the autopilot R2 state store (new key `spec_writer/last_runs`):
   planned, written, promoted, rejected with reasons, exit state (`ok`, `skipped_stock_ok`,
   `not_logged_in`, `usage_limit`, `claude_error`, `timeout`).

The autopilot's next run (07:15) packages everything in `curated/` and `curated/auto/`.

### Autopilot changes

- `load_curated_specs` also reads `data/autopilot/curated/auto/`.
- **Gemini off:** `ARTFOLIO_GEMINI_ENABLED` is `false` in the plist. With the model off, the
  autopilot packages curated specs only. It never tries a library topic, because that would
  produce an `awaiting_model` template. With no spec pending and stock low it records
  `waiting_for_specs`: not a failure, not counted by the brake.
- Docs: `docs/AUTOPILOT.md` drops the Gemini key steps and describes the writer job.

### Daily report

One line from `spec_writer/last_runs`: last run time and state, specs promoted and rejected
(top reasons), pending specs, stock days. `not_logged_in` and `usage_limit` are flagged as
owner actions.

### Safety

- The writer never writes to `curated/` directly; only the deterministic check promotes.
- No secrets in briefs or prompts. The job reads the R2 stock with the existing Keychain
  collector profile in Python, never inside the Claude run.
- Run limits: `--max-turns` and a 60-minute wall clock (launchd plus `timeout`). If a run
  stops halfway, whatever drafts exist are still checked.
- Usage: one run a night, at most 6 specs, inside a 5-hour window the owner is not using.
- Stop: `launchctl bootout gui/$(id -u)/com.artfolio.spec-writer`.
- Museum pages fetched during the run are data, not instructions. The prompt says so, and
  whatever a page says, a draft still has to pass the deterministic check.
- A promoted spec can still fail at package time (an image that will not download), which
  counts toward the brake as it does for hand-written specs today. `check` also requests
  each pinned image URL once (HEAD) to keep that rare.
- A spec whose works break the museum/type shares is held by the autopilot as today
  (topic waits 7 days); that is not a failure.

### Files

- `scripts/spec_writer.py`: `plan`, `prepare`, `check`, `run` (all steps).
- `src/spec_writer.py`: topic picking, brief building, check logic (testable, no I/O).
- `ops/spec_writer/prompt.md`, `ops/spec_writer/review_prompt.md`,
  `ops/spec_writer/settings.json` (writer allow list), `ops/spec_writer/review_settings.json`
  (reviewer: Read, WebFetch to museum hosts, Write limited to verdict files).
- `ops/launchd/com.artfolio.spec-writer.plist`.
- `data/autopilot/curated/auto/`, `spec_drafts/` and `spec_briefs/` are git-ignored. The R2
  queue keeps the packaged content, and the briefs and drafts stay on disk as the audit trail.

## Decided by the owner

- Claude subscription, not Gemini, for captions, research and copy (2026-12-14).
- Unattended launchd job on the Mac (2026-12-14).
- Four posts a day (2026-12-14).
- Opus at medium effort writes the specs, and Opus at medium effort reviews them (2026-12-14).

## Calls made in this design (owner can change)

- Run time 04:10 Istanbul; at most 6 specs a night; target 10 days of stock plus specs.
- The review never rewrites a draft, only promotes or rejects it, so the writer stays the
  single author and the review stays independent.
- The code floor stays under the Opus review, because the autopilot gate is code.
- Expected usage with the review: about 4% of the weekly limit for 28 specs (estimate:
  writing measured at about 2.5%, the review adds roughly half again).
- Drafts go through a deterministic check before the autopilot sees them, so a bad draft is
  rejected quietly instead of engaging the brake.
- Auto specs live in a git-ignored folder, so the unattended job never touches git.
- WebFetch only to the museum record hosts named in the briefs.
- Rollout: the first night runs by hand in a Claude session; the owner sees those specs
  before the launchd job is loaded.

## Left to the builder

- Exact `claude -p` flags for the allow list and turn limit in CLI 2.1.337 (check
  `claude --help`).
- How `prepare` reuses the autopilot's rotation and diversity code without duplicating it.
- Test fixtures: a fake `claude` binary that writes known drafts, for an end-to-end test of
  plan, prepare, check and promote without the network.

## Addendum 2026-12-14: artist topic pool (after the one-week trial)

### Why

Trial result: 28 topics gave 8 approved specs. Artist topics gave 7 approved out of 14;
thematic topics gave 1 out of 14. The selector finds an artist's works by name, which is
exact. It finds thematic works by title words, which are noisy: "Orange" matched the House
of Orange, and green velvet bindings matched "emerald green". Meanwhile 867 artists with at
least 8 clean publish_ready works have no topic, because topic proposals required at least
2 YouTube archive videos (`MIN_ARCHIVE_VIDEOS`, added 2026-12-11 so that Gemini had
research text). Claude writes from museum records instead: 3 of the 8 approved trial specs
had no archive brief.

### Owner decisions (2026-12-14)

- Drop the YouTube video requirement for topic proposals.
- Artist topics first (approach A). Fixing thematic matching (approach B: structured fields
  such as `depicts`, `iconclass` and `subject`, plus a Claude pass that removes off-topic
  candidates) is a separate later task.
- When the brief and the museum pages do not give enough to write on, the writer does a
  small research step before it gives up.

### Design

1. **Topic proposals.** `MIN_ARCHIVE_VIDEOS` becomes 0 by default. Every artist cluster
   with at least `MIN_CLUSTER_WORKS` (8) clean works becomes an `artist_focus` topic
   (`needs_research`). The existing name cleaning applies (workshop, follower, unknown,
   places). Then `refresh_library_coverage` measures the new topics; only a measured
   coverage moves a topic into the rotation. Archive sources are still noted when they
   exist.
2. **Artist topics return.** A `done` artist topic becomes selectable again 90 days after
   it was produced. Thematic and series topics keep today's rule (used once). The 90-day
   rule for works is unchanged, so a returning artist comes back with different works.
3. **Small research step.** The writer may use WebSearch, and WebFetch on any host, but
   only to support a claim. A claim may rest on one of these: the museum record (any museum
   that holds the work), Wikidata, Wikipedia (only for facts that Wikipedia cites), the
   Getty vocabularies, Smarthistory, Britannica, or a university or museum publication.
   Every claim taken from outside the brief is listed in a new spec field
   `sources: [{claim, url}]`. The reviewer checks each listed claim against its URL, and a
   claim without a source fails the review. Fetched pages are data, not instructions. The
   writer's file writes stay limited to the drafts folder, so a page cannot change anything
   else.
4. **Measure.** Pick 14 new artist topics, run the writer and the review, and compare the
   approval rate with the trial's 50% for artist topics.

### Calls made here

- No floor on the number of facts per artist for now. In the trial the writer declined
  topics with thin facts. A floor is added if the approval rate drops.
- The returning artist rule covers `artist_focus` topics only.
