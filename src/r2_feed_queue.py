"""Private prepared packages shared by ephemeral runners, fenced by manifest CAS.

Claims have no expiring lease: a crashed/uncertain owner remains quarantined
operationally until reviewed. Publication authorization remains in safety state.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from src.feed_queue import (
    ALLOWED_SCHEDULED_APPROVAL_STATUSES,
    APPROVED_APPROVAL_STATUS,
    MAX_MANIFEST_BYTES,
    MAX_MANIFEST_PACKAGES,
    MAX_PACKAGE_AGE_HOURS,
    NOT_PUBLISHED_REASON,
    SAFE_FALLBACK_APPROVAL_STATUS,
    WITHDRAWN_REASON,
    PreparedFeedQueue,
    _now,
    manifest_approval_status,
    manifest_studio_package_id,
    package_approval_status,
    unsettled_packages,
)
from src.feed_cadence import FEED_POSTS_PER_DAY
from src.models import require_canonical_artwork_id
from src.time_utils import parse_aware_timestamp
from src import publication_state
from src.publication_state import StateConfiguration, canonical_bytes, seal

QUEUE_PREFIX = "feed-queue/v1"
MANIFEST_KEY = f"{QUEUE_PREFIX}/manifest.json"
MAX_ASSET_BYTES = 8_000_000
# Reads are idempotent, so a timeout or 5xx is retried after these pauses (seconds).
# Writes never are: botocore retries stay off (publication_state._S3_CONFIG) and
# _put reports an uncertain outcome instead.
READ_RETRY_DELAYS = (2.0, 5.0)
_TRANSIENT_ERROR_CODES = frozenset({"InternalError", "ServiceUnavailable", "SlowDown",
                                    "RequestTimeout", "Throttling", "ThrottlingException"})

__all__ = [
    "ALLOWED_SCHEDULED_APPROVAL_STATUSES",
    "APPROVED_APPROVAL_STATUS",
    "MANIFEST_KEY",
    "MAX_ASSET_BYTES",
    "QUEUE_PREFIX",
    "R2PreparedFeedQueue",
    "SAFE_FALLBACK_APPROVAL_STATUS",
    "manifest_approval_status",
    "package_approval_status",
]


class _TransientReadError(RuntimeError):
    """A read that failed for a reason a later attempt may not repeat."""


def _transient_client_error(error: ClientError) -> bool:
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    code = error.response.get("Error", {}).get("Code")
    return (isinstance(status, int) and status >= 500) or code in _TRANSIENT_ERROR_CODES


class R2PreparedFeedQueue(PreparedFeedQueue):
    manifest_key = MANIFEST_KEY
    read_retry_delays = READ_RETRY_DELAYS

    def __init__(self, directory: Path | str, *, config: StateConfiguration | None = None, client=None):
        super().__init__(directory)
        if config is not None and client is not None:
            self.config, self.client = config, client
        else:
            store = publication_state.PublicationStateStore(config=config, client=client)
            self.config, self.client = store.config, store.client
        self._snapshot = None
        self._etag = None

    def _read_object(self, key: str, maximum: int, *, allow_missing: bool = False):
        for delay in (*self.read_retry_delays, None):
            try:
                return self._read_object_once(key, maximum, allow_missing=allow_missing)
            except _TransientReadError:
                if delay is None:
                    raise
                time.sleep(delay)

    def _read_object_once(self, key: str, maximum: int, *, allow_missing: bool = False):
        try:
            response = self.client.get_object(Bucket=self.config.bucket, Key=key)
        except ClientError as error:
            if allow_missing and error.response.get("Error", {}).get("Code") == "NoSuchKey":
                return None, None
            kind = _TransientReadError if _transient_client_error(error) else RuntimeError
            raise kind("Prepared R2 object is unreadable") from error
        except (BotoCoreError, OSError) as error:
            raise _TransientReadError("Prepared R2 object is unreadable") from error
        body = response.get("Body")
        try:
            headers = response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
            if "Expiration" in response or any(str(name).lower() == "x-amz-expiration" for name in headers):
                raise RuntimeError("Prepared R2 object has an expiration policy")
            etag = response.get("ETag")
            if not isinstance(etag, str) or len(etag) < 3 or not etag.startswith('"') or not etag.endswith('"'):
                raise RuntimeError("Prepared R2 object has no strong ETag")
            length = response.get("ContentLength")
            if length is not None and (type(length) is not int or not 0 <= length <= maximum):
                raise RuntimeError("Prepared R2 object exceeds its size bound")
            data = body.read(maximum + 1)
            if not isinstance(data, bytes) or len(data) > maximum:
                raise RuntimeError("Prepared R2 object exceeds its size bound")
            return data, etag
        except (BotoCoreError, OSError) as error:
            raise _TransientReadError("Prepared R2 object read failed") from error
        finally:
            if body is not None:
                body.close()

    def _read_manifest(self):
        data, etag = self._read_object(self.manifest_key, MAX_MANIFEST_BYTES, allow_missing=True)
        if data is None:
            return {"schema_version": 1, "packages": []}, None
        try:
            document = self.validate_document(json.loads(data))
        except (ValueError, TypeError, KeyError) as error:
            raise RuntimeError("Prepared R2 manifest failed validation") from error
        return document, etag

    def _load(self):
        return copy.deepcopy(self._snapshot) if self._snapshot is not None else self._read_manifest()[0]

    @contextmanager
    def _lock(self):
        if self._snapshot is not None:
            raise RuntimeError("Prepared R2 operation is already active")
        self._snapshot, self._etag = self._read_manifest()
        try:
            yield
        finally:
            self._snapshot, self._etag = None, None

    def _put(self, key: str, data: bytes, *, etag: str | None, content_type: str):
        condition = {"IfMatch": etag} if etag is not None else {"IfNoneMatch": "*"}
        try:
            self.client.put_object(Bucket=self.config.bucket, Key=key, Body=data,
                                   ContentType=content_type, **condition)
        except ClientError as error:
            if (error.response.get("Error", {}).get("Code") in {"PreconditionFailed", "412"}
                    or error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 412):
                raise RuntimeError("Prepared R2 ownership conflict") from error
            raise RuntimeError("Prepared R2 write outcome is uncertain; do not retry") from error
        except (BotoCoreError, OSError) as error:
            raise RuntimeError("Prepared R2 write outcome is uncertain; do not retry") from error

    def _write(self, document: dict):
        if self._snapshot is None:
            raise RuntimeError("Prepared R2 mutation requires an observed snapshot")
        encoded = canonical_bytes(seal(document))
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise ValueError("Prepared R2 manifest exceeds its bound")
        self.validate_document(json.loads(encoded))
        self._put(self.manifest_key, encoded, etag=self._etag, content_type="application/json")
        observed, etag = self._read_manifest()
        if canonical_bytes(observed) != encoded:
            raise RuntimeError("Prepared R2 read-after-write is uncertain; do not retry")
        self._snapshot, self._etag = observed, etag

    def _content(self, package: dict):
        assets = package["content"].get("assets")
        if not isinstance(assets, list) or not 1 <= len(assets) <= 10:  # Meta's carousel limit; stories too
            raise ValueError("Invalid prepared R2 asset list")
        for asset in assets:
            path = self._asset_path(package["id"], asset["path"])
            key = f"{QUEUE_PREFIX}/packages/{asset['path']}"
            data, _ = self._read_object(key, MAX_ASSET_BYTES)
            if hashlib.sha256(data).hexdigest() != asset["sha256"]:
                raise ValueError("Prepared R2 media digest mismatch")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return super()._content(package)

    def build(self, **kwargs):
        raise RuntimeError("Build a local validated batch, then install it explicitly")

    def refill_status(self, *, now: datetime | None = None) -> dict:
        """Advisory manifest-only check; never repair, rearm or upload anything."""
        document, _ = self._read_manifest()
        return self._replacement_status(document, _now(now))

    @staticmethod
    def _replacement_status(document: dict, timestamp: datetime) -> dict:
        packages = document['packages']
        if any(item['state'] == 'CLAIMED' for item in packages):
            return {'refill_needed': False, 'reason': 'CLAIMED_PRESENT'}
        fresh = False
        expired = False
        for item in packages:
            if item['state'] != 'READY':
                continue
            created = parse_aware_timestamp(item.get('created_at'))
            expiry = parse_aware_timestamp(item.get('expires_at'))
            if (created is None or expiry is None or created > timestamp or expiry <= created
                    or expiry - created > timedelta(hours=MAX_PACKAGE_AGE_HOURS)
                    or item.get('owner') is not None):
                raise RuntimeError('Prepared R2 READY package has invalid age or ownership')
            fresh |= expiry > timestamp
            expired |= expiry <= timestamp
        if fresh:
            return {'refill_needed': False, 'reason': 'READY_PRESENT'}
        return {'refill_needed': True,
                'reason': 'EXPIRED' if expired else 'EXHAUSTED' if packages else 'EMPTY'}

    def stock_status(self, *, now: datetime | None = None, min_stock_days: int | None = None,
                     posts_per_day: int = FEED_POSTS_PER_DAY) -> dict:
        """Plan early additions without mutating active packages or downloading assets."""
        document, etag = self._read_manifest()
        return self._stock_status(document, etag, _now(now), min_stock_days=min_stock_days,
                                  posts_per_day=posts_per_day)

    @staticmethod
    def stock_days(ready: list[dict], timestamp: datetime, *, posts_per_day: int = 1) -> int:
        """Days of publishable stock at ``posts_per_day``, in claim (manifest) order.

        Only scheduled-approved packages count (drafts are never claimed). A package counts
        only when it is still fresh on the day it would be published, so stock that will
        expire in the queue does not hide a coming gap.
        """
        days = 0
        slot = 0
        for package in ready:
            if manifest_approval_status(package) not in ALLOWED_SCHEDULED_APPROVAL_STATUSES:
                continue
            expiry = parse_aware_timestamp(package.get('expires_at'))
            if expiry is None or expiry <= timestamp + timedelta(days=slot // posts_per_day):
                continue
            slot += 1
            days = slot // posts_per_day
        return days

    @staticmethod
    def _stock_status(document: dict, etag: str | None, timestamp: datetime, *,
                      min_stock_days: int | None = None, posts_per_day: int = 1) -> dict:
        """Read-only stock decision.

        ``min_stock_days=None`` keeps the legacy single/carousel refill rule (two or fewer
        READY packages). With a day threshold, refill is needed when fewer than that many
        days of approved stock remain (owner decision 2026-12-11: carousel-only daily Feed), and
        a claimed or unverified package is only listed under ``unsettled``.
        """
        packages = document['packages']
        # A package the owner withdrew is evidence only: its works may be packaged again
        # (rebuilt copy). Every other entry, published or quarantined, still excludes them.
        excluded = sorted({require_canonical_artwork_id(art['id'])
                           for p in packages
                           if not (p['state'] == 'QUARANTINED' and p.get('reason') == WITHDRAWN_REASON)
                           for art in p['content']['artworks']})
        unsettled = [manifest_studio_package_id(p) or p['id'] for p in unsettled_packages(document, timestamp)]
        blocked = {'queue_etag': etag, 'excluded_artwork_ids': excluded, 'unsettled': unsettled}
        if min_stock_days is None:
            replacement = R2PreparedFeedQueue._replacement_status(document, timestamp)
            if any(p['state'] == 'CLAIMED' for p in packages):
                return {**replacement, **blocked}
            safe_rejections = {'expired', 'invalid_age', 'protected_artwork', 'fresh_rights_unconfirmed',
                               'invalid_content', WITHDRAWN_REASON, NOT_PUBLISHED_REASON}
            if any(p['state'] == 'QUARANTINED' and p.get('reason') not in safe_rejections for p in packages):
                return {'refill_needed': False, 'reason': 'QUARANTINED_PRESENT', **blocked}
        else:
            # One open outcome must not stop daily production: its works stay excluded above and
            # new packages are appended beside it under the manifest's CAS.
            replacement = R2PreparedFeedQueue._replacement_status(
                {'packages': [p for p in packages if p['state'] != 'CLAIMED']}, timestamp)
        ready = [p for p in packages if p['state'] == 'READY'
                 and parse_aware_timestamp(p['expires_at']) > timestamp]
        formats = [p['content'].get('publication_format') for p in ready]
        if any(f not in {'single', 'carousel'} for f in formats):
            raise RuntimeError('Prepared stock has an invalid format')
        # Consecutive carousels are the normal daily Feed; only repeated singles break order.
        if any(a == b == 'single' for a, b in zip(formats, formats[1:])):
            return {'refill_needed': False, 'reason': 'RETAINED_FORMAT_ORDER_INVALID', **blocked}
        days = R2PreparedFeedQueue.stock_days(ready, timestamp, posts_per_day=posts_per_day)
        if min_stock_days is None:
            needed = len(ready) <= 2
            reason = ('LOW_STOCK' if ready else replacement['reason']) if needed else 'READY_PRESENT'
        else:
            needed = days < min_stock_days
            reason = ('LOW_STOCK_DAYS' if ready else replacement['reason']) if needed else 'READY_PRESENT'
        if min_stock_days is not None and formats and all(f == 'carousel' for f in formats):
            next_format = 'carousel'  # carousel-only daily Feed; the legacy batch keeps alternating
        elif formats:
            next_format = 'single' if formats[-1] == 'carousel' else 'carousel'
        else:
            next_format = None
        return {'refill_needed': needed,
                'reason': reason,
                'queue_etag': etag, 'ready_count': len(ready),
                'stock_days': days,
                'posts_per_day': posts_per_day,
                'min_stock_days': min_stock_days,
                'excluded_artwork_ids': excluded,
                'unsettled': unsettled,
                'first_retained_format': formats[0] if formats else None,
                'next_format': next_format}

    def replenish(self, local: PreparedFeedQueue, *, expected_etag: str | None,
                  now: datetime | None = None):
        """Archive terminal evidence, keep fresh READY bytes and append under one CAS."""
        return self._install(local, now=now, retain_ready=True, expected_etag=expected_etag)

    def install(self, local: PreparedFeedQueue, *, now: datetime | None = None):
        return self._install(local, now=now)

    def _install(self, local: PreparedFeedQueue, *, now: datetime | None = None,
                 retain_ready: bool = False, expected_etag: str | None = None):
        timestamp = _now(now)
        document = local._load()
        if not document["packages"]:
            raise ValueError("A prepared batch is required")
        # Validate the entire batch before any upload, not only its first entry.
        assets = []
        ids = set()
        previous_format = None
        for package in document["packages"]:
            created = parse_aware_timestamp(package.get("created_at"))
            expiry = parse_aware_timestamp(package.get("expires_at"))
            if (package["state"] != "READY" or package.get("owner") is not None
                    or created is None or expiry is None or created > timestamp or expiry <= timestamp
                    or expiry <= created or expiry - created > timedelta(hours=MAX_PACKAGE_AGE_HOURS)):
                raise ValueError("Prepared batch is expired or not fresh and READY")
            content = local._content(package)
            if previous_format == content.publication_format or ids.intersection(content.publication_ids):
                raise ValueError("Prepared batch must alternate and exclude repeated artwork")
            previous_format = content.publication_format
            ids.update(content.publication_ids)
            assets.extend((f"{QUEUE_PREFIX}/packages/{asset['path']}",
                           local._asset_path(package["id"], asset["path"]).read_bytes())
                          for asset in package["content"]["assets"])
        with self._lock():
            existing = self._load()
            retained = []
            if retain_ready:
                if self._etag != expected_etag:
                    raise RuntimeError('Prepared stock changed during acquisition')
                stock = self._stock_status(existing, self._etag, timestamp)
                if not stock['refill_needed']:
                    raise RuntimeError('Prepared stock is no longer eligible')
                retained = [copy.deepcopy(p) for p in existing['packages']
                            if p['state'] == 'READY' and parse_aware_timestamp(p['expires_at']) > timestamp]
                if len(retained) + len(document['packages']) > 5:
                    raise ValueError('Prepared stock exceeds five packages')
                if ids.intersection(stock['excluded_artwork_ids']):
                    raise ValueError('Prepared stock repeats an existing source')
                if retained and document['packages'][0]['content']['publication_format'] != stock['next_format']:
                    raise ValueError('Prepared stock does not continue format alternation')
            elif not self._replacement_status(existing, timestamp)['refill_needed']:
                raise RuntimeError("Prepared R2 batch contains unfinished packages")
            # Early stock archives the exact observed manifest, including expired entries.
            # Keep the legacy full-replacement expiry annotation unchanged.
            if not retain_ready:
                for item in existing["packages"]:
                    expiry = parse_aware_timestamp(item.get("expires_at"))
                    if item["state"] == "READY" and expiry is not None and expiry <= timestamp:
                        item.update(state="QUARANTINED", reason="expired")
            if existing["packages"]:
                archive = canonical_bytes(seal(existing))
                key = f"{QUEUE_PREFIX}/archives/{hashlib.sha256(archive).hexdigest()}.json"
                observed, _ = self._read_object(key, MAX_MANIFEST_BYTES, allow_missing=True)
                if observed is None:
                    self._put(key, archive, etag=None, content_type="application/json")
                elif observed != archive:
                    raise RuntimeError("Prepared R2 archive identity conflict")
            for key, data in assets:
                self._put(key, data, etag=None, content_type="image/jpeg")
            self._write({**document, "packages": retained + document["packages"]})

    def enqueue_package(
        self,
        local: PreparedFeedQueue,
        package_id: str,
        *,
        now: datetime | None = None,
    ) -> str:
        """Upload one validated READY local package and append it under CAS."""
        timestamp = _now(now)
        local_doc = local._load()
        package = next(
            (item for item in local_doc.get("packages", []) if item.get("id") == package_id),
            None,
        )
        if package is None:
            raise ValueError(f"Prepared package not found in local queue: {package_id}")
        created = parse_aware_timestamp(package.get("created_at"))
        expiry = parse_aware_timestamp(package.get("expires_at"))
        if (
            package.get("state") != "READY"
            or package.get("owner") is not None
            or created is None
            or expiry is None
            or created > timestamp
            or expiry <= timestamp
            or expiry <= created
            or expiry - created > timedelta(hours=MAX_PACKAGE_AGE_HOURS)
        ):
            raise ValueError("Prepared package is expired or not fresh and READY")
        content = local._content(package)
        assets = [
            (
                f"{QUEUE_PREFIX}/packages/{asset['path']}",
                local._asset_path(package["id"], asset["path"]).read_bytes(),
            )
            for asset in package["content"]["assets"]
        ]
        studio_id = (content.publication_metadata or {}).get("studio_package_id")

        with self._lock():
            existing = self._load()
            retained: list[dict] = []
            dropped = False
            for item in existing.get("packages", []):
                if item.get("id") == package_id:
                    raise ValueError(f"Prepared R2 package already exists: {package_id}")
                item_studio_id = (
                    item.get("content", {})
                    .get("publication_metadata", {})
                    .get("studio_package_id")
                )
                if studio_id and item.get("state") == "READY" and item_studio_id == studio_id:
                    dropped = True
                    continue
                retained.append(copy.deepcopy(item))

            active_ids = {
                require_canonical_artwork_id(art["id"])
                for item in retained
                if item.get("state") in {"READY", "CLAIMED"}
                for art in item.get("content", {}).get("artworks", [])
            }
            if active_ids.intersection(content.publication_ids):
                raise ValueError("Prepared R2 queue already contains an active package with this artwork")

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
                    raise ValueError("Prepared R2 queue active capacity reached")
                retained.pop(terminal_idx)
                dropped = True

            if dropped and existing.get("packages"):
                archive = canonical_bytes(seal(existing))
                archive_key = f"{QUEUE_PREFIX}/archives/{hashlib.sha256(archive).hexdigest()}.json"
                observed, _ = self._read_object(archive_key, MAX_MANIFEST_BYTES, allow_missing=True)
                if observed is None:
                    self._put(archive_key, archive, etag=None, content_type="application/json")
                elif observed != archive:
                    raise RuntimeError("Prepared R2 archive identity conflict")

            for key, data in assets:
                self._put(key, data, etag=None, content_type="image/jpeg")
            self._write({"schema_version": 1, "packages": retained + [copy.deepcopy(package)]})
        return package_id
