"""Decide which Instagram highlight a published Story belongs to, and report it to the owner.

The Graph API cannot add a Story to a highlight, so the owner does that by hand from the Story
archive; this module only says where each one goes. Nothing here publishes or schedules.

The artwork library exists only on the production Mac while the daily report runs on GitHub. So
the Mac classifies (``scripts/story_highlights.py``) and leaves the answers in the state bucket;
the report copies them into the Story's own result record and shows them.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from botocore.exceptions import BotoCoreError, ClientError

from src.artwork_metadata import parse_artwork_date, states_bce
from src.instagram_stories import StoryError
from src.story_schedule import RESULT_PREFIX, StoryStore

CONFIG_PATH = Path(__file__).resolve().parents[1] / "data" / "story_highlights.json"
TARGETS_KEY = "stories/highlight_targets.json"
ISTANBUL = ZoneInfo("Europe/Istanbul")
REPORT_HOUR = time(5, tzinfo=timezone.utc)  # the daily report's hour; a late report covers the same day
DAILY_LINES = 6
MONTHS_TR = ("Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara")

_STYLE_FIELDS = ("culture", "cultural_origin", "origin_place", "movement_style", "style_or_period")
_LIBRARY_FIELDS = (*_STYLE_FIELDS, "classification", "artistic_technique_json", "creation_date", "century",
                   "region", "artist_name", "title")
_NO_ARTIST = re.compile(r"(?i)^(\W*|unknown.*|anonymous.*|unidentified.*)$")


@dataclass(frozen=True)
class Highlight:
    highlight_target: str
    highlight_confidence: str  # "high" or "low"; low is always the default category
    highlight_reason: str


# --- rules ---------------------------------------------------------------------------------

def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    config = json.loads(path.read_text(encoding="utf-8"))
    names = [category["name"] for category in config["categories"]]
    if not config["default"] or config["default"] in names or len(set(names)) != len(names):
        raise ValueError("story_highlights.json needs unique category names and a separate default")
    return config


def _found(terms: Sequence[str] | None, text: str) -> str | None:
    """First term that stands as its own word; a hyphenated compound is another word."""
    return next((term for term in terms or () if re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", text)), None)


def _year_span(meta: Mapping[str, Any]) -> tuple[int, int] | None:
    if states_bce(meta.get("creation_date")):  # the library's century column counts "1890-1800 BCE" as the 19th
        return None
    date = parse_artwork_date(meta.get("creation_date"))
    if date is not None and date.earliest_year is not None and date.latest_year is not None:
        return date.earliest_year, date.latest_year
    century = meta.get("century")
    return ((int(century) - 1) * 100, int(century) * 100 - 1) if century else None


def classify(meta: Mapping[str, Any], config: Mapping[str, Any]) -> Highlight:
    """First category in config order with strong evidence. Weak evidence gives the default, low."""
    # Walters states the period inside the date: "ca. 1700 (Baroque)".
    period = " ".join(re.findall(r"\(([^)]*)\)", str(meta.get("creation_date") or "")))
    style = " | ".join([*(str(meta.get(field) or "") for field in _STYLE_FIELDS), period]).casefold()
    kind = str(meta.get("classification") or "").casefold()
    technique = str(meta.get("artistic_technique_json") or "").casefold()
    region = str(meta.get("region") or "unknown").casefold()
    span = _year_span(meta)
    hint = None
    for category in config["categories"]:
        name = category["name"]
        weak = _found(category.get("hint_terms"), style)
        if weak:
            hint = hint or (name, weak)
            continue
        if region in category.get("regions", ()):
            return Highlight(name, "high", f"region {region}")
        term = _found(category.get("terms"), style)
        if term and (not category.get("terms_need") or any(need in kind for need in category["terms_need"])):
            return Highlight(name, "high", f"metadata says {term}")
        if any(part.strip() in category.get("classifications", ()) for part in re.split(r"[/;&]", kind)) \
                and not re.search(r"jar|vessel|ceramic|sculpture", kind):
            return Highlight(name, "high", f"classification {kind}")
        made = next((item for item in category.get("techniques", ()) if item in technique), None)
        if made and not re.search(r"print|photograph", kind):
            return Highlight(name, "high", f"technique {made}")
        years = category.get("years")
        if years and span and years[0] <= span[0] and span[1] <= years[1]:
            conflict = _found(category.get("conflicts"), style)
            if conflict:
                hint = hint or (name, f"{span[0]}-{span[1]}, but metadata says {conflict}")
            elif "year_regions" not in category:  # a period, not a style: any region counts
                if not hint:
                    return Highlight(name, "high", f"{span[0]}-{span[1]}")
            elif region in category["year_regions"]:
                return Highlight(name, "high", f"{region}, {span[0]}-{span[1]}")
            elif region == "unknown":
                hint = hint or (name, f"{span[0]}-{span[1]}, region unknown")
        weak = next((item for item in category.get("hint_techniques", ()) if item in technique), None)
        if weak and region == "unknown":
            hint = hint or (name, weak)
    if hint:
        return Highlight(config["default"], "low", f"maybe {hint[0]}: {hint[1]}")
    if region == "unknown" and not style.strip(" |"):
        return Highlight(config["default"], "low", "no region or style in the metadata")
    return Highlight(config["default"], "high", "no category rule matches")


# --- library (production Mac only) -----------------------------------------------------------

def library_metadata(db: Path, work_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Metadata per work. A missing region is taken from the artist's other works when at least
    two state one and nine in ten agree."""
    if not db.is_file():
        raise StoryError(f"The artwork library is missing: {db}")
    connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        found = {}
        for work_id in dict.fromkeys(work_ids):
            row = connection.execute(
                f"SELECT {', '.join(_LIBRARY_FIELDS)} FROM normalized_artworks WHERE canonical_id = ?",
                (work_id,)).fetchone()
            if row is None:
                continue
            meta = dict(row)
            artist = str(meta["artist_name"] or "")
            if str(meta["region"] or "unknown") == "unknown" and not _NO_ARTIST.match(artist):
                regions = Counter(dict(connection.execute(
                    "SELECT region, COUNT(*) FROM normalized_artworks WHERE artist_name = ? "
                    "AND COALESCE(region, 'unknown') <> 'unknown' GROUP BY region", (artist,)).fetchall()))
                if regions and regions.total() >= 2 and regions.most_common(1)[0][1] >= 0.9 * regions.total():
                    meta["region"] = regions.most_common(1)[0][0]
            found[work_id] = meta
        return found
    finally:
        connection.close()


def targets_for(db: Path, works: Mapping[str, str | None], config: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Answer per work id; ``works`` maps the id to the title on the Story, if known."""
    metadata = library_metadata(db, list(works))
    unknown = Highlight(config["default"], "low", "not in the library")
    return {work_id: {"title": title or (metadata.get(work_id) or {}).get("title") or work_id,
                      **asdict(classify(metadata[work_id], config) if work_id in metadata else unknown)}
            for work_id, title in works.items()}


# --- records in the state bucket ---------------------------------------------------------------

class HighlightRecords:
    """Reads Story result records and adds the highlight fields to published ones."""

    def __init__(self, store: StoryStore):
        self.store = store
        self.bucket = store.configuration.bucket

    def _keys(self) -> list[str]:
        keys, token = [], None
        while True:
            page = self.store.client.list_objects_v2(
                Bucket=self.bucket, Prefix=f"{RESULT_PREFIX}/", **({"ContinuationToken": token} if token else {}))
            keys += [item["Key"] for item in page.get("Contents", ())]
            token = page.get("NextContinuationToken")
            if not token:
                return sorted(keys)

    def published(self, since: datetime | None = None) -> list[dict[str, Any]]:
        """Published records, oldest first, each with its ``_key`` and ``_etag``."""
        # Keys start with the planned UTC time; a day of slack covers late runs.
        first = f"{RESULT_PREFIX}/{since.astimezone(timezone.utc) - timedelta(days=1):%Y%m%dT%H%MZ}" if since else ""
        try:
            rows = []
            for key in self._keys():
                if key < first:
                    continue
                response = self.store.client.get_object(Bucket=self.bucket, Key=key)
                row = json.loads(response["Body"].read())
                if row.get("state") == "published" and (since is None or published_at(row) >= since):
                    rows.append({**row, "_key": key, "_etag": response["ETag"]})
        except (ClientError, BotoCoreError, OSError, ValueError, KeyError) as error:
            raise StoryError(f"Story records could not be read ({type(error).__name__}).") from None
        return sorted(rows, key=published_at)

    def first_published(self) -> datetime | None:
        for key in self._keys():
            row = json.loads(self.store.read(key) or b"{}")
            if row.get("state") == "published":
                return published_at(row)
        return None

    def save(self, row: dict[str, Any]) -> None:
        """Rewrite one record only if nobody changed it since it was read."""
        body = json.dumps({key: value for key, value in row.items() if not key.startswith("_")},
                          ensure_ascii=False).encode()
        condition = {"IfMatch": row["_etag"]} if row.get("_etag") else {"IfNoneMatch": "*"}
        try:
            self.store.client.put_object(Bucket=self.bucket, Key=row["_key"], Body=body,
                                         ContentType="application/json", **condition)
        except (ClientError, BotoCoreError, OSError) as error:
            raise StoryError(f"{row['_key']} could not be updated ({type(error).__name__}).") from None

    def targets(self) -> dict[str, dict[str, str]]:
        raw = self.store.read(TARGETS_KEY)
        return json.loads(raw) if raw else {}

    def add_targets(self, new: Mapping[str, Mapping[str, str]]) -> None:
        self.store.write(TARGETS_KEY, json.dumps({**self.targets(), **new}, ensure_ascii=False).encode())


def published_at(row: Mapping[str, Any]) -> datetime:
    return datetime.fromisoformat(row["recorded_at"])


def annotate(rows: Sequence[dict[str, Any]], targets: Mapping[str, Mapping[str, str]], default: str, *,
             again: bool = False) -> list[dict[str, Any]]:
    """Fill the highlight fields in place and return the rows that changed.

    This is also the migration of records written before the fields existed. A work without an
    answer is shown as default/low but not stored, so a later answer still reaches the record.
    """
    changed = []
    for row in rows:
        answer = targets.get(row["id"])
        if answer and (again or "highlight_target" not in row):
            before = dict(row)
            row.update(answer)
            row.setdefault("highlighted", False)
            if row != before:
                changed.append(row)
        elif "highlight_target" not in row:
            row.update(title=row.get("title") or row["id"], highlighted=False,
                       **asdict(Highlight(default, "low", "not classified yet")))
    return changed


def mark_highlighted(rows: Sequence[dict[str, Any]], work_ids: Sequence[str], now: datetime) -> list[dict[str, Any]]:
    """Mark the named works, or every row for ``all``; returns the rows that changed."""
    missing = set(work_ids) - {row["id"] for row in rows} - {"all"}
    if missing:
        raise StoryError(f"No published Story for: {', '.join(sorted(missing))}.")
    chosen = [row for row in rows if not row.get("highlighted") and ("all" in work_ids or row["id"] in work_ids)]
    for row in chosen:
        row.update(highlighted=True, highlighted_at=now.astimezone(timezone.utc).isoformat(timespec="seconds"))
    return chosen


# --- report ------------------------------------------------------------------------------------

def report_day(now: datetime) -> tuple[datetime, datetime]:
    """The 24 hours up to the last 05:00 UTC, so a late or repeated report covers the same day."""
    end = datetime.combine(now.astimezone(timezone.utc).date(), REPORT_HOUR)
    if end > now:
        end -= timedelta(days=1)
    return end - timedelta(days=1), end


def _plain(text: object) -> str:
    return re.sub(r"[\s*_`\[\]<>|@#]+", " ", str(text)).strip()


def _story_line(row: Mapping[str, Any]) -> str:
    line = f"- {published_at(row).astimezone(ISTANBUL):%H:%M} **{_plain(row['title'])}** → {row['highlight_target']}"
    if row["highlight_confidence"] == "low":
        maybe = re.match(r"maybe ([^:]+):", row.get("highlight_reason") or "")
        line += " · kontrol et" + (f" ({maybe[1]} olabilir)" if maybe else "")
    return line


def report_lines(rows: Sequence[Mapping[str, Any]], first_published: datetime | None, now: datetime,
                 config: Mapping[str, Any]) -> list[str]:
    """Daily block (at most six lines) and, on Sundays, the week's Stories still to be added."""
    if not rows:
        return []
    start, end = report_day(now)
    day = [row for row in rows if start <= published_at(row) < end]
    reminder = config.get("archive_reminder") or {}
    remind = bool(reminder.get("enabled") and first_published
                  and end - first_published < timedelta(days=reminder.get("days", 7)))
    lines = ["### Story highlight"]
    room = DAILY_LINES - 2 - remind
    shown = day if len(day) <= room else day[:room - 1]
    lines += [_story_line(row) for row in shown]
    if len(day) > len(shown):
        lines.append(f"- … ve {len(day) - len(shown)} Story daha")
    if day:
        counts = Counter(row["highlight_target"] for row in day)
        low = sum(row["highlight_confidence"] == "low" for row in day)
        lines.append(f"- Özet: {len(day)} Story ({', '.join(f'{name} {count}' for name, count in counts.most_common())})"
                     + (f", {low} tanesi kontrol edilecek." if low else "."))
    else:
        lines.append("- Özet: son raporda yeni Story yok.")
    if remind:
        lines.append("- Hatırlatma: Instagram'da \"Story'yi arşive kaydet\" açık mı?")

    if end.astimezone(ISTANBUL).weekday() == 6:
        week = [row for row in rows if end - timedelta(days=7) <= published_at(row) < end and not row.get("highlighted")]
        lines += ["", f"**Bu hafta highlight'a eklenmeyenler ({len(week)})**"]
        groups: dict[str, list[str]] = {}
        for row in week:
            local = published_at(row).astimezone(ISTANBUL)
            check = "?" if row["highlight_confidence"] == "low" else ""
            groups.setdefault(row["highlight_target"], []).append(
                f"{_plain(row['title'])}{check} ({local.day} {MONTHS_TR[local.month - 1]})")
        lines += [f"- {name} ({len(groups[name])}): {', '.join(groups[name])}" for name in sorted(groups)]
        if not week:
            lines.append("- Hepsi eklendi.")
        elif any(row["highlight_confidence"] == "low" for row in week):
            lines.append("- Soru işaretliler kontrol edilecek.")
    return lines


def daily_section(now: datetime, store: StoryStore | None = None) -> str:
    """Markdown for the end of the daily report. Any failure becomes one line, never an error."""
    try:
        config = load_config()
        records = HighlightRecords(store or StoryStore())
        rows = records.published(report_day(now)[1] - timedelta(days=7))
        if not rows:
            return ""
        for row in annotate(rows, records.targets(), config["default"]):
            try:
                records.save(row)
            except StoryError:
                pass  # shown anyway; the next report or --sync stores it
        first = records.first_published() if config["archive_reminder"]["enabled"] else None
        return "\n" + "\n".join(report_lines(rows, first, now, config)) + "\n"
    except Exception as error:  # noqa: BLE001 - an optional block must never cost the report or the brake
        return f"\n- Story highlight bölümü okunamadı ({type(error).__name__}).\n"
