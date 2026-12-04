#!/usr/bin/env python3
"""Launch the local loopback 1-page Artfolio Carousel Studio."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.carousel_studio_server import (  # noqa: E402
    DEFAULT_STUDIO_PORT,
    CarouselStudioService,
    create_studio_server,
)


def _load_published_ids(history_path: Path) -> set[str]:
    if not history_path.is_file():
        return set()
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    ids: set[str] = set()
    entries = data if isinstance(data, list) else data.get("posts", []) if isinstance(data, dict) else []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for key in ("artwork_id", "canonical_id", "id"):
            val = entry.get(key)
            if val:
                ids.add(str(val).strip())
        for art in entry.get("artworks", []):
            if isinstance(art, dict):
                for key in ("artwork_id", "canonical_id", "id"):
                    val = art.get(key)
                    if val:
                        ids.add(str(val).strip())
    return ids


def _load_last_published(history_path: Path) -> dict[str, Any] | None:
    if not history_path.is_file():
        return None
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries = data if isinstance(data, list) else data.get("posts", []) if isinstance(data, dict) else []
    for entry in reversed(entries):
        if isinstance(entry, dict):
            return {
                "id": entry.get("id") or entry.get("package_id") or "unknown",
                "theme_title": entry.get("theme_title") or entry.get("title") or "Published Carousel",
                "published_at": entry.get("published_at") or entry.get("timestamp"),
            }
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve the local Artfolio Carousel Studio.")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_STUDIO_PORT,
        help=f"Loopback TCP port (default: {DEFAULT_STUDIO_PORT})",
    )
    parser.add_argument(
        "--studio-dir",
        type=Path,
        default=ROOT / "data" / "studio",
        help="Directory for draft/approved carousel studio packages",
    )
    parser.add_argument(
        "--history-path",
        type=Path,
        default=ROOT / "data" / "history.json",
        help="Optional publication history JSON for published IDs and last-published status",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the local Studio URL in the default browser on startup",
    )
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    service = CarouselStudioService(
        args.studio_dir,
        published_ids_provider=lambda: _load_published_ids(args.history_path),
        last_published=_load_last_published(args.history_path),
    )
    try:
        with create_studio_server(service, port=args.port) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"ARTFOLIO Carousel Studio: {url}", flush=True)
            if args.open:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except Exception as error:
        print(f"Carousel Studio failed ({type(error).__name__}): {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
