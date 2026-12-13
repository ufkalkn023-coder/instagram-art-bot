"""Episode research briefs from the YouTube archive as a fact source for carousel copy.

``scripts/sync_research_briefs.py`` copies the text briefs into ``data/research_briefs/``
(git-ignored: the briefs quote video transcripts verbatim and the repository is public).
A brief is research only. Its sentences are never copied into a caption: the copy writer
gets short excerpts as ``research_notes.video_research`` with an explicit rewrite rule, and
the autonomous gate rejects a caption that shares an 8-word run with the brief.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIEFS_DIR = ROOT / "data" / "research_briefs"
MAX_FACTS_PER_WORK = 3
MAX_FACT_CHARS = 260
REWRITE_RULE = ("Video research is a fact source only: restate a fact in your own words, never quote "
                "or closely paraphrase it, and keep museum record fields as the authority for dates.")

_BULLET_RE = re.compile(r"^- \[(\d{1,2}:\d{2}(?::\d{2})?)\]\((https://www\.youtube\.com/watch\?v=[\w-]+&t=\d+s)\)\s*(.+)$")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_BRIEF_PATH_RE = re.compile(r"^[a-z0-9-]+/[a-z0-9-]+\.md$")


def brief_path(topic: Mapping[str, Any], root: Path = DEFAULT_BRIEFS_DIR) -> Path | None:
    relative = str(topic.get("research_brief") or "").strip()
    if not _BRIEF_PATH_RE.match(relative):
        return None
    return Path(root) / relative


def load_brief(topic: Mapping[str, Any], root: Path = DEFAULT_BRIEFS_DIR) -> str:
    path = brief_path(topic, root)
    if path is None or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def brief_passages(text: str) -> list[dict[str, str]]:
    """Transcript passages with their timestamped video link."""
    passages: list[dict[str, str]] = []
    for line in text.splitlines():
        if match := _BULLET_RE.match(line.strip()):
            passages.append({"text": _BOLD_RE.sub(r"\1", match.group(3)).strip(), "source": match.group(2)})
    return passages


def _keys(art: Mapping[str, Any]) -> list[str]:
    artist = str(art.get("artist") or art.get("artist_name") or "")
    title = str(art.get("title") or "")
    keys = [w for w in re.findall(r"[A-Za-zÀ-ɏ'-]{4,}", artist) if w[0].isupper()][-1:]
    words = [w for w in re.findall(r"[A-Za-zÀ-ɏ'-]{5,}", title)]
    if len(words) >= 2:
        keys.append(" ".join(title.split()[:4]))
    return [k for k in keys if k]


def facts_for_artwork(passages: Sequence[Mapping[str, str]], art: Mapping[str, Any]) -> list[dict[str, str]]:
    keys = [k.casefold() for k in _keys(art)]
    if not keys:
        return []
    facts: list[dict[str, str]] = []
    for passage in passages:
        for sentence in _SENTENCE_RE.split(passage["text"]):
            low = sentence.casefold()
            if any(k in low for k in keys) and 40 <= len(sentence) <= MAX_FACT_CHARS:
                facts.append({"text": sentence.strip(), "source": passage["source"]})
                break
        if len(facts) >= MAX_FACTS_PER_WORK:
            break
    return facts


def attach_topic_brief(context: MutableMapping[str, Any] | None, topic: Mapping[str, Any],
                       artworks: Sequence[MutableMapping[str, Any]], *, root: Path = DEFAULT_BRIEFS_DIR) -> dict[str, Any]:
    """Attach brief excerpts to each work's ``research_notes``; return the lineage record."""
    text = load_brief(topic, root)
    lineage: dict[str, Any] = {"available": bool(text), "brief": topic.get("research_brief")}
    if not text:
        if context is not None and topic.get("research_brief"):
            context.setdefault("uncertain", []).append("research_brief_missing")
        return lineage
    passages = brief_passages(text)
    attached = 0
    for art in artworks:
        facts = facts_for_artwork(passages, art)
        if not facts:
            continue
        notes = dict(art.get("research_notes") or {})
        notes["video_research"] = facts
        notes["video_research_rule"] = REWRITE_RULE
        art["research_notes"] = notes
        attached += 1
    lineage.update(works_with_facts=attached, sources=sorted({p["source"].split("&t=")[0] for p in passages})[:12])
    if context is not None:
        context["research_brief"] = {**lineage, "origin": "research_brief"}
    return lineage


def brief_text_for_gate(topic: Mapping[str, Any], root: Path = DEFAULT_BRIEFS_DIR) -> str:
    """Only the transcript passages (the part a caption must never copy)."""
    return "\n".join(p["text"] for p in brief_passages(load_brief(topic, root)))
