# Artfolio Carousel Bot

Automated Instagram Carousel pipeline that curates public-domain museum artworks, renders `4:5` (`1080x1350`) editorial slides, verifies copy and dimensions through a strict preflight gate, and publishes 4x/day via Cloudflare R2 and the Instagram Graph API.

## Setup

Python **3.13** is required.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements-dev.lock
```

Configure Instagram, Cloudflare R2, and optional museum/Gemini credentials as environment variables (never commit secrets). See [docs/TECHNICAL-REFERENCE.md](docs/TECHNICAL-REFERENCE.md#environment-variables) for the full variable list.

## Core Commands

1. **Launch the 1-Page Local Browser Studio** (generate drafts, inspect `4:5` slides, edit/reorder slides, toggle cover template or light/dark palette, and approve into the buffer):

```bash
python scripts/studio.py --open
```

2. **Check Preflight & Schedule Status** (read-only production readiness and 4x/day schedule state):

```bash
python main.py --preflight-feed
python scripts/manage_feed_schedule.py status
```

3. **Run the Scheduled 4x/Day Publisher** (used by GitHub Actions at `03:17`, `09:17`, `15:17`, and `21:17` Europe/Istanbul; claims `approved` or `safe_fallback`, runs strict preflight, publishes with max-2 transient retries, and archives permanently):

```bash
python main.py --publish-scheduled
```

The publisher only takes packages that are already in the queue; with none ready it records `waiting` and posts nothing. To preview a post without publishing, open its draft in the Studio.

## Troubleshooting

- **Dependency install or lock drift:** Ensure you are using Python 3.13 and installing with `python -m pip install --require-hashes -r requirements-dev.lock`. Run `./scripts/compile_requirements.sh` if `requirements.in` changed.
- **Missing or invalid production config:** Run `python main.py --validate-production-config` to report missing environment variables without printing secrets. State R2 and media R2 buckets/credentials must be distinct, and `ARTFOLIO_RIGHTS_POLICY` must be `strict_public_domain`.
- **Preflight rejected a carousel:** Check that the package has 1 cover + 3 to 7 artworks (`4-8` slides total), every image is a valid `1080x1350` file, captions are `<= 2200` characters with ordered full museum credits, and there are zero em-dashes (`—`), AI-slop phrases, or duplicate artwork IDs.
- **Local Studio refuses requests (`403`):** Always access the Studio via its loopback URL (`http://127.0.0.1:38145/`) so the Host check and CSRF session token match.
- **Scheduled publish skipped or blocked:** Inspect `python scripts/manage_feed_schedule.py status` and `python main.py --preview-publication-reconciliation` for cooldown, mismatched SHA, pending receipt sync, or unresolved `PUBLISHING`/`AMBIGUOUS` locks.

## Reference & Backlog

- [Technical Reference](docs/TECHNICAL-REFERENCE.md)
- [Future Ideas Parking Lot](IDEAS.md)
