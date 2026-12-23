#!/usr/bin/env python3
"""Encrypted off-site backup of the knowledge DB, Cover Lab data and R2 state (backlog #20).

  # once: create the key in the Keychain; --copy puts it on the clipboard for a password manager
  .venv/bin/python scripts/offsite_backup.py init-key --copy
  # weekly (launchd template: ops/launchd/com.artfolio.offsite-backup.plist)
  .venv/bin/python scripts/offsite_backup.py run --dest "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Artfolio backups"
  # check a backup, or restore it into an empty folder
  .venv/bin/python scripts/offsite_backup.py verify <file.afbk> [--extract-to <empty dir>]

The key is read from the Keychain, or on another Mac from ARTFOLIO_BACKUP_KEY or a hidden
prompt. Exit codes: 0 ok, 1 backup failed (the message names the step, never the key).
See src/offsite_backup.py for the format.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import offsite_backup as ob  # noqa: E402
from src.cover_lab.paths import _detect_git_common_parent, resolve_cover_lab_home  # noqa: E402

SECURITY = "/usr/bin/security"
R2_UNAVAILABLE = "r2-state/UNAVAILABLE.json"


def shared_root() -> Path:
    return _detect_git_common_parent(ROOT) or ROOT


def read_keychain_key(runner=subprocess.run) -> str | None:
    result = runner([SECURITY, "find-generic-password", "-a", getpass.getuser(), "-s", ob.KEYCHAIN_SERVICE, "-w"],
                    check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    value = result.stdout.strip() if result.returncode == 0 else ""
    return value or None


def write_keychain_key(key: str, runner=subprocess.run) -> None:
    """Add the key through `security -i` stdin so it never appears in argv (no -U: never overwrite)."""
    command = f"add-generic-password -a {getpass.getuser()} -s {ob.KEYCHAIN_SERVICE} -w {key}\n"
    result = runner([SECURITY, "-i"], input=command, text=True, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, check=False)
    if result.returncode != 0:
        raise ob.BackupError(f"Keychain write failed (exit {result.returncode})")


def master_key(*, interactive: bool) -> bytes:
    text = os.environ.get("ARTFOLIO_BACKUP_KEY") or read_keychain_key()
    if not text and interactive and sys.stdin.isatty():
        text = getpass.getpass("Backup key: ")
    if not text:
        raise ob.BackupError("No backup key: run `init-key` on this Mac, or set ARTFOLIO_BACKUP_KEY")
    return ob.decode_key(text)


def default_sources(*, r2_state: bool) -> list[ob.Source]:
    root = shared_root()
    cover_lab = resolve_cover_lab_home(ROOT, root)
    sources = [
        ob.Source("knowledge/artfolio_knowledge_v1_4_1.sqlite3", "sqlite",
                  root / "data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3"),
        ob.Source("cover-lab/design_library.sqlite3", "sqlite",
                  cover_lab / "data/design_library/design_library.sqlite3"),
        ob.Source("cover-lab/second_brain_state.json", "file", cover_lab / "data/cover_lab/second_brain_state.json"),
        ob.Source("cover-lab/cl_preference_proposal.json", "file",
                  cover_lab / "data/cover_lab/cl_preference_proposal.json", required=False),
        ob.Source("cover-lab/assets/design_library", "dir", cover_lab / "assets/design_library", required=False),
        ob.Source("autopilot/curated", "dir", root / "data/autopilot/curated", required=False),
        # Which topics and specs are done or skipped, and the gate log: only on this Mac, about 1 MB.
        ob.Source("autopilot/state", "dir", root / "data/autopilot/state", required=False),
    ]
    if r2_state:
        try:
            sources += r2_sources()
        except (Exception, SystemExit) as error:  # local data still gets backed up; the gap is recorded
            print(f"R2 state not backed up: {type(error).__name__}", file=sys.stderr)
            sources.append(ob.Source(R2_UNAVAILABLE, "json", document={"error": type(error).__name__}))
    return sources


def r2_store():
    from scripts.autopilot import _r2_queue  # Keychain collector profile, as the nightly job
    from src.autopilot import R2StateStore

    return R2StateStore(_r2_queue())


def r2_sources() -> list[ob.Source]:
    from scripts.report_feed_daily import STREAK_KEY
    from src.autopilot import BRAKE_KEY, LIBRARY_KEY, PRODUCTION_KEY, SPEC_WRITER_KEY
    from src.feed_schedule import FeedScheduleManager

    store = r2_store()
    manager = FeedScheduleManager()
    return ob.r2_state_sources(
        lambda key: store.read(key)[0],
        (PRODUCTION_KEY, BRAKE_KEY, LIBRARY_KEY, SPEC_WRITER_KEY, STREAK_KEY),
        {"publication-safety": lambda: manager.store.load_safety()[0].model_dump(mode="json"),
         "publication-receipts": lambda: manager.store.load_receipts()[0].model_dump(mode="json")},
    )


def report_status(document: dict, *, enabled: bool) -> None:
    """Best effort: write the run result to R2 so the daily report can flag a stale backup."""
    if not enabled:
        return
    from datetime import datetime, timezone

    from src.autopilot import BACKUP_KEY

    try:
        store = r2_store()
        _, etag = store.read(BACKUP_KEY)
        store.write(BACKUP_KEY, {**document, "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                    etag)
    except (Exception, SystemExit) as error:
        print(f"Backup status not written to R2: {type(error).__name__}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init-key", help="Create the backup key in the Keychain (never overwrites)")
    init.add_argument("--copy", action="store_true", help="Copy the key to the clipboard for a password manager")
    run = sub.add_parser("run", help="Write one encrypted backup to --dest and keep the newest --keep")
    run.add_argument("--dest", type=Path, required=True)
    run.add_argument("--keep", type=int, default=4)
    run.add_argument("--no-r2-state", action="store_true", help="Skip the R2 state documents")
    verify = sub.add_parser("verify", help="Decrypt and check a backup; optionally extract it")
    verify.add_argument("file", type=Path)
    verify.add_argument("--extract-to", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "init-key":
            existing = read_keychain_key()
            if existing:
                key = existing
                print("A backup key already exists in the Keychain; it was not changed.")
            else:
                key = ob.new_key()
                write_keychain_key(key)
                print(f"Backup key created in the Keychain ({ob.KEYCHAIN_SERVICE}).")
            if args.copy:
                subprocess.run(["/usr/bin/pbcopy"], input=key, text=True, check=True)
                print("Key copied to the clipboard: paste it into your password manager, then copy something else.")
            return 0
        if args.command == "run":
            try:
                master = master_key(interactive=False)
                sources = default_sources(r2_state=not args.no_r2_state)
                partial = any(source.name == R2_UNAVAILABLE for source in sources)
                # A backup without the R2 state never pushes out an older one that has it.
                summary = ob.run_backup(sources, args.dest.expanduser(), master, keep=0 if partial else args.keep)
            except (ob.BackupError, OSError) as error:
                # An OSError message can hold a local path; the report is a GitHub issue.
                failure = error if isinstance(error, ob.BackupError) else ob.BackupError(
                    f"{type(error).__name__}: {error.strerror or 'no detail'}")
                report_status({"state": "failed", "error": str(failure)}, enabled=not args.no_r2_state)
                raise failure from error
            report_status({"state": "partial" if partial else "ok", "bytes": summary["bytes"], "files": summary["files"],
                           "skipped": summary["skipped"]}, enabled=not args.no_r2_state)
        else:
            if args.extract_to is not None and args.extract_to.exists() and any(args.extract_to.iterdir()):
                raise ob.BackupError("--extract-to must be an empty or new folder")
            summary = ob.verify_backup(args.file, master_key(interactive=True), extract_to=args.extract_to)
    except ob.BackupError as error:
        print(f"backup failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
