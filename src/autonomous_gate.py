"""Autonomous approval gate: the checks that stand in for the owner's review (2026-12-11).

The owner decided that Artfolio runs end to end without manual steps. A Studio package may
be approved by the autopilot only when every check below passes; otherwise it is rejected
and production moves on. The gate never relaxes an existing check: Studio ``approve_package``
still re-runs preflight, the editorial quality gate, the publish gate and the approval
blockers (selection judge, cover claims) after this gate passes.

Checks (each failure is a short code; the autopilot logs them for the daily report):

* existing gates: editorial quality gate (12 items + AI-slop), caption fact check, open
  approval blockers, model or curated copy (never a deterministic template);
* rights: every work is public domain with a CC0 or Public Domain Mark image licence,
  ``rights_state`` verified, never a non-commercial source (V&A, Mauritshuis ...);
* text: English viewer copy with no em-dash, no spaced hyphen or en dash between clauses,
  no banned cliche, date ranges written out in prose, the museum's own date string kept in
  each credit, "(?)" attribution marks kept, no sentence copied from a research brief;
* image: contain-only cover and inner slides (see ``src.contain_policy``), the cover work
  is not repeated inside, the topic term is on the cover (headline, subtitle or credit), and
  each work's image shows what its record says (``src.image_record_match``, owner decision
  2026-12-15, #114: blank image, text page, or a named subject Vision cannot see);
* search: the topic term is in the caption opening Instagram shows before "more" (about 125
  characters), where Instagram search reads it (owner decision 2026-12-15, backlog #211/#253);
* story similarity does not block;
* repetition: no work published in the last 90 days or already waiting in the queue.

Advisories never block: they are recorded on the attempt so the owner can decide later
whether one should become a check (changing the gate needs owner approval).
"""

from __future__ import annotations

import re
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from src.contain_policy import manifest_contain_violations
from src.editorial_copy_rules import BANNED_AI_CLICHES
from src.image_record_match import package_mismatches
from src.rights_policy import is_non_commercial_artwork
from src.text_folding import fold_diacritics

OPEN_IMAGE_LICENSES = frozenset({"cc0-1.0", "cc0", "pdm-1.0", "public domain", "public-domain"})
VERIFIED_RIGHTS_STATE = "verified_open_usable"
BRIEF_COPY_WORDS = 8  # an 8-word run shared with a research brief counts as copied
CREDIT_PREFIX_RE = re.compile(r"^(?:\d+\.\s|Cover:\s)")
SPACED_DASH_RE = re.compile(r"\s[-–]\s|--")
NUMERIC_RANGE_RE = re.compile(r"\b1\d{3}\s*[-–/]\s*\d{2,4}\b")
HASHTAG_LINE_RE = re.compile(r"^(?:#\w+\s*)+$")
CAPTION_PREVIEW_CHARS = 125  # caption text Instagram shows before "more"
LAST_SLIDE_RE = re.compile(r"\b(?:last|final|closing)\s+slide\b", re.IGNORECASE)
_STOP = frozenset({
    "the", "and", "with", "from", "that", "this", "their", "into", "over", "about", "painted",
    "paintings", "painting", "works", "work", "how", "what", "when", "where", "which", "who",
    "art", "artists", "artist", "a", "an", "of", "in", "on", "to", "for", "by", "as", "at",
})


@dataclass
class GateContext:
    """Facts the gate needs that are not in the manifest."""

    recent_published_ids: frozenset[str] = frozenset()  # published within the repeat window
    queued_ids: frozenset[str] = frozenset()  # works in READY or CLAIMED queue packages
    # Works the publisher refuses: ever published, or an embargoed source (history_tracker.get_posted_ids;
    # only ``in`` is meaningful, the embargo is not a list of ids).
    protected_ids: Container[str] = frozenset()
    safe_composition_ids: set[str] | None = None  # contain-safe Cover Lab compositions
    research_brief_text: str = ""
    extra_cliches: tuple[str, ...] = ()


@dataclass
class GateResult:
    passed: bool
    failures: list[str] = field(default_factory=list)
    checks: dict[str, bool] = field(default_factory=dict)
    advisories: list[str] = field(default_factory=list)  # recorded, never blocking

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "failures": list(self.failures), "checks": dict(self.checks),
                "advisories": list(self.advisories)}


def _text(value: object) -> str:
    return str(value or "").strip()


def _cid(art: Mapping[str, Any]) -> str:
    return _text(art.get("canonical_id") or art.get("id") or art.get("artwork_id"))


def package_artworks(manifest: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    cover = manifest.get("cover_artwork")
    inner = [a for a in manifest.get("artworks") or [] if isinstance(a, Mapping)]
    return ([cover] if isinstance(cover, Mapping) else []) + inner


def _artist(art: Mapping[str, Any]) -> str:
    return _text(art.get("artist") or art.get("artist_name"))


def _date(art: Mapping[str, Any]) -> str:
    return _text(art.get("date") or art.get("creation_date") or art.get("year"))


def _museum(art: Mapping[str, Any]) -> str:
    return _text(art.get("museum") or art.get("museum_name") or art.get("source"))


# ------------------------------------------------------------------ rights
def rights_failures(artworks: Iterable[Mapping[str, Any]]) -> list[str]:
    failures: list[str] = []
    for art in artworks:
        cid = _cid(art) or "unknown"
        licence = _text(art.get("image_license") or art.get("license")).casefold()
        if is_non_commercial_artwork(art):
            failures.append(f"rights_non_commercial_source:{cid}")
            continue
        if _text(art.get("rights_state")) != VERIFIED_RIGHTS_STATE:
            failures.append(f"rights_state_unverified:{cid}")
        if art.get("is_public_domain") is not True:
            failures.append(f"rights_not_public_domain:{cid}")
        if licence not in OPEN_IMAGE_LICENSES:
            failures.append(f"rights_licence_not_cc0_or_pd:{cid}")
    return failures


# ------------------------------------------------------------------ text
def split_caption(caption: str, artworks: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """Return (prose lines, credit lines). Hashtag and image-rights lines are neither."""
    museums = [m for m in (_museum(a) for a in artworks) if m]
    prose: list[str] = []
    credits: list[str] = []
    for raw in caption.splitlines():
        line = raw.strip()
        if not line or HASHTAG_LINE_RE.match(line) or line.lower().startswith("images:"):
            continue
        is_credit = bool(CREDIT_PREFIX_RE.match(line)) or (
            any(m in line for m in museums) and any(_date(a) and _date(a) in line for a in artworks)
        )
        (credits if is_credit else prose).append(line)
    return prose, credits


def cover_texts(manifest: Mapping[str, Any]) -> dict[str, str]:
    cover = manifest.get("cover_design") if isinstance(manifest.get("cover_design"), Mapping) else {}
    bundle = manifest.get("copy_bundle") if isinstance(manifest.get("copy_bundle"), Mapping) else {}
    return {
        "headline": _text(cover.get("headline") or bundle.get("cover_headline") or manifest.get("theme_title")),
        "kicker": _text(cover.get("kicker")),
        "subline": _text(cover.get("subline")),
    }


def _cliches(extra: Sequence[str]) -> list[str]:
    terms = list(BANNED_AI_CLICHES) + [t for t in extra if t]
    try:  # the shared AI-slop vocabulary used by the copy writer
        from src.carousel_copy import _load_slop_rules

        terms += [term for term, _ in _load_slop_rules()[0]]
    except Exception:  # pragma: no cover - the copy module is always importable in the repo
        pass
    return list(dict.fromkeys(t.casefold() for t in terms))


def _word_runs(text: str, n: int) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9']+", text.casefold())
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


# Instagram caps a post at five hashtags since December 2025; more fail or get dropped.
INSTAGRAM_MAX_HASHTAGS = 5
HASHTAG_RE = re.compile(r"(?<![\w&])#\w+")


def text_failures(manifest: Mapping[str, Any], ctx: GateContext) -> list[str]:
    failures: list[str] = []
    artworks = package_artworks(manifest)
    caption = _text(manifest.get("caption"))
    covers = cover_texts(manifest)
    viewer = {"caption": caption, **covers}
    for name, value in viewer.items():
        if "—" in value:
            failures.append(f"em_dash:{name}")
    prose, credits = split_caption(caption, artworks)
    prose_text = "\n".join([*prose, covers["headline"], covers["kicker"]])
    if SPACED_DASH_RE.search(prose_text):
        failures.append("sentence_dash")
    hashtags = HASHTAG_RE.findall(caption)
    if len(hashtags) > INSTAGRAM_MAX_HASHTAGS:
        failures.append(f"hashtag_limit:{len(hashtags)}")
    if NUMERIC_RANGE_RE.search(prose_text):
        failures.append("numeric_date_range_in_prose")
    low = prose_text.casefold()
    found = [t for t in _cliches(ctx.extra_cliches) if re.search(rf"(?<!\w){re.escape(t)}(?!\w)", low)]
    if found:
        failures.append("banned_cliche:" + ",".join(sorted(found)[:5]))
    credit_text = "\n".join(credits)
    for art in artworks:
        date = _date(art)
        if date and date not in credit_text:
            failures.append(f"credit_date_not_original:{_cid(art)}")
    marked = sum(1 for art in artworks if any("(?)" in _text(art.get(k)) for k in ("artist", "artist_name", "title", "date")))
    if marked and caption.count("(?)") < marked:
        failures.append("attribution_question_mark_dropped")
    if ctx.research_brief_text and _word_runs(caption, BRIEF_COPY_WORDS) & _word_runs(ctx.research_brief_text, BRIEF_COPY_WORDS):
        failures.append("copied_from_research_brief")
    if manifest.get("info_slides") and LAST_SLIDE_RE.search(caption):
        # The timeline (#99) is the last slide now; "the last slide shows ..." would point at it.
        failures.append("caption_last_slide_is_info_slide")
    return failures


# ------------------------------------------------------------------ image
def topic_terms(topic: Mapping[str, Any]) -> list[str]:
    """Words that must appear on the cover for the viewer to see what the post is about."""
    explicit = [t for t in (topic.get("cover_terms") or []) if _text(t)]
    if explicit:
        return [_text(t) for t in explicit]
    artist = _text((topic.get("selection_criteria") or {}).get("artist"))
    if artist:
        return [artist.split()[-1]]
    words = re.findall(r"[A-Za-z][A-Za-z'\-]{3,}", _text(topic.get("title_en")))
    return [w for w in words if w.casefold() not in _STOP][:6]


def image_failures(manifest: Mapping[str, Any], ctx: GateContext) -> list[str]:
    failures = list(manifest_contain_violations(manifest, safe_composition_ids=ctx.safe_composition_ids))
    cover = manifest.get("cover_artwork") if isinstance(manifest.get("cover_artwork"), Mapping) else None
    inner_ids = {_cid(a) for a in manifest.get("artworks") or [] if isinstance(a, Mapping)}
    if cover is None:
        failures.append("cover_artwork_missing")
    elif _cid(cover) in inner_ids:
        failures.append("cover_artwork_repeated_inside")
    topic = manifest.get("topic") if isinstance(manifest.get("topic"), Mapping) else {}
    terms = topic_terms(topic)
    cover_text = " ".join(cover_texts(manifest).values()).casefold()
    if terms and not any(t.casefold() in cover_text for t in terms):
        failures.append("topic_term_not_on_cover")
    failures.extend(package_mismatches(package_artworks(manifest)))  # #114; skipped where Vision cannot run
    return failures


def search_failures(manifest: Mapping[str, Any]) -> list[str]:
    """The topic term must be in the caption text shown before "more" (accents folded).

    Reads the raw caption start, as Instagram shows it: an opening sentence that names a
    museum and a year is still the opening, even where ``split_caption`` would call it a credit.
    """
    topic = manifest.get("topic") if isinstance(manifest.get("topic"), Mapping) else {}
    terms = [fold_diacritics(t).casefold() for t in topic_terms(topic)]
    opening = " ".join(_text(manifest.get("caption")).split())[:CAPTION_PREVIEW_CHARS]
    opening = fold_diacritics(opening).casefold()
    if terms and not any(t in opening for t in terms):
        return ["caption_hook_lacks_topic_term"]
    return []


# ------------------------------------------------------------------ existing gates
def existing_gate_failures(manifest: Mapping[str, Any]) -> list[str]:
    from src.caption_fact_check import check_caption_facts
    from src.publish_gate import approval_blockers, manual_copy_pending

    failures: list[str] = []
    editorial = manifest.get("editorial_quality")
    if not isinstance(editorial, Mapping) or editorial.get("passed") is not True:
        reasons = (editorial or {}).get("blocking_reasons") if isinstance(editorial, Mapping) else None
        failures.append("editorial_quality_failed" + (":" + ",".join(map(str, reasons[:3])) if reasons else ""))
    preflight = manifest.get("preflight")
    if isinstance(preflight, Mapping) and preflight.get("passed") is False:
        failures.append("preflight_failed")
    facts = check_caption_facts(manifest)
    if not facts.passed:
        failures.append("caption_fact_errors:" + ",".join(sorted({f.code for f in facts.errors})))
    audit = manifest.get("selection_audit") if isinstance(manifest.get("selection_audit"), Mapping) else {}
    copy_origin = (audit or {}).get("copy_origin")
    if copy_origin != "existing_gemini" and not isinstance(manifest.get("manual_copy"), Mapping):
        failures.append("template_copy")
    elif manual_copy_pending(manifest) and not manifest.get("autopilot_curated_copy"):
        failures.append("manual_copy_not_curated")
    for blocker in approval_blockers(manifest):
        if blocker["code"] != "stale_gate_result":  # approve_package recomputes stale results
            failures.append(f"approval_blocker:{blocker['code']}")
    similarity = manifest.get("story_similarity")
    if isinstance(similarity, Mapping) and similarity.get("blocked"):
        failures.append("story_similarity_blocked")
    return failures


def repetition_failures(manifest: Mapping[str, Any], ctx: GateContext) -> list[str]:
    failures: list[str] = []
    for art in package_artworks(manifest):
        cid = _cid(art)
        if cid in ctx.recent_published_ids:
            failures.append(f"published_within_90_days:{cid}")
        elif cid in ctx.protected_ids:
            failures.append(f"publisher_blocks:{cid}")
        if cid in ctx.queued_ids:
            failures.append(f"already_in_queue:{cid}")
    return failures


# Owner decision 2026-12-15: for curated copy an Opus review judges (or, in the spec writer's
# isolated build, is about to judge), these become notes for the reviewer instead of hard
# failures. Platform, rights, truth-of-record (credit dates, attribution marks), em dashes,
# repetition and copying from research briefs stay hard for everyone.
REVIEW_JUDGED_PREFIXES = ("sentence_dash", "numeric_date_range_in_prose", "banned_cliche",
                          "topic_term_not_on_cover", "caption_fact_errors")


def copy_review_promoted(manifest: Mapping[str, Any]) -> bool:
    """True when the package's curated copy carries an Opus review verdict of promote."""
    record = manifest.get("autopilot_curated_copy")
    review = record.get("review") if isinstance(record, Mapping) else None
    return isinstance(review, Mapping) and review.get("verdict") == "promote"


def evaluate_autonomous_gate(manifest: Mapping[str, Any], ctx: GateContext | None = None, *,
                             review_judged: bool | None = None) -> GateResult:
    from src.carousel_copy import style_is_judged_by_review

    ctx = ctx or GateContext()
    if review_judged is None:
        review_judged = copy_review_promoted(manifest) or style_is_judged_by_review()
    groups = {
        "existing_gates": existing_gate_failures(manifest),
        "rights": rights_failures(package_artworks(manifest)),
        "text": text_failures(manifest, ctx),
        "image": image_failures(manifest, ctx),
        "repetition": repetition_failures(manifest, ctx),
        "search": search_failures(manifest),
    }
    topic = manifest.get("topic") if isinstance(manifest.get("topic"), Mapping) else {}
    if topic.get("category") == "work_first" and not review_judged:
        # Its topic fit is the review's call (editorial_quality_gate, owner decision 2026-12-16).
        groups["existing_gates"].append("work_first_without_review")
    advisories: list[str] = []
    if review_judged:
        for name, codes in groups.items():
            judged = [c for c in codes if c.startswith(REVIEW_JUDGED_PREFIXES)]
            groups[name] = [c for c in codes if c not in judged]
            advisories += [f"review_judged:{c}" for c in judged]
    failures = [code for codes in groups.values() for code in codes]
    return GateResult(passed=not failures, failures=failures,
                      checks={name: not codes for name, codes in groups.items()},
                      advisories=advisories)


def failure_category(code: str) -> str:
    """Short reason bucket for logs and the daily report (``rights_state_unverified:x`` -> ``rights``)."""
    head = code.split(":", 1)[0]
    for prefix, bucket in (("rights_", "rights"), ("cover_", "image"), ("inner_slide", "image"),
                           ("topic_term", "image"), ("image_record", "image"), ("em_dash", "text"), ("sentence_dash", "text"),
                           ("numeric_date", "text"), ("banned_cliche", "text"), ("credit_date", "text"),
                           ("attribution", "text"), ("copied_from", "text"), ("caption_last_slide", "text"), ("hashtag_limit", "text"), ("published_within", "repetition"),
                           ("already_in_queue", "repetition"), ("publisher_blocks", "publisher_block"),
                           ("caption_hook", "search")):
        if head.startswith(prefix):
            return bucket
    return head
