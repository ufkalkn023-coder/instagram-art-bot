#!/usr/bin/env python3
"""Check candidate Facebook location Pages for museums before they go into museum_accounts.json.

Read-only Graph API GET per candidate (``/{page}?fields=id,name,location``) with the Keychain
collector token; the token is never printed. A candidate is usable only when Meta returns a
numeric id and a ``location`` object (the IG User Media reference requires a Page with location
data). The script never edits the mapping file: copy a passing id into ``location_id`` and its
evidence into ``location_source`` by hand.

    python scripts/verify_museum_locations.py rijksmuseum museedulouvre
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def check(page: str, *, get, base_url: str, token: str) -> dict:
    response = get(f"{base_url}/{quote(page, safe='')}", params={"fields": "id,name,location"},
                   headers={"Authorization": f"Bearer {token}"}, timeout=20)
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200 or "error" in payload:
        error = payload.get("error") or {}
        return {"candidate": page, "usable": False, "error": f"{error.get('code')}:{error.get('message', '')[:120]}"}
    location = payload.get("location")
    usable = str(payload.get("id", "")).isdigit() and isinstance(location, dict) and bool(location)
    return {"candidate": page, "usable": usable, "location_id": payload.get("id"), "name": payload.get("name"),
            "city": (location or {}).get("city"), "country": (location or {}).get("country")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pages", nargs="+", help="Facebook Page usernames or numeric ids from the museum's own site")
    args = parser.parse_args(argv)
    import requests

    import config
    from src.local_credentials import COLLECTOR_PROFILE, load_keychain_credentials

    load_keychain_credentials(COLLECTOR_PROFILE, os.environ)
    token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "")
    if not token:
        raise SystemExit("collector token missing in the Keychain")
    results = [check(page, get=requests.get, base_url=config.GRAPH_API_BASE_URL, token=token) for page in args.pages]
    print(json.dumps(results, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
