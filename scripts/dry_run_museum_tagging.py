#!/usr/bin/env python3
"""Dry run: the location tag and caption line museum tagging would add to queued carousels.

Read-only. Reads a saved queue manifest (``--manifest``) or the R2 queue manifest (``--r2``,
Keychain collector profile); never claims, edits or publishes a package. Uses the same
``plan_tagging`` the publisher uses, whatever ``ARTFOLIO_MUSEUM_TAGGING`` says.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.museum_tagging import DEFAULT_ACCOUNTS_PATH, MuseumAccounts, plan_tagging  # noqa: E402


def _read_r2_manifest(cache: Path) -> dict:
    import os

    from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials
    from src.r2_feed_queue import R2PreparedFeedQueue

    load_keychain_credentials(COLLECTOR_PROFILE, os.environ)
    document, _ = R2PreparedFeedQueue(cache)._read_manifest()
    return document


def dry_run(document: dict, accounts: MuseumAccounts) -> list[dict]:
    rows = []
    for package in document.get("packages") or ():
        content = package.get("content") or {}
        if package.get("state") != "READY" or content.get("publication_format") != "carousel":
            continue
        artworks = content.get("artworks") or []
        plan = plan_tagging(str(content.get("caption") or ""), artworks, accounts)
        rows.append({"package": package.get("id"), "theme": content.get("theme_id"),
                     "museums": dict(Counter(str(a.get("museum") or a.get("museum_name")) for a in artworks)),
                     **plan.to_dict()})
    return rows


def render(rows: list[dict]) -> str:
    tagged = [r for r in rows if r["caption_line"]]
    located = [r for r in rows if r["location_id"]]
    lines = ["# Müze etiketi kuru çalıştırma", "",
             f"Hazır carousel: {len(rows)} · Caption satırı eklenecek: {len(tagged)} · Konum etiketi eklenecek: {len(located)}",
             "", "| Paket | Müzeler (eser) | Konum | Caption sonuna eklenecek satır |", "| --- | --- | --- | --- |"]
    for r in rows:
        museums = "; ".join(f"{name} ({count})" for name, count in r["museums"].items())
        location = f"{r['location_museum']} ({r['location_id']})" if r["location_id"] else "yok"
        lines.append(f"| {str(r['package'])[:8]} | {museums} | {location} | {r['caption_line'] or '(eklenmez)'} |")
    missing = Counter(note.split(": ", 1)[1] for r in rows for note in r["notes"] if note.startswith("no verified"))
    if missing:
        lines += ["", "Eşlemesi doğrulanmamış müzeler (paket sayısı): "
                  + ", ".join(f"{name} {count}" for name, count in missing.most_common())]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path, help="saved queue manifest JSON")
    source.add_argument("--r2", action="store_true", help="read the R2 queue manifest (read-only)")
    parser.add_argument("--accounts", type=Path, default=DEFAULT_ACCOUNTS_PATH)
    parser.add_argument("--output", type=Path, help="Markdown output (JSON beside it); default stdout")
    args = parser.parse_args(argv)
    document = (json.loads(args.manifest.read_text(encoding="utf-8")) if args.manifest
                else _read_r2_manifest(ROOT / "data" / "feed_queue" / ".r2-sync"))
    rows = dry_run(document, MuseumAccounts.load(args.accounts))
    text = render(rows)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        args.output.with_suffix(".json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
