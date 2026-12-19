"""Instagram Stories on request: one artwork on a flat 1080x1920 ground, previewed, then published.

Stories are kept apart from the Feed on purpose. Staged files live under ``stories/`` because the
Feed refuses to publish when it finds an object it does not know under its own media prefix, and
nothing here reads or writes the publication history: a Story is gone after 24 hours, so it must
not use up a work the Feed may still post. Repeats are tracked in a small local ledger.
"""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import logging
import os
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import requests
from boto3.exceptions import S3UploadFailedError
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image, ImageCms, ImageDraw, ImageFont

from src import instagram_poster, r2_media

logger = logging.getLogger(__name__)

FONTS = Path(__file__).resolve().parents[1] / "assets" / "fonts"
SERIF = FONTS / "source-serif" / "SourceSerif4-Regular.otf"
SANS = FONTS / "source-sans" / "SourceSans3-Regular.otf"

WIDTH, HEIGHT = 1080, 1920
SAFE_TOP, SAFE_BOTTOM = 250, 340  # covered by the profile row and the reply box
MARGIN = 72
GAP = 56
TITLE_GAP = 14
NARROW_WORK = 640  # narrower than this, the label is centred under the work
MIN_WORK_SIDE = 700  # longest side on screen; below it the source image is too small
TITLE_SIZES = (62, 54, 46)
MAX_TITLE_LINES = 3
INK = (246, 242, 234)
INK_SOFT = (226, 222, 212)
DARK_GROUND, LIGHTER_GROUND = 50, 96
DARK_EDGE = 70  # mean luminance of the work's border

STAGING_PREFIX = "stories"
STAGED_URL_SECONDS = 3600
# The production Mac uploads at about 40 KB/s, so one attempt of 30 seconds is not enough.
# Repeating is safe: it happens before any Instagram call and writes the same key.
UPLOAD_CONFIG = r2_media.R2_CLIENT_CONFIG.merge(Config(
    signature_version="s3v4", read_timeout=90, retries={"total_max_attempts": 3, "mode": "standard"}))
CONFIRM_LENGTH = 8
OPEN_LICENSES = frozenset({"CC0-1.0", "PDM-1.0", "OPEN_ACCESS"})


class StoryError(RuntimeError):
    """A Story cannot be rendered or published; the message is safe to show."""


@dataclass(frozen=True)
class Work:
    canonical_id: str
    title: str
    artist: str
    date: str
    museum: str
    license: str
    image_url: str


# --- library -------------------------------------------------------------------------------

_COLUMNS = "canonical_id, title, artist_name, creation_date, museum_name, image_license, image_url"
_PLAIN_LETTERS = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "ı": "i", "æ": "ae", "œ": "oe", "ß": "ss"})


def _fold(text: object) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "").casefold().translate(_PLAIN_LETTERS))
    return "".join(char for char in plain if not unicodedata.combining(char))


def _query(db: Path, where: str, parameters: tuple[Any, ...]) -> list[Work]:
    if not db.is_file():
        raise StoryError(f"The artwork library is missing: {db}")
    connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        connection.create_function("fold", 1, _fold, deterministic=True)
        rows = connection.execute(
            f"SELECT {_COLUMNS} FROM normalized_artworks WHERE archive_tier = 'publish_ready' AND {where}",
            parameters,
        ).fetchall()
    finally:
        connection.close()
    return [Work(*(str(value or "").strip() for value in row)) for row in rows]


def search_works(db: Path, text: str, limit: int = 10) -> list[Work]:
    """Publish-ready works whose title and artist contain every word, accents ignored."""
    words = _fold(text).split()
    if not words:
        raise StoryError("Give at least one word of the title or the artist.")
    where = " AND ".join(["instr(fold(title || ' ' || COALESCE(artist_name, '')), ?) > 0"] * len(words))
    return _query(db, f"{where} ORDER BY curator_score DESC, canonical_id LIMIT ?", (*words, limit))


def load_work(db: Path, canonical_id: str) -> Work:
    works = _query(db, "canonical_id = ?", (canonical_id,))
    if not works:
        raise StoryError(f"{canonical_id} is not a publish-ready work in the library.")
    if works[0].license not in OPEN_LICENSES:
        raise StoryError(f"{canonical_id} needs a licence check first ({works[0].license or 'no licence'}).")
    return works[0]


# --- render --------------------------------------------------------------------------------

def _luminance(color: tuple[float, ...]) -> float:
    return 0.2126 * color[0] + 0.7152 * color[1] + 0.0722 * color[2]


def ground_color(work: Image.Image) -> tuple[int, int, int]:
    """A flat ground in the work's own hue, lighter when its border would melt into a dark one."""
    small = work.resize((64, 64), Image.Resampling.BOX)
    border = [small.getpixel((x, y)) for x in range(64) for y in range(64) if x in (0, 63) or y in (0, 63)]
    edge = sum(_luminance(pixel) for pixel in border) / len(border)
    mean = small.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    # The lighter ground keeps half the saturation, or it competes with a dark work.
    target, saturation = (LIGHTER_GROUND, 0.5) if edge < DARK_EDGE else (DARK_GROUND, 1.0)
    grey = sum(mean) / 3
    muted = [grey + (channel - grey) * saturation for channel in mean]
    scale = target / max(max(muted), 1)
    red, green, blue = (round(channel * scale) for channel in muted)
    return red, green, blue


def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


def _require_glyphs(text: str, font: ImageFont.FreeTypeFont) -> None:
    missing = bytes(font.getmask("\U0010fffe"))
    for char in set(text):
        if not char.isspace() and bytes(font.getmask(char)) == missing:
            raise StoryError(f"The label font has no glyph for {char!r}; give the text in Latin letters.")


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines = [""]
    for word in text.split():
        candidate = f"{lines[-1]} {word}".strip()
        if not lines[-1] or font.getlength(candidate) <= width:
            lines[-1] = candidate
        else:
            lines.append(word)
    return lines


def _label(work: Work, width: int = WIDTH - 2 * MARGIN,
           ) -> list[tuple[str, ImageFont.FreeTypeFont, tuple[int, int, int], int]]:
    """Label lines as (text, font, colour, line height), within the text width."""
    # Owner rule: viewer-facing copy carries no em dash.
    title, artist, date, museum = (
        " ".join(value.replace(" — ", ", ").replace("—", ", ").split())
        for value in (work.title, work.artist, work.date, work.museum)
    )
    if not title or not museum:
        raise StoryError("A Story label needs a title and a museum.")
    for size in TITLE_SIZES:
        font = _font(SERIF, size)
        lines = _wrap(title, font, width)
        if len(lines) <= MAX_TITLE_LINES and all(font.getlength(line) <= width for line in lines):
            break
    else:
        raise StoryError("The title is too long for a Story; give a shorter one with --title.")
    _require_glyphs(title, font)
    rows = [(line, font, INK, round(size * 1.2)) for line in lines]
    rows[-1] = (*rows[-1][:3], rows[-1][3] + TITLE_GAP)
    for text, size, color in ((", ".join(filter(None, (artist, date))), 38, INK), (museum, 32, INK_SOFT)):
        sans = _font(SANS, size)
        _require_glyphs(text, sans)
        rows += [(line, sans, color, round(size * 1.35)) for line in _wrap(text, sans, width) if line]
    return rows


def _open_rgb(path: Path) -> Image.Image:
    with Image.open(path) as source:
        source.load()
        profile = source.info.get("icc_profile")
        if profile:
            try:
                return ImageCms.profileToProfile(
                    source, ImageCms.ImageCmsProfile(io.BytesIO(profile)), ImageCms.createProfile("sRGB"),
                    outputMode="RGB")
            except (ImageCms.PyCMSError, OSError, ValueError):
                logger.warning("story_icc_profile_ignored file=%s", path.name)
        return source.convert("RGB")


def render_story(image_path: Path, work: Work) -> Image.Image:
    """The whole work, never cropped or enlarged, with its label inside the safe area."""
    art = _open_rgb(image_path)
    inner = WIDTH - 2 * MARGIN
    rows = _label(work)
    # The label wraps between the work's left edge and the margin, and its height limits the
    # work, so the two are settled together; text only grows here, so a few rounds are enough.
    for _ in range(4):
        available = HEIGHT - SAFE_TOP - SAFE_BOTTOM - GAP - sum(row[3] for row in rows)
        scale = min(WIDTH / art.width, available / art.height, 1.0)
        # Edge to edge or inside the margins, never with thin strips at the sides.
        if inner < round(art.width * scale) < WIDTH or art.width < art.height:
            scale = min(scale, inner / art.width)
        size = (round(art.width * scale), round(art.height * scale))
        left = (WIDTH - size[0]) // 2
        centred = size[0] < NARROW_WORK
        wrapped = _label(work, inner if centred else WIDTH - MARGIN - max(left, MARGIN))
        if [row[0] for row in wrapped] == [row[0] for row in rows]:
            break
        rows = wrapped
    if max(size) < MIN_WORK_SIDE:
        raise StoryError(f"The image is too small for a Story ({art.width}x{art.height}).")
    canvas = Image.new("RGB", (WIDTH, HEIGHT), ground_color(art))
    top = SAFE_TOP + (available - size[1]) // 2
    canvas.paste(art.resize(size, Image.Resampling.LANCZOS), (left, top))

    draw = ImageDraw.Draw(canvas)
    x = max(left, MARGIN)
    y = top + size[1] + GAP
    for text, font, color, line_height in rows:
        draw.text(((WIDTH - font.getlength(text)) / 2 if centred else x, y), text, font=font, fill=color)
        y += line_height
    return canvas


def save_draft(canvas: Image.Image, work: Work, folder: Path) -> tuple[Path, str]:
    """Write the JPEG and its record; the returned code ties an approval to these exact bytes."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{work.canonical_id}.jpg"
    canvas.save(path, "JPEG", quality=92)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".json").write_text(
        json.dumps({"sha256": digest, "work": asdict(work)}, ensure_ascii=False, indent=1), encoding="utf-8")
    return path, digest[:CONFIRM_LENGTH]


# --- ledger --------------------------------------------------------------------------------

class Ledger:
    """Append-only local record of Story attempts; the last row of a work is its state."""

    def __init__(self, path: Path):
        self.path = path

    def rows(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def last(self) -> dict[str, dict[str, Any]]:
        return {row["canonical_id"]: row for row in self.rows()}

    def append(self, canonical_id: str, state: str, **details: Any) -> None:
        row = {"canonical_id": canonical_id, "state": state,
               "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **details}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoryError("Another Story is being published right now.") from None
            yield


# --- publish -------------------------------------------------------------------------------

@contextmanager
def staged_image(path: Path) -> Iterator[str]:
    """Upload one JPEG, yield a short-lived signed URL Meta can fetch, then delete the object."""
    configuration = r2_media._load_configuration(require_public_url=False)
    client = r2_media._get_s3_client(configuration, UPLOAD_CONFIG)
    key = f"{STAGING_PREFIX}/{uuid.uuid4().hex}.jpg"
    try:
        try:
            client.upload_file(str(path), configuration.bucket_name, key, ExtraArgs={"ContentType": "image/jpeg"})
        except (BotoCoreError, ClientError, S3UploadFailedError) as error:
            raise StoryError(f"The image could not be uploaded ({type(error).__name__}); nothing was posted.") from None
        url = client.generate_presigned_url(
            "get_object", Params={"Bucket": configuration.bucket_name, "Key": key}, ExpiresIn=STAGED_URL_SECONDS)
        # Never log the URL: its signature grants access to the object.
        try:
            response = requests.get(url, timeout=20)
        except requests.RequestException as error:
            raise StoryError(f"The staged image could not be read back ({type(error).__name__}).") from None
        if (response.status_code != 200 or response.headers.get("Content-Type") != "image/jpeg"
                or response.content != path.read_bytes()):
            raise StoryError(f"The staged image could not be read back (HTTP {response.status_code}).")
        yield url
    finally:
        try:
            client.delete_object(Bucket=configuration.bucket_name, Key=key)
        except Exception as error:  # the bucket's one-day expiry removes what is left
            logger.warning("story_staged_image_not_deleted error=%s", type(error).__name__)


def publish_story(draft: Path, confirm: str, ledger: Ledger, *, account_id: str, access_token: str,
                  again: bool = False) -> str:
    """Publish one approved draft once. An unknown outcome is recorded and never retried."""
    try:
        record = json.loads(draft.with_suffix(".json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(draft.read_bytes()).hexdigest()
        canonical_id = record["work"]["canonical_id"]
    except (OSError, ValueError, KeyError, TypeError):
        raise StoryError(f"No readable draft at {draft}; render it first.") from None
    if digest != record.get("sha256"):
        raise StoryError("The image changed after it was rendered; render and approve it again.")
    if confirm != digest[:CONFIRM_LENGTH]:
        raise StoryError("The approval code does not match this image; show the owner the current draft.")

    with ledger.exclusive():
        previous = ledger.last().get(canonical_id)
        if previous and previous["state"] in ("publishing", "unknown"):
            raise StoryError("The last attempt for this work has no known outcome; run the status command first.")
        if previous and previous["state"] == "published" and not again:
            raise StoryError(f"This work was already a Story on {previous['at'][:10]}; use --again to repeat it.")

        def before_publish(container_id: str, _children: tuple[str, ...]) -> None:
            ledger.append(canonical_id, "publishing", container_id=container_id, sha256=digest)

        with staged_image(draft) as url:
            try:
                media_id = instagram_poster.post_story_to_instagram_graph_api(
                    url, account_id, access_token, before_publish=before_publish)
            except instagram_poster.InstagramPublishAmbiguousError:
                container_id = ledger.last()[canonical_id].get("container_id")
                ledger.append(canonical_id, "unknown", container_id=container_id, sha256=digest)
                raise
            except instagram_poster.InstagramAPIError as error:
                ledger.append(canonical_id, "failed", error=type(error).__name__, sha256=digest)
                raise
            ledger.append(canonical_id, "published", media_id=media_id, sha256=digest)
    return media_id


def resolve_unknown(ledger: Ledger, access_token: str) -> list[dict[str, Any]]:
    """Ask Meta about attempts without a known outcome; return those still open."""
    still_open = []
    with ledger.exclusive():
        for canonical_id, row in ledger.last().items():
            if row["state"] not in ("publishing", "unknown"):
                continue
            status = instagram_poster.get_container_status(row["container_id"], access_token)
            if status == "PUBLISHED":
                ledger.append(canonical_id, "published", container_id=row["container_id"], media_id=None)
            elif status in ("ERROR", "EXPIRED"):
                ledger.append(canonical_id, "failed", container_id=row["container_id"], error=status)
            else:
                still_open.append({**row, "container_status": status})
    return still_open
