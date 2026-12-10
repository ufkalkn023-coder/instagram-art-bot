#!/usr/bin/env python3
"""Standalone CLI & loopback web server launcher for Artfolio Cover Lab V1."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.cover_lab.studio_server import DEFAULT_COVER_LAB_PORT, create_cover_lab_server  # noqa: E402
from src.cover_lab.studio_service import CoverLabService  # noqa: E402


def cmd_serve(args: argparse.Namespace) -> int:
    service = CoverLabService()
    server = create_cover_lab_server(service, host="127.0.0.1", port=args.port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/cover-lab"
    print(f"Artfolio Cover Lab Studio running at {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Cover Lab Studio...")
    finally:
        server.server_close()
        service.close()
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    service = CoverLabService()
    try:
        if args.options > 1:
            covers = service.generate_options_for_topic(
                topic_title=args.topic or "Quiet Light in Art",
                headline=args.headline or "",
                artist=args.artist or "",
                artwork_id=args.artwork_id or "",
                count=args.options,
            )
            print(json.dumps([{"cover_id": c["cover_id"], "family": c["family_id"], "composition": c["composition_id"], "png": c["output_png"], "ms": c["render_ms"], "qa_passed": c["qa_passed"]} for c in covers], indent=2))
        else:
            rec = service.generate_cover(
                topic_title=args.topic or "",
                headline=args.headline or "",
                artist=args.artist or "",
                artwork_id=args.artwork_id or "",
                family_id=args.family or None,
                composition_id=args.composition or None,
                palette_id=args.palette or None,
                auto_topic=not bool(args.topic),
            )
            print(json.dumps({"cover_id": rec["cover_id"], "family": rec["family_id"], "composition": rec["composition_id"], "palette": rec["palette_id"], "png": rec["output_png"], "ms": rec["render_ms"], "qa_passed": rec["qa_passed"]}, indent=2))
    finally:
        service.close()
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    service = CoverLabService()
    try:
        print(json.dumps(service.status(), indent=2, ensure_ascii=False))
    finally:
        service.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Artfolio Cover Lab V1 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Launch local loopback Cover Lab Studio UI")
    p_serve.add_argument("--port", type=int, default=DEFAULT_COVER_LAB_PORT)
    p_serve.add_argument("--no-browser", action="store_true")
    p_serve.set_defaults(func=cmd_serve)

    p_gen = sub.add_parser("generate", help="Generate single cover or multiple divergent options")
    p_gen.add_argument("--topic", default="")
    p_gen.add_argument("--headline", default="")
    p_gen.add_argument("--artist", default="")
    p_gen.add_argument("--artwork-id", default="")
    p_gen.add_argument("--family", default="")
    p_gen.add_argument("--composition", default="")
    p_gen.add_argument("--palette", default="")
    p_gen.add_argument("--options", type=int, default=1)
    p_gen.set_defaults(func=cmd_generate)

    p_status = sub.add_parser("status", help="Inspect Cover Design System V1, library, and Second Brain status")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
