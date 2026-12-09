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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--dirs", nargs="+", default=["output", "data/studio"])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    result = measure(collect(args.root, args.dirs))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {k: v for k, v in result.items() if k != "rows"}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
