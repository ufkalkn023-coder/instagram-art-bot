#!/usr/bin/env python3
"""Refresh the Artfolio Instagram Page token without ever displaying it.

Flow (operator runs this by hand, interactively):
1. Read the Meta App Secret and a fresh short-lived *user* token with hidden input.
2. Exchange the user token for a long-lived user token (server side, POST body).
3. Read the Page token of the Facebook Page linked to INSTAGRAM_ACCOUNT_ID
   (a Page token derived from a long-lived user token does not expire).
4. Check it with debug_token: valid, PAGE type, required permissions present.
5. After an explicit "yes", write it to the macOS Keychain (collector profile) and
   to the GitHub secrets INSTAGRAM_PUBLICATION_ACCESS_TOKEN and
   INSTAGRAM_INSIGHTS_ACCESS_TOKEN. The value goes through stdin only, never argv.
6. Re-read the Keychain copy and print a debug_token summary.

Nothing here prints, logs or writes a token to disk. Errors are reduced to the
Graph error code and a redacted message.
"""

from __future__ import annotations

import argparse
import getpass
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from src.local_credentials import (  # noqa: E402
    COLLECTOR_PROFILE,
    keychain_service,
    read_keychain_credential,
)

GRAPH = config.GRAPH_API_BASE_URL
DEFAULT_REPOSITORY = "ufkalkn023-coder/instagram-art-bot"
GITHUB_SECRETS = ("INSTAGRAM_PUBLICATION_ACCESS_TOKEN", "INSTAGRAM_INSIGHTS_ACCESS_TOKEN")
KEYCHAIN_VARIABLE = "INSTAGRAM_ACCESS_TOKEN"
REQUIRED_SCOPES = frozenset({
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_insights",
    "pages_show_list",
    "pages_read_engagement",
})
HTTP_TIMEOUT = 20


class RefreshError(RuntimeError):
    """A refresh step failed; the message never contains a secret."""


@dataclass(frozen=True)
class TokenSummary:
    is_valid: bool
    token_type: str | None
    scopes: tuple[str, ...]
    expires_at: str
    data_access_expires_at: str
    missing_scopes: tuple[str, ...]


Secrets = Sequence[str]
Http = Callable[..., Any]


def redact(text: str, secrets: Secrets) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return re.sub(r"EAA[A-Za-z0-9]{16,}", "<redacted>", text)


def _graph(http: Http, method: str, path: str, *, secrets: Secrets, **data: str) -> dict[str, Any]:
    """Call Graph with every parameter in the POST body or query; return JSON or raise redacted."""
    url = f"{GRAPH}/{path}"
    try:
        if method == "POST":
            response = http(url, data=data, timeout=HTTP_TIMEOUT)
        else:
            response = http(url, params=data, timeout=HTTP_TIMEOUT)
        payload = response.json()
    except (requests.RequestException, ValueError) as error:
        raise RefreshError(f"Graph {path} request failed ({type(error).__name__})") from None
    if not isinstance(payload, dict):
        raise RefreshError(f"Graph {path} returned an unexpected response")
    if "error" in payload or response.status_code >= 400:
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        message = redact(str(error.get("message", "unknown error")), secrets)
        raise RefreshError(f"Graph {path} failed: code={error.get('code')} {message}")
    return payload


def exchange_long_lived_user_token(http: Http, app_id: str, app_secret: str, short_token: str) -> str:
    payload = _graph(
        http, "POST", "oauth/access_token", secrets=(app_secret, short_token),
        grant_type="fb_exchange_token", client_id=app_id,
        client_secret=app_secret, fb_exchange_token=short_token,
    )
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise RefreshError("Long-lived user token exchange returned no token")
    return token


def page_token_for_instagram_account(http: Http, user_token: str, account_id: str) -> tuple[str, str]:
    """Return (page token, page name) for the Page linked to the Instagram account."""
    payload = _graph(
        http, "GET", "me/accounts", secrets=(user_token,), access_token=user_token,
        fields="id,name,access_token,instagram_business_account", limit="100",
    )
    pages = payload.get("data") if isinstance(payload.get("data"), list) else []
    matches = [
        page for page in pages
        if isinstance(page, dict)
        and isinstance(page.get("instagram_business_account"), dict)
        and page["instagram_business_account"].get("id") == account_id
    ]
    if len(matches) != 1:
        raise RefreshError(
            f"Expected one Facebook Page linked to the Instagram account, found {len(matches)} "
            f"among {len(pages)} pages (check pages_show_list and the Page selection in the login dialog)"
        )
    token = matches[0].get("access_token")
    if not isinstance(token, str) or not token:
        raise RefreshError("The linked Page returned no access token")
    return token, str(matches[0].get("name") or "")


def _timestamp(value: Any) -> str:
    if not isinstance(value, int) or value <= 0:
        return "never"
    return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def inspect_token(http: Http, token: str, *, app_token: str | None = None) -> TokenSummary:
    payload = _graph(
        http, "GET", "debug_token", secrets=(token, app_token or ""),
        input_token=token, access_token=app_token or token,
    )
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    scopes = tuple(sorted(s for s in data.get("scopes", []) if isinstance(s, str)))
    return TokenSummary(
        is_valid=data.get("is_valid") is True,
        token_type=data.get("type"),
        scopes=scopes,
        expires_at=_timestamp(data.get("expires_at")),
        data_access_expires_at=_timestamp(data.get("data_access_expires_at")),
        missing_scopes=tuple(sorted(REQUIRED_SCOPES - set(scopes))),
    )


def require_publishable(summary: TokenSummary) -> None:
    if not summary.is_valid:
        raise RefreshError("debug_token reports the new token as invalid")
    if summary.token_type != "PAGE":
        raise RefreshError(f"Expected a PAGE token, got {summary.token_type}")
    if summary.missing_scopes:
        raise RefreshError("Missing permissions: " + ", ".join(summary.missing_scopes))


def write_keychain(token: str, *, account: str | None = None,
                   runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> None:
    """Upsert the Keychain item through `security -i` stdin, so the value never appears in argv."""
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", token):
        raise RefreshError("Token has unexpected characters; refusing to write it")
    service = keychain_service(COLLECTOR_PROFILE, KEYCHAIN_VARIABLE)
    command = (
        f"add-generic-password -U -a {account or getpass.getuser()} "
        f"-s {service} -w {token}\n"
    )
    result = runner(["/usr/bin/security", "-i"], input=command, text=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if result.returncode != 0:
        raise RefreshError(f"Keychain update failed (exit {result.returncode})")


def write_github_secret(name: str, token: str, *, repository: str,
                        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> None:
    """`gh secret set` reads the value from stdin when --body is absent."""
    result = runner(["gh", "secret", "set", name, "--repo", repository], input=token, text=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0:
        detail = redact((result.stderr or "").strip(), (token,))[:200]
        raise RefreshError(f"GitHub secret {name} update failed (exit {result.returncode}): {detail}")


def print_summary(title: str, summary: TokenSummary, out: Callable[[str], None]) -> None:
    out(f"\n{title}")
    out(f"  valid:                  {summary.is_valid}")
    out(f"  type:                   {summary.token_type}")
    out(f"  expires_at:             {summary.expires_at}")
    out(f"  data_access_expires_at: {summary.data_access_expires_at}")
    out(f"  permissions:            {', '.join(summary.scopes) or '-'}")
    out(f"  missing required:       {', '.join(summary.missing_scopes) or 'none'}")


def run(
    *,
    repository: str,
    skip_github: bool,
    http_get: Http = requests.get,
    http_post: Http = requests.post,
    ask_hidden: Callable[[str], str] = getpass.getpass,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    keychain_reader: Callable[..., str | None] = read_keychain_credential,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    def http(url, **kwargs):
        return (http_post if "data" in kwargs else http_get)(url, **kwargs)

    account_id = keychain_reader("INSTAGRAM_ACCOUNT_ID", profile=COLLECTOR_PROFILE) or ask(
        "Instagram account ID (not secret): "
    ).strip()
    app_id = ask("Meta App ID (not secret): ").strip()
    app_secret = ask_hidden("Meta App Secret (hidden): ").strip()
    short_token = ask_hidden("Short-lived user token from Graph API Explorer (hidden): ").strip()
    if not (account_id and app_id and app_secret and short_token):
        raise RefreshError("Account ID, App ID, App Secret and user token are all required")

    out("Exchanging for a long-lived user token...")
    user_token = exchange_long_lived_user_token(http, app_id, app_secret, short_token)
    out("Reading the Page token for the linked Instagram account...")
    page_token, page_name = page_token_for_instagram_account(http, user_token, account_id)
    summary = inspect_token(http, page_token)
    print_summary(f"New Page token for '{page_name}' (not yet saved)", summary, out)
    require_publishable(summary)

    targets = ["macOS Keychain (collector profile)"]
    if not skip_github:
        targets += [f"GitHub secret {name} ({repository})" for name in GITHUB_SECRETS]
    out("\nWill write the new token to:\n  - " + "\n  - ".join(targets))
    if ask("Type yes to write it: ").strip().lower() != "yes":
        out("Cancelled. Nothing was written.")
        return 1

    write_keychain(page_token, runner=runner)
    out("Keychain updated.")
    if not skip_github:
        for name in GITHUB_SECRETS:
            write_github_secret(name, page_token, repository=repository, runner=runner)
            out(f"GitHub secret {name} updated.")

    stored = keychain_reader(KEYCHAIN_VARIABLE, profile=COLLECTOR_PROFILE)
    if stored != page_token:
        raise RefreshError("Keychain read-back does not match the new token")
    final = inspect_token(http, stored)
    print_summary("Verified from Keychain read-back", final, out)
    require_publishable(final)
    out("\nDone. GitHub secret values cannot be read back; `gh secret list` shows their update time.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=DEFAULT_REPOSITORY, help="GitHub repository owner/name")
    parser.add_argument("--skip-github", action="store_true", help="Only update the local Keychain")
    args = parser.parse_args(argv)
    if not sys.stdin.isatty():
        print("Run this interactively in a terminal (hidden input is required).", file=sys.stderr)
        return 2
    try:
        return run(repository=args.repo, skip_github=args.skip_github)
    except RefreshError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled. Nothing further was written.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
