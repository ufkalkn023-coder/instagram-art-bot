"""Claude spec writer: briefs for Claude-written curated specs, and the code floor they must pass.

Design: docs/superpowers/specs/2026-12-14-claude-spec-writer-design.md (owner decisions
2026-12-14: captions, research and copy come from the owner's Claude subscription, not Gemini).

Pure helpers only (no network, no model): topic picking with the autopilot's own rotation,
brief building from publish_ready candidates and ``artwork_facts``, and the deterministic check
a draft spec must pass before the Opus review and before the autopilot sees it.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import unicodedata
from collections.abc import Callable, Collection, Container, Mapping, Sequence
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from src.autonomous_gate import (
    REVIEW_JUDGED_PREFIXES,
    GateContext,
    rights_failures,
    repetition_failures,
    search_failures,
    text_failures,
    topic_terms,
)
from src.artist_aliases import artist_alias
from src.autopilot import (
    is_infra_failure,
    next_topic,
    returned_artists,
    spec_sha,
    topic_artist,
    topic_lane,
    with_house_credits,
)
from src.carousel_caption import MAX_CAPTION_CHARS
from src.learning_selection import LearningPlanner
from src.library_clusters import _PARTICLES, artist_key, topic_artist_key
from src.library_coverage import rotation_eligible

# Facts worth giving the writer; the rest (keywords, bibliography) is noise for a caption.
FACT_FIELDS = (
    "description", "depicts", "subject", "theme", "genre", "style", "school", "cultural_attribution",
    "provenance", "exhibition_history", "artist_display_original", "producer:painter", "iconclass",
)
FACT_VALUE_CHARS = 600
FACTS_PER_FIELD = 4
CANDIDATES_PER_BRIEF = 16
# The Studio builds a curated package from PINNED_MIN to PINNED_MAX pinned works
# (src/studio/service.py, owner decision 2026-12-15: up to the Instagram API ceiling); a spec
# outside that range fails at packaging and counts toward the brake. Five is the smallest set
# the hand-written specs use.
MIN_WORKS = 5
MAX_WORKS = 10  # PINNED_MAX: cover + 9 works, the Instagram API carousel ceiling
ARTWORK_FIELDS = (
    "canonical_id", "title", "artist", "date", "medium", "museum", "museum_record_url", "image_url",
    "classification", "culture", "style_or_period", "curatorial_tier", "inclusion_reason_en",
)


def _topic_done(spec: Mapping[str, Any], state: Mapping[str, Any], now: datetime | None) -> bool:
    """The spec's topic was packaged and has not come back yet (``returned_artists``)."""
    topic_id = str(spec.get("topic_id"))
    return (topic_id in ((state or {}).get("done") or {})
            and topic_id not in returned_artists(state, now or datetime.now(timezone.utc)))


def is_packaged(spec: Mapping[str, Any], state: Mapping[str, Any], now: datetime | None = None) -> bool:
    return spec.get("key") in ((state or {}).get("done") or {}) or _topic_done(spec, state, now)


def is_pending(spec: Mapping[str, Any], state: Mapping[str, Any], now: datetime | None = None) -> bool:
    """The autopilot would still package this spec: not packaged, not skipped with this content."""
    skipped = ((state or {}).get("spec_skipped") or {}).get(str(spec.get("key"))) or {}
    return not is_packaged(spec, state, now) and skipped.get("sha") != spec_sha(spec)


def taken_topics(specs: Sequence[Mapping[str, Any]], state: Mapping[str, Any], now: datetime | None = None) -> set[str]:
    """Topics a new spec may not use. A packaged artist topic is free again once it has returned; the
    topic of a skipped spec is not, because the autopilot holds that topic until the file changes."""
    done = (state or {}).get("done") or {}
    return {str(s.get("topic_id")) for s in specs if s.get("key") not in done or _topic_done(s, state, now)}


def pick_topics(state: Mapping[str, Any], pool: Sequence[Mapping[str, Any]], *, count: int,
                curated: Sequence[Mapping[str, Any]], rotation: Sequence[str],
                lane_topics: Mapping[str, Sequence[str]] | None, now: datetime,
                exclude: set[str] = frozenset(), artist_only: bool = False,
                planner: LearningPlanner | None = None) -> list[Mapping[str, Any]]:
    """The next ``count`` topics the autopilot rotation would take, skipping pending specs.

    Each pick advances a copy of the rotation state (lane and artist), so the batch keeps the
    same lane alternation the autopilot keeps one package at a time. ``planner`` (learning
    selection, off by default) only reorders the topics inside the lane the rotation chose.
    """
    taken = set(exclude) | taken_topics(curated, state, now)
    if artist_only:  # owner decision 2026-12-14: artist topics first; thematic matching is a later task
        pool = [t for t in pool if (t.get("selection_criteria") or {}).get("artist")]
    sim = {**state, "done": dict(state.get("done") or {})}
    picked: list[Mapping[str, Any]] = []
    while len(picked) < count:
        remaining = [t for t in pool if str(t.get("topic_id")) not in taken]
        topic, _ = next_topic(sim, remaining, curated=(), rotation=rotation, lane_topics=lane_topics, now=now,
                              within_lane=planner.pick_first if planner is not None else None)
        if topic is None:
            break
        picked.append(topic)
        taken.add(str(topic["topic_id"]))
        sim["last_series"] = topic_lane(topic, lane_topics)
        sim["last_artist"] = topic_artist(topic)
    return picked


def compact_facts(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Fact rows for one work: chosen fields, a few values each, long values cut."""
    out: list[dict[str, str]] = []
    per_field: dict[str, int] = {}
    for row in rows:
        field = str(row.get("field"))
        if field not in FACT_FIELDS or per_field.get(field, 0) >= FACTS_PER_FIELD:
            continue
        per_field[field] = per_field.get(field, 0) + 1
        value = str(row.get("value") or "").strip()
        out.append({"field": field, "value": value[:FACT_VALUE_CHARS],
                    "source": str(row.get("source") or ""), "source_ref": str(row.get("source_ref") or "")})
    return out


def artwork_card(art: Mapping[str, Any], facts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    card = {k: str(art.get(k) or "") for k in ARTWORK_FIELDS}
    card["canonical_id"] = str(art.get("canonical_id") or art.get("id"))
    card["museum_record_url"] = str(art.get("museum_record_url") or art.get("artwork_url") or art.get("source_url") or "")
    card["facts"] = compact_facts(facts)
    return card


def build_brief(topic: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]],
                facts_for: Callable[[str], Sequence[Mapping[str, Any]]], *, research_brief: str = "",
                blocked_ids: set[str] = frozenset(), protected_ids: Container[str] = frozenset()) -> dict[str, Any]:
    # Works the gate would reject (repeat, queue, publisher block, licence) never reach the writer.
    # So are works by another artist in an artist topic (#298: same-surname painters,
    # imitators and copies share the surname cluster).
    usable = [a for a in candidates if (cid := str(a.get("canonical_id") or a.get("id"))) not in blocked_ids
              and cid not in protected_ids and not rights_failures([a]) and not topic_artist_failures([a], topic)]
    cards = [artwork_card(a, facts_for(str(a.get("canonical_id") or a.get("id"))))
             for a in usable[:CANDIDATES_PER_BRIEF]]
    return {
        "topic": {k: topic.get(k) for k in ("topic_id", "title_en", "category", "series_id", "description_en",
                                             "selection_criteria")},
        "cover_terms": topic_terms(topic),
        "research_brief": research_brief,
        "works_to_pick": [MIN_WORKS, MAX_WORKS],
        "candidates": cards,
    }


# The writer looks at the works (owner request 2026-12-16): each candidate gets a small local
# copy of its image inside the run folder, the only place a Claude run may read.
WRITER_IMAGE_PX = 1200


# Owner decision 2026-12-18: a chunk took 64-93 minutes, mostly fetching candidate images one by
# one. Museums are fetched in parallel, each museum's images still one at a time (the source's
# own politeness rules, e.g. the AIC request policy, stay as they are).
IMAGE_WORKERS = 4


def _image_source(card: Mapping[str, Any]) -> str:
    """The museum a card's image comes from: the canonical id's prefix (``aic_123`` -> ``aic``)."""
    return str(card.get("canonical_id") or "").split("_", 1)[0] or "unknown"


def _attach_one(card: dict[str, Any], images_dir: Path,
                local_image: Callable[[Mapping[str, Any]], Path | None]) -> bool:
    from PIL import Image

    cid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(card.get("canonical_id") or ""))
    target = images_dir / f"{cid}.jpg"
    if not target.is_file():
        source = local_image(card)
        if source is None or not Path(source).is_file():
            card["image_file"] = ""
            return False
        try:
            with Image.open(source) as im:
                im = im.convert("RGB")
                im.thumbnail((WRITER_IMAGE_PX, WRITER_IMAGE_PX))
                im.save(target, "JPEG", quality=85)
        except OSError:
            card["image_file"] = ""
            return False
    card["image_file"] = str(target)
    return True


def attach_images(brief: dict[str, Any], images_dir: Path,
                  local_image: Callable[[Mapping[str, Any]], Path | None], *, workers: int = IMAGE_WORKERS) -> int:
    """Set ``image_file`` on every candidate card ('' when no image); return how many have one."""
    from concurrent.futures import ThreadPoolExecutor

    images_dir.mkdir(parents=True, exist_ok=True)
    by_source: dict[str, list[dict[str, Any]]] = {}
    for card in brief.get("candidates") or []:
        by_source.setdefault(_image_source(card), []).append(card)

    def one_source(cards: list[dict[str, Any]]) -> int:
        return sum(_attach_one(card, images_dir, local_image) for card in cards)

    if workers <= 1 or len(by_source) <= 1:
        return sum(one_source(cards) for cards in by_source.values())
    with ThreadPoolExecutor(max_workers=min(workers, len(by_source))) as pool:
        return sum(pool.map(one_source, by_source.values()))


# ------------------------------------------------------------------ work-first lane (#298)
WORK_FIRST_ENV = "ARTFOLIO_WORK_FIRST"
WORK_FIRST_GROUPS_PER_NIGHT = 4
WORK_FIRST_MAX_PER_FIELD = 2


def work_first_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """The work-first lane runs only when the owner turns it on (default off)."""
    import os

    value = (os.environ if environ is None else environ).get(WORK_FIRST_ENV, "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def group_brief(group: Mapping[str, Any], records: Mapping[str, Mapping[str, Any]],
                facts_for: Callable[[str], Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """Brief for one seed group: the works and the record fact they share (not the topic)."""
    return {
        "group": {"group_id": group["group_id"], "shared_record_fact": {group["seed_field"]: group["seed_value"]}},
        "works_to_pick": [MIN_WORKS, MAX_WORKS],
        "candidates": [artwork_card(records[cid], facts_for(cid)) for cid in group["works"] if cid in records],
    }


def finish_work_first_draft(draft: Mapping[str, Any], group: Mapping[str, Any]) -> dict[str, Any]:
    """The writer's draft with the topic it carries from now on (src/work_first.py)."""
    from src.work_first import work_first_topic

    topic = work_first_topic(draft, seed_value=str(group["seed_value"]), library_works=int(group["library_works"]))
    return {**draft, "topic_id": topic["topic_id"], "topic": topic}


def spec_manifest(spec: Mapping[str, Any], records: Mapping[str, Mapping[str, Any]],
                  topic: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """The package fields the gate reads, built from a draft spec and library records."""
    ids = [str(i) for i in spec.get("pinned_ids") or []]
    missing = [i for i in ids if i not in records]
    failures = [f"pinned_not_publish_ready:{i}" for i in missing]
    if not MIN_WORKS <= len(ids) <= MAX_WORKS:
        failures.append(f"work_count:{len(ids)}")
    if len(set(ids)) != len(ids):
        failures.append("pinned_duplicate")
    if failures:
        return None, failures
    cover, *inner = [records[i] for i in ids]
    copy = spec.get("copy") or {}
    caption = with_house_credits(str(copy.get("caption") or ""), cover, inner)
    return {"cover_artwork": cover, "artworks": inner, "caption": caption, "topic": dict(topic),
            "cover_design": {"headline": str(copy.get("headline") or ""), "kicker": str(copy.get("cover_kicker") or "")},
            "theme_title": str(copy.get("headline") or "")}, []


# Backlog #298: a work in an artist topic must be made by that artist. A leading qualifier
# says someone else made it (a workshop piece, a follower's work, a later copy); a trailing
# one keeps the artist as the maker ("X and Workshop", or an engraver "X after Y").
_NOT_BY_ARTIST = re.compile(r"^(workshop|studio|circle|follower|followers|pupil|school|manner|style|copy|after|"
                            r"imitator|imitation)\b")
_MAKER_END = re.compile(r"\s+(?:and|with)\s+(?:workshop|assistants|studio)\b|\s+after\s+")


def _ascii_lower(text: str) -> str:
    return unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()


def work_maker(name: str) -> str:
    """The maker part of a museum artist line, or '' when it says someone else made the work."""
    text = re.split(r"[;|\n]", _ascii_lower(name))[0].strip(" ,.")
    if _NOT_BY_ARTIST.match(text):
        return ""
    text = re.sub(r"^attributed to\s+", "", text)
    return _MAKER_END.split(text)[0].strip(" ,.")


_TITLES = frozenset({"sir", "dame", "lord", "st", "saint", "mr", "mrs"})


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", _ascii_lower(text))


def _given_name(name: str) -> str:
    """First name of a 'Given Surname' line; '' for a single name (Rembrandt, Hokusai) or an initial."""
    words = [w for w in _words(re.split(r"[(]", name)[0]) if w not in _PARTICLES and w not in _TITLES]
    return words[0] if len(words) >= 2 and len(words[0]) > 2 else ""


# Given names that are one name in another language or spelling (Dutch, German, Latin,
# Italian, French and English records of the same painter).
_GIVEN_VARIANTS = tuple(frozenset(group.split()) for group in (
    "jan johan johann johannes hans giovanni john jean juan joan",
    "gerard gerrit gerardus gerhard", "arent aert arnold", "jacob jakob jacobus jacques giacomo jacopo",
    "dieric dirck dirk dierick", "cosimo cosme", "riza reza", "jost josse joost jodocus",
    "barthel bartholomaeus bartholomeus bartolomeo", "godfried godefridus gottfried", "quirijn quiringh",
    "adolf adolph", "hendrik hendrick henry heinrich henri enrico", "pieter peter pierre pietro pedro",
    "willem william wilhelm guillaume guglielmo", "frans franz francois francesco francisco",
    "karl carl charles carel carlo carlos", "dominik domenico dominique domingo",
))


def _same_given(a: str, b: str) -> bool:
    """Spelling and language variants (Hendrik/Hendrick, Gerrit/Gerard, Wolf/Wolfgang) match;
    Filippino/Filippo, two different painters, do not."""
    if a == b or any(a in group and b in group for group in _GIVEN_VARIANTS):
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 4 and long_.startswith(short):
        return True
    return abs(len(a) - len(b)) <= 1 and SequenceMatcher(None, a, b).ratio() >= 0.85


def same_artist(maker: str, topic_artist: str) -> bool:
    """Same surname key (either side's key among the other's name words, so 'Rembrandt' and
    'Rembrandt van Rijn' match) and no conflicting first name ('Gerard David' is not
    'Jacques-Louis David')."""
    if not maker:
        return False
    alias = artist_alias(topic_artist)
    if alias is not None and alias is artist_alias(re.split(r"[(]", maker)[0].strip()):
        return True
    maker_key = artist_key(re.split(r"[(]", maker)[0]) or artist_key(maker)
    topic_key = artist_key(topic_artist)
    if not topic_key or not (topic_key in _words(maker) or maker_key in _words(topic_artist)):
        return False
    mine, theirs = _given_name(maker), _given_name(topic_artist)
    if not mine or not theirs:
        return True
    return any(_same_given(mine, w) for w in _words(topic_artist)) or any(_same_given(theirs, w) for w in _words(maker))


def topic_artist_failures(artworks: Sequence[Mapping[str, Any]], topic: Mapping[str, Any]) -> list[str]:
    if not topic_artist_key(topic):
        return []  # thematic topic: fit is the Opus review's call
    artist = str((topic.get("selection_criteria") or {}).get("artist") or "")
    return [f"topic_artist_mismatch:{work.get('canonical_id') or work.get('id')}" for work in artworks
            if not same_artist(work_maker(str(work.get("artist") or work.get("artist_name") or "")), artist)]


# Cover headline length: the renderer needs 2+ words and a three-line fit; the editorial
# gate allows up to 10 words (MAX_HEADLINE_WORDS).
HEADLINE_WORDS = (2, 10)  # cover fit decides beyond these (owner 2026-12-15)
# Owner decision 2026-12-18: Instagram shows about the first 125 characters of a caption before
# "more", so the first sentence is the hook and must fit there.
HOOK_MAX_CHARS = 125
KEY_PATTERN = r"[a-z0-9]+(-[a-z0-9]+)*-\d\d"  # also a file name: no dots or slashes
REQUIRED_KEYS = ("key", "topic_id", "pinned_ids", "copy", "verified", "copy_record")


def check_spec(spec: Mapping[str, Any], *, records: Mapping[str, Mapping[str, Any]],
               pool_by_id: Mapping[str, Mapping[str, Any]], ctx: GateContext,
               taken_topics: set[str] = frozenset(), pending_owners: Mapping[str, str] | None = None,
               trusted_topics: Mapping[str, Mapping[str, Any]] | None = None) -> list[str]:
    """Code floor for a draft spec: the autopilot gate's text, rights and repetition checks."""
    failures = [f"missing_field:{k}" for k in REQUIRED_KEYS if not spec.get(k)]
    if not re.fullmatch(KEY_PATTERN, str(spec.get("key") or "")):
        failures.append("key_format")
    copy = spec.get("copy") or {}
    for field in ("headline", "cover_kicker", "caption"):
        if not str(copy.get(field) or "").strip():
            failures.append(f"missing_copy:{field}")
    for index, source in enumerate(spec.get("sources") or []):
        if not (isinstance(source, Mapping) and str(source.get("claim") or "").strip()
                and str(source.get("url") or "").startswith(("http://", "https://"))):
            failures.append(f"sources_malformed:{index}")
    # A topic carried in the draft is trusted only when it is exactly the one the runner built
    # for it (run_work_first); a writer could otherwise claim the work-first gate rules.
    topic_id = str(spec.get("topic_id"))
    trusted = (trusted_topics or {}).get(topic_id)
    if "topic" in spec or topic_id.startswith("work_first_"):
        if trusted is None or spec.get("topic") != trusted:
            return ["work_first_topic_untrusted"]
    topic = pool_by_id.get(topic_id) or trusted
    if topic is None or not rotation_eligible(topic):
        failures.append("topic_not_eligible")
    elif str(spec.get("topic_id")) in taken_topics:
        failures.append("topic_already_used")
    if failures:
        return failures
    manifest, failures = spec_manifest(spec, records, topic)
    if manifest is None:
        return failures
    artworks = [manifest["cover_artwork"], *manifest["artworks"]]
    # Style codes are the review's call (owner decision 2026-12-15); the full gate passes
    # them to the reviewer as notes, so the floor keeps only the hard ones.
    failures += [f for f in text_failures(manifest, ctx) if not f.startswith(REVIEW_JUDGED_PREFIXES)]
    failures += search_failures(manifest)
    failures += rights_failures(artworks)
    failures += topic_artist_failures(artworks, topic)
    failures += repetition_failures(manifest, ctx)
    # A work may sit in one pending spec only: once the first is packaged its works are
    # queued, and the second would fail the gate's repetition rule at packaging.
    failures += [f"pinned_in_pending_spec:{work}:{owner}" for work in spec.get("pinned_ids") or []
                 if (owner := (pending_owners or {}).get(str(work))) and owner != spec.get("key")]
    words = len(str(copy.get("headline") or "").split())
    if not HEADLINE_WORDS[0] <= words <= HEADLINE_WORDS[1]:
        failures.append(f"headline_words:{words}")
    hook = caption_hook(manifest["caption"])
    if len(hook) > HOOK_MAX_CHARS:
        failures.append(f"caption_hook_long:{len(hook)}")
    if "#" not in manifest["caption"]:
        failures.append("hashtags_missing")
    if len(manifest["caption"]) > MAX_CAPTION_CHARS:  # Instagram's limit, after the house credits
        failures.append(f"caption_too_long:{len(manifest['caption'])}")
    return failures


def caption_hook(caption: str) -> str:
    """The caption's first sentence: what a reader sees before Instagram's "more"."""
    first_line = str(caption or "").strip().split("\n", 1)[0]
    # A single letter before the dot is an initial or "c." (circa), not the end of a sentence.
    match = re.search(r"(?<!\b\w)[.!?](?=\s|$)", first_line)
    return first_line[:match.end()] if match else first_line


# ------------------------------------------------------------------ nightly run (pure parts)
# Measured 2026-12-14: 8 of 14 random artist topics approved after the Opus review.
EXPECTED_APPROVAL_RATE = 0.5
MAX_TOPICS_PER_NIGHT = 8
TARGET_STOCK_DAYS = 10
WRITER_BATCH = 7
RUNS_KEPT = 30
OWNER_ACTION_STATES = frozenset({"not_logged_in", "usage_limit"})


def topics_needed(stock_days: int, pending_specs: int, *, posts_per_day: int,
                  target_days: int = TARGET_STOCK_DAYS, approval_rate: float = EXPECTED_APPROVAL_RATE,
                  max_topics: int = MAX_TOPICS_PER_NIGHT) -> int:
    """Topics to try tonight: enough that the expected approvals cover the missing packages."""
    missing = (target_days - stock_days) * posts_per_day - pending_specs
    if missing <= 0:
        return 0
    return min(max_topics, math.ceil(missing / approval_rate))


def pending_spec_count(specs: Sequence[Mapping[str, Any]], state: Mapping[str, Any]) -> int:
    return sum(1 for s in specs if is_pending(s, state))


def pending_pinned_ids(specs: Sequence[Mapping[str, Any]], state: Mapping[str, Any]) -> dict[str, str]:
    """Work id -> key of the pending (not yet packaged) spec that pins it."""
    owners: dict[str, str] = {}
    for spec in specs:
        if not is_pending(spec, state):
            continue
        for work in spec.get("pinned_ids") or []:
            owners.setdefault(str(work), str(spec.get("key")))
    return owners


# "Claude usage limit reached", "5-hour limit reached", "You've hit your weekly limit, resets 3am".
USAGE_LIMIT_RE = re.compile(
    r"usage limit|limit reached|rate[ _]limit|out of extra usage"
    r"|\b(?:(?:5|five)[- ]?hour|weekly|session|daily|opus|sonnet|fable) limit\b"
    r"|\b(?:hit|reached|exceeded) your [^.\n]{0,40}\blimit\b")  # "the ... limit" is any other limit


def classify_claude_run(returncode: int | None, result: Mapping[str, Any] | None, stderr: str,
                        timed_out: bool = False) -> str:
    """ok, timeout, not_logged_in, usage_limit or claude_error (owner action for the middle two)."""
    if timed_out:
        return "timeout"
    if returncode == 0 and result is not None and not result.get("is_error"):
        return "ok"  # a finished run may still quote a site's "rate limit" in its summary
    text = f"{stderr} {(result or {}).get('result') or ''}".casefold()
    if any(k in text for k in ("not logged in", "please run /login", "invalid api key", "oauth token has expired")):
        return "not_logged_in"
    if USAGE_LIMIT_RE.search(text):
        return "usage_limit"
    if returncode != 0 or result is None or result.get("is_error"):
        return "claude_error"
    return "ok"


def promote_reviewed(passed_dir: Path, verdicts_dir: Path, auto_dir: Path) -> dict[str, list]:
    """Move drafts the review promoted into ``auto_dir``; everything else stays with its reason."""
    out: dict[str, list] = {"promoted": [], "rejected": [], "no_verdict": []}
    for path in sorted(Path(passed_dir).glob("*.json")):
        key = path.stem
        verdict_path = Path(verdicts_dir) / f"{key}.json"
        try:
            verdict = json.loads(verdict_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out["no_verdict"].append(key)
            continue
        try:
            spec_key = json.loads(path.read_text(encoding="utf-8")).get("key")
        except ValueError:
            spec_key = None
        if verdict.get("verdict") == "promote" and spec_key != key:
            out["rejected"].append({"key": key, "reasons": ["file name does not match the spec key"]})
        elif verdict.get("verdict") == "promote" and (auto_dir / path.name).exists():
            out["rejected"].append({"key": key, "reasons": ["a promoted spec with this key already exists"]})
        elif verdict.get("verdict") == "promote":
            # The review verdict travels with the copy record: the autopilot gate leaves style
            # to this review for promoted copy (owner decision 2026-12-15).
            spec = json.loads(path.read_text(encoding="utf-8"))
            spec.setdefault("copy_record", {})["review"] = {
                "verdict": "promote", "by": "claude opus medium",
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "checked": str(verdict.get("checked") or "")[:500]}
            auto_dir.mkdir(parents=True, exist_ok=True)
            (auto_dir / path.name).write_text(json.dumps(spec, indent=1, ensure_ascii=False), encoding="utf-8")
            path.unlink()
            out["promoted"].append(key)
        else:
            out["rejected"].append({"key": key, "reasons": list(verdict.get("reasons") or [])[:3]})
    return out


def record_run(document: Mapping[str, Any] | None, run: Mapping[str, Any]) -> dict[str, Any]:
    runs = [*((document or {}).get("runs") or []), dict(run)][-RUNS_KEPT:]
    return {"runs": runs, "last_run_at": run.get("finished_at") or run.get("started_at")}


def fill_prompt(template: str, **values: str) -> str:
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


# Hosts the writer and the review may read: the source kinds the writer prompt accepts.
# Museum hosts come from the briefs; never the bare WebFetch rule, so a page cannot steer a
# fetch to an arbitrary host.
SOURCE_HOSTS = (
    "en.wikipedia.org", "www.wikidata.org", "www.getty.edu", "vocab.getty.edu", "smarthistory.org",
    "www.britannica.com", "www.nationalgallery.org.uk", "sammlung.staedelmuseum.de", "www.rijksmuseum.nl",
    "collections.louvre.fr", "www.museodelprado.es", "www.metmuseum.org", "www.nga.gov", "www.artic.edu",
    "clevelandart.org", "art.thewalters.org", "www.khm.at", "www.belvedere.at", "open.smk.dk",
    "www.nationalmuseum.se", "collections.vam.ac.uk", "www.britishmuseum.org", "collections.mfa.org",
    "philamuseum.org", "www.tate.org.uk", "www.vangoghmuseum.nl", "www.mauritshuis.nl", "www.musee-orsay.fr",
    "collections.artsmia.org", "www.nationalgalleries.org", "www.royalacademy.org.uk",
)


def web_allowlist(record_urls: Sequence[str]) -> list[str]:
    from urllib.parse import urlparse

    hosts = {urlparse(u).hostname for u in record_urls if str(u).startswith(("http://", "https://"))}
    hosts |= set(SOURCE_HOSTS)
    return [*(f"WebFetch(domain:{h})" for h in sorted(h for h in hosts if h)), "WebSearch"]


# A topic that gave no approved spec waits this long before the writer tries it again.
SKIP_DAYS = 30


def topics_to_skip(topics: Sequence[str], *, finished: Collection[str], drafts: Mapping[str, str],
                   promoted: Collection[str], undecided: Collection[str]) -> list[str]:
    """Topics this run really decided against; only these wait SKIP_DAYS.

    ``finished``: topics of writer batches that ran to the end. ``drafts``: draft key -> topic.
    ``undecided``: drafts without a review verdict, or whose gate build met a network error. A
    topic the writer never reached, or whose draft nobody judged, is tried again.
    """
    written = set(drafts.values())
    approved = {drafts[key] for key in promoted if key in drafts}
    unjudged = {drafts[key] for key in undecided if key in drafts}
    return [t for t in topics if (t in written or t in finished) and t not in approved | unjudged]


def skip_list_update(skips: Mapping[str, str], topic_ids: Sequence[str], now: datetime) -> dict[str, str]:
    return {**dict(skips or {}), **{str(t): now.isoformat(timespec="seconds") for t in topic_ids}}


def skipped_topics(skips: Mapping[str, str], now: datetime, days: int = SKIP_DAYS) -> set[str]:
    from datetime import timedelta

    out = set()
    for topic_id, at in (skips or {}).items():
        try:
            when = datetime.fromisoformat(str(at))
        except ValueError:
            continue
        if when > now - timedelta(days=days):
            out.add(topic_id)
    return out


def gate_drafts(drafts: Path, promote_to: Path,
                build: Callable[[Mapping[str, Any]], Sequence[str]]) -> list[dict[str, Any]]:
    """Dry-build every draft as the autopilot would and keep only those the full gate passes.

    ``build`` returns the autonomous gate's failures for one spec (an empty list passes). A
    build that raises counts as a failure here, never at packaging, so a spec that the Studio
    or the gate would refuse cannot reach the queue or the brake. A build that met a network or
    server error says nothing about the spec and is marked ``infra``.
    """
    results: list[dict[str, Any]] = []
    for path in sorted(Path(drafts).glob("*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        try:
            failures = list(build(spec))
            infra = False
        except Exception as error:  # the Studio refused to build it: same as a gate failure
            failures = [f"build_error:{type(error).__name__}:{str(error)[:160]}"]
            infra = is_infra_failure(error)
        results.append({"file": path.name, "failures": failures, **({"infra": True} if infra else {})})
        if not failures:
            promote_to.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), promote_to / path.name)
    return results
