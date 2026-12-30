# Incremental museum collection

`scripts/collect_artwork_library.py` grows the existing artwork library
(`data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3`) from official museum
sources. It extends the existing Museum Research Engine; it is not a second database or
engine.

## What it reuses

| Piece | Reused from |
|---|---|
| Schema, century, dedup key, curator score | `scripts/build_artwork_library.py` (`init_db`, `_compute_curator_score`, `_make_dedup_key`, `_extract_century`) |
| Raw records, identifiers, sourced facts | `src/artwork_enrichment.py` (`store_raw`, `upsert_identifier`, `replace_facts`, official extractors, FTS enrichment terms) |
| Official-record and Wikidata enrichment | `scripts/enrich_artwork_library.py` (`run_official`, `run_wikidata`, `run_iconclass_labels`, its pacer) |
| SMK and Rijksmuseum parsing | `src/museums/smk.py` helpers, `src/museums/rijksmuseum.py` resolver chain |
| AIC traffic rules | `src/aic_image_policy.py` (`aic_request_headers`) |
| Failure categories | `src/source_health.py` (`classify_http_failure`) |
| Publish resolution floor | `src/quality_filter.py` (`MIN_CAROUSEL_HIGH_RES_SHORT_EDGE` = 1080 px) |
| Region | `src/region.py` (`infer_region`) |

New code: `src/library_collectors.py` (one collector per museum) and
`src/library_collection.py` (state, classification, the two lines, integrity, merge).

## Two lines

**Line 1, `collect`.** Discovery, metadata, normalization, duplicate check, basic licence
check (CC0 or Public Domain Mark only), art-type classification, research record. New rows
are always `archive_tier='research_only'`, `image_verified_status='unverified'`. A public-domain
record whose rights URI is not recognised keeps fail-closed rights (`rights_state='unverified'`,
empty `image_license`) and the note `license_uri_unrecognised`.

**Line 2, `verify`.** A ranged read (at most 256 KB) of each image confirms it exists and
measures its real size; no image is stored and the 4 GB image cache is not touched. The
probe only talks https to the museum image hosts in `IMAGE_HOST_ALLOWLIST`
(`src/library_collection.py`), and only when every address the name resolves to is public;
each redirect hop is checked the same way. Add the host there when a new museum is wired in,
otherwise its images come back as `url_not_allowed`. A host that does not resolve is
`dns_lookup_failed` and retried later, never `broken_image`. Then
the licence is re-checked, official-record facts are extracted (from the record stored in
line 1 when possible, otherwise fetched by the existing enrichment code), Wikidata is
matched by museum ID, and the publish decision is made. Verify judges the date again under the
current rules, so works collected before a rule change need no correction; a work it already gave
a verdict is not read again. A work whose stored maker leaves out what the museum says
("After Raphael", "School of Rembrandt") is held, and so is one the museum calls a forgery or a
reproduction (`src/museum_attribution.py`; `promote` asks the same). Cleveland's open-access CSV
leaves these words out, so `verify` reads the makers of such a work from the API first; when the
API does not answer, the work keeps waiting.

| Result | Condition |
|---|---|
| `publish_ready` | image reachable, short edge at least 1080 px, open licence, metadata class `research_ready`, and no `publish_ready` work with the same `dedup_key` |
| `research_only` | image fine but below 1080 px, metadata needs verification, the twin of a `publish_ready` work (`duplicate_of:<id>`), or a Wikidata work (`commons_licence_unchecked`: only the `wikidata` phase of `promote` reads the file licence) |
| `broken_image` | image URL returns a permanent error (404, 410, wrong type) |
| unchanged, retried later | a 403 (the work then waits behind every never-tried work), a 429, ten 403s or five network errors in a row (the host is skipped for the rest of the run) or a single network error |

## Quality classes (`collection_items.quality_class`)

* `research_ready`: complete, sourced metadata.
* `needs_verification`: kept for research but never published until a person checks it
  (`promote` skips works whose `verify_status` carries this mark).
  Reasons are stored in `reasons_json`: `artist_id_unresolved` (a numeric id where a name
  should be), `date_missing` (blank, "n.d.", "Unknown", or the date of an imitation such as
  "20th century fake"), `photo_date_unknown` (nothing proves the photograph is from 1950 or
  earlier), `no_artist_or_culture`, `date_inconsistent` (a year range that runs the wrong way,
  such as "1945/1902"), `date_is_artist_lifespan` (SMK gives the artist's birth and death years
  as the date), `marked_without_reason` (marked, but nothing says why).
  `verify` adds, in `verify_reasons_json`: `attribution_lost:<the museum's words>`,
  `attribution_unchecked` (no museum record that could tell) and `not_an_original`.
* A date the museum states without a year is complete: a century ("late 15th/early 16th
  century"), an era year ("c. 50 BCE", "1-25 CE") or a period ("late Edo", "Qianlong period").
  BCE ranges count down ("1523-1028 BCE"). The credit prints the museum's own words
  (`src/autonomous_gate.py`), and code that needs a CE year reads none from a BCE date
  (`states_bce` in `src/artwork_metadata.py`).
* `possible_match:<id>` in `reasons_json` (same normalized artist and title as another record)
  is a note, not a mark. The two are never merged; they share a `dedup_key`, and `verify` and
  `promote` let only one work per key become `publish_ready`, the first that passes every other
  check. The other one stays `research_only` with `duplicate_of:<id>`.
* Notes that start with `editorial:` (for example `editorial:title_not_english`) are for
  the carousel editor and never block metadata.
* Rejected records are counted per reason and not stored: `out_of_scope`,
  `rights_unverified`, `no_image`, `missing_title`, `low_resolution` (known short edge
  under 600 px), `photo_not_historical` (after 1950), `low_quality` (curator score under 60).

In scope: painting, drawing, watercolour/gouache, print (engraving, etching, woodcut,
lithograph, woodblock), miniature, manuscript illumination, sculpture, historical
photograph. The type comes from the museum's own classification and object name; the
title is never used to exclude a work. A decisive classification wins over the medium
("Photograph | albumen print from glass plate negative" is a photograph), books,
incunabula and wallpaper are always out, and a classification such as "painting; fan" is
out because a fan is a decorative object.

Artist names keep the museum's attribution: SMK "copy after", "attributed to",
"workshop of" become a prefix ("Copy after Isaack van Ostade"), and so do the words in AIC
`artist_display`, Cleveland `creators[].qualifier` and Met `artistPrefix`; SMK "Ubekendt"
placeholders become "Unknown Artist"; Rijksmuseum suffixes "(signed by artist)" and
"(mentioned on object)" are removed; Walters creator ids ("4182|4523") are stored as
identifiers and never shown as a name. Provenance phrases ("Collected by ...", "Gift
of ...") are not subjects.

## Safety

* Pre-existing rows are never updated or deleted. Inserts use `ON CONFLICT DO NOTHING`;
  every update is limited to ids in `collection_items`.
* One page = one transaction (rows + cursor). An interrupted run loses at most the page in
  progress and resumes there; re-running never creates duplicates.
* A 403 or 429 is never retried or worked around. The stream pauses (403: 24 h, 429:
  `Retry-After` or 1 h, network errors: 30 min) and the other sources continue.
* Isolated runs: work on a copy, prove integrity, then merge.

## Sources

| Source | Method | Notes |
|---|---|---|
| Cleveland | Open Access API, `skip` cursor, one stream per type | ~15 s per 100-record page (large records) |
| SMK | Open API, `offset` cursor, one stream per object name | Many titles are Danish |
| AIC | API listing, `page` cursor, 1.1 s per request | Public-domain check per record |
| Met | v1.1 search by department (`offset` cursor) + one object request each, 1 s apart | Refused us after ~100 fast requests before; keep the budget small |
| Rijksmuseum | Data Services search page + Linked Art resolver (~5 requests per object) | Paced; small budget |
| Walters | Cached `source_cache/walters_art.csv`, row cursor, no network | Creator column holds ids, not names: such rows become `needs_verification` |
| NGA | none | No API; needs bulk CSVs that are not cached. Reported as `unavailable` |
| Smithsonian | none yet | Needs a free api.data.gov key in `SMITHSONIAN_API_KEY` (adapter exists in `src/museums/smithsonian.py`) |
| Europeana | none yet | Needs a free key in `EUROPEANA_API_KEY` (adapter exists in `src/museums/europeana.py`) |

Per-run budgets are in `DEFAULT_BUDGETS` (`src/library_collection.py`) and can be
overridden with `--budgets budgets.json`:

```json
{"met": {"max_requests": 200, "max_accepted": 150}}
```

`--max-source-share` (default 0.35) and `--max-type-share` (default 0.40) stop one museum or
one art type from filling a run. `CollectConfig` also enforces cumulative, library-aware quotas
across four axes (`museum`, `art_type`, `century_bucket`, `region`), computed against both
`collection_items` and active `normalized_artworks` (`cumulative_quotas=True`,
`max_century_share=0.35`, `max_region_share=0.45`, `overrepresented_floor_share=0.10`), with
deficit-weighted stream scheduling and per-candidate enforcement so a large page never overshoots
its cap. Quality-accepted candidates blocked by a quota or target cap are persisted in
`collection_deferred` (atomically with the page cursor) and drained first on later runs once
quota opens up, so no accepted record is ever silently dropped. Quality gates
(`classify_candidate` and line 2 `verify`) are unchanged. Use
`library_collection.plan_quotas(conn, config)` for a read-only dry-run quota preview.

## Commands

Run from the repository root with the project virtualenv.

```bash
# progress, per-stream cursors, pauses, failures (read-only)
.venv/bin/python scripts/collect_artwork_library.py status

# daily lines on the production library (back it up first)
.venv/bin/python scripts/collect_artwork_library.py collect --target 5000
.venv/bin/python scripts/collect_artwork_library.py verify --limit 1000
# (the nightly job runs both with a backlog brake and without embargoed museums:
#  docs/AUTOPILOT.md, "Nightly library job"; run by hand, neither rule applies)

# graceful stop of a running job (finishes the current page), then allow new runs
.venv/bin/python scripts/collect_artwork_library.py stop
.venv/bin/python scripts/collect_artwork_library.py resume
```

Isolated run and merge (the pilot used this path):

```bash
P=data/knowledge_engine_v1_4_1
.venv/bin/python scripts/collect_artwork_library.py copy --to $P/staging/run.sqlite3
.venv/bin/python scripts/collect_artwork_library.py collect --db $P/staging/run.sqlite3 --target 1000
.venv/bin/python scripts/collect_artwork_library.py verify --db $P/staging/run.sqlite3 --limit 150
.venv/bin/python scripts/collect_artwork_library.py integrity --baseline $P/artfolio_knowledge_v1_4_1.sqlite3 --db $P/staging/run.sqlite3
.venv/bin/python scripts/collect_artwork_library.py merge --staging $P/staging/run.sqlite3 --backup
```

`merge` re-runs the integrity check, refuses to merge on any problem, takes a backup with
`--backup`, and copies only qualified rows owned by `collection_items` in one transaction.

When the normalization or classification rules change, rebuild the collected rows from
the raw records stored at collection time (no network, only ids in `collection_items`):

```bash
.venv/bin/python scripts/collect_artwork_library.py renormalize --db $P/staging/run.sqlite3
```

A row whose metadata changed goes back to `research_only` and must be verified again. A
row the current rules reject moves to `archive_tier='low_quality_excluded'` (kept, never
deleted, never verified again). Image sizes measured by line 2 are kept. Running it twice
changes nothing the second time.
Ctrl-C or SIGTERM also stops a job after its current page. No scheduler is installed.
