"""Run the caption fact check over stored packages and run records (read-only).

Scans JSON files under the given directories for objects that carry a caption
(Studio manifests: ``caption``/``caption_tr``/``artworks``; curation and production run
records: ``caption_en``/``caption_tr``/``works`` or ``artworks``), removes duplicate
caption pairs, runs ``check_caption_facts`` on each and writes one JSON summary.

    python scripts/measure_caption_fact_check.py --root /path/to/repo \
        --dirs output data/studio --out output/caption_check_2026-12/results.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from src.caption_fact_check import check_caption_facts

MAX_FILE_BYTES = 40_000_000


def _walk(obj: Any, path: str) -> Iterator[tuple[str, Mapping[str, Any]]]:
    if isinstance(obj, Mapping):
        caption = obj.get("caption") or obj.get("caption_en")
        has_works = isinstance(obj.get("artworks"), list) or isinstance(obj.get("works"), list)
        if isinstance(caption, str) and caption.strip() and has_works:
            yield path, obj
        for key, value in obj.items():
            yield from _walk(value, f"{path}/{key}")
    elif isinstance(obj, list):
        for index, value in enumerate(obj[:2000]):
            yield from _walk(value, f"{path}[{index}]")


def collect(root: Path, dirs: list[str]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for directory in dirs:
        base = root / directory
        for file in sorted(base.rglob("*.json")):
            if file.stat().st_size > MAX_FILE_BYTES:
                continue
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (ValueError, OSError, UnicodeDecodeError):
                continue
            for pointer, record in _walk(data, ""):
                caption_en = str(record.get("caption") or record.get("caption_en") or "")
                caption_tr = str(record.get("caption_tr") or "")
                digest = hashlib.sha256(f"{caption_en}\x00{caption_tr}".encode()).hexdigest()[:16]
                entry = seen.setdefault(
                    digest,
                    {"digest": digest, "source": f"{file.relative_to(root)}#{pointer}", "copies": 0, "record": record},
                )
                entry["copies"] += 1
    return list(seen.values())


def _copy_origin(record: Mapping[str, Any]) -> str:
    audit = record.get("selection_audit") if isinstance(record.get("selection_audit"), Mapping) else {}
    model = (audit or {}).get("model") if isinstance((audit or {}).get("model"), Mapping) else {}
    if record.get("use_gemini") is True or (model or {}).get("used") is True or record.get("model_status") == "used":
        return "model"
    if record.get("model_status") or model or "use_gemini" in record:
        return "template"
    return "unknown"


def _date_from_credit(line: str, title: str) -> str:
    from src.caption_fact_check import extract_date_mentions, fold

    remainder = fold(line).replace(fold(title), " ") if title else fold(line)
    return ", ".join(m.raw for m in extract_date_mentions(remainder, "en"))


def with_credit_dates(record: Mapping[str, Any]) -> tuple[Mapping[str, Any], bool]:
    """Summary run records drop work dates; recover them from the English credit lines.

    Credits are formatted from the same metadata, so this restores the metadata date. It
    makes the credit-date rule tautological for these records, which the report states.
    """
    key = "artworks" if isinstance(record.get("artworks"), list) and record.get("artworks") else "works"
    works = [dict(w) for w in record.get(key) or [] if isinstance(w, Mapping)]
    if not works or any(w.get("date") or w.get("year") for w in works):
        return record, False
    caption = str(record.get("caption") or record.get("caption_en") or "")
    lines = [ln.strip() for ln in caption.splitlines()]
    numbered = [ln.split(". ", 1)[1] for ln in lines if ln[:3].rstrip(". ").isdigit() and ". " in ln[:4]]
    cover_lines = [ln.split(":", 1)[1].strip() for ln in lines if ln.lower().startswith("cover:")]
    changed = False
    for work in works:
        title = str(work.get("title") or "")
        pool = cover_lines if work.get("slot") == "cover" else numbered
        for line in pool:
            artist = str(work.get("artist") or "").split("(")[0].strip()
            exact = f"{title}," in line
            if title and (exact or title[:30] in line) and (not artist or artist.split()[-1] in line):
                if not exact and any(f"{title}," in other for other in pool):
                    continue
                date = _date_from_credit(line, title)
                if date:
                    work["date"] = date
                    changed = True
                break
    return ({**record, key: works}, True) if changed else (record, False)


def measure(entries: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    errors_by_code: Counter[str] = Counter()
    unverified_by_code: Counter[str] = Counter()
    for entry in entries:
        record, dates_from_credits = with_credit_dates(entry["record"])
        report = check_caption_facts(record).to_dict()
        errors_by_code.update(f["code"] for f in report["errors"])
        unverified_by_code.update(f["code"] for f in report["unverified"])
        rows.append(
            {
                "digest": entry["digest"],
                "source": entry["source"],
                "copies": entry["copies"],
                "copy_origin": _copy_origin(record),
                "has_tr": bool(str(record.get("caption_tr") or "").strip()),
                "dates_from_credits": dates_from_credits,
                "report": report,
            }
        )
    return {
        "captions": len(rows),
        "with_tr": sum(r["has_tr"] for r in rows),
        "with_error": sum(bool(r["report"]["errors"]) for r in rows),
        "with_unverified": sum(bool(r["report"]["unverified"]) for r in rows),
        "errors_by_code": dict(errors_by_code.most_common()),
        "unverified_by_code": dict(unverified_by_code.most_common()),
        "by_origin": dict(Counter(r["copy_origin"] for r in rows)),
        "dates_from_credits": sum(r["dates_from_credits"] for r in rows),
        "rows": rows,
    }


# ------------------------------------------------------------------ seeded faults (recall)
_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = {2: "twenty", 3: "thirty", 4: "forty", 5: "fifty", 6: "sixty", 7: "seventy", 8: "eighty", 9: "ninety"}


def _spell_year(year: int) -> str:
    high, low = divmod(year, 100)
    if low == 0:
        tail = "hundred"
    elif low < 10:
        tail = f"oh {_ONES[low]}"
    elif low < 20:
        tail = _ONES[low]
    else:
        tens, ones = divmod(low, 10)
        tail = _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")
    return f"{_ONES[high]} {tail}"


def _insert_prose(caption: str, sentence: str) -> str:
    head, sep, rest = caption.partition("\n\n")
    return f"{head} {sentence}{sep}{rest}"


def _seed_mutations(record: Mapping[str, Any]) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """Each mutation: (expected error code, mutated record). Skips what does not apply."""
    from src.caption_fact_check import _build_work, _short_title

    works = [w for w in record.get("artworks") or [] if isinstance(w, Mapping)]
    caption = str(record.get("caption") or "")
    caption_tr = str(record.get("caption_tr") or "")
    built = [_build_work(w, {}) for w in works]
    dated = [b for b in built if b.interval]
    out: dict[str, tuple[str, Mapping[str, Any]]] = {}
    if not works or not caption:
        return out
    first = dated[0] if dated else None
    if first and caption_tr:
        century = (first.interval[0] - 1) // 100 + 1
        wrong = century - 10 if century > 10 else century + 10
        out["tr_century_digit_dropped"] = ("tr_en_date_mismatch", {**record, "caption_tr": _insert_prose(
            caption_tr, f"Bu eserler {wrong}. yüzyıla aittir.")})
        out["tr_year_not_in_en"] = ("tr_en_date_mismatch", {**record, "caption_tr": _insert_prose(
            caption_tr, f"Eser {first.interval[0] - 250} yılında tamamlandı.")})
    lines = caption.splitlines()
    credit_index = next((i for i, ln in enumerate(lines) if ln.startswith("1. ")), None)
    if credit_index is not None and len(built) >= 2:
        line = lines[credit_index]
        other = next((b for b in built[1:] if b.surnames and not set(b.surnames) & set(built[0].surnames)), None)
        if other and built[0].artist_display and line[3:].startswith(built[0].artist_display):
            swapped = lines.copy()
            swapped[credit_index] = "1. " + other.artist_display + line[3 + len(built[0].artist_display):]
            out["credit_artist_swapped"] = ("credit_artist_mismatch", {**record, "caption": "\n".join(swapped)})
    if credit_index is not None and built and built[0].interval:
        line = lines[credit_index]
        year = str(built[0].interval[0])
        if year in line:
            shifted = lines.copy()
            lo, hi = built[0].interval
            shifted[credit_index] = line.replace(year, str(int(year) + (hi - lo) + 37), 1)
            out["credit_year_shifted"] = ("credit_date_mismatch", {**record, "caption": "\n".join(shifted)})
    titled = next((b for b in dated if len(_short_title(b.title).split()) >= 2), None)
    if titled:
        short = _short_title(titled.title)
        wrong_year = titled.interval[1] + 40
        out["prose_title_wrong_year"] = ("date_mismatch", {**record, "caption": _insert_prose(
            caption, f"{short} dates from {wrong_year}.")})
        out["prose_title_wrong_spelled_year"] = ("date_mismatch", {**record, "caption": _insert_prose(
            caption, f"{short} was finished in {_spell_year(wrong_year)}.")})
        other = next((b for b in built if b.surnames and not set(b.surnames) & set(titled.surnames)), None)
        if other:
            out["prose_wrong_artist"] = ("wrong_artist", {**record, "caption": _insert_prose(
                caption, f"{other.surnames[0].title()}'s {short} holds the light.")})
    plain = next((i for i, w in enumerate(works) if not _build_work(w, {}).qualifier and _build_work(w, {}).surnames), None)
    if plain is not None:
        qualified = [dict(w) for w in works]
        name = str(qualified[plain].get("artist") or qualified[plain].get("artist_name") or "")
        qualified[plain]["artist"] = f"Attributed to {name}"
        qualified[plain].pop("artist_name", None)
        out["attribution_qualifier_dropped"] = ("attribution_qualifier_dropped", {**record, "artworks": qualified})
    out["qa_note_leak"] = ("leak", {**record, "caption": _insert_prose(caption, "QA warning: verify the cover date.")})
    out["placeholder_leak"] = ("leak", {**record, "caption": _insert_prose(caption, "Painted by {artist_name}.")})
    return out


def seeded_recall(entries: list[dict[str, Any]]) -> dict[str, Any]:
    tally: dict[str, dict[str, int]] = {}
    misses: list[dict[str, str]] = []
    for entry in entries:
        record = entry["record"]
        if not isinstance(record.get("artworks"), list) or not record.get("caption"):
            continue  # full Studio manifests only
        baseline = {(f["code"], f["detail"]) for f in check_caption_facts(record).to_dict()["errors"]}
        for name, (code, mutated) in _seed_mutations(record).items():
            stats = tally.setdefault(name, {"applied": 0, "caught": 0, "blocked_other_code": 0})
            stats["applied"] += 1
            fresh = [f for f in check_caption_facts(mutated).to_dict()["errors"]
                     if (f["code"], f["detail"]) not in baseline]
            if any(f["code"] == code for f in fresh):
                stats["caught"] += 1
                continue
            if fresh:  # still blocked, under another code (e.g. a swapped artist read as a date clash)
                stats["blocked_other_code"] += 1
            misses.append({"mutation": name, "source": entry["source"],
                           "fresh_errors": [f"{f['code']}: {f['detail']}" for f in fresh]})
    return {"by_mutation": tally, "misses": misses}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--dirs", nargs="+", default=["output", "data/studio"])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    entries = collect(args.root, args.dirs)
    result = measure(entries)
    result["seeded_recall"] = seeded_recall(entries)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {k: v for k, v in result.items() if k != "rows"}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
