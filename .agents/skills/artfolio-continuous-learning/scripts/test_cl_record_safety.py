#!/usr/bin/env python3
"""Regression tests for cl_cli.py duplicate-ID safety and --shard handling.

All tests operate exclusively on a temporary copy of `knowledge/` passed via
`--kb-root` and never touch the real knowledge base.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
CL_CLI = SCRIPTS_DIR / "cl_cli.py"
REAL_KB_ROOT = SCRIPTS_DIR.parent / "knowledge"


def _snapshot_tree_bytes(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            snap[path.relative_to(root).as_posix()] = path.read_bytes()
    return snap


def _snapshot_tree_sha256(root: Path) -> dict[str, str]:
    return {rel: hashlib.sha256(data).hexdigest() for rel, data in _snapshot_tree_bytes(root).items()}


def _all_records_by_id(kb_root: Path) -> dict[str, tuple[str, dict[str, Any]]]:
    found: dict[str, tuple[str, dict[str, Any]]] = {}
    for shard_file in sorted((kb_root / "experiences").glob("*.json")):
        data = json.loads(shard_file.read_text(encoding="utf-8"))
        rel = shard_file.relative_to(kb_root).as_posix()
        for rec in data.get("records", []):
            rid = str(rec["id"])
            assert rid not in found, f"Duplicate id '{rid}' already present in KB"
            found[rid] = (rel, rec)
    return found


def _count_id_occurrences(kb_root: Path, rec_id: str) -> tuple[int, int]:
    shard_hits = 0
    for shard_file in sorted((kb_root / "experiences").glob("*.json")):
        data = json.loads(shard_file.read_text(encoding="utf-8"))
        shard_hits += sum(1 for rec in data.get("records", []) if rec.get("id") == rec_id)
    index_data = json.loads((kb_root / "index.json").read_text(encoding="utf-8"))
    index_hits = sum(1 for entry in index_data.get("entries", []) if entry.get("id") == rec_id)
    return shard_hits, index_hits


def _make_record(
    rec_id: str,
    *,
    title: str = "Test safety experience record",
    project: str = "instagram-art-bot-push",
    component: str = "cl-cli-safety",
    error_signature: str = "UNIQUE_TEST_SIGNATURE_001",
) -> dict[str, Any]:
    return {
        "id": rec_id,
        "title": title,
        "recorded_at": "2026-12-08",
        "project": project,
        "component": component,
        "file_paths": [".agents/skills/artfolio-continuous-learning/scripts/cl_cli.py"],
        "task_type": "bugfix",
        "category": "regression-rule",
        "symptoms": ["Duplicate ID overwrote an unrelated experience record"],
        "error_signature": error_signature,
        "root_cause": "_merge_record_into_shard merged matching IDs in place before checking --shard.",
        "failed_approaches": ["Relying on callers to check index.json manually before running record"],
        "verified_solution": "Refuse duplicate record IDs across all shards before writing anything.",
        "working_commands": ["python3 cl_cli.py next-id --prefix EXP-AGT"],
        "preconditions": ["Python 3.10+"],
        "dependency_versions": {"python": "3.10"},
        "verification_method": "pytest on temporary KB copy",
        "test_results": "all assertions passed",
        "source_refs": [".agents/skills/artfolio-continuous-learning/scripts/cl_cli.py"],
        "preventive_control": "Duplicate ID refusal across record, propose, and merge",
        "regression_test": ".agents/skills/artfolio-continuous-learning/scripts/test_cl_record_safety.py",
        "confidence": 1.0,
        "last_verified": "2026-12-08",
        "status": "VERIFIED",
        "tags": ["continuous-learning", "safety", "regression"],
        "related_ids": [],
        "occurrences": 1,
        "superseded_by": None,
    }


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CL_CLI), *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture()
def tmp_kb(tmp_path: Path) -> Path:
    dest = tmp_path / "knowledge"
    shutil.copytree(REAL_KB_ROOT, dest)
    return dest


def test_record_refuses_duplicate_id_across_shards_and_leaves_files_byte_identical(
    tmp_kb: Path, tmp_path: Path
) -> None:
    """Reproduces the 2026-12-08 EXP-AGT-005 incident: duplicate ID must fail with no file mutations."""
    before_bytes = _snapshot_tree_bytes(tmp_kb)
    existing_records = _all_records_by_id(tmp_kb)
    existing_shard, existing_rec = existing_records["EXP-AGT-005"]
    assert existing_shard == "experiences/instagram-art-bot-push.json"

    rec_file = tmp_path / "dup_exp_agt_005.json"
    rec_file.write_text(
        json.dumps(
            _make_record(
                "EXP-AGT-005",
                title="Unrelated new lesson attempting to reuse EXP-AGT-005",
                error_signature="COMPLETELY_DIFFERENT_SIGNATURE",
            ),
            indent=2,
        ),
        encoding="utf-8",
    )

    proc = _run_cli(
        "record",
        "--kb-root",
        str(tmp_kb),
        "--file",
        str(rec_file),
        "--shard",
        "workflow-and-agents",
    )

    assert proc.returncode != 0
    assert proc.stdout == ""
    err_payload = json.loads(proc.stderr)
    assert err_payload["ok"] is False
    assert err_payload["id"] == "EXP-AGT-005"
    assert err_payload["existing_title"] == existing_rec["title"]
    assert err_payload["existing_shard"] == "experiences/instagram-art-bot-push.json"
    assert err_payload["suggested_next_id"] == "EXP-AGT-007"
    assert existing_rec["title"] in err_payload["error"]
    assert "experiences/instagram-art-bot-push.json" in err_payload["error"]
    assert "EXP-AGT-007" in err_payload["error"]

    after_bytes = _snapshot_tree_bytes(tmp_kb)
    assert after_bytes == before_bytes


def test_record_refuses_duplicate_id_same_shard_and_case_insensitive(
    tmp_kb: Path, tmp_path: Path
) -> None:
    before_bytes = _snapshot_tree_bytes(tmp_kb)

    for dup_id in ("EXP-AGT-005", "exp-agt-005"):
        rec_file = tmp_path / f"{dup_id}.json"
        rec_file.write_text(json.dumps(_make_record(dup_id), indent=2), encoding="utf-8")

        proc = _run_cli("record", "--kb-root", str(tmp_kb), "--file", str(rec_file))
        assert proc.returncode != 0
        payload = json.loads(proc.stderr)
        assert payload["ok"] is False
        assert payload["existing_shard"] == "experiences/instagram-art-bot-push.json"
        assert payload["suggested_next_id"].lower() == "exp-agt-007"

    assert _snapshot_tree_bytes(tmp_kb) == before_bytes


def test_record_accepts_new_unique_id_honors_shard_and_preserves_existing_records(
    tmp_kb: Path, tmp_path: Path
) -> None:
    before_records = _all_records_by_id(tmp_kb)
    before_hashes = _snapshot_tree_sha256(tmp_kb)

    new_rec = _make_record(
        "EXP-AGT-007",
        title="Guard continuous-learning record writes against duplicate IDs",
        project="instagram-art-bot-push",
    )
    rec_file = tmp_path / "new_exp_agt_007.json"
    rec_file.write_text(json.dumps(new_rec, indent=2), encoding="utf-8")

    proc = _run_cli(
        "record",
        "--kb-root",
        str(tmp_kb),
        "--file",
        str(rec_file),
        "--shard",
        "workflow-and-agents",
    )

    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["ok"] is True
    assert out["action"] == "inserted"
    assert out["id"] == "EXP-AGT-007"
    assert out["shard"] == "experiences/workflow-and-agents.json"
    assert out["total_records"] == len(before_records) + 1

    # Appears exactly once in shards and index.json.
    assert _count_id_occurrences(tmp_kb, "EXP-AGT-007") == (1, 1)

    # All unrelated shard files remain byte-identical.
    after_hashes = _snapshot_tree_sha256(tmp_kb)
    for rel, digest in before_hashes.items():
        if rel not in ("experiences/workflow-and-agents.json", "index.json"):
            assert after_hashes[rel] == digest, f"Unexpected modification of {rel}"

    # Every pre-existing record across all shards is completely unchanged.
    after_records = _all_records_by_id(tmp_kb)
    assert set(after_records.keys()) == set(before_records.keys()) | {"EXP-AGT-007"}
    for rid, before_pair in before_records.items():
        assert after_records[rid] == before_pair, f"Existing record {rid} changed unexpectedly"
    assert after_records["EXP-AGT-007"] == ("experiences/workflow-and-agents.json", new_rec)

    # index.json is consistent and passes validate_kb.
    val_proc = _run_cli("validate", "--kb-root", str(tmp_kb))
    assert val_proc.returncode == 0, val_proc.stderr
    val_out = json.loads(val_proc.stdout)
    assert val_out["ok"] is True
    assert val_out["errors"] == []
    assert val_out["total_shard_records"] == len(before_records) + 1
    assert val_out["total_index_entries"] == len(before_records) + 1


def test_record_unique_id_with_matching_signature_does_not_overwrite_existing(
    tmp_kb: Path, tmp_path: Path
) -> None:
    """A new unique ID sharing (component, error_signature) must not silently overwrite another record."""
    before_records = _all_records_by_id(tmp_kb)
    _, existing_agt_005 = before_records["EXP-AGT-005"]
    before_ig_bytes = (tmp_kb / "experiences/instagram-art-bot-push.json").read_bytes()

    new_rec = _make_record(
        "EXP-AGT-007",
        title="Distinct lesson with same component and error_signature",
        component=str(existing_agt_005["component"]),
        error_signature=str(existing_agt_005["error_signature"]),
    )
    rec_file = tmp_path / "same_sig_unique_id.json"
    rec_file.write_text(json.dumps(new_rec, indent=2), encoding="utf-8")

    proc = _run_cli(
        "record",
        "--kb-root",
        str(tmp_kb),
        "--file",
        str(rec_file),
        "--shard",
        "workflow-and-agents",
    )

    assert proc.returncode == 0, proc.stderr
    assert (tmp_kb / "experiences/instagram-art-bot-push.json").read_bytes() == before_ig_bytes
    after_records = _all_records_by_id(tmp_kb)
    assert after_records["EXP-AGT-005"] == before_records["EXP-AGT-005"]
    assert after_records["EXP-AGT-007"][0] == "experiences/workflow-and-agents.json"


@pytest.mark.parametrize(
    "bad_shard",
    [
        "",
        "   ",
        "../preferences",
        "experiences/../preferences.json",
        "/tmp/evil.json",
        "other-dir/workflow-and-agents.json",
        "bad shard name!",
        ".hidden",
    ],
)
def test_record_rejects_invalid_shard_without_modifying_kb(
    tmp_kb: Path, tmp_path: Path, bad_shard: str
) -> None:
    before_bytes = _snapshot_tree_bytes(tmp_kb)
    rec_file = tmp_path / "unique.json"
    rec_file.write_text(json.dumps(_make_record("EXP-AGT-007"), indent=2), encoding="utf-8")

    proc = _run_cli(
        "record",
        "--kb-root",
        str(tmp_kb),
        "--file",
        str(rec_file),
        "--shard",
        bad_shard,
    )

    assert proc.returncode != 0
    payload = json.loads(proc.stderr)
    assert payload["ok"] is False
    assert "Invalid --shard" in payload["error"]
    assert _snapshot_tree_bytes(tmp_kb) == before_bytes


def test_record_honors_relative_shard_path_and_new_shard_name(tmp_kb: Path, tmp_path: Path) -> None:
    rec1 = tmp_path / "rec1.json"
    rec1.write_text(json.dumps(_make_record("EXP-AGT-007"), indent=2), encoding="utf-8")
    p1 = _run_cli(
        "record",
        "--kb-root",
        str(tmp_kb),
        "--file",
        str(rec1),
        "--shard",
        "knowledge/experiences/workflow-and-agents.json",
    )
    assert p1.returncode == 0, p1.stderr
    assert json.loads(p1.stdout)["shard"] == "experiences/workflow-and-agents.json"

    rec2 = tmp_path / "rec2.json"
    rec2.write_text(json.dumps(_make_record("EXP-NEW-001"), indent=2), encoding="utf-8")
    p2 = _run_cli(
        "record",
        "--kb-root",
        str(tmp_kb),
        "--file",
        str(rec2),
        "--shard",
        "custom-topic",
    )
    assert p2.returncode == 0, p2.stderr
    assert json.loads(p2.stdout)["shard"] == "experiences/custom-topic.json"

    val = _run_cli("validate", "--kb-root", str(tmp_kb))
    assert val.returncode == 0, val.stderr
    assert json.loads(val.stdout)["ok"] is True


def test_next_id_command_returns_next_free_ids_without_modifying_kb(tmp_kb: Path) -> None:
    before_bytes = _snapshot_tree_bytes(tmp_kb)

    p_agt = _run_cli("next-id", "--kb-root", str(tmp_kb), "--prefix", "EXP-AGT")
    assert p_agt.returncode == 0
    assert json.loads(p_agt.stdout) == {"ok": True, "prefix": "EXP-AGT", "next_id": "EXP-AGT-007"}

    p_agt_text = _run_cli("next-id", "--kb-root", str(tmp_kb), "--prefix", "EXP-AGT", "--format", "text")
    assert p_agt_text.returncode == 0
    assert p_agt_text.stdout.strip() == "EXP-AGT-007"

    p_bot = _run_cli("next-id", "--kb-root", str(tmp_kb), "--prefix", "EXP-BOT")
    assert p_bot.returncode == 0
    assert json.loads(p_bot.stdout)["next_id"] == "EXP-BOT-063"

    p_rem = _run_cli("next-id", "--kb-root", str(tmp_kb), "--prefix", "EXP-REM")
    assert p_rem.returncode == 0
    assert json.loads(p_rem.stdout)["next_id"] == "EXP-REM-008"

    p_new = _run_cli("next-id", "--kb-root", str(tmp_kb), "--prefix", "EXP-NEW")
    assert p_new.returncode == 0
    assert json.loads(p_new.stdout)["next_id"] == "EXP-NEW-001"

    p_bad = _run_cli("next-id", "--kb-root", str(tmp_kb), "--prefix", "   ")
    assert p_bad.returncode != 0
    assert json.loads(p_bad.stderr)["ok"] is False

    assert _snapshot_tree_bytes(tmp_kb) == before_bytes


def test_propose_refuses_duplicate_id_in_shards_and_pending_proposals(
    tmp_kb: Path, tmp_path: Path
) -> None:
    before_bytes = _snapshot_tree_bytes(tmp_kb)
    existing_title = _all_records_by_id(tmp_kb)["EXP-AGT-005"][1]["title"]

    # 1. Duplicate of existing shard record is refused with zero files written.
    dup_file = tmp_path / "prop_dup.json"
    dup_file.write_text(json.dumps(_make_record("EXP-AGT-005"), indent=2), encoding="utf-8")
    p_dup = _run_cli("propose", "--kb-root", str(tmp_kb), "--agent-id", "worker-1", "--file", str(dup_file))
    assert p_dup.returncode != 0
    err = json.loads(p_dup.stderr)
    assert err["ok"] is False
    assert err["existing_title"] == existing_title
    assert err["existing_shard"] == "experiences/instagram-art-bot-push.json"
    assert err["suggested_next_id"] == "EXP-AGT-007"
    assert _snapshot_tree_bytes(tmp_kb) == before_bytes

    # 2. Unique ID proposal succeeds.
    uniq_file = tmp_path / "prop_uniq.json"
    uniq_file.write_text(
        json.dumps(_make_record("EXP-AGT-007", title="First pending proposal"), indent=2),
        encoding="utf-8",
    )
    p_ok = _run_cli("propose", "--kb-root", str(tmp_kb), "--agent-id", "worker-1", "--file", str(uniq_file))
    assert p_ok.returncode == 0, p_ok.stderr
    prop_files_after_first = sorted((tmp_kb / "proposals").glob("*.json"))
    assert len(prop_files_after_first) == 1

    # 3. Second proposal reusing the same pending ID is refused and writes nothing.
    second_file = tmp_path / "prop_uniq_2.json"
    second_file.write_text(
        json.dumps(_make_record("EXP-AGT-007", title="Colliding pending proposal"), indent=2),
        encoding="utf-8",
    )
    p_dup_pending = _run_cli(
        "propose", "--kb-root", str(tmp_kb), "--agent-id", "worker-2", "--file", str(second_file)
    )
    assert p_dup_pending.returncode != 0
    err2 = json.loads(p_dup_pending.stderr)
    assert err2["ok"] is False
    assert err2["existing_title"] == "First pending proposal"
    assert err2["existing_shard"].startswith("proposals/")
    assert err2["suggested_next_id"] == "EXP-AGT-008"
    assert sorted((tmp_kb / "proposals").glob("*.json")) == prop_files_after_first


def test_merge_refuses_duplicate_proposal_and_leaves_shards_and_index_byte_identical(
    tmp_kb: Path,
) -> None:
    existing_title = _all_records_by_id(tmp_kb)["EXP-AGT-005"][1]["title"]
    prop_path = tmp_kb / "proposals" / "manual-dup-exp-agt-005.json"
    prop_path.write_text(
        json.dumps(_make_record("EXP-AGT-005", title="Malicious duplicate proposal"), indent=2),
        encoding="utf-8",
    )
    before_bytes = _snapshot_tree_bytes(tmp_kb)

    proc = _run_cli("merge", "--kb-root", str(tmp_kb))
    assert proc.returncode != 0
    assert proc.stdout == ""
    payload = json.loads(proc.stderr)
    assert payload["ok"] is False
    assert payload["merged"] == 0
    assert payload["deduplicated"] == 0
    assert len(payload["rejected"]) == 1
    rej = payload["rejected"][0]
    assert rej["file"] == "manual-dup-exp-agt-005.json"
    assert rej["id"] == "EXP-AGT-005"
    assert rej["existing_title"] == existing_title
    assert rej["existing_shard"] == "experiences/instagram-art-bot-push.json"
    assert rej["suggested_next_id"] == "EXP-AGT-007"

    # Proposal remains unarchived, and all shards + index.json are byte-identical.
    assert _snapshot_tree_bytes(tmp_kb) == before_bytes


def test_merge_rejects_intra_batch_duplicate_and_preserves_index_consistency(
    tmp_kb: Path,
) -> None:
    before_records = _all_records_by_id(tmp_kb)
    prop1 = tmp_kb / "proposals" / "01-first.json"
    prop2 = tmp_kb / "proposals" / "02-second.json"
    rec1 = _make_record("EXP-AGT-007", title="First merged proposal")
    rec2 = _make_record("EXP-AGT-007", title="Second colliding proposal")
    prop1.write_text(json.dumps(rec1, indent=2), encoding="utf-8")
    prop2.write_text(json.dumps(rec2, indent=2), encoding="utf-8")

    proc = _run_cli("merge", "--kb-root", str(tmp_kb))
    assert proc.returncode != 0
    payload = json.loads(proc.stderr)
    assert payload["ok"] is False
    assert payload["merged"] == 1
    assert len(payload["rejected"]) == 1
    assert payload["rejected"][0]["file"] == "02-second.json"
    assert payload["rejected"][0]["existing_title"] == "First merged proposal"
    assert payload["rejected"][0]["suggested_next_id"] == "EXP-AGT-008"

    assert not prop1.exists()
    assert (tmp_kb / "archive" / "merged-proposals" / "01-first.json").exists()
    assert prop2.exists()
    assert _count_id_occurrences(tmp_kb, "EXP-AGT-007") == (1, 1)

    after_records = _all_records_by_id(tmp_kb)
    for rid, before_pair in before_records.items():
        assert after_records[rid] == before_pair
    assert after_records["EXP-AGT-007"][1]["title"] == "First merged proposal"

    val = _run_cli("validate", "--kb-root", str(tmp_kb))
    assert val.returncode == 0, val.stderr
    assert json.loads(val.stdout)["ok"] is True


def test_mark_status_still_updates_existing_record_in_place(tmp_kb: Path) -> None:
    before_records = _all_records_by_id(tmp_kb)

    proc = _run_cli(
        "mark-status",
        "--kb-root",
        str(tmp_kb),
        "--id",
        "EXP-AGT-005",
        "--status",
        "PARTIAL",
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["status"] == "PARTIAL"

    after_records = _all_records_by_id(tmp_kb)
    assert after_records["EXP-AGT-005"][1]["status"] == "PARTIAL"
    for rid, before_pair in before_records.items():
        if rid != "EXP-AGT-005":
            assert after_records[rid] == before_pair

    val = _run_cli("validate", "--kb-root", str(tmp_kb))
    assert val.returncode == 0, val.stderr
    assert json.loads(val.stdout)["ok"] is True
