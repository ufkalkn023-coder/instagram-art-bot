"""Small Apple Vision command-line tools under ``tools/*.swift``, compiled once per source.

Each tool takes one image path and prints JSON. They run on macOS only (where Studio and the
autopilot render), need no network and no model download; ``swiftc`` builds them into the user
cache the first time, keyed by the source hash so an edited tool is rebuilt. Anywhere else
``run_tool`` returns None and the caller treats the check as unavailable.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
RUN_TIMEOUT_S = 120  # the first Vision text request loads its model
COMPILE_TIMEOUT_S = 300


def _cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / "Library" / "Caches")
    return Path(base) / "artfolio"


def tool_path(name: str) -> Path | None:
    """The compiled ``tools/<name>.swift`` for its current source, or None when unavailable."""
    source = TOOLS_DIR / f"{name}.swift"
    if platform.system() != "Darwin" or not source.is_file() or shutil.which("swiftc") is None:
        return None
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:12]
    binary = _cache_dir() / f"{name}-{digest}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    tmp = binary.with_name(binary.name + f".building-{os.getpid()}")
    try:
        subprocess.run(["swiftc", "-O", str(source), "-o", str(tmp)], check=True,
                       capture_output=True, timeout=COMPILE_TIMEOUT_S)
        tmp.replace(binary)
    except (OSError, subprocess.SubprocessError):
        tmp.unlink(missing_ok=True)
        return None
    return binary


def run_tool(name: str, image: Path) -> Any | None:
    """The tool's JSON output for ``image``, or None when the tool cannot run."""
    binary = tool_path(name)
    if binary is None:
        return None
    try:
        run = subprocess.run([str(binary), str(image)], check=True, capture_output=True,
                             text=True, timeout=RUN_TIMEOUT_S)
        return json.loads(run.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None
