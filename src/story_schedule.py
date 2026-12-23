"""Publish an approved Story plan on time, one Story per run.

The plan and its images live in the private state bucket under ``stories/``. A run publishes the
newest Story whose time has come and that nobody has claimed. The claim is a create-only write made
right before ``media_publish``, so two runs, a GitHub rerun or a crash can never post a Story
twice: after the claim it is never tried again, whatever the outcome.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image

from src import instagram_poster, instagram_stories
from src.instagram_stories import StoryError
from src.publication_state import StateConfiguration

logger = logging.getLogger(__name__)

PLAN_KEY = "stories/plan.json"
IMAGE_PREFIX = "stories/images"
RESULT_PREFIX = "stories/results"
LATE_LIMIT = timedelta(hours=3)  # later than this a Story is skipped, never posted in a burst
_ID = re.compile(r"[A-Za-z0-9_.-]{1,120}")
_SHA = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class PlannedStory:
    work_id: str
    at: datetime
    sha256: str
    title: str

    @property
    def image_key(self) -> str:
        return f"{IMAGE_PREFIX}/{self.sha256}.jpg"

    @property
    def result_key(self) -> str:
        return f"{RESULT_PREFIX}/{self.at.astimezone(timezone.utc):%Y%m%dT%H%MZ}.json"


def parse_plan(raw: bytes) -> list[PlannedStory]:
    """Validate a plan: aware times, one Story per time, sorted."""
    try:
        stories = [PlannedStory(row["id"], datetime.fromisoformat(row["at"]), row["sha256"], row["title"])
                   for row in json.loads(raw)]
    except (ValueError, KeyError, TypeError) as error:
        raise StoryError(f"The Story plan is malformed ({type(error).__name__}).") from None
    for story in stories:
        if story.at.tzinfo is None or not _ID.fullmatch(story.work_id) or not _SHA.fullmatch(story.sha256):
            raise StoryError(f"The Story plan has an invalid entry: {story.work_id!r}.")
    if not stories or len({story.result_key for story in stories}) != len(stories):
        raise StoryError("The Story plan is empty or has two Stories at the same time.")
    return sorted(stories, key=lambda story: story.at)


def plan_code(raw: bytes) -> str:
    """Approval code of a plan; the plan holds every image's hash, so it covers the images too."""
    return hashlib.sha256(raw).hexdigest()[:instagram_stories.CONFIRM_LENGTH]


def _error_code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


class StoryStore:
    """The few state-bucket operations Stories need, all under ``stories/``."""

    def __init__(self, configuration: StateConfiguration | None = None, client: Any | None = None):
        self.configuration = configuration or StateConfiguration.from_environment()
        self.client = client or boto3.client(
            "s3", endpoint_url=f"https://{self.configuration.account_id}.r2.cloudflarestorage.com",
            aws_access_key_id=self.configuration.access_key,
            aws_secret_access_key=self.configuration.secret_key,
            region_name="auto", config=instagram_stories.UPLOAD_CONFIG)

    def read(self, key: str) -> bytes | None:
        """The object's bytes, or None only when it certainly does not exist."""
        try:
            return self.client.get_object(Bucket=self.configuration.bucket, Key=key)["Body"].read()
        except ClientError as error:
            if _error_code(error) == "NoSuchKey":
                return None
            raise StoryError(f"{key} could not be read ({_error_code(error)}).") from None
        except (BotoCoreError, OSError) as error:
            raise StoryError(f"{key} could not be read ({type(error).__name__}).") from None

    def write(self, key: str, body: bytes, content_type: str = "application/json", *, create_only: bool = False) -> None:
        try:
            self.client.put_object(Bucket=self.configuration.bucket, Key=key, Body=body, ContentType=content_type,
                                   **({"IfNoneMatch": "*"} if create_only else {}))
        except ClientError as error:
            raise StoryError(f"{key} could not be written ({_error_code(error)}).") from None
        except (BotoCoreError, OSError) as error:
            raise StoryError(f"{key} could not be written ({type(error).__name__}).") from None

    def keys(self, prefix: str) -> list[str]:
        keys, token = [], None
        while True:
            try:
                page = self.client.list_objects_v2(
                    Bucket=self.configuration.bucket, Prefix=prefix, **({"ContinuationToken": token} if token else {}))
            except ClientError as error:
                raise StoryError(f"{prefix} could not be listed ({_error_code(error)}).") from None
            except (BotoCoreError, OSError) as error:
                raise StoryError(f"{prefix} could not be listed ({type(error).__name__}).") from None
            keys += [item["Key"] for item in page.get("Contents", ())]
            token = page.get("NextContinuationToken")
            if not token:
                return sorted(keys)

    def signed_url(self, key: str) -> str:
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.configuration.bucket, "Key": key},
            ExpiresIn=instagram_stories.STAGED_URL_SECONDS)

    def plan(self) -> list[PlannedStory]:
        raw = self.read(PLAN_KEY)
        return parse_plan(raw) if raw is not None else []

    def result(self, story: PlannedStory) -> dict[str, Any] | None:
        raw = self.read(story.result_key)
        return json.loads(raw) if raw is not None else None

    def record(self, story: PlannedStory, state: str, *, create_only: bool = False, **details: Any) -> None:
        row = {"id": story.work_id, "at": story.at.isoformat(), "sha256": story.sha256, "state": state,
               "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **details}
        self.write(story.result_key, json.dumps(row, ensure_ascii=False).encode(), create_only=create_only)


def _checked_image(raw: bytes | None, story: PlannedStory) -> bytes:
    if raw is None or hashlib.sha256(raw).hexdigest() != story.sha256:
        raise StoryError(f"The image of {story.work_id} is missing or is not the approved one.")
    with Image.open(io.BytesIO(raw)) as image:
        if image.format != "JPEG" or image.size != (instagram_stories.WIDTH, instagram_stories.HEIGHT):
            raise StoryError(f"The image of {story.work_id} is not a 1080x1920 JPEG.")
    return raw


def upload_plan(plan_path: Path, confirm: str, store: StoryStore) -> int:
    """Store an approved plan. Images go first, so a stored plan never points at a missing one."""
    raw = plan_path.read_bytes()
    stories = parse_plan(raw)
    if confirm != plan_code(raw):
        raise StoryError("The approval code does not match this plan; show the owner the current plan.")
    for story in stories:
        path = plan_path.parent / f"{story.work_id}.jpg"
        image = _checked_image(path.read_bytes() if path.is_file() else None, story)
        if store.read(story.image_key) != image:
            store.write(story.image_key, image, "image/jpeg")
    store.write(PLAN_KEY, raw)
    return len(stories)


def due_story(store: StoryStore, now: datetime) -> PlannedStory | None:
    """The newest Story inside its time window that has no claim yet."""
    for story in reversed(store.plan()):
        if story.at <= now < story.at + LATE_LIMIT:
            return story if store.result(story) is None else None
    return None


def publish_due(store: StoryStore, now: datetime, *, account_id: str, access_token: str,
                dry_run: bool = False) -> tuple[PlannedStory, str | None] | None:
    """Publish at most one Story. Errors before the claim leave it for the next run."""
    story = due_story(store, now)
    if story is None:
        return None
    _checked_image(store.read(story.image_key), story)
    if dry_run:
        return story, None
    claimed: list[str] = []

    def claim(container_id: str, _children: tuple[str, ...]) -> None:
        store.record(story, "publishing", create_only=True, container_id=container_id)
        claimed.append(container_id)

    try:
        media_id = instagram_poster.post_story_to_instagram_graph_api(
            store.signed_url(story.image_key), account_id, access_token, before_publish=claim)
    except instagram_poster.InstagramAPIError as error:
        if claimed:
            unknown = isinstance(error, instagram_poster.InstagramPublishAmbiguousError)
            store.record(story, "unknown" if unknown else "failed",
                         container_id=claimed[0], error=type(error).__name__)
        raise
    store.record(story, "published", container_id=claimed[0], media_id=media_id)
    return story, media_id


def plan_status(store: StoryStore, now: datetime) -> list[tuple[PlannedStory, str]]:
    """Every planned Story with its state: waiting, due, missed or the recorded outcome."""
    rows = []
    for story in store.plan():
        result = store.result(story) if story.at <= now else None
        if result:
            state = result["state"]
        elif story.at > now:
            state = "waiting"
        else:
            state = "due" if now < story.at + LATE_LIMIT else "missed"
        rows.append((story, state))
    return rows
