"""Encrypted off-site backup of the data git does not hold (backlog #20).

The knowledge DB, the Cover Lab runtime data and the R2 state documents each exist once:
the nightly job's library backups sit on the same SSD, and R2 is a single bucket. This
module packs consistent copies into one tar.gz, encrypts it, and writes it to a folder that
leaves the Mac (iCloud Drive, an external disk): ``<dest>/artfolio-backup-YYYYMMDD-HHMMSS.afbk``.

Encryption: AES-256-GCM in 4 MiB chunks. Each file has a random 16-byte id; the chunk key is
HKDF-SHA256(master key, salt=file id), each nonce is the chunk counter, and the associated
data binds magic, file id, counter and a final-chunk flag, so reordering, truncation and
appending are detected. The 32-byte master key lives in the macOS Keychain; the owner keeps
a second copy in a password manager, because a backup is only useful if the key survives the
Mac. Nothing here prints or logs the key.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import struct
import tarfile
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"AFBK1\n"
FILE_ID_BYTES = 16
CHUNK_BYTES = 4 * 1024 * 1024
TAG_BYTES = 16
SUFFIX = ".afbk"
NAME_PREFIX = "artfolio-backup-"
KEYCHAIN_SERVICE = "com.artfolio.offsite-backup.key"


class BackupError(RuntimeError):
    """A backup step failed; the message never contains key material."""


# ------------------------------------------------------------------ key
def new_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def decode_key(text: str) -> bytes:
    text = text.strip()
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise BackupError("Backup key is not valid base64") from None
    if len(raw) != 32:
        raise BackupError("Backup key must be 32 bytes")
    return raw


def _chunk_key(master: bytes, file_id: bytes) -> AESGCM:
    derived = HKDF(algorithm=hashes.SHA256(), length=32, salt=file_id, info=b"artfolio-offsite-backup/v1").derive(master)
    return AESGCM(derived)


def _aad(file_id: bytes, counter: int, final: bool) -> bytes:
    return MAGIC + file_id + struct.pack(">Q?", counter, final)


def _nonce(counter: int) -> bytes:
    return struct.pack(">IQ", 0, counter)


# ------------------------------------------------------------------ stream cipher
def encrypt_stream(source: BinaryIO, target: BinaryIO, master: bytes) -> str:
    """Encrypt ``source`` into ``target``; return the plaintext SHA-256."""
    file_id = secrets.token_bytes(FILE_ID_BYTES)
    aead = _chunk_key(master, file_id)
    digest = hashlib.sha256()
    target.write(MAGIC + file_id)
    counter = 0
    current = source.read(CHUNK_BYTES)
    while True:
        following = source.read(CHUNK_BYTES) if current else b""
        final = not following
        digest.update(current)
        sealed = aead.encrypt(_nonce(counter), current, _aad(file_id, counter, final))
        target.write(struct.pack(">I", len(sealed)) + sealed)
        if final:
            return digest.hexdigest()
        counter += 1
        current = following


def decrypt_stream(source: BinaryIO, target: BinaryIO | None, master: bytes) -> str:
    """Decrypt ``source`` (into ``target`` when given); return the plaintext SHA-256.

    Raises BackupError on a wrong key, a modified, reordered or truncated file.
    """
    header = source.read(len(MAGIC) + FILE_ID_BYTES)
    if len(header) != len(MAGIC) + FILE_ID_BYTES or not header.startswith(MAGIC):
        raise BackupError("Not an Artfolio backup file")
    file_id = header[len(MAGIC):]
    aead = _chunk_key(master, file_id)
    digest = hashlib.sha256()
    counter = 0
    while True:
        size_bytes = source.read(4)
        if len(size_bytes) != 4:
            raise BackupError("Backup file is truncated")
        (size,) = struct.unpack(">I", size_bytes)
        if size < TAG_BYTES or size > CHUNK_BYTES + TAG_BYTES:
            raise BackupError("Backup file is corrupt")
        sealed = source.read(size)
        if len(sealed) != size:
            raise BackupError("Backup file is truncated")
        plain = None
        for final in (False, True):
            try:
                plain = aead.decrypt(_nonce(counter), sealed, _aad(file_id, counter, final))
            except InvalidTag:
                continue
            break
        if plain is None:
            raise BackupError("Backup cannot be decrypted: wrong key or modified file")
        digest.update(plain)
        if target is not None:
            target.write(plain)
        if final:
            if source.read(1):
                raise BackupError("Backup file has data after its final chunk")
            return digest.hexdigest()
        counter += 1


# ------------------------------------------------------------------ sources
@dataclass(frozen=True)
class Source:
    """One thing to back up: an SQLite DB (online backup API), a file, a folder or a JSON document."""

    name: str  # path inside the archive
    kind: str  # "sqlite" | "file" | "dir" | "json"
    path: Path | None = None
    document: Any = None
    required: bool = True


@dataclass
class Snapshot:
    root: Path
    files: dict[str, str] = field(default_factory=dict)  # archive path -> sha256
    skipped: list[str] = field(default_factory=list)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _sqlite_copy(source: Path, target: Path) -> None:
    src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError(f"Integrity check failed for the copy of {source.name}")
    finally:
        src.close()
        dst.close()


def take_snapshot(sources: Iterable[Source], root: Path) -> Snapshot:
    """Copy every source under ``root`` consistently and hash each file."""
    snapshot = Snapshot(root=root)
    for source in sources:
        target = root / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        present = source.kind == "json" or (source.path is not None and source.path.exists())
        if not present:
            if source.required:
                raise BackupError(f"Required backup source is missing: {source.name}")
            snapshot.skipped.append(source.name)
            continue
        if source.kind == "sqlite":
            _sqlite_copy(source.path, target)
        elif source.kind == "file":
            shutil.copy2(source.path, target)
        elif source.kind == "dir":
            shutil.copytree(source.path, target, symlinks=False)
        elif source.kind == "json":
            target.write_text(json.dumps(source.document, indent=2, sort_keys=True, default=str), encoding="utf-8")
        else:
            raise BackupError(f"Unknown source kind {source.kind}")
        for path in sorted([target] if target.is_file() else (p for p in target.rglob("*") if p.is_file())):
            snapshot.files[path.relative_to(root).as_posix()] = _sha256(path)
    return snapshot


def write_archive(snapshot: Snapshot, target: BinaryIO, *, created_at: datetime) -> None:
    manifest = {"schema_version": 1, "created_at": created_at.isoformat(timespec="seconds"),
                "files": snapshot.files, "skipped": snapshot.skipped}
    with tarfile.open(fileobj=target, mode="w:gz", compresslevel=6) as tar:
        encoded = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
        info = tarfile.TarInfo("MANIFEST.json")
        info.size, info.mtime = len(encoded), int(created_at.timestamp())
        tar.addfile(info, io.BytesIO(encoded))
        for name in sorted(snapshot.files):
            tar.add(snapshot.root / name, arcname=name, recursive=False)


def _safe_members(tar: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
    for member in tar.getmembers():
        path = Path(member.name)
        if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
            raise BackupError(f"Unsafe path in backup archive: {member.name}")
        yield member


def check_archive(archive: BinaryIO, extract_to: Path | None = None) -> dict[str, Any]:
    """Verify every file against MANIFEST.json (and extract when asked); return the manifest."""
    with tarfile.open(fileobj=archive, mode="r:gz") as tar:
        members = list(_safe_members(tar))
        manifest_member = next((m for m in members if m.name == "MANIFEST.json"), None)
        if manifest_member is None:
            raise BackupError("Backup archive has no MANIFEST.json")
        manifest = json.loads(tar.extractfile(manifest_member).read())
        seen = {}
        for member in members:
            if not member.isfile() or member.name == "MANIFEST.json":
                continue
            digest = hashlib.sha256()
            handle = tar.extractfile(member)
            out = None
            if extract_to is not None:
                destination = extract_to / member.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                out = destination.open("wb")
            try:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
                    if out is not None:
                        out.write(block)
            finally:
                if out is not None:
                    out.close()
            seen[member.name] = digest.hexdigest()
    if seen != manifest.get("files"):
        raise BackupError("Backup contents do not match MANIFEST.json")
    return manifest


# ------------------------------------------------------------------ run
def backup_name(now: datetime) -> str:
    return f"{NAME_PREFIX}{now.astimezone(timezone.utc):%Y%m%d-%H%M%S}{SUFFIX}"


def prune(dest: Path, keep: int) -> list[Path]:
    """Remove all but the newest ``keep`` backups in ``dest``; return the removed paths."""
    backups = sorted(p for p in dest.glob(f"{NAME_PREFIX}*{SUFFIX}") if p.is_file())
    removed = backups[:-keep] if keep > 0 else []
    for path in removed:
        path.unlink()
    return removed


def run_backup(sources: Iterable[Source], dest: Path, master: bytes, *, keep: int = 4,
               now: datetime | None = None, workdir: Path | None = None) -> dict[str, Any]:
    """Snapshot, archive, encrypt, verify by decrypting, then prune (``keep=0``: prune nothing). Returns a summary."""
    now = now or datetime.now(timezone.utc)
    if not dest.is_dir():
        raise BackupError(f"Backup destination is not a folder: {dest}")
    with tempfile.TemporaryDirectory(prefix="artfolio-backup-", dir=workdir) as tmp:
        tmp_path = Path(tmp)
        snapshot = take_snapshot(sources, tmp_path / "snapshot")
        archive_path = tmp_path / "archive.tar.gz"
        with archive_path.open("wb") as handle:
            write_archive(snapshot, handle, created_at=now)
        final = dest / backup_name(now)
        partial = final.with_suffix(".partial")
        try:
            with archive_path.open("rb") as plain, partial.open("wb") as sealed:
                plain_sha = encrypt_stream(plain, sealed, master)
            with partial.open("rb") as sealed:
                if decrypt_stream(sealed, None, master) != plain_sha:
                    raise BackupError("Encrypted backup does not decrypt to the archive just written")
            os.replace(partial, final)
        finally:
            partial.unlink(missing_ok=True)  # a failed write (full disk) must not stay behind
        size = final.stat().st_size
    removed = prune(dest, keep)
    return {"path": str(final), "bytes": size, "files": len(snapshot.files), "skipped": snapshot.skipped,
            "archive_sha256": plain_sha, "pruned": [p.name for p in removed]}


def verify_backup(path: Path, master: bytes, *, extract_to: Path | None = None,
                  workdir: Path | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="artfolio-restore-", dir=workdir) as tmp:
        archive_path = Path(tmp) / "archive.tar.gz"
        with path.open("rb") as sealed, archive_path.open("wb") as plain:
            decrypt_stream(sealed, plain, master)
        with archive_path.open("rb") as plain:
            manifest = check_archive(plain, extract_to)
    return {"created_at": manifest.get("created_at"), "files": len(manifest.get("files") or {}),
            "skipped": manifest.get("skipped") or []}


def r2_state_sources(read: Callable[[str], Any], keys: Iterable[str],
                     extra: Mapping[str, Callable[[], Any]] | None = None) -> list[Source]:
    """JSON sources for R2 state: ``read(key)`` per key, plus named loader callables."""
    sources = [Source(f"r2-state/{key}", "json", document=read(key)) for key in keys]
    sources += [Source(f"r2-state/{name}.json", "json", document=load()) for name, load in (extra or {}).items()]
    return sources
