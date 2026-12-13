"""Model judge for curatorial selections: a human-review flag, never a gate.

Owner decision (2026-12-09): publishing stays human-approved. The judge never removes a
work and never blocks ``publish_gate``. For every selected work it returns a flag

* ``ok``            the model says the work fits the topic,
* ``warn``          the model says a real promise of the topic is not met,
* ``unsure``        the catalogue text is too thin to decide,
* ``not_evaluated`` no verdict (judge off for this work, cache miss in cache-only mode,
                    budget exhausted, model unreachable or invalid output),

with a one-sentence reason. For a ``warn`` work it proposes the next fitting candidate of
the same topic from the selector's pre-selected fallbacks; backups are judged too. The
package gets ``needs_human_review`` when any work is not ``ok``.

The prompt (``judge_prompts/prompt_v3.txt``) and the work cards are the frozen v3 of the
2026-12 experiment (output/curation/judge_2026-12/FROZEN.json), so cached experiment
verdicts are valid here under the same key ``(prompt_version, topic_id, canonical_id)``.
``v3`` is the production default because it is the only measured version. ``v3.1`` adds
the topic profile's structural fields (type, period, place or culture, artist, anchor terms)
and the title words none of them accounts for, so an ambiguous title word is read in the
sense the profile implies. It is opt-in (``ARTFOLIO_SELECTION_JUDGE_PROMPT=v3.1``) and not
measured: it was designed from the holdout2 "Studios" error, so it will be measured on the
owner's stock-approval decisions, never on holdout2 (owner decision 2026-12-09).

Calls: one batch call per topic for the selection, one for the backups, through the
existing Gemini client and ``model_usage.guarded_call`` on the shared ledger and monthly
cap. Default mode is ``off``; a paid call happens only in ``live`` mode, which must be
enabled explicitly (``ARTFOLIO_SELECTION_JUDGE=live`` or the Studio ``--selection-judge``
flag). Offline runs downgrade ``live`` to ``cache_only``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Sequence

from pydantic import BaseModel

from src.model_usage import (
    ModelBudget,
    ModelCallGuard,
    ModelUnavailableError,
    active_guard,
    classify_model_error,
    default_ledger_path,
    default_monthly_cap_usd,
    guarded_call,
    input_token_bound,
    is_model_available,
    is_model_not_found_error,
    resolve_model,
    use_guard,
)

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = Path(__file__).resolve().parent / "judge_prompts"
PROMPT_VERSIONS = ("v3", "v3.1")
# Measured version (judge_2026-12 test set). v3.1 is opt-in until measured (see module docstring).
DEFAULT_PROMPT_VERSION = "v3"
# v3 is byte-identical to the frozen experiment prompt (FROZEN.json prompt_sha256).
FROZEN_PROMPT_SHA256 = {"v3": "d8ecb9e67f5eb650cca0bdd1d7d6dd359a57f5a17df122327ff308b4a9c9a920"}
JUDGE_MODEL = "gemini-3.5-flash-lite"  # cheapest available model with a confirmed price (model_usage)
PURPOSE = "selection_judge"
MODES = ("off", "cache_only", "live")
DEFAULT_MODE = "off"
OUTPUT_TOKENS_BASE = 200
OUTPUT_TOKENS_PER_WORK = 160
DEFAULT_MAX_CALLS_PER_REVIEW = 2  # selection batch + backup batch
DEFAULT_REVIEW_COST_CAP_USD = 0.05  # worst case per package review; a 6-work batch is ~0.005
DEFAULT_KNOWLEDGE_DB = _REPO_ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"

FLAG_BY_VERDICT = {"fits": "ok", "does_not_fit": "warn", "unsure": "unsure"}
FLAGS = ("ok", "warn", "unsure", "not_evaluated")

Verdict = Literal["fits", "does_not_fit", "unsure"]
Unmet = Literal["place", "scene", "culture", "period", "technique", "work_type", "main_subject",
                "motif_only", "artist", "word_coincidence", "none"]


class WorkVerdict(BaseModel):
    canonical_id: str
    verdict: Verdict
    unmet_promise: Unmet
    reason: str


class JudgeBatch(BaseModel):
    works: list[WorkVerdict]


# ---------------------------------------------------------------------- configuration
@dataclass(frozen=True)
class JudgeConfig:
    mode: str = DEFAULT_MODE
    prompt_version: str = DEFAULT_PROMPT_VERSION
    model: str = JUDGE_MODEL
    cache_path: Path = field(default_factory=lambda: default_cache_path())
    extra_cache_paths: tuple[Path, ...] = ()
    max_calls: int = DEFAULT_MAX_CALLS_PER_REVIEW
    review_cost_cap_usd: float = DEFAULT_REVIEW_COST_CAP_USD
    model_fallback_reason: str | None = None


def default_cache_path() -> Path:
    override = os.environ.get("ARTFOLIO_SELECTION_JUDGE_CACHE")
    return Path(override) if override else _REPO_ROOT / "data" / "production" / "selection_judge_cache.jsonl"


def _normalize_mode(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    if value == "live":
        return "live"
    if value in {"cache", "cache_only"}:
        return "cache_only"
    return "off"


def judge_config_from_env(*, offline: bool = False, mode: str | None = None) -> JudgeConfig:
    """Judge settings: explicit ``mode`` > ``ARTFOLIO_SELECTION_JUDGE`` > ``config.SELECTION_JUDGE_MODE``.

    Anything but ``live`` / ``cache`` means off. ``offline`` never allows a paid call.
    """
    if mode is None:
        mode = os.environ.get("ARTFOLIO_SELECTION_JUDGE")
    if mode is None:
        try:
            import config as app_config

            mode = getattr(app_config, "SELECTION_JUDGE_MODE", DEFAULT_MODE)
        except ImportError:  # pragma: no cover - config.py always exists in the repo
            mode = DEFAULT_MODE
    resolved_mode = _normalize_mode(mode)
    if offline and resolved_mode == "live":
        resolved_mode = "cache_only"
    prompt = os.environ.get("ARTFOLIO_SELECTION_JUDGE_PROMPT") or DEFAULT_PROMPT_VERSION
    if prompt not in PROMPT_VERSIONS:
        logger.warning("[judge] unknown prompt version %r; using %s", prompt, DEFAULT_PROMPT_VERSION)
        prompt = DEFAULT_PROMPT_VERSION
    requested = os.environ.get("ARTFOLIO_SELECTION_JUDGE_MODEL") or JUDGE_MODEL
    try:
        choice = resolve_model(requested)
        model, fallback_reason = choice.model, choice.fallback_reason
    except ModelUnavailableError as error:
        logger.warning("[judge] %s", error)
        model, fallback_reason = requested, "model_unavailable_no_fallback"
    if fallback_reason:
        logger.warning("[judge] model %s unavailable; using %s", requested, model)
    return JudgeConfig(mode=resolved_mode, prompt_version=prompt, model=model, cache_path=default_cache_path(),
                       model_fallback_reason=fallback_reason)


# ---------------------------------------------------------------------- prompt
def load_prompt(version: str) -> str:
    if version not in PROMPT_VERSIONS:
        raise ValueError(f"unknown judge prompt version {version!r}; known: {PROMPT_VERSIONS}")
    return (PROMPTS_DIR / f"prompt_{version}.txt").read_text(encoding="utf-8")


def order_ids(topic_id: str, cids: Sequence[str]) -> list[str]:
    """Stable pseudo-random order, independent of the selector's ranking (experiment order)."""
    return sorted(cids, key=lambda c: hashlib.sha256(f"{topic_id}|{c}".encode()).hexdigest())


_STOPWORDS = frozenset(
    "a an and are as at be between by for from how in into is it its of on or the their this to was were "
    "what when where which who why with without vs versus across after before during over under through "
    "s".split()
)
_WORD = re.compile(r"[a-z][a-z\-]*[a-z]|[a-z]")


def _title_words(title: str) -> list[str]:
    text = re.sub(r"['’]s\b", "", title.lower())
    return [w for w in dict.fromkeys(_WORD.findall(text)) if w not in _STOPWORDS and len(w) > 2]


def _covered(word: str, terms: Sequence[str]) -> bool:
    stem = word[:6]
    for term in terms:
        for part in re.split(r"[\s\-]+", str(term).lower()):
            if part and (part.startswith(stem) or word.startswith(part[:6])) and min(len(part), len(word)) >= 3:
                return True
    return False


def topic_block(topic: Mapping[str, Any], prompt_version: str = DEFAULT_PROMPT_VERSION) -> dict[str, Any]:
    """Topic part of the prompt. v3 is the experiment's block; v3.1 adds the structured profile."""
    from src.curatorial_relevance import build_topic_profile

    profile = build_topic_profile(dict(topic))
    sem = profile.semantics
    semd = sem.to_dict() if sem is not None else {}
    constraints: list[str] = []
    for c in semd.get("constraints", []):
        text = f"{c['facet']}: {', '.join(map(str, c['values']))}"
        if c.get("span"):
            text += f" (years {c['span'][0]}-{c['span'][1]})"
        if text not in constraints:
            constraints.append(text)
    block: dict[str, Any] = {
        "title": topic.get("title_en"),
        "description": topic.get("description_en"),
        "derived_constraints": constraints,
        "derived_promises": list(dict.fromkeys([*semd.get("required_promises", []), *semd.get("promises", [])])),
    }
    if prompt_version == "v3":
        return block

    pdict = profile.to_dict()
    year_range = pdict.get("year_range")
    period = (f"{year_range[0]}-{year_range[1]}" if year_range else
              str(pdict["exact_year"]) if pdict.get("exact_year") else None)
    for c in semd.get("constraints", []):
        if c.get("facet") == "period" and not period:
            period = f"{c['span'][0]}-{c['span'][1]}" if c.get("span") else ", ".join(map(str, c["values"]))
    place = [str(v) for c in semd.get("constraints", []) if c.get("facet") in {"place", "culture"} for v in c["values"]]
    work_type = [str(v) for c in semd.get("constraints", []) if c.get("facet") in {"work_type", "genre"}
                 for v in c["values"]]
    anchors = list(dict.fromkeys([*(pdict.get("anchor_terms") or []), *(pdict.get("related_terms") or [])]))
    style = list(pdict.get("generic_terms") or []) + list(pdict.get("modifier_terms") or [])
    artist = pdict.get("artist")
    accounted = [*place, *work_type, *anchors, *style, *(str(artist).split() if artist else []),
                 *([semd["lead_subject"]] if semd.get("lead_subject") else [])]
    other = [w for w in _title_words(str(topic.get("title_en") or ""))
             if not w.isdigit() and not re.fullmatch(r"\d+(-\d+)?", w) and not _covered(w, accounted)]
    block["profile"] = {
        "topic_type": topic.get("category") or pdict.get("category"),
        "period": period,
        "place_or_culture": list(dict.fromkeys(place)),
        "work_type": list(dict.fromkeys(work_type)),
        "artist": artist,
        "anchor_terms": anchors,
        "style_words": list(dict.fromkeys(style)),
        "other_title_words": other,
    }
    return block


def build_prompt(system: str, block: Mapping[str, Any], works: Mapping[str, str]) -> str:
    lines = [system.strip(), "", "=== TOPIC ===", f"Title: {block['title']}", f"Description: {block['description']}"]
    if block.get("derived_constraints") or block.get("derived_promises"):
        lines.append("Automatic hints (derived by software from the title; may be wrong or incomplete; "
                     "the title and description are authoritative):")
        if block.get("derived_constraints"):
            lines.append("  constraints: " + "; ".join(block["derived_constraints"]))
        if block.get("derived_promises"):
            lines.append("  motif words: " + ", ".join(block["derived_promises"]))
    profile = block.get("profile")
    if profile:
        def _fmt(value: Any) -> str:
            if isinstance(value, (list, tuple)):
                return ", ".join(map(str, value)) if value else "none"
            return str(value) if value else "none"

        lines += [
            "Structured topic profile:",
            f"  topic type: {_fmt(profile.get('topic_type'))}",
            f"  period: {_fmt(profile.get('period'))}",
            f"  place or culture: {_fmt(profile.get('place_or_culture'))}",
            f"  work type: {_fmt(profile.get('work_type'))}",
            f"  artist: {_fmt(profile.get('artist'))}",
            f"  anchor terms (derived by software): {_fmt(profile.get('anchor_terms'))}",
            f"  style words: {_fmt(profile.get('style_words'))}",
            f"  other title words: {_fmt(profile.get('other_title_words'))}",
        ]
    lines += ["", f"=== CANDIDATE WORKS ({len(works)}) ==="]
    for i, (cid, card) in enumerate(works.items(), 1):
        lines += [f"--- Work {i} | canonical_id: {cid}", card, ""]
    lines.append("Return JSON with one entry per work, in the same order.")
    return "\n".join(lines)


# ---------------------------------------------------------------------- work cards (read-only DB)
ATTRIBUTION_FIELDS = ("artist_display_original", "attribution_qualifier", "attribution_evidence",
                      "cultural_attribution")
CONTEXT_FIELDS = ("depicts", "subject", "iconclass", "genre", "theme", "keyword", "style",
                  "movement", "school", "place", "alt_title")
MAX_DESCRIPTION_CHARS = 700
MAX_VALUES_PER_FIELD = 12
ICONCLASS_CODE = re.compile(r"[0-9A-Z]+[0-9A-Z()+:.,\s\-]*")


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3].rsplit(" ", 1)[0] + "..."


def _json_list(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return [raw] if raw else []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def work_card(conn: sqlite3.Connection, cid: str) -> str:
    """Text-only catalogue card, identical to the experiment's ``build_inputs.work_card``."""
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM normalized_artworks WHERE canonical_id = ?", (cid,)).fetchone()
    if row is None:
        return "(no catalogue record available)"
    facts: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for f in conn.execute("SELECT field, value, source FROM artwork_facts WHERE canonical_id = ? "
                          "ORDER BY field, rowid", (cid,)):
        facts[f["field"]].append((f["value"], f["source"]))
    lines = [f"Title: {row['title']}", f"Artist: {row['artist_name']}"]
    attribution = [f"{k}: {_clip(v, 200)} [{s}]" for k, vals in facts.items()
                   if k in ATTRIBUTION_FIELDS or k.startswith("producer:") for v, s in vals[:3]]
    if attribution:
        lines.append("Attribution statements: " + " | ".join(attribution[:6]))
    for label, value in (("Date", row["creation_date"]), ("Culture", row["culture"]),
                         ("Cultural origin", row["cultural_origin"]), ("Place of origin", row["origin_place"]),
                         ("Classification", row["classification"]), ("Style/period", row["style_or_period"])):
        if value:
            lines.append(f"{label}: {value}")
    technique = _json_list(row["artistic_technique_json"])
    if technique:
        lines.append("Technique/medium: " + _clip("; ".join(technique), 300))
    subjects = _json_list(row["subjects_json"])
    if subjects:
        lines.append("Museum subject/department tags: " + _clip("; ".join(dict.fromkeys(subjects)), 400))
    descriptions = facts.get("description", [])
    if descriptions:
        value, source = descriptions[0]
        lines.append(f"Curator description [{source}]: {_clip(value, MAX_DESCRIPTION_CHARS)}")
    for fname in CONTEXT_FIELDS:
        vals = facts.get(fname)
        if not vals:
            continue
        by_source: dict[str, list[str]] = defaultdict(list)
        for v, s in vals:
            if fname == "iconclass" and ICONCLASS_CODE.fullmatch(v.strip()):
                continue  # bare notation codes carry no readable meaning for a text judge
            if v not in by_source[s]:
                by_source[s].append(_clip(v, 120))
        if not by_source:
            continue
        parts = [f"{'; '.join(vs[:MAX_VALUES_PER_FIELD])} [{s}]" for s, vs in by_source.items()]
        lines.append(f"Fact {fname}: " + " | ".join(parts))
    return "\n".join(lines)


def _safe_card(conn: sqlite3.Connection, cid: str) -> str:
    try:
        return work_card(conn, cid)
    except sqlite3.Error:
        return "(no catalogue record available)"


def open_knowledge_db(path: Path | None = None) -> sqlite3.Connection:
    """Read-only connection (``mode=ro``); the judge never writes the knowledge DB."""
    conn = sqlite3.connect(f"file:{path or DEFAULT_KNOWLEDGE_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------- cache
class JudgeCache:
    """Append-only JSONL cache keyed by (prompt_version, topic_id, canonical_id).

    ``extra_paths`` are read-only seeds (the experiment cache uses ``prompt_key``).
    """

    def __init__(self, path: Path, extra_paths: Sequence[Path] = ()):
        self.path = Path(path)
        self._rows: dict[tuple[str, str, str], dict[str, Any]] = {}
        for source in (*extra_paths, self.path):
            if not Path(source).is_file():
                continue
            for line in Path(source).read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                version = row.get("prompt_version") or row.get("prompt_key")
                if row.get("verdict") not in FLAG_BY_VERDICT or not version:
                    continue
                self._rows[(str(version), str(row.get("topic_id")), str(row.get("canonical_id")))] = row

    def get(self, version: str, topic_id: str, cid: str) -> dict[str, Any] | None:
        return self._rows.get((version, topic_id, cid))

    def put(self, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                self._rows[(row["prompt_version"], row["topic_id"], row["canonical_id"])] = row


# ---------------------------------------------------------------------- judging
def _entry(cid: str, row: Mapping[str, Any], *, source: str, version: str) -> dict[str, Any]:
    verdict = str(row["verdict"])
    return {
        "canonical_id": cid,
        "verdict": verdict,
        "flag": FLAG_BY_VERDICT[verdict],
        "unmet_promise": row.get("unmet_promise"),
        "reason": row.get("reason"),
        "source": source,
        "prompt_version": version,
        "model": row.get("served_model") or row.get("model"),
    }


def _not_evaluated(cid: str, reason: str, version: str) -> dict[str, Any]:
    return {"canonical_id": cid, "verdict": None, "flag": "not_evaluated", "unmet_promise": None,
            "reason": None, "source": "none", "prompt_version": version, "model": None,
            "not_evaluated_reason": reason}


def review_guard(config: JudgeConfig) -> ModelCallGuard:
    """A separate allowance for the judge on the shared ledger and the shared monthly cap.

    The judge never consumes the call allowance of an active copy guard (headline/caption).
    """
    outer = active_guard()
    ledger = outer.budget.ledger_path if outer is not None and outer.budget.ledger_path else default_ledger_path()
    guard = ModelCallGuard(ModelBudget(
        max_calls_per_package=config.max_calls,
        monthly_cost_cap_usd=min(default_monthly_cap_usd(),
                                 outer.budget.monthly_cost_cap_usd if outer is not None else float("inf")),
        ledger_path=ledger,
        run_cost_cap_usd=config.review_cost_cap_usd,
    ))
    if outer is not None and outer.circuit_open_reason:
        guard.circuit_open_reason = outer.circuit_open_reason
    return guard


def _make_client() -> Any | None:
    key = os.environ.get("GOOGLE_GEMINI_API_KEY")
    if not key:
        return None
    from src.gemini_ai import _create_client

    return _create_client(key)


def judge_works(
    topic: Mapping[str, Any],
    cids: Sequence[str],
    *,
    config: JudgeConfig,
    cards: Mapping[str, str] | None = None,
    conn: sqlite3.Connection | None = None,
    client: Any = None,
    cache: JudgeCache | None = None,
    guard: ModelCallGuard | None = None,
) -> dict[str, dict[str, Any]]:
    """Verdict entry per canonical id: cache first, then one batch call (live mode only)."""
    version = config.prompt_version
    topic_id = str(topic.get("topic_id") or "")
    ids = list(dict.fromkeys(str(c) for c in cids if c))
    if cache is None:
        cache = JudgeCache(config.cache_path, config.extra_cache_paths)
    out: dict[str, dict[str, Any]] = {}
    todo: list[str] = []
    for cid in ids:
        row = cache.get(version, topic_id, cid)
        if row is not None:
            out[cid] = _entry(cid, row, source="cache", version=version)
        else:
            todo.append(cid)
    if not todo:
        return out

    def _all(reason: str) -> dict[str, dict[str, Any]]:
        for cid in todo:
            out[cid] = _not_evaluated(cid, reason, version)
        return out

    if config.mode != "live":
        return _all("judge_cache_miss" if config.mode == "cache_only" else "judge_off")
    if not is_model_available(config.model):
        return _all("model_unavailable")
    if client is None:
        client = _make_client()
        if client is None:
            return _all("judge_api_key_missing")

    ordered = order_ids(topic_id, todo)
    if cards is None:
        own_conn = conn is None
        db = conn or open_knowledge_db()
        try:
            cards = {cid: _safe_card(db, cid) for cid in ordered}
        finally:
            if own_conn:
                db.close()
    text = build_prompt(load_prompt(version), topic_block(topic, version), {c: cards[c] for c in ordered})
    max_out = OUTPUT_TOKENS_BASE + OUTPUT_TOKENS_PER_WORK * len(ordered)
    guard = guard or review_guard(config)

    parsed: JudgeBatch | None = None
    failure: str | None = None
    response = None
    with use_guard(guard):
        with guarded_call(PURPOSE, config.model, input_tokens=input_token_bound(text),
                          max_output_tokens=max_out) as call:
            if call["skip"]:
                failure = call["skip"]
            else:
                try:
                    from google.genai import types

                    response = client.models.generate_content(
                        model=config.model, contents=text,
                        config=types.GenerateContentConfig(
                            temperature=0.0, max_output_tokens=max_out,
                            response_mime_type="application/json", response_schema=JudgeBatch,
                            thinking_config=types.ThinkingConfig(thinking_level="minimal")))
                    call["response"] = response
                    parsed = JudgeBatch.model_validate_json(response.text)
                except Exception as exc:  # recorded on the ledger; production never stops here
                    if response is None:
                        call["outcome"], call["reason"] = "error", classify_model_error(exc)
                        failure = "model_not_found" if is_model_not_found_error(exc) else call["reason"]
                    else:
                        call["outcome"], call["reason"] = "rejected", "model_output_invalid"
                        failure = "model_output_invalid"
                    logger.warning("[judge] %s for topic %s (%s)", failure, topic_id, type(exc).__name__)
    if parsed is None:
        return _all(failure or "model_output_invalid")

    served = getattr(response, "model_version", None) or config.model
    got = {w.canonical_id: w for w in parsed.works}
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    fresh: list[dict[str, Any]] = []
    for cid in todo:
        w = got.get(cid)
        if w is None:
            out[cid] = _not_evaluated(cid, "judge_missing_verdict", version)
            continue
        row = {"prompt_version": version, "topic_id": topic_id, "canonical_id": cid, "verdict": w.verdict,
               "unmet_promise": w.unmet_promise, "reason": w.reason, "model": config.model,
               "served_model": served, "batch_size": len(ordered), "at": now}
        fresh.append(row)
        out[cid] = _entry(cid, row, source="model", version=version)
    cache.put(fresh)
    return out


def _counts(entries: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return {flag: sum(1 for e in entries if e["flag"] == flag) for flag in FLAGS}


def review_selection(
    topic: Mapping[str, Any],
    selected_ids: Sequence[str],
    backup_ids: Sequence[str],
    *,
    config: JudgeConfig,
    cards: Mapping[str, str] | None = None,
    conn: sqlite3.Connection | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """Judge a selection, propose backups for ``warn`` works and set the package review flag.

    Never removes or swaps a work and never blocks publishing (``blocks_publish`` is always False).
    """
    if config.mode == "off":
        return {"enabled": False, "status": "disabled", "needs_human_review": False, "blocks_publish": False}
    cache = JudgeCache(config.cache_path, config.extra_cache_paths)
    guard = review_guard(config)
    selected = list(dict.fromkeys(str(c) for c in selected_ids if c))
    kwargs = dict(config=config, cards=cards, conn=conn, client=client, cache=cache, guard=guard)
    verdicts = judge_works(topic, selected, **kwargs)
    works = [{"slot_index": i, **verdicts[cid]} for i, cid in enumerate(selected)]
    warned = [w for w in works if w["flag"] == "warn"]

    pool = [c for c in dict.fromkeys(str(b) for b in backup_ids if b) if c not in set(selected)]
    backups: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []
    if warned:
        if pool:
            backup_verdicts = judge_works(topic, pool, **kwargs)
            backups = [backup_verdicts[c] for c in pool]
        free = [b for b in backups if b["flag"] == "ok"]
        for w in warned:
            if free:
                b = free.pop(0)
                suggestions.append({"replace": w["canonical_id"], "with": b["canonical_id"], "backup_flag": "ok",
                                    "reason": "next_fitting_backup"})
                continue
            if not pool:
                reason = "no_backup_candidates"
            elif any(b["flag"] == "not_evaluated" for b in backups):
                reason = "backup_not_evaluated"
            else:
                reason = "no_fitting_backup"
            suggestions.append({"replace": w["canonical_id"], "with": None, "backup_flag": None, "reason": reason})

    counts = _counts(works)
    reasons = [f"judge_{flag}:{counts[flag]}" for flag in ("warn", "unsure", "not_evaluated") if counts[flag]]
    if works and counts["not_evaluated"] == len(works):
        status = "not_evaluated"
    elif counts["not_evaluated"]:
        status = "partial"
    else:
        status = "evaluated"
    usage = guard.package_summary()
    return {
        "enabled": True,
        "mode": config.mode,
        "prompt_version": config.prompt_version,
        "model": config.model,
        "model_fallback_reason": config.model_fallback_reason,
        "status": status,
        "needs_human_review": bool(reasons),
        "blocks_publish": False,
        "review_reasons": reasons,
        "counts": counts,
        "works": works,
        "backups": backups,
        "suggestions": suggestions,
        "usage": {k: usage[k] for k in ("calls", "skipped", "input_tokens", "output_tokens", "estimated_cost_usd")},
    }


# ---------------------------------------------------------------------- selection-time fit
MAX_SELECTION_ROUNDS = 4


def _work_id(item: Any) -> str:
    if isinstance(item, Mapping):
        return str(item.get("canonical_id") or item.get("id") or "").strip()
    return str(getattr(item, "canonical_id", "") or getattr(item, "id", "") or "").strip()


def judge_filtered_selection(
    topic: Mapping[str, Any],
    select: Callable[[set[str]], Any],
    blocked_ids: set[str],
    *,
    config: JudgeConfig | None,
    conn: sqlite3.Connection | None = None,
    client: Any = None,
    max_rounds: int = MAX_SELECTION_ROUNDS,
) -> tuple[Any, list[dict[str, Any]]]:
    """Run ``select(blocked)`` until no selected or pre-selected fallback work is ``does_not_fit``.

    Round 4 (owner brief, 2026-12-09): the judge's topic-level verdict acts inside selection.
    The check looks at the outcome, not the path: a work that reached a slot through an image
    resolution or download replacement is judged like any other. ``unsure`` never excludes.
    Cached verdicts are reused, so each round only asks about new works; ``cache_only`` mode
    never calls the model and never excludes a work it has no verdict for.
    Returns the final ``SelectionResult`` and the excluded works.
    """
    blocked = set(blocked_ids)
    if config is None or config.mode == "off":
        return select(blocked), []
    cache = JudgeCache(config.cache_path, config.extra_cache_paths)
    guard = review_guard(replace(config, max_calls=max(1, max_rounds) + 1))
    excluded: list[dict[str, Any]] = []

    def _verdicts(res: Any) -> tuple[list[str], dict[str, dict[str, Any]]]:
        ids = [c for c in dict.fromkeys(_work_id(w) for w in (*res.selected, *res.fallbacks)) if c]
        return ids, judge_works(topic, ids, config=config, conn=conn, client=client, cache=cache, guard=guard)

    def _exclude(ids: Sequence[str], verdicts: Mapping[str, Mapping[str, Any]]) -> set[str]:
        bad = {c for c in ids if verdicts[c].get("verdict") == "does_not_fit"}
        for c in ids:
            if c in bad:
                excluded.append({"canonical_id": c, "reason_code": "judge_does_not_fit",
                                 "unmet_promise": verdicts[c].get("unmet_promise"),
                                 "reason": verdicts[c].get("reason")})
        return bad

    res = None
    for _ in range(max(1, max_rounds)):
        res = select(blocked)
        ids, verdicts = _verdicts(res)
        bad = _exclude(ids, verdicts)
        if not bad:
            return _with_exclusions(res, excluded), excluded
        blocked |= bad
    # Rounds exhausted: one last selection without the excluded works; anything still judged
    # off-topic is dropped, never kept (the package then reports a shortfall).
    res = select(blocked)
    ids, verdicts = _verdicts(res)
    bad = _exclude(ids, verdicts)
    if bad:
        kept = tuple(w for w in res.selected if _work_id(w) not in bad)
        target = int(getattr(res, "target_works", 0) or len(res.selected))
        # Studio's 422 message reads the shortfall; without it the owner saw "0 works missing".
        shortfall = {**dict(res.shortfall or {}), "missing_works": max(0, target - len(kept)),
                     "judge_excluded": len(excluded)}
        res = replace(res, selected=kept, fallbacks=tuple(w for w in res.fallbacks if _work_id(w) not in bad),
                      sufficient=False, shortfall=shortfall)
    return _with_exclusions(res, excluded), excluded


def _with_exclusions(res: Any, excluded: Sequence[Mapping[str, Any]]) -> Any:
    if not excluded:
        return res
    counts = dict(res.rejected_counts or {})
    counts["judge_does_not_fit"] = len(excluded)
    return replace(res, rejected_counts=counts,
                   rejected_candidates=(*[dict(e) for e in excluded], *tuple(res.rejected_candidates or ())))


def with_mode(config: JudgeConfig, mode: str) -> JudgeConfig:
    return replace(config, mode=_normalize_mode(mode))
