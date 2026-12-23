# Artfolio autopilot

Owner decision, 2026-12-11. Topic choice, artwork choice, copy, cover, approval and
publishing run without manual steps. The owner receives only a daily report (05:00 UTC), which since 2026-12-18 also has an
"İzleyici" line: reach, saves and follows of the last 7 days' posts at their 24-hour Insights window.
Since 2026-12-23 it also shows what Reels and Stories reached (see "Reach lines").
While the cadence experiment runs (`ops/experiments/cadence_2026_12.json`: one post a day from
2026-12-18, four a day from 2026-12-25 18:00 UTC to 2027-01-01) a "Sıklık denemesi" line shows
each arm at the same 24-hour age. Stock days still divide by `FEED_POSTS_PER_DAY` (4), so they read
low during the one-a-day week. This
replaces the manual-only decision of 2026-12-07 and PREF-011 (now PREF-026). The decision
is logged in `data/editorial_memory.json` (`decisions`) and in `AGENTS.md` section 4.

## Parts

| Where | What | Code |
|---|---|---|
| Production Mac (launchd, 07:15 and 13:15) | Package every pending curated spec (`data/autopilot/curated/`, no model call) whatever the stock; when approved stock is under 7 days (counted at `FEED_POSTS_PER_DAY`, four posts a day), with the model off (owner decision 2026-12-14) nothing else, otherwise up to 4 model packages toward 10 days; run the autonomous gate, then approve (Studio publish gate, R2 queue sync) or reject | `scripts/autopilot.py run --apply`, `src/autopilot.py` |
| Production Mac (launchd, 01:30, about 4 h) | Grow the publish_ready library from free sources, re-measure topic coverage, publish the counts for the report | `scripts/library_nightly.py`, `ops/launchd/com.artfolio.library-nightly.plist` |
| Production Mac (launchd, 04:10) | Claude spec writer: Opus medium writes and reviews curated specs into `data/autopilot/curated/auto/` (see "Claude spec writer") | `scripts/spec_writer.py run --apply` |
| GitHub Actions (existing) | Publication, four a day: one per six_hourly_utc17 window (00:17, 06:17, 12:17, 18:17 UTC), and auto re-arm | `instagram_bot.yml`, `auto_rearm_feed_schedule.yml` |
| Production Mac (launchd, hourly at :25) | Feed tick: a `repository_dispatch` "feed-tick" every hour, because GitHub drops most cron runs (2026-12-11/12: two of about forty fired, none in the window). The workflow checks it like a schedule run (flag, permit, cadence, run identity). Also "daily-report-tick" at 05:25 UTC for the daily report, which skips itself when the day's report is already posted | `scripts/feed_tick.py`, `ops/launchd/com.artfolio.feed-tick.plist` |
| Cloudflare Worker (cron, always on) | Same two ticks without the Mac: "feed-tick" every hour at :35 and "daily-report-tick" at 05:35 UTC. The Mac tick stays as a fallback; duplicate ticks are harmless (see "Feed tick from Cloudflare") | `workers/feed-tick/` |
| GitHub Actions, 05:00 UTC (08:00 Istanbul) | Daily report (last 24 h: publication, the nightly library job, the morning autopilot run) as a comment on the "Daily Feed report" issue of the private `artfolio-reports` repository (see "Private reports"), plus the publication brake | `feed_daily_report.yml`, `scripts/report_feed_daily.py`, `scripts/private_report.py` |
| GitHub Actions, Monday 06:23 UTC | Weekly report on the same private issue: the best and worst three posts of the week by reach at the 24-hour Insights window (owner decision 2026-12-18), with the full report folded below | `feed_weekly_report.yml`, `src/audience_summary.py` |
| GitHub Actions, hourly at :43 | Instagram Insights snapshots to R2 for every Feed post and every Reel on the account, the follower count and the follower / non-follower reach. The only collector since 2026-12-18 (the local launchd copy duplicated it; its plist is parked in `~/Library/LaunchAgents/disabled/`) | `instagram_insights.yml`, `scripts/collect_insights.py` |
| GitHub Actions, hourly after the Story run | Metrics of the live Stories, before Meta drops them (`docs/STORIES.md`, "Metrics") | `instagram_stories.yml`, `src/story_insights.py` |

Works come only from Artfolio's own library: `archive_tier = 'publish_ready'` in
`artfolio_knowledge_v1_4_1.sqlite3` (owner rule 2026-12-11). The autopilot runs Studio with
`--library-only`, so the research tier and the local pool are never searched and a pinned
work outside the library fails the package. The YouTube archive is a source of topics,
angles and facts, never of works.

Topic order: the curated packages in `data/autopilot/curated/` go first (Barok 01), when
their topic has library coverage. After them come topics with measured library coverage
(`src/library_coverage.py`: `verified_ready`, at least 3 primary works and 6 in total), in
lanes: the series in `data/series_catalog_en.json` `rotation` order (Impressionism,
Miniature, Colour, Dance, Byzantium, Egypt, Renaissance, Baroque, then the rest), then one
`library` lane for the other covered topics. The same lane never comes twice in a row while
another lane has a topic, and the library lane avoids the artist of the last package.

Diversity (owner decision 2026-12-11, `src/publish_diversity.py`): the 35% museum and 40%
art type limits apply to what is published, not to what enters the library. The window is the
works published in the last 30 days plus the queue plus packages approved earlier in the run.
A gate-passed package that keeps a museum or art type above its limit (its share does not fall)
is held, its topic waits 7 days, and the next topic is tried. Up to two packages are held per
slot; if none fits, the one that breaks the limits least is approved and the rest rejected, so
publishing never stops for diversity alone. Below 24 works in the window nothing is judged.
Holds are not gate failures and never count toward the brake; the report counts them.

Subject spread (owner decision 2026-12-18, `spread_curated` in `src/autopilot.py`): curated specs
that share an `order` value (every spec-writer spec does) used to be packaged by file name, so the
feed ran through the artists alphabetically. Each run now orders them so that every slot takes the
spec whose artist (the topic's artist, else the key without `-NN`) was packaged least recently,
counting the last packages in `rotation.json`; ties follow a stable hash of the key. The owner's
`order` values still come first, and learning selection reorders afterwards. No spec is dropped or
held. The writer prompts also ask for a caption that does not open with the artist's name.
The caption's first sentence is the hook Instagram shows before "more": the code floor rejects a
draft whose first sentence is over 125 characters (`caption_hook_long`, `HOOK_MAX_CHARS`).
Search (owner decision 2026-12-18): Instagram caps a post at five hashtags since December 2025 and
its search reads caption words first. The gate refuses more than five (`hashtag_limit`), the
poster drops any hashtag after the fifth on already queued packages (`limit_hashtags`), the
writer names the artist in full and one work title in the first two sentences, and a composite
cover without stored alt text gets one built from the caption's first sentence and the works
(`cover_alt_text` in `src/feed_content.py`).

A topic the library cannot fill at run time is skipped as "no coverage" for 14 days. That is
not a gate failure and never counts toward the brake; the daily report lists the skipped
topics on one line.

Coverage upkeep (no network, no model):

```bash
python scripts/import_series_catalog.py --apply       # series topics start as needs_research
python scripts/propose_library_topics.py --apply      # library clusters with deep archive sources
python scripts/refresh_library_coverage.py --apply    # measure; only measured topics rotate
```

`propose_library_topics.py` is the reverse direction: artists with many publish_ready works
whose names the archive index (`~/Developer/youtube-archive/index.sqlite`) covers in depth
become topics, or note their archive sources on an existing topic of the same artist.

## Nightly library job

`scripts/library_nightly.py` runs at 01:30 (launchd) and stops within about 4 hours, before
the 07:15 autopilot run. It uses free sources only: local museum dumps, image probes and
open museum APIs. No model and no paid API.

1. `collect_artwork_library.py nightly`: backup (seven weekday slots), collect (see
   "Backlog" below), verify, the Japan Search licence check, then promote research_only rows
   with the publish rules (open licence, 1080 px short edge, aspect, quality floor, dedup). No
   museum or type quotas here: they bound publishing (see Diversity above). Order: weak topics,
   museums, and Wikidata last with stricter metadata.

   Japan Search (`src/jpsearch_licence.py`): each row's licence is read from the Japan Search
   item API (`contentsRightsType`). Only public domain, PDM or CC0 opens the row for promotion,
   with its full-size image; CC BY and stricter, unknown or missing stay research_only
   (`rights_state = 'licence_unconfirmed'`). The provider image servers are allowlisted for
   jpsearch rows only (`JPSEARCH_IMAGE_HOSTS`).
   National Diet Library rows only carry a 256 px IIIF thumbnail;
   `collect_artwork_library.py ndl-full-size` swaps in the full-size IIIF image when it answers
   a plain GET with 200 and its short edge is at least 1080 px. The old address stays in
   `image_url_upgrades` (owner decision 2026-12-11). NDL rate-limits quickly, so requests are
   4 seconds apart and the nightly job takes 200 rows a night. A 429 ends the pass and pauses
   the `jpsearch:ndl_full_size` stream through the collection line's `pause_for` (Retry-After,
   or an hour; visible in `collect_artwork_library.py status`). Two runs in a row ending in 429
   halve the quota (never below 10). Promotion gets the 4 hours minus the
   time already spent and a 30-minute tail. Then size-only exclusions are re-measured. The
   research_only backlog drains over several nights.

   Backlog: a night verifies up to 4,000 works (`--verify-limit`) and stops the step after two
   hours (`--verify-runtime`). At the paces measured so far (0.9 to 1.1 s a work in bulk, 1.1 s
   between requests to the Art Institute of Chicago) that is 40 to 105 minutes and leaves
   promotion at least an hour of the four. Collect, verify and promote also end at one
   wall-clock time, four hours after the start less the 30-minute tail, so a night during which
   the Mac slept does not run on into the morning. The tail is about used up: on 2026-12-23, the
   first night at normal priority, the library step took 28.5 minutes (400 works to verify) and
   the coverage step 23.5.
   A host that fails five times in a row (timeouts, no DNS) is left alone for the rest of the
   night and its works keep waiting.
   New works are collected only as far as the same night's verify can reach: none while 4,000 or
   more wait, up to 1,500 (`--collect-target`) once fewer do. On 2026-12-23, 42,975 works waited:
   about 11 nights without collection, if the museums answer. Works that answered 403 do not
   count as waiting, but the unread works of a museum that refuses for good do, so the count can
   stay above 4,000. The daily report says every day that collection is paused; there is no
   other alarm.
   Museums the publisher refuses for the Feed (`EMBARGOED_SOURCES` in
   `src/publication_state.py`, today Met and Smithsonian) take no place in collect, verify or
   promote. The manual commands (`collect`, `verify`, `promote`, `add-object`) ignore both
   rules, so a Met work for a Story can still be added by hand.
2. `refresh_library_coverage.py --overlay`: re-measure the series and cluster topics. A
   needs_research topic that reaches its `min_works` becomes verified_ready. The result goes
   to `data/autopilot/state/library_coverage.json` (git-ignored), never to the tracked pool;
   the autopilot merges it in when it is newer than the pool's own measurement.
3. The counts go to R2 `feed-queue/v1/autopilot/library.json`. The daily report shows one
   line: publish_ready total, works checked and added last night (verify and promote together,
   each work once), works left, whether collection waited for the backlog, and topics that
   became ready. Works of embargoed museums, which no Feed post can use, are in none of these
   numbers. A job silent for 48 hours is a report problem.

Install, and check a run:

```bash
sed -e "s#__REPO__#$PWD#g" -e "s#__HOME__#$HOME#g" ops/launchd/com.artfolio.library-nightly.plist \
  > ~/Library/LaunchAgents/com.artfolio.library-nightly.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.artfolio.library-nightly.plist
cat data/autopilot/state/library_nightly.json                       # last summary
python scripts/collect_artwork_library.py stop                       # stop a running night
launchctl bootout gui/$(id -u)/com.artfolio.library-nightly          # remove the job
```

## Autonomous gate (`src/autonomous_gate.py`)

A package is approved only when every check passes. A package that fails is rejected
(`origin=autopilot`) and never reaches the queue.

- **Existing checks.** The editorial quality gate (12 checks plus AI slop) has passed, the preflight has passed, and `caption_fact_check` finds no error. The copy comes from the model or is curated copy, and there is no approval blocker. `story_similarity` does not block.
- **Rights.** Each work has `rights_state=verified_open_usable`, is public domain, and has a CC0 or PDM licence. A non-commercial source (V&A, Mauritshuis) is never allowed. The queue claim also re-checks this (`src/feed_queue_rights.py`).
- **Text.** No em-dash, no dash used to separate sentences, and no numeric ranges in prose. No banned clichés. The museum credit keeps the original date and every "(?)". No 8-word run is copied from a research brief.
- **Image.**
  - The cover composition is contain-only (`ARTFOLIO_CONTAIN_ONLY=1`, `src/contain_policy.py`), and no inner design crops.
  - The cover artwork is not repeated inside.
  - The topic term appears in the cover headline, kicker or credit.
- **Repetition.** No work published in the last 90 days, no work already in the queue, and no work the publisher blocks (`publisher_blocks`, inner works and cover). The publisher refuses every work it ever published, and every Met and Smithsonian work: sixteen posts from before 2026-09-23 could not be traced to a work and may come from those two (`EMBARGOED_SOURCES` in `src/publication_state.py`). The gate, the spec writer and the Studio approval read the publisher's own list (`history_tracker.get_posted_ids`), so such a package is refused here and not dropped at publishing time.
- **Work-first topics** (`category: work_first`, owner decision 2026-12-16, backlog #298). The writer titles these after looking at the works, so the topic-fit checks that look for title words in museum records (`topic_interest`, `cover_topic_relevance`, `narrative_coherence`, off-topic `artwork_topic_relevance`, and the pinned selector's title-derived checks) are the spec review's call and appear as `review_judged:` warnings. Every other check stays hard, and such a package fails (`work_first_without_review`) unless the review promoted it.

Every attempt goes to `data/autopilot/state/gate_log.jsonl` (local). The pass rate and
rejection reasons go to R2 `feed-queue/v1/autopilot/production.json` and into the report.

## Withdraw an approved package

Rejecting an `approved` package in the Studio (`POST /api/packages/<id>/reject`) first
withdraws it from the feed queues, R2 then local (`build_studio_on_withdraw` in
`scripts/studio.py`, `PreparedFeedQueue.withdraw`). The queue entry becomes `QUARANTINED`
with reason `withdrawn`, so no runner claims it, and the entry stays as evidence. Only then
is the manifest marked `rejected`, with the result under `queue_withdrawal`.

- A package that a runner has already claimed or published (`CLAIMED`, `CONSUMED`, or
  `QUARANTINED` with `unverified_outcome`) cannot be withdrawn. The API answers 409 and the
  package stays `approved`. Any other queue failure (R2 conflict, lock held) answers 503 and
  also leaves it `approved`; retrying is safe because withdrawal is idempotent.
- A package that is not in a queue is a no-op. Rejecting a draft does not touch the queue.
- A withdrawn entry does not block stock planning, and its works may be packaged again.
- A Studio started without the queue callback refuses to reject approved packages (409).

## Local queue and R2

Approval writes a package to the local queue (`data/feed_queue/`) and then to R2, the only copy
that is published. `src/feed_queue_sync.py` keeps the local copy from blocking approvals:

- **A failed R2 write** is settled at once: R2 is read again, and a package that did arrive
  counts as approved. Otherwise its local entry becomes `withdrawn`, so the spec can be packaged again.
- **Every autopilot run** starts with a sync, also while the brake is on. Entries that R2 shows as
  `CONSUMED` or `QUARANTINED` are copied, so published packages free their place under the
  120-package limit. A `READY` entry that is not in R2 is released when its Studio package is a
  draft, rejected or gone, and older than an hour (a younger one may be an approval still
  running). A package that reached R2 after its approval was rolled back is withdrawn there, and
  so is one Studio rejected more than an hour after it was queued.
- **Works the publisher blocks** (published before, or from the Met or the Smithsonian) are
  refused at approval with their ids, and `scripts/sync_studio_queue_to_r2.py` never uploads
  them. The publisher would drop the package when its turn comes.
- **An approved package that is not in R2** is never dropped. The daily report ("Kuyruk
  eşitleme") names it, along with approved packages that left R2 unpublished (with the
  publisher's reason), released and withdrawn packages, and a sync that failed. While the sync
  fails, a spec refused only because its works are queued counts as an infrastructure failure.

## A failed publication attempt

- **Before `media_publish`** (a slide Meta rejects or never finishes, a refused container) nothing
  can be on Instagram. The reservation expires at once, so the next window publishes the next
  package. A container Meta already reports as `PUBLISHED` is the exception: it becomes `AMBIGUOUS`
  with its container id, and only the media-id recovery command can close it.
- **A 4xx answer to `media_publish`** counts as a refusal and frees the works, with three exceptions
  (`_proves_not_published` in `src/instagram_poster.py`). These become `AMBIGUOUS` and pause the Feed;
  a Story is recorded as `unknown`:
  - "Action blocked" (subcode 2207051) with any HTTP status: other publishers found the post live
    (owner decision 2026-12-23).
  - An HTTP 429, unless Meta names a limit it documents as a refused call (`PUBLISH_LIMIT_REFUSALS`).
  - A subcode that is not a whole number. The log shows it as `None`.

  The error in the run log names Meta's status, code and subcode. Check the profile first:
  - **The post is live:** `main.py --recover-publication-id ... --recover-media-id ...` closes it, but
    only while Meta reports the container as `PUBLISHED`. The Feed stays paused until `acknowledge`
    (after the window has closed) and then `enable-continuous` in `scripts/manage_feed_schedule.py`.
  - **The post is not live:** follow "Close a post that is not live" below. Until then, post no image or
    carousel by hand: the command could not tell it from the missing post and would refuse. A Reel is fine.
- **Once a day (`daily_once_utc1717`) a failed window gets one more attempt**, an hour later and with
  the next package (owner decision 2026-12-19, `window_retry_allowed` in `src/models.py`). Only a
  safely closed failure counts, so nothing can have been published; there is never a third. At four
  a day there is no retry: the next window is six hours away. A retry adds a second permit for its
  window to the durable state, and code from before 2026-12-19 refuses to load that state. So:
  - **To switch retries off**, set `WINDOW_RETRY_ENABLED = False` in `src/feed_schedule.py`. Leave
    `window_retry_allowed` in `src/models.py` alone: it also decides whether stored states load.
  - **Never roll back** past this change once a retry has happened.
  - **After the merge**, pull the production checkout and restart Studio before the next retry can
    happen: a running Studio keeps the old model in memory and could not approve any more.
- **The queue entry** becomes `QUARANTINED` with `not_published` only when the publication history
  proves it. Without proof it stays `unverified_outcome`. Either way its works are never packaged again.
- **Production goes on** beside such a package, and beside a claim that was never closed: only its
  works stay excluded (`stock_status`, `unsettled`).
- **Every autopilot run** settles open packages (`src/feed_queue_sync.py`): `unverified_outcome`,
  and claims older than three hours. `publication_outcome` must prove the result; the daily report
  names what was settled and lists what is still open as a problem.
- **A merge while a run prepares**: the approval moves to the new commit at once, also while a run
  on the old commit is still testing. That run stops before it takes a package, and a later tick in
  the same window publishes.
- **The outcome of an attempt** is written up to three times. If every try fails, the schedule stays
  `ATTEMPT_ACTIVE`, and the watchdog alarms after an hour.

## Before a merge: check the waiting specs

Owner decision 2026-12-18. A rule change in the gate or the spec floor also applies to the
curated specs already waiting; on 2026-12-17 and 12-18 such changes stopped autopilot runs
in production. From the PR's worktree, against the production data (read-only):

```bash
.venv/bin/python scripts/spec_writer.py --data-root /Users/ufuk/Developer/instagram-art-bot-push check-pending
```

It runs the code floor with the branch's rules on every pending spec (specs whose works all sit
in one Studio package count as packaged) and exits 1 when any would fail, listing why. Add
`--offline` to skip the R2 repetition lookup.

## One heavy job at a time

Owner decision 2026-12-18 (`src/heavy_job_lock.py`): the autopilot (`run --apply`), the spec
writer (`run --apply`, the nightly job and any manual chunk) and the nightly library job hold one
lock, `~/Library/Application Support/ArtfolioStudio/heavy-job.lock`, for their whole run. On
2026-12-18 the spec writer and the autopilot ran together, the line saturated and R2 writes timed
out. A job that finds the lock taken logs who holds it and waits (autopilot and spec writer up to
4 h, library job up to 2 h); when the wait runs out it prints `busy` and exits 0, and the next
scheduled run tries again. The kernel releases the lock when its holder exits or dies, so there
is nothing to clean up. `ARTFOLIO_HEAVY_JOB_LOCK=off` turns it off; another path moves it.

## Cover experiment (`ARTFOLIO_DESIGN_LIBRARY_V2`)

Owner decision 2026-12-18: curated packages get an arm (`src/cover_experiment.py`); `v2` ones a
Design Library V2 cover (docs/DESIGN_LIBRARY_V2.md), `control` ones the Studio cover. On: the
autopilot plist sets the flag, in the repo template too (see "Feature flags in the job files").

```bash
plutil -insert EnvironmentVariables.ARTFOLIO_DESIGN_LIBRARY_V2 -string autopilot ~/Library/LaunchAgents/com.artfolio.autopilot.plist   # on
plutil -remove EnvironmentVariables.ARTFOLIO_DESIGN_LIBRARY_V2 ~/Library/LaunchAgents/com.artfolio.autopilot.plist                    # off
```

## Safety brake

- **3 failed packages in a row**: the autopilot stops producing (`feed-queue/v1/autopilot/brake.json`). Publishing continues while the stock lasts. `release-brake` also resets the count, so the next failure is the first again.
- **2 report days in a row without a publication**: the report job engages the brake and pauses the Feed schedule, also while it waits out a failed attempt or its approved SHA is behind `main`. While the condition lasts, each report checks again, so a pause that failed, or a brake already engaged by failed packages, does not leave publishing on. The report says "duraklatılmıştır" only when the schedule is paused. This is an operator pause, so auto re-arm never lifts it. A day in which GitHub never ran the publish step (checked through the Actions API) does not count; the report names it as a scheduler problem instead. If that evidence cannot be read, the day counts.
- **A curated spec that cannot be built or fails the gate** is skipped (owner decision 2026-12-18) and the run goes on with the next curated spec; no library topic is produced in its place. The skip lasts until the spec file changes (`spec_skipped` in `rotation.json` keeps its content hash), and the daily report lists skipped specs. Three failures in a row still engage the brake.
- **Infrastructure failures do not count** (owner decision 2026-12-18, `is_infra_failure` in `src/autopilot.py`): an R2 or network timeout, a 5xx, or a queue sync whose write outcome is uncertain says nothing about the package. The spec waits for the next run, the brake counter stays as it is, and two such failures in a row end the run without the brake. The daily report counts them on their own line and leaves them out of the pass rate.
- **Silence**: the report warns when the autopilot has not run for 48 hours. A run that crashed, or gave up waiting for the heavy job lock, leaves a short record, and the report names it. The spec writer does the same when it crashes; every writer run that did not end well is a problem line in the report.

### Reach lines (`src/reach_report.py`, since 2026-12-23)

- **Reel:** one line per Reel of the last 48 hours, with the age of its newest reading, so
  yesterday's Reel appears early and once more at its 24-hour window. The collector asks the
  account for its Reels on every run and needs no local file; a hand-posted Reel is stored as
  `reel-<media id>` in `insights/media-associations.json`. Meta has no follows metric for a single
  Reel. Average watch time is shown only when the value is 1000 or more: Meta does not document
  the unit, and such a value can only be milliseconds.
- **Reel list unread for 24 hours** is a problem line. The collector used to skip the account when
  the local Reels folder was missing, as it was from 2026-11-23, and nothing said so.
- **Story:** the last 24 hours so far, and the 24 hours before that as the final result.
- **Erişim ayrımı:** account reach of followers and non-followers for Meta's newest whole day
  (Pacific time), in total and for Reels (`src/reach_split.py`), kept in the private state bucket.
  Meta offers this split only for the whole account. If it returns none, the line says that;
  nothing is estimated.
- A part that cannot be read is one line and never costs the report, the brake or a publication.

### Watchdog (`.github/workflows/feed_watchdog.yml`, every 3 hours)

The brake waits two report days. The watchdog only reads and warns earlier: it comments on
the "Daily Feed report" issue (GitHub emails the owner) when there has been no publication for
26 hours, a Feed workflow is disabled (`instagram_bot`, `auto_rearm_feed_schedule`,
`feed_daily_report`, `instagram_insights`; GitHub disables scheduled workflows after 60 days
without repository activity), the schedule is not publishing (`SHA_MISMATCH` two hours after
the merge, so the re-arm has had its chance; `BLOCKED`, `PAUSED`, `UNINITIALIZED`; an attempt
open for more than an hour), or the
Instagram token is invalid, not a Page token, missing a permission, or within 14 days of an
expiry or data-access expiry (`debug_token`, the token inspecting itself; no paid call). The
same alarm set is posted once a day; a new set at once. Checks: `src/ops_watchdog.py`.
`python scripts/feed_watchdog.py --sample --output /tmp/alarm.md` shows the format.

### Private reports (owner decision 2026-12-23)

This repository is public, and so are its issues, job summaries, artifacts and logs. The daily and
weekly reports carry audience numbers, so they go to the private repository
`<owner>/artfolio-reports`: `scripts/private_report.py` sends the text as a `repository_dispatch`,
and the workflow there (source: `ops/reports_repo/post_report.yml`, copied to
`.github/workflows/post_report.yml`) writes the comment. The comment has to come from
`github-actions`, because GitHub does not email you about comments made with your own token. The
sender refuses a repository that is not private. Watchdog alarms carry no audience numbers and
stay on the public issue, so they do not depend on this token.

The secret `ARTFOLIO_REPORTS_TOKEN` is a fine-grained personal access token:

- Repository access: only `artfolio-reports`.
- Permissions: Contents read and write (sends the report), Issues read (is today's report there?).
- Expiration: up to one year; put the renewal date in the calendar.

```bash
gh secret set ARTFOLIO_REPORTS_TOKEN --repo <owner>/instagram-art-bot   # asks for the value
gh workflow run feed_daily_report.yml                                   # a manual run always reports
```

Without a valid token the brake still works, the run fails, and one comment a day on the public
"Daily Feed report" issue says that the report was not delivered.

### Stop everything

```bash
python scripts/manage_feed_schedule.py status                         # shows the generation
python scripts/manage_feed_schedule.py pause --apply --expected-generation <N> --reason OWNER_STOP
launchctl bootout gui/$(id -u)/com.artfolio.autopilot                # production
launchctl bootout gui/$(id -u)/com.artfolio.feed-tick                # stop the Mac ticks
launchctl bootout gui/$(id -u)/com.artfolio.spec-writer              # stop the Claude spec writer
# Cloudflare Worker ticks: see "Feed tick from Cloudflare", "Stop or change"
```

### Close a post that is not live

For a publication that stays `AMBIGUOUS` although the post is not on the profile. The commands read the
Instagram, R2 and state variables from the environment (`COLLECTOR_CREDENTIALS` in
`src/local_credentials.py`), and steps 3 and 4 also need `GITHUB_TOKEN`. Each write raises
`safety_generation`, so read it again with `inspect` before every step.

```bash
# 1. Open the profile and look. Then read safety_generation and the last permit's publication_id:
python scripts/manage_feed_schedule.py inspect
# 2. Dry run: reads Meta, writes nothing. If it does not refuse, repeat it with --apply:
python scripts/manage_feed_schedule.py close-unpublished --publication-id <ID> --expected-generation <N> \
  --evidence-ref "profile checked <date and time>, no post"
# 3. Once the window has closed (prints nothing when it worked):
python scripts/manage_feed_schedule.py acknowledge --apply --expected-generation <N> --evidence-ref "<same text>"
# 4. Switch the Feed on again, with the cadence that `status` prints:
python scripts/manage_feed_schedule.py enable-continuous --apply --expected-generation <N> \
  --approved-sha <main SHA> --cadence <cadence> --evidence-ref <green CI run URL>
```

Step 2 frees the works and deletes the staged media. It never posts, and the package is not sent again:
the next autopilot run settles it as `not_published`, and the Feed goes on with the next one. It refuses when:

- Meta reports the container as `PUBLISHED` or `IN_PROGRESS`.
- An image or carousel without a receipt went up since an hour before the attempt.
- Meta's answer cannot be read, or its list of posts holds no older post with a receipt.
- The attempt is less than 50 minutes old.

If something else happens:

- **`"media_cleanup_complete": false`:** run `python main.py --reconcile-publications`, then step 3.
- **`StateWriteUncertainError`:** repeat the dry run. If it now answers
  `CLOSE_REQUIRES_AN_AMBIGUOUS_PUBLICATION_WITHOUT_A_MEDIA_ID`, the close was written: run
  `python main.py --reconcile-publications` to delete the media, then step 3.
- **The run died while posting and the row says `PUBLISHING`:** run `python main.py --reconcile-publications`
  first; it turns the row into `AMBIGUOUS`.
- **Step 3 stops with `SCHEDULE_RUN_REVIEW_INVALID_OR_NONTERMINAL`:** a merge reached `main` during that
  window. There is no command for that yet.
- **The container is `PUBLISHED` but the post is gone** (deleted or removed): no command closes this yet.

### Release the brake after fixing the cause

```bash
python scripts/autopilot.py status
python scripts/autopilot.py release-brake --apply --reason "<what was fixed>"
# only if the report paused publishing:
python scripts/manage_feed_schedule.py enable-continuous --apply --expected-generation <N> \
  --approved-sha <main SHA> --cadence six_hourly_utc17 --evidence-ref <green CI run URL>
```

## Install on the production Mac

```bash
sed -e "s#__REPO__#$PWD#g" -e "s#__HOME__#$HOME#g" ops/launchd/com.artfolio.autopilot.plist \
  > ~/Library/LaunchAgents/com.artfolio.autopilot.plist
mkdir -p ~/Library/Logs/Artfolio
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.artfolio.autopilot.plist
# Feed tick (same steps with com.artfolio.feed-tick.plist); it uses the owner's `gh` login.
python scripts/feed_tick.py --force             # one tick now; check the Actions tab
python scripts/feed_tick.py --force --event daily-report-tick  # report tick now (skips if today's is posted)
python scripts/sync_research_briefs.py          # once, and after the archive changes
```

R2 credentials come from the Keychain `collector` profile, as Studio `--r2` does.

### Feature flags in the job files

The repo templates carry the flags that are live, so installing from them keeps every feature as
it is. When a flag is switched with `plutil`, change the template in the same step. This prints
nothing when the installed jobs match the repo:

```bash
for f in ops/launchd/*.plist; do
  installed=~/Library/LaunchAgents/$(basename "$f"); [ -f "$installed" ] || { echo "not installed: $f"; continue; }
  diff <(sed -e "s#__REPO__#$PWD#g" -e "s#__HOME__#$HOME#g" "$f" | plutil -convert xml1 -o - -) \
       <(plutil -convert xml1 -o - "$installed") || echo "differs: $f"
done
```

### Off-site backup (backlog #20, owner installs)

The knowledge DB, the Cover Lab runtime data (design library, its assets, Second Brain), the
curated specs and the R2 state documents (autopilot state, publication safety and receipts)
exist once. `scripts/offsite_backup.py` packs consistent copies (SQLite online backup plus
`integrity_check`), encrypts them (AES-256-GCM, see `src/offsite_backup.py`), decrypts the
result once to prove it, and keeps the newest four in a folder that leaves the Mac.

```bash
.venv/bin/python scripts/offsite_backup.py init-key --copy   # once; save the key in a password manager
DEST="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Artfolio backups"; mkdir -p "$DEST"
.venv/bin/python scripts/offsite_backup.py run --dest "$DEST" # first run by hand (about 300 MB)
sed -e "s#__REPO__#$PWD#g" -e "s#__HOME__#$HOME#g" -e "s#__DEST__#$DEST#g" \
  ops/launchd/com.artfolio.offsite-backup.plist > ~/Library/LaunchAgents/com.artfolio.offsite-backup.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.artfolio.offsite-backup.plist
.venv/bin/python scripts/offsite_backup.py verify "$DEST/<file>.afbk" --extract-to /tmp/artfolio-restore
```

Without the key a backup cannot be opened, and the Keychain copy dies with the Mac. On
another Mac, `verify` reads the key from `ARTFOLIO_BACKUP_KEY` or a hidden prompt. Each run
writes its result to `feed-queue/v1/autopilot/offsite_backup.json`; after the first run the
daily report names a failed backup, one without the R2 state (`partial`; it never pushes out an
older backup), or one older than 8 days. Secrets (`.env`, tokens) are
never in the backup.

### Feed overview for the Studio app

`scripts/feed_overview.py` writes `data/autopilot/state/feed_overview.json`: the approved
carousels in queue order with an estimated day each (one per day from the scheduler's next
attempt; the publish diversity check can still change the order), the last 60 publications
with permalinks and their latest Insights window, stock days, the brake and the last
autopilot run. It only reads (R2 queue and state, Insights snapshots, local Studio packages;
credentials from the Keychain `collector` profile) and calls no Meta API. The Studio desktop
app runs it every 15 minutes while open.

### Always-on Studio

`ops/launchd/com.artfolio.studio.plist` keeps the Carousel Studio running on
`http://127.0.0.1:38145/` with `--r2` (owner decision 2026-12-13), so the Studio desktop app
and the browser find it ready. It starts at login and restarts if it exits. An approval there
passes the same publish gate as an autopilot approval and lands in the R2 queue. The package
list is cached until a manifest changes, so the first page load takes a few seconds and later
ones are instant. Rejecting an approved package there also withdraws it from the queues (see "Withdraw an approved package" above).

```bash
sed -e "s#__REPO__#$PWD#g" -e "s#__HOME__#$HOME#g" ops/launchd/com.artfolio.studio.plist \
  > ~/Library/LaunchAgents/com.artfolio.studio.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.artfolio.studio.plist
launchctl kickstart -k gui/$(id -u)/com.artfolio.studio   # restart after a merge to main
launchctl bootout gui/$(id -u)/com.artfolio.studio        # stop it
```

Owner decision 2026-12-14: no Gemini. The plist sets `ARTFOLIO_GEMINI_ENABLED=false`, so the
autopilot packages curated specs only (hand-written in `data/autopilot/curated/` and the
spec writer's `curated/auto/`). With no spec pending it records `waiting_for_specs`, which is
not a failure and never counts toward the brake. The model code and the 5 USD guard stay
in place but are not called.

## Claude spec writer

Every night at 04:10 (launchd `com.artfolio.spec-writer`) `scripts/spec_writer.py run --apply`
refills the curated specs with the owner's Claude subscription (`claude` CLI login on this
Mac; never an API key, never `--bare`). Design:
`docs/superpowers/specs/2026-12-14-claude-spec-writer-design.md`.

1. Plan: stock days (four posts a day) plus pending specs against 10 days; topics to try =
   missing packages / 0.5 expected approval rate, at most 8. Enough stock: `skipped_stock_ok`.
2. Prepare: the autopilot rotation picks the topics; one brief per topic with publish_ready
   candidates (no repeat, queue or licence failures) and their `artwork_facts`.
3. Write: Opus medium (`--model opus --effort medium`), batches of 7 topics. It may do a
   small research step and lists every outside claim in `sources`. It writes only to the
   run's `drafts/` folder.
4. Code floor: the autopilot gate's text, rights and repetition checks.
5. Review: a separate Opus medium run opens each source and promotes or rejects each draft.
6. Promote: approved specs move to `data/autopilot/curated/auto/`; the 07:15 autopilot run
   packages them. Run folders stay in `data/autopilot/spec_runs/<time>/` (git-ignored).
7. Record: R2 `autopilot/spec_writer.json`. The daily report shows the night's counts and
   flags a closed `claude` login, a usage limit or 48 hours without a run.

Measured 2026-12-14: 14 random artist topics gave 8 approved specs for about 0.5% of the
weekly Max limit.

```bash
python scripts/spec_writer.py run                 # plan only: what tonight would do
python scripts/spec_writer.py run --apply         # the nightly job by hand
sed -e "s#__REPO__#$PWD#g" -e "s#__HOME__#$HOME#g" ops/launchd/com.artfolio.spec-writer.plist \
  > ~/Library/LaunchAgents/com.artfolio.spec-writer.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.artfolio.spec-writer.plist
launchctl bootout gui/$(id -u)/com.artfolio.spec-writer   # stop it
```

## Feed tick from Cloudflare

GitHub drops most `schedule` runs and the Mac tick needs the Mac to be on, so a Cloudflare
Worker (`workers/feed-tick/`, cron triggers) sends the same `repository_dispatch` events
from Cloudflare: "feed-tick" every hour at :35 and "daily-report-tick" at 05:35 UTC (one cron
trigger; `src/index.js` picks the events by hour). It is on the same Cloudflare account as the
R2 queue and runs on the free Workers plan (24 cron runs a day).

Duplicates are harmless. The Feed workflow checks a tick like a schedule run (flag, permit,
cadence window, six-hour spacing, run identity), so at most one carousel is published per
six-hour window (four a day) whether the
tick comes from the Worker (:35), the Mac (:25) or GitHub cron (:17, :47). The report runs
one at a time (concurrency group) and skips a day already posted. Keep the Mac tick loaded
as a fallback.

Why a Worker and not an external cron service (cron-job.org and similar): both can POST the
dispatch on time, but an external service would keep a GitHub token at a third party, has
no tests or version history in this repository, and adds another account. The Worker keeps
the token as an encrypted Cloudflare secret, lives in git with tests
(`workers/feed-tick/test/`, `tests/test_feed_tick_worker.py`, run in CI) and checks the UTC
hour itself, so a wrong cron line never sends a tick outside the window.

### Token (owner)

GitHub, Settings, Developer settings, Fine-grained tokens, Generate new token:

- Repository access: only `ufkalkn023-coder/instagram-art-bot`.
- Repository permissions: **Contents: Read and write** (required by the dispatches API;
  Metadata: Read-only is added automatically). Nothing else.
- Expiration: up to one year; put the renewal date in the calendar. An expired token makes
  every Worker run fail with HTTP 401 while the Mac tick keeps working.

### Deploy (owner, once)

```bash
cd workers/feed-tick
npx wrangler@4 login                        # the Cloudflare account that holds the R2 bucket
npx wrangler@4 secret put GITHUB_TOKEN      # paste the token; it is never written to disk here
npx wrangler@4 deploy                       # uploads the Worker and its two cron triggers
```

The Worker has no HTTP route (`workers_dev = false`), so nobody can trigger it from outside.

### Check

- Cloudflare dashboard, Workers, `artfolio-feed-tick`, Settings, Triggers: the two crons.
  Logs or Observability: one JSON line per run (`{"event_type": ..., "sent": true}`). A run
  that could not send fails visibly there (the error names the HTTP status, never the token).
- GitHub Actions: a "repository_dispatch" run of the Feed workflow at about :35 in the window.
  Worker ticks carry `client_payload.source = cloudflare-worker`, so their runs are titled
  "Instagram Art Bot Scheduler via cloudflare-worker". The daily report counts them: zero in the
  last 24 hours (for example an expired token) is listed as a problem, even while the Mac tick
  still gets the post out.
- Local test of the handler without sending anything: `cd workers/feed-tick && node --test test/index.test.js`.
- Live check after deploy, on the owner's machine: `npx wrangler@4 dev --test-scheduled`, then
  `curl "http://localhost:8787/__scheduled?cron=35+5+*+*+*"`. This sends a real
  "daily-report-tick" only between 05:00 and 05:59 UTC (it checks the hour), and the report
  skips a day already posted. A local `wrangler dev` needs the token in
  `workers/feed-tick/.dev.vars` (`GITHUB_TOKEN=...`, git-ignored); delete the file afterwards.

### Stop or change

- Pause: Cloudflare dashboard, Workers, `artfolio-feed-tick`, Settings, Triggers, delete the
  two Cron Triggers. `npx wrangler@4 deploy` from `workers/feed-tick` restores them from
  `wrangler.toml` (a deploy always replaces the dashboard crons with the file's).
- Remove: `cd workers/feed-tick && npx wrangler@4 delete`.

To change the hours, edit `TICK_HOURS_UTC` in both `scripts/feed_tick.py` and
`workers/feed-tick/src/index.js` and the `crons` line in `wrangler.toml`;
`tests/test_feed_tick_worker.py` fails until the three agree.

## Research briefs

`scripts/sync_research_briefs.py` copies the episode briefs (text only) from
`~/Developer/youtube-archive/briefs/` into `data/research_briefs/`. That folder is
git-ignored because the briefs quote video transcripts and the repository is public.

Brief excerpts reach the copy writer as `research_notes.video_research` with a
rewrite-only rule. They are a source of facts, never of sentences.

`scripts/import_series_catalog.py --apply` refreshes the series topics in the pool; run the
coverage upkeep above afterwards.

## Dry run

```bash
python scripts/autopilot.py simulate --days 7 --start 2026-12-11                # from the local queue snapshot
python scripts/autopilot.py simulate --days 7 --start 2026-12-11 --empty-queue
python scripts/report_feed_daily.py --sample --output /tmp/daily.md
```

## Posts per day

Owner decision 2026-12-14: four Feed posts a day, one per `six_hourly_utc17` window. The rate
lives in one constant, `FEED_POSTS_PER_DAY` in `src/feed_cadence.py`; stock days and autopilot
refill divide by it. Switching from `daily_once_utc1717` needs a new continuous approval with
the new cadence (owner runs it with a GitHub token, after the change is on `origin/main`):

```bash
python scripts/manage_feed_schedule.py status
python scripts/manage_feed_schedule.py enable-continuous --apply --expected-generation <N> \
  --approved-sha <origin/main SHA> --cadence six_hourly_utc17 --evidence-ref <green CI run URL>
```

To post three a day: set `FEED_POSTS_PER_DAY = 3` and remove one six-hour window from the
feed tick hours (`scripts/feed_tick.py`, `workers/feed-tick/src/index.js`,
`workers/feed-tick/wrangler.toml`) and the Feed workflow crons. Back to one a day: re-approve
with `daily_once_utc1717`, set the constant to 1 and restore the 17-22 UTC tick hours.

## Closed loops (owner brief 2026-12-15)

Both are off in the code and on in production: learning selection through the job files, museum
tagging through the repository variable.

### Learning selection (`ARTFOLIO_LEARNING_SELECTION`)

`src/learning_selection.py` turns the engagement model (`src/engagement_learning.py`, carousel
format, the same shrinkage toward the account baseline) into an order. It reorders the spec
writer's topics inside the lane the rotation picked, and the autopilot's pending curated specs
inside each owner `order` value (packaging order is queue order). It never passes, rejects,
adds or drops a package; the gate, curation rules and cover rules are untouched.

- Proven: the shrunk prediction's confidence is at least 0.30 and the effect is at least
  1 point. Everything else counts as baseline. Without a proven topic the order is unchanged.
- Exploration: every fourth slot (25%) takes the first unproven topic in the original order.
- Every decision is logged to `data/autopilot/state/learning_selection.jsonl`; run summaries
  go into `production.json` and the spec writer's run record, and the weekly report has an
  "Öğrenme seçimi nasıl etkiledi" section.
- An unreadable Insights archive keeps today's order and prints the reason on stderr.

On since 2026-12-15 (both Mac jobs, and both repo templates). To turn it on again after a stop,
set it in both jobs and reload them:

```bash
for job in autopilot spec-writer; do
  plutil -insert EnvironmentVariables.ARTFOLIO_LEARNING_SELECTION -string true ~/Library/LaunchAgents/com.artfolio.$job.plist
  launchctl bootout gui/$(id -u)/com.artfolio.$job
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.artfolio.$job.plist
done
```

Turn off: the same loop with `plutil -remove EnvironmentVariables.ARTFOLIO_LEARNING_SELECTION`.
Dry run on saved copies of history and snapshots (read-only):

```bash
python scripts/dry_run_learning_selection.py --history H.json --snapshots S.json --output /tmp/learning.md
```

### First comment with sources (`ARTFOLIO_FIRST_COMMENT`)

`src/first_comment.py` comments once on each confirmed carousel with every work's museum record
page in slide order ("Cover:", then the caption's credit numbers) and a public-domain line. It
runs after the queue claim is finished, is never retried (a timed-out comment may exist) and a
failure is only logged and stored as `first_comment` in the carousel archive metadata. The token
needs `instagram_manage_comments` (docs/INSTAGRAM_TOKEN_REFRESH.md); without it the comment
fails with a permission error and the post stays as it is.

```bash
gh variable set ARTFOLIO_FIRST_COMMENT --body true    # on, after the token has the permission
gh variable delete ARTFOLIO_FIRST_COMMENT              # off
```

### Posting hour inside the window (`ARTFOLIO_POSTING_HOURS`, off)

`src/posting_hours.py` can hold a READY six-hour window until its busiest follower hour (from the
archived `online_followers`, at least 7 days; at most 3 hours into the window). The readiness
step passes `--posting-hours`; the variable decides. Keep it off: a held post completes more
than an hour after its slot, the next window is then spaced from the completion
(`feed_cadence.nominal_success`), and the drift can skip a window. Turning it on needs a spacing
anchor change, which is an owner decision, and Meta sends hourly data only from 100 followers.

### Artist timeline slide (`ARTFOLIO_TIMELINE_SLIDE`, on)

Owner decision 2026-12-15 (#99). For a single-artist topic Studio adds a last slide with the
artist's life (birth and death years from the library's Met, Cleveland and Mia records, which must
agree) and the post's works at their museum dates (`src/artist_timeline.py`,
`src/studio/timeline_slide.py`). It is left out when the records disagree or are missing, a work is
by someone else or dated outside the life, the carousel already has 10 items, the caption speaks
of "the last slide", or the slide fails slide QA; the reason is stored as `timeline_slide` on the
manifest. The slide shows no artwork, so it travels as an info slide (`src/info_slides.py`): the
file name carries `_info_`, the queued content has `info_slides` with its alt text and the content
kind `carousel_info_slides` (code from before this change refuses such a package instead of
misreading it). The autonomous gate refuses a caption that mentions the last slide when one is
present. Preview: `scripts/preview_timeline_slides.py`. Off: set `ARTFOLIO_TIMELINE_SLIDE=false` in
the Studio and autopilot LaunchAgents.

### Museum tagging (`ARTFOLIO_MUSEUM_TAGGING`)

`src/museum_tagging.py` adds the holding museum's location Page (`location_id`, CAROUSEL parent
only, as Graph API v27.0 documents) and ends the caption with `Collection: @handle` (up to three
museums, most works first). Only `verified` rows of `data/museum_accounts.json` are used; an
unknown museum, a full caption or a refused location id leaves the post as it was, and a
refused location id is retried once without it. `user_tags` is not used (not on the CAROUSEL
parent in v27.0).

Publishing runs in GitHub Actions, so the flag is a repository variable:

```bash
gh variable set ARTFOLIO_MUSEUM_TAGGING --body true    # on
gh variable delete ARTFOLIO_MUSEUM_TAGGING              # off
python scripts/dry_run_museum_tagging.py --r2           # what the queue would get (read-only)
python scripts/verify_museum_locations.py <facebook page name or id> ...   # before adding a location_id
```

### Work-first topics (`ARTFOLIO_WORK_FIRST`, on since 2026-12-18)

Owner decisions 2026-12-16 (backlog #298). Besides artist topics, the nightly spec writer
can start from the works: it takes 4 seed groups of publish_ready works that share one
museum record fact (`src/work_first.py`), the writer looks at their images and writes the
topic last (`ops/spec_writer/writer_prompt_workfirst.md`). The draft then carries that topic
(`work_first_<key>`) through the same code floor, isolated Studio gate and Opus review. Its
topic fit is the review's call (see the autonomous gate section). Tried groups are listed in
`data/autopilot/state/work_first_used.json` and not offered again.

Measured before wiring (`output/curation/workfirst2_2026-12/REPORT.md`): 56 of 56 promoted
works fit their topic; written topics scored 74% on holdout2.

The spec writer runs from launchd, so the flag goes into its plist environment (the repo template
has it):

```bash
plutil -insert EnvironmentVariables.ARTFOLIO_WORK_FIRST -string true ~/Library/LaunchAgents/com.artfolio.spec-writer.plist   # on
plutil -remove EnvironmentVariables.ARTFOLIO_WORK_FIRST ~/Library/LaunchAgents/com.artfolio.spec-writer.plist               # off
python scripts/work_first_groups.py --count 4 --seed 20261216      # the groups a night would get (read-only)
```

Reload the job after a change (`launchctl bootout` and `bootstrap` of the plist).
