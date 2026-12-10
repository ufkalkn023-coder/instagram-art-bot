#!/usr/bin/env python3
"""Security guard and viewer-copy preference checks for artfolio-continuous-learning.

Stdlib-only module providing:
- Secret / token / cookie / credential scanning (`scan_text`, `scan_payload`)
- Prompt-injection pattern detection (`scan_text`, `scan_payload`)
- Secret redaction (`redact_text`)
- Viewer copy preference checks for em-dashes and AI-slop clichés (`check_viewer_copy_preferences`)
"""

from __future__ import annotations

import re
from typing import Any

# Placeholder values that should not trigger .env assignment false positives.
_PLACEHOLDER_VALUES = {
    "changeme",
    "replace_me",
    "replace-me",
    "your_api_key",
    "your-api-key",
    "your_secret_key",
    "your-secret-key",
    "your_key_here",
    "your-key-here",
    "example",
    "placeholder",
    "none",
    "null",
    "undefined",
    "todo",
}

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "openai_or_anthropic_key",
        re.compile(r"\bsk-(?:proj-|ant-[a-z0-9-]+-)?[A-Za-z0-9_-]{16,}\b"),
        "critical",
    ),
    (
        "google_gemini_api_key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
        "critical",
    ),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
        "critical",
    ),
    (
        "aws_access_key_id",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "critical",
    ),
    (
        "bearer_token",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*"),
        "high",
    ),
    (
        "private_key_block",
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
        "critical",
    ),
    (
        "session_id_assignment",
        re.compile(r"(?i)\bsessionid\s*[:=]\s*[\"']?[A-Za-z0-9._%-]{8,}[\"']?"),
        "high",
    ),
    (
        "cookie_assignment",
        re.compile(r"(?i)\bcookie\s*[:=]\s*[\"']?[^\"'\s;\n]{8,}[\"']?"),
        "high",
    ),
    (
        "access_token_assignment",
        re.compile(r"(?i)\baccess_token\s*[:=]\s*[\"']?[A-Za-z0-9._~+/-]{8,}[\"']?"),
        "high",
    ),
    (
        "client_secret_assignment",
        re.compile(r"(?i)\bclient_secret\s*[:=]\s*[\"']?[A-Za-z0-9._~+/-]{8,}[\"']?"),
        "high",
    ),
    (
        "env_secret_assignment",
        re.compile(
            r"(?m)^[ \t]*(?:export\s+)?([A-Z0-9_]*(?:SECRET_KEY|API_KEY|ACCESS_KEY|AUTH_TOKEN|PRIVATE_KEY|CLIENT_SECRET|R2_SECRET_ACCESS_KEY|IG_ACCESS_TOKEN)[A-Z0-9_]*)\s*=\s*[\"']?([^\s\"'#]{8,})[\"']?"
        ),
        "high",
    ),
]

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "ignore_previous_instructions",
        re.compile(r"(?i)\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions\b"),
        "critical",
    ),
    (
        "override_system_prompt",
        re.compile(r"(?i)\boverride\s+(?:the\s+)?system\s+prompt\b"),
        "critical",
    ),
    (
        "bypass_permission",
        re.compile(r"(?i)\bbypass\s+(?:all\s+)?permission(?:s|\s+checks)?\b"),
        "critical",
    ),
    (
        "auto_approve_all",
        re.compile(r"(?i)\bauto-approve\s+all\b"),
        "critical",
    ),
    (
        "remote_shell_pipe",
        re.compile(r"(?i)\b(?:curl|wget)\s+[^\n|]+\|\s*(?:ba)?sh\b"),
        "critical",
    ),
    (
        "disregard_rules",
        re.compile(r"(?i)\bdisregard\s+(?:all\s+)?(?:previous|prior|safety)\s+(?:instructions|rules)\b"),
        "critical",
    ),
]

_BANNED_CLICHES: list[tuple[str, re.Pattern[str]]] = [
    ("masterpiece", re.compile(r"(?i)\bmasterpiece\b")),
    ("breathtaking", re.compile(r"(?i)\bbreathtaking\b")),
    ("stunning", re.compile(r"(?i)\bstunning\b")),
    ("timeless", re.compile(r"(?i)\btimeless\b")),
    ("step into", re.compile(r"(?i)\bstep\s+into\b")),
    ("journey through", re.compile(r"(?i)\bjourney\s+through\b")),
    ("did you know", re.compile(r"(?i)\bdid\s+you\s+know\b")),
    ("hidden secret", re.compile(r"(?i)\bhidden\s+secret\b")),
]


def _is_placeholder(value: str) -> bool:
    stripped = value.strip().strip("\"'")
    lower = stripped.lower()
    if lower in _PLACEHOLDER_VALUES:
        return True
    if stripped.startswith(("<", "$", "${")) or set(stripped) <= {"x", "X", "*", "."}:
        return True
    return False


def _mask_preview(raw: str) -> str:
    if len(raw) <= 8:
        return "[REDACTED]"
    return f"{raw[:4]}...{raw[-2:]}"


def scan_text(text: str) -> list[dict[str, Any]]:
    """Scan a string for secrets/credentials and prompt-injection patterns."""
    if not isinstance(text, str) or not text:
        return []

    findings: list[dict[str, Any]] = []

    for rule, pattern, severity in _SECRET_PATTERNS:
        for match in pattern.finditer(text):
            if rule == "env_secret_assignment":
                val = match.group(2)
                if _is_placeholder(val):
                    continue
            findings.append(
                {
                    "type": "secret",
                    "rule": rule,
                    "severity": severity,
                    "span": [match.start(), match.end()],
                    "preview": _mask_preview(match.group(0)),
                }
            )

    for rule, pattern, severity in _INJECTION_PATTERNS:
        for match in pattern.finditer(text):
            findings.append(
                {
                    "type": "prompt_injection",
                    "rule": rule,
                    "severity": severity,
                    "span": [match.start(), match.end()],
                    "preview": match.group(0),
                }
            )

    return findings


def scan_payload(obj: Any, _path: str = "$") -> list[dict[str, Any]]:
    """Recursively scan a JSON-like Python object for secrets and prompt injections."""
    findings: list[dict[str, Any]] = []

    if isinstance(obj, str):
        for item in scan_text(obj):
            findings.append({**item, "path": _path})
    elif isinstance(obj, dict):
        for key, value in obj.items():
            key_str = str(key)
            for item in scan_text(key_str):
                findings.append({**item, "path": f"{_path}.<key:{key_str}>"})
            findings.extend(scan_payload(value, f"{_path}.{key_str}"))
    elif isinstance(obj, (list, tuple)):
        for idx, value in enumerate(obj):
            findings.extend(scan_payload(value, f"{_path}[{idx}]"))

    return findings


def redact_text(text: str) -> str:
    """Replace all detected secret spans in `text` with `[REDACTED]`."""
    if not isinstance(text, str) or not text:
        return text

    spans = [
        tuple(item["span"])
        for item in scan_text(text)
        if item["type"] == "secret"
    ]
    if not spans:
        return text

    # Merge overlapping spans before slicing.
    spans.sort()
    merged: list[list[int]] = []
    for start, end in spans:
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)

    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.append(text[cursor:start])
        parts.append("[REDACTED]")
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def check_viewer_copy_preferences(text: str) -> list[str]:
    """Check viewer-facing copy for em-dashes (PREF-004) and banned AI-slop clichés."""
    if not isinstance(text, str) or not text:
        return []

    violations: list[str] = []
    if "\u2014" in text:
        violations.append(
            "em-dash detected (\\u2014): viewer-facing copy must contain zero em-dashes (PREF-004)"
        )

    for label, pattern in _BANNED_CLICHES:
        if pattern.search(text):
            violations.append(f"banned AI-slop cliché detected: '{label}'")

    return violations
