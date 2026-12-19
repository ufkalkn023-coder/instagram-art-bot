"""Bounded local Feed queue with atomic ownership and conservative consumption.

This store is for one host/shared filesystem. It is not a distributed R2 queue;
GitHub runners need an explicitly provisioned persistent store before enabling it.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import UUID, uuid4

from src.carousel_policy import INSTAGRAM_API_MAX_CAROUSEL_ITEMS
from src.feed_content import PreparedFeedContent
from src.time_utils import parse_aware_timestamp, utc_timestamp
from src.instagram_image import inspect_instagram_image_publishability
from src.models import CONFIRMED_RIGHTS_STATUSES, require_canonical_artwork_id
from src.publication_state import canonical_bytes, payload_digest, seal

MAX_MANIFEST_BYTES = 8_000_000
MAX_QUEUE_PACKAGES = 5
# Owner decision 2026-12-12: room for a month or more of approved stock plus history.
MAX_MANIFEST_PACKAGES = 120
# Owner decision 2026-12-12: prepared packages no longer go stale. The field stays in the
# sealed manifest schema, so the cap is set far out (10 years) instead of removed. Freshness
# of rights is still re-checked live when a package is claimed (src/feed_queue_rights.py).
MAX_PACKAGE_AGE_HOURS = 3650 * 24
INFO_SLIDES_CONTENT_KIND = "carousel_info_slides"
ARTWORK_FIELDS = frozenset({
    "id", "title", "artist", "date", "year", "museum", "image_url", "artwork_url", "source",
    "is_public_domain", "rights_status", "license", "credit_line", "alt_text", "medium",
    "rights_text", "copyright_notice", "image_width", "image_height",
    "classification", "description", "period", "region", "quality_score", "measurement_coverage",
    "selection_score", "visual_category", "period_or_style", "style_or_period", "normalized_artist_key",
    "semantic_family", "published_orientation", "visual_tone", "luminance_bucket", "visual_color_family",
    "orientation", "dominant_color", "engagement_features", "engagement_applied", "learned_score",
    "engagement_confidence", "quality_component", "engagement_component", "diversity_component",
    "exploration_component", "exploration_selected", "feed_variety_adjustment",
})


APPROVED_APPROVAL_STATUS = "approved"
SAFE_FALLBACK_APPROVAL_STATUS = "safe_fallback"
DEFAULT_UNAPPROVED_STATUS = "draft"
ALLOWED_SCHEDULED_APPROVAL_STATUSES = (
    APPROVED_APPROVAL_STATUS,
    SAFE_FALLBACK_APPROVAL_STATUS,
)
# Quarantine reason for a READY package the owner withdrew before publication.
WITHDRAWN_REASON = "withdrawn"
# Quarantine reasons after a claim: nothing reached Instagram (proven), or nobody knows yet.
NOT_PUBLISHED_REASON = "not_published"
UNVERIFIED_REASON = "unverified_outcome"
FAILED_CLAIM_REASONS = frozenset({NOT_PUBLISHED_REASON, UNVERIFIED_REASON, "expired"})
# A claim this old belongs to no running publisher (the Feed workflow stops after 45 minutes).
CLAIM_ABANDONED_AFTER = timedelta(hours=3)


class QueueWithdrawRefused(RuntimeError):
    """The package may already be published (claimed, consumed or uncertain); it cannot be withdrawn."""


def package_approval_status(content: PreparedFeedContent) -> str:
    """Return normalized approval status for a prepared package; defaults to unapproved draft."""
    raw = (content.publication_metadata or {}).get("approval_status")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().casefold()
    return DEFAULT_UNAPPROVED_STATUS


def manifest_studio_package_id(package: Mapping[str, object]) -> str | None:
    """Return the Studio package id recorded in a queue manifest entry, if any."""
    content = package.get("content") if isinstance(package, Mapping) else None
    meta = content.get("publication_metadata") if isinstance(content, Mapping) else None
    raw = meta.get("studio_package_id") if isinstance(meta, Mapping) else None
    return raw if isinstance(raw, str) and raw else None


def manifest_approval_status(package: Mapping[str, object]) -> str:
    """Return normalized approval status directly from a queue manifest entry."""
    content = package.get("content") if isinstance(package, Mapping) else None
    meta = content.get("publication_metadata") if isinstance(content, Mapping) else None
    raw = meta.get("approval_status") if isinstance(meta, Mapping) else None
    if isinstance(raw, str) and raw.strip():
        return raw.strip().casefold()
    return DEFAULT_UNAPPROVED_STATUS


def unsettled_packages(document: Mapping[str, object], timestamp: datetime) -> list[dict]:
    """Packages whose publication outcome is still open: abandoned claims and unverified failures."""
    def is_open(package: dict) -> bool:
        if package["state"] == "CLAIMED":
            claimed = parse_aware_timestamp(package.get("claimed_at"))
            return claimed is None or timestamp - claimed >= CLAIM_ABANDONED_AFTER
        return package["state"] == "QUARANTINED" and package.get("reason") == UNVERIFIED_REASON

    return [package for package in document["packages"] if is_open(package)]


@dataclass(frozen=True)
class QueueClaim:
    package_id: str
    content: PreparedFeedContent
    expires_at: datetime
    approval_status: str | None = None


def _now(value: datetime | None) -> datetime:
    timestamp = value or datetime.now(timezone.utc)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Queue time must be timezone-aware")
    return timestamp.astimezone(timezone.utc)


class PreparedFeedQueue:
    def __init__(self, directory: Path | str):
        self.directory = Path(directory).resolve()
        self.manifest = self.directory / "queue.json"

    @contextmanager
    def _lock(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        lock_path = self.directory / ".queue.lock"
        if lock_path.is_symlink():
            raise RuntimeError("Queue lock must not be a symlink")
        with lock_path.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("Prepared queue is owned by another process") from error
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _load(self) -> dict:
        if not self.manifest.exists():
            return {"schema_version": 1, "packages": []}
        if self.manifest.is_symlink() or self.manifest.stat().st_size > MAX_MANIFEST_BYTES:
            raise RuntimeError("Prepared queue manifest is unsafe")
        document = json.loads(self.manifest.read_text(encoding="utf-8"))
        return self.validate_document(document)

    @staticmethod
    def validate_document(document: object) -> dict:
        if (not isinstance(document, dict) or document.get("schema_version") != 1
                or document.get("payload_sha256") != payload_digest(document)
                or not isinstance(document.get("packages"), list)
                or not 1 <= len(document["packages"]) <= MAX_MANIFEST_PACKAGES):
            raise RuntimeError("Prepared queue manifest failed validation")
        seen = set()
        for package in document["packages"]:
            if not isinstance(package, dict):
                raise RuntimeError("Invalid prepared queue entry")
            identifier = package.get("id")
            try:
                valid_id = str(UUID(identifier, version=4)) == identifier
            except (ValueError, TypeError, AttributeError):
                valid_id = False
            if (not valid_id or identifier in seen
                    or package.get("state") not in {"READY", "CLAIMED", "CONSUMED", "QUARANTINED"}
                    or not isinstance(package.get("content"), dict)
                    or package.get("content_sha256") != hashlib.sha256(canonical_bytes(package["content"])).hexdigest()):
                raise RuntimeError("Invalid or conflicting prepared package")
            seen.add(identifier)
            if package["state"] in {"CLAIMED", "CONSUMED"} and not isinstance(package.get("owner"), str):
                raise RuntimeError("Prepared package has no recorded owner")
        return document

    def _write(self, document: dict) -> None:
        encoded = canonical_bytes(seal(document))
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise ValueError("Prepared queue manifest exceeds its bound")
        fd, path = tempfile.mkstemp(prefix=".queue-write-", dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(path, self.manifest)
            directory_fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def _asset_path(self, package_id: str, relative: str) -> Path:
        if not isinstance(relative, str):
            raise ValueError("Invalid prepared asset path")
        path = self.directory / relative
        if (Path(relative).is_absolute() or ".." in Path(relative).parts
                or path.parent != self.directory / package_id or path.is_symlink()
                or path.parent.is_symlink() or not path.resolve().is_relative_to(self.directory)):
            raise ValueError("Prepared asset escaped package ownership")
        return path

    def _content(self, package: dict) -> PreparedFeedContent:
        content = package["content"]
        assets = content.get("assets")
        kind = content.get("content_kind", "legacy")
        if kind not in {"legacy", INFO_SLIDES_CONTENT_KIND}:
            raise ValueError("Unsupported prepared content kind")
        if (kind == INFO_SLIDES_CONTENT_KIND) != bool(content.get("info_slides")):
            raise ValueError("Info slides and their content kind must come together")
        if not isinstance(assets, list) or not 1 <= len(assets) <= INSTAGRAM_API_MAX_CAROUSEL_ITEMS:
            raise ValueError("Invalid prepared asset list")
        paths = []
        for asset in assets:
            path = self._asset_path(package["id"], asset["path"])
            if not path.is_file() or path.stat().st_size > 8_000_000:
                raise ValueError("Prepared media is missing or oversized")
            if hashlib.sha256(path.read_bytes()).hexdigest() != asset["sha256"]:
                raise ValueError("Prepared media digest mismatch")
            if not inspect_instagram_image_publishability(str(path)).publishable:
                raise ValueError("Prepared media is not Instagram-compatible")
            paths.append(str(path))
        result = PreparedFeedContent(
            content["publication_format"], tuple(content["artworks"]), tuple(paths), content["caption"],
            alt_text=content.get("alt_text"), publication_metadata=content.get("publication_metadata", {}),
            theme_id=content.get("theme_id"), theme_family=content.get("theme_family"),
            carousel_format=content.get("carousel_format"),
            info_slides=tuple(content.get("info_slides") or ()),
        )
        ids = [require_canonical_artwork_id(identifier) for identifier in result.publication_ids]
        if len(ids) != len(set(ids)):
            raise ValueError("Prepared content repeats an artwork")
        if any(art.get("is_public_domain") is not True or art.get("rights_status") not in CONFIRMED_RIGHTS_STATUSES
               for art in result.artworks):
            raise ValueError("Prepared content requires confirmed source rights")
        return result

    def _build_package_dict(
        self,
        prepared: PreparedFeedContent,
        *,
        package_id: str,
        timestamp: datetime,
        ttl_hours: int,
    ) -> tuple[dict, PreparedFeedContent]:
        workdir = self.directory / package_id
        workdir.mkdir()
        try:
            assets = []
            for index, source in enumerate(prepared.media_paths):
                path = workdir / f"media-{index}.jpg"
                if Path(source).resolve() != path.resolve():
                    shutil.copyfile(source, path)
                assets.append({"path": f"{package_id}/{path.name}",
                               "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
            data = {"publication_format": prepared.publication_format,
                    "artworks": [{key: value for key, value in art.items() if key in ARTWORK_FIELDS}
                                 for art in prepared.artworks],
                    "assets": assets, "caption": prepared.caption, "alt_text": prepared.alt_text,
                    "publication_metadata": prepared.publication_metadata,
                    "theme_id": prepared.theme_id, "theme_family": prepared.theme_family,
                    "carousel_format": prepared.carousel_format}
            if prepared.info_slides:  # only then, so packages without one keep their digest
                # Its own kind: code from before info slides rejects the package ("Unsupported
                # prepared content kind") instead of reading slides == works + 1 as a composite cover.
                data["content_kind"] = INFO_SLIDES_CONTENT_KIND
                data["info_slides"] = [dict(entry) for entry in prepared.info_slides]
            package = {"id": package_id, "state": "READY", "owner": None, "reason": None,
                       "created_at": utc_timestamp(timestamp),
                       "expires_at": utc_timestamp(timestamp + timedelta(hours=ttl_hours)),
                       "content": data, "content_sha256": hashlib.sha256(canonical_bytes(data)).hexdigest()}
            validated = self._content(package)
            return package, validated
        except Exception:
            shutil.rmtree(workdir, ignore_errors=True)
            raise

    def enqueue_package(
        self,
        prepared: PreparedFeedContent,
        *,
        now: datetime | None = None,
        ttl_hours: int = MAX_PACKAGE_AGE_HOURS,
    ) -> str:
        """Append one validated READY package into the local queue without resetting existing entries."""
        timestamp = _now(now)
        if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, int) or not 1 <= ttl_hours <= MAX_PACKAGE_AGE_HOURS:
            raise ValueError("Prepared content expiry is outside the allowed package age")
        with self._lock():
            document = self._load()
            packages = list(document.get("packages", []))
            package_id = str(uuid4())
            package, validated = self._build_package_dict(
                prepared,
                package_id=package_id,
                timestamp=timestamp,
                ttl_hours=ttl_hours,
            )
            try:
                studio_id = (prepared.publication_metadata or {}).get("studio_package_id")
                retained: list[dict] = []
                for existing in packages:
                    existing_studio_id = (
                        existing.get("content", {})
                        .get("publication_metadata", {})
                        .get("studio_package_id")
                    )
                    if (
                        studio_id
                        and existing.get("state") == "READY"
                        and existing_studio_id == studio_id
                    ):
                        continue
                    retained.append(existing)
                active_ids = {
                    require_canonical_artwork_id(art["id"])
                    for item in retained
                    if item.get("state") in {"READY", "CLAIMED"}
                    for art in item.get("content", {}).get("artworks", [])
                }
                if active_ids.intersection(validated.publication_ids):
                    raise ValueError("Prepared queue already contains an active package with this artwork")
                while len(retained) >= MAX_MANIFEST_PACKAGES:
                    terminal_idx = next(
                        (
                            idx
                            for idx, item in enumerate(retained)
                            if item.get("state") in {"CONSUMED", "QUARANTINED"}
                        ),
                        None,
                    )
                    if terminal_idx is None:
                        raise ValueError("Prepared queue active capacity reached")
                    retained.pop(terminal_idx)
                retained.append(package)
                self._write({"schema_version": 1, "packages": retained})
                return package_id
            except Exception:
                shutil.rmtree(self.directory / package_id, ignore_errors=True)
                raise

    def build(self, *, target: int, first_format: str,
              prepare: Callable[[str, Path, set[str]], PreparedFeedContent],
              now: datetime | None = None, ttl_hours: int = MAX_PACKAGE_AGE_HOURS) -> None:
        timestamp = _now(now)
        if isinstance(target, bool) or not isinstance(target, int) or not 3 <= target <= MAX_QUEUE_PACKAGES:
            raise ValueError("Prepare between 3 and 5 Feed packages")
        if first_format not in {"single", "carousel"}:
            raise ValueError("Unsupported starting Feed format")
        if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, int) or not 1 <= ttl_hours <= MAX_PACKAGE_AGE_HOURS:
            raise ValueError("Prepared content expiry is outside the allowed package age")
        with self._lock():
            if self.manifest.exists():
                raise FileExistsError("Use a new directory; existing queue evidence is preserved")
            packages, excluded = [], set()
            format_name = first_format
            for _ in range(target):
                package_id = str(uuid4())
                workdir = self.directory / package_id
                workdir.mkdir()
                prepared = prepare(format_name, workdir, set(excluded))
                if prepared.publication_format != format_name:
                    raise ValueError("Preparation returned the wrong Feed format")
                assets = []
                for index, source in enumerate(prepared.media_paths):
                    path = workdir / f"media-{index}.jpg"
                    if Path(source).resolve() != path.resolve():
                        shutil.copyfile(source, path)
                    assets.append({"path": f"{package_id}/{path.name}",
                                   "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
                data = {"publication_format": prepared.publication_format,
                        "artworks": [{key: value for key, value in art.items() if key in ARTWORK_FIELDS}
                                     for art in prepared.artworks],
                        "assets": assets, "caption": prepared.caption, "alt_text": prepared.alt_text,
                        "publication_metadata": prepared.publication_metadata,
                        "theme_id": prepared.theme_id, "theme_family": prepared.theme_family,
                        "carousel_format": prepared.carousel_format}
                package = {"id": package_id, "state": "READY", "owner": None, "reason": None,
                           "created_at": utc_timestamp(timestamp),
                           "expires_at": utc_timestamp(timestamp + timedelta(hours=ttl_hours)),
                           "content": data, "content_sha256": hashlib.sha256(canonical_bytes(data)).hexdigest()}
                validated = self._content(package)
                if any(identifier in excluded for identifier in validated.publication_ids):
                    raise ValueError("Prepared queue repeats an earlier artwork")
                excluded.update(validated.publication_ids)
                packages.append(package)
                format_name = "single" if format_name == "carousel" else "carousel"
            self._write({"schema_version": 1, "packages": packages})

    def status(self) -> list[dict]:
        return [{"id": package["id"], "publication_format": package["content"]["publication_format"],
                 **({"content_kind": "story"} if package["content"].get("content_kind") == "story" else {}),
                 "state": package["state"], "reason": package["reason"], "created_at": package["created_at"],
                 "expires_at": package["expires_at"], "owner": package.get("owner")}
                for package in self._load()["packages"]]

    def claim(self, expected_format: str, *, protected_ids: set[str], owner: str,
              now: datetime | None = None,
              rights_revalidator: Callable[[PreparedFeedContent], bool] | None = None,
              content_filter: Callable[[PreparedFeedContent], bool] | None = None,
              manifest_filter: Callable[[dict], bool] | None = None) -> QueueClaim | None:
        timestamp = _now(now)
        if expected_format not in {"single", "carousel"} or not isinstance(owner, str) or not owner.strip():
            raise ValueError("Queue claim requires a Feed format and owner")
        with self._lock():
            document = self._load()
            changed = False
            for package in document["packages"]:
                if package["state"] != "READY" or package["content"]["publication_format"] != expected_format:
                    continue
                if manifest_filter is not None and not manifest_filter(package):
                    continue
                created, expiry = parse_aware_timestamp(package["created_at"]), parse_aware_timestamp(package["expires_at"])
                reason = None
                if created is None or expiry is None or created > timestamp or expiry <= created or expiry-created > timedelta(hours=MAX_PACKAGE_AGE_HOURS):
                    reason = "invalid_age"
                elif timestamp >= expiry:
                    reason = "expired"
                else:
                    try:
                        content = self._content(package)
                        if content_filter is not None and not content_filter(content):
                            continue
                        if any(identifier in protected_ids for identifier in content.publication_ids):
                            reason = "protected_artwork"
                        elif rights_revalidator is not None and not rights_revalidator(content):
                            reason = "fresh_rights_unconfirmed"
                    except (OSError, ValueError, KeyError, TypeError):
                        reason = "invalid_content"
                if reason:
                    package.update(state="QUARANTINED", reason=reason)
                    changed = True
                    continue
                package.update(state="CLAIMED", owner=owner, reason=None, claimed_at=utc_timestamp(timestamp))
                self._write(document)
                return QueueClaim(
                    package["id"],
                    content,
                    expiry,
                    approval_status=package_approval_status(content),
                )
            if changed:
                self._write(document)
            return None

    def claim_approved_or_fallback(
        self,
        *,
        protected_ids: set[str],
        owner: str,
        now: datetime | None = None,
        rights_revalidator: Callable[[PreparedFeedContent], bool] | None = None,
    ) -> QueueClaim | None:
        """Claim next approved carousel; fall back to pre-vetted safe_fallback; never claim drafts."""
        for target_status in ALLOWED_SCHEDULED_APPROVAL_STATUSES:
            claim = self.claim(
                "carousel",
                protected_ids=protected_ids,
                owner=owner,
                now=now,
                rights_revalidator=rights_revalidator,
                manifest_filter=lambda pkg, expected=target_status: (
                    manifest_approval_status(pkg) == expected
                ),
                content_filter=lambda content, expected=target_status: (
                    package_approval_status(content) == expected
                ),
            )
            if claim is not None:
                return QueueClaim(
                    claim.package_id,
                    claim.content,
                    claim.expires_at,
                    approval_status=target_status,
                )
        return None

    def finish(self, package_id: str, *, owner: str, successful: bool, reason: str | None = None) -> None:
        """Close a claim. A failure is unverified unless the caller proved a narrower ``reason``."""
        if reason is not None and (successful or reason not in FAILED_CLAIM_REASONS):
            raise ValueError("Unsupported prepared package outcome reason")
        with self._lock():
            document = self._load()
            package = next((item for item in document["packages"] if item["id"] == package_id), None)
            if package is None or package["state"] != "CLAIMED" or package["owner"] != owner:
                raise RuntimeError("Prepared package ownership does not match")
            package.update(state="CONSUMED" if successful else "QUARANTINED",
                           reason="confirmed_publication" if successful else reason or UNVERIFIED_REASON)
            self._write(document)

    def settle(self, outcome: Callable[[tuple[str, ...]], str], *, now: datetime | None = None) -> dict[str, list[str]]:
        """Close open outcomes that the publication history now proves; leave the rest untouched.

        ``outcome`` maps a package's artwork ids to ``published``, ``not_published`` or
        ``unknown`` (``history_tracker.publication_outcome``).
        """
        timestamp = _now(now)
        settled: dict[str, list[str]] = {"published": [], "not_published": []}
        with self._lock():
            document = self._load()
            for package in unsettled_packages(document, timestamp):
                if package["state"] == "CLAIMED" and parse_aware_timestamp(package.get("claimed_at")) is None:
                    continue  # its age is unknown, so a publisher may still hold it
                result = outcome(tuple(str(art["id"]) for art in package["content"]["artworks"]))
                if result == "published" and isinstance(package.get("owner"), str):
                    package.update(state="CONSUMED", reason="confirmed_publication")
                elif result == "not_published":
                    package.update(state="QUARANTINED", reason=NOT_PUBLISHED_REASON)
                else:
                    continue
                settled[result].append(manifest_studio_package_id(package) or package["id"])
            if settled["published"] or settled["not_published"]:
                self._write(document)
        return settled

    def withdraw(self, package_id: str, *, now: datetime | None = None) -> dict:
        """Withdraw a READY package so it is never claimed or published.

        ``package_id`` matches either the queue entry id or the Studio package id recorded in
        its publication metadata. Matching READY entries become QUARANTINED with reason
        ``withdrawn`` (kept as evidence; the manifest may never be empty). The call refuses,
        without writing, when any match is CLAIMED, CONSUMED or has an unverified publication
        outcome, because that copy may already be on Instagram. An id that is not queued, or
        is already withdrawn, is a no-op. Writes go through the queue's own lock (local flock,
        R2 etag CAS), so a concurrent claim either wins first (refused here) or sees the
        withdrawal.
        """
        if not isinstance(package_id, str) or not package_id.strip():
            raise ValueError("Queue withdraw requires a package id")
        timestamp = _now(now)
        with self._lock():
            document = self._load()
            matches = [item for item in document["packages"]
                       if item.get("id") == package_id or manifest_studio_package_id(item) == package_id]
            published = [item for item in matches
                         if item.get("state") in {"CLAIMED", "CONSUMED"}
                         or (item.get("state") == "QUARANTINED" and item.get("reason") == UNVERIFIED_REASON)]
            if published:
                states = ", ".join(sorted({f"{item['state']}:{item.get('reason') or '-'}" for item in published}))
                raise QueueWithdrawRefused(
                    f"Queue package {package_id} is already claimed or published ({states}); it cannot be withdrawn"
                )
            ready = [item for item in matches if item.get("state") == "READY"]
            already = [item["id"] for item in matches
                       if item.get("state") == "QUARANTINED" and item.get("reason") == WITHDRAWN_REASON]
            if ready:
                for item in ready:
                    item.update(state="QUARANTINED", reason=WITHDRAWN_REASON, owner=None,
                                withdrawn_at=utc_timestamp(timestamp))
                self._write(document)
            return {"withdrawn": [item["id"] for item in ready], "already_withdrawn": already}
