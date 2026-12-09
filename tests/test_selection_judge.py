"""Selection judge: frozen prompt, cache, budget and review flags. No paid calls: the
Gemini client is always a fake."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import selection_judge as sj
from src.curatorial_topics import load_topic_pool

FLEMISH = {t["topic_id"]: t for t in load_topic_pool()}["period_flemish_baroque_antwerp"]
CARDS = {f"w{i}": f"Title: Work {i}\nArtist: Painter {i}" for i in range(1, 9)}


class FakeModels:
    def __init__(self, verdicts=None, error=None, text=None):
        self.verdicts = verdicts or {}
        self.error = error
        self.text = text
        self.calls = []

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.error:
            raise self.error
        ids = [line.split("canonical_id: ")[1].strip() for line in contents.splitlines() if "| canonical_id: " in line]
        body = self.text if self.text is not None else json.dumps({"works": [
            {"canonical_id": cid, "verdict": self.verdicts.get(cid, "fits"),
             "unmet_promise": "none" if self.verdicts.get(cid, "fits") == "fits" else "main_subject",
             "reason": f"reason for {cid}"} for cid in ids]})
        return SimpleNamespace(text=body, model_version=model,
                               usage_metadata=SimpleNamespace(prompt_token_count=1000, candidates_token_count=200,
                                                              thoughts_token_count=0))


def fake_client(**kwargs):
    return SimpleNamespace(models=FakeModels(**kwargs))


def live_config(tmp_path: Path, **overrides) -> sj.JudgeConfig:
    base = dict(mode="live", prompt_version="v3", model=sj.JUDGE_MODEL, cache_path=tmp_path / "judge_cache.jsonl")
    base.update(overrides)
    return sj.JudgeConfig(**base)


def ledger_rows() -> list[dict]:
    from src.model_usage import default_ledger_path

    path = default_ledger_path()
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


# ------------------------------------------------------------------ prompt and input
def test_v3_prompt_is_the_frozen_experiment_prompt():
    text = (Path(sj.__file__).parent / "judge_prompts" / "prompt_v3.txt").read_bytes()
    assert hashlib.sha256(text).hexdigest() == sj.FROZEN_PROMPT_SHA256["v3"]
    assert sj.load_prompt("v3") == text.decode()


def test_v3_1_prompt_extends_v3_with_a_general_profile_rule_only():
    v3, v31 = sj.load_prompt("v3"), sj.load_prompt("v3.1")
    assert v31.startswith(v3.split("STEP 2.")[0])
    assert v31.endswith(v3[v3.index("STEP 2."):])
    added = v31[len(v3.split("STEP 2.")[0]): v31.index("STEP 2.")]
    assert "Structured topic profile" in added and "other title words" in added
    assert "studios" not in added.lower()  # no word-specific exception


def test_unknown_prompt_version_is_refused():
    with pytest.raises(ValueError):
        sj.load_prompt("v9")


def test_v3_prompt_layout_matches_the_experiment_builder():
    block = {"title": "T", "description": "D", "derived_constraints": ["place: x"], "derived_promises": ["gold"]}
    text = sj.build_prompt("SYSTEM", block, {"a": "card a", "b": "card b"})
    assert text == "\n".join([
        "SYSTEM", "", "=== TOPIC ===", "Title: T", "Description: D",
        "Automatic hints (derived by software from the title; may be wrong or incomplete; "
        "the title and description are authoritative):",
        "  constraints: place: x", "  motif words: gold", "", "=== CANDIDATE WORKS (2) ===",
        "--- Work 1 | canonical_id: a", "card a", "", "--- Work 2 | canonical_id: b", "card b", "",
        "Return JSON with one entry per work, in the same order.",
    ])


def test_order_ids_is_the_experiment_order():
    ids = ["w1", "w2", "w3"]
    expected = sorted(ids, key=lambda c: hashlib.sha256(f"t|{c}".encode()).hexdigest())
    assert sj.order_ids("t", ids) == expected


def test_v3_topic_block_has_no_structured_profile():
    block = sj.topic_block(FLEMISH, "v3")
    assert set(block) == {"title", "description", "derived_constraints", "derived_promises"}
    assert block["derived_constraints"] == ["place: flemish, flanders, antwerp, belgium, belgian, brussels"]


def test_v3_1_topic_block_gives_structural_fields_and_unaccounted_title_words():
    block = sj.topic_block(FLEMISH, "v3.1")
    profile = block["profile"]
    assert profile["topic_type"] == "date_range_period"
    assert profile["period"] == "1605-1665"
    assert "antwerp" in profile["place_or_culture"] and "flemish" in profile["place_or_culture"]
    assert profile["artist"] is None
    assert profile["other_title_words"] == ["studios"]
    text = sj.build_prompt("SYSTEM", block, {"a": "card a"})
    assert "Structured topic profile" in text
    assert "  other title words: studios" in text
    assert "  period: 1605-1665" in text


def test_v3_1_profile_for_an_artist_topic_names_the_artist():
    topic = {"topic_id": "artist_focus_mary_cassatt", "category": "artist_focus",
             "title_en": "Mary Cassatt and the Intimate Gesture", "description_en": "Mothers and children."}
    profile = sj.topic_block(topic, "v3.1")["profile"]
    assert profile["topic_type"] == "artist_focus"
    assert "mary" not in profile["other_title_words"] and "cassatt" not in profile["other_title_words"]


def test_work_card_reads_the_catalogue_read_only_layout():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE normalized_artworks (canonical_id TEXT, title TEXT, artist_name TEXT, creation_date TEXT,
          culture TEXT, cultural_origin TEXT, origin_place TEXT, classification TEXT, style_or_period TEXT,
          artistic_technique_json TEXT, subjects_json TEXT);
        CREATE TABLE artwork_facts (canonical_id TEXT, field TEXT, value TEXT, source TEXT);
        INSERT INTO normalized_artworks VALUES ('c1', 'Allegory of Antwerp', 'Rubens', '1610', 'Flemish', NULL,
          NULL, 'Painting', NULL, '["oil on panel"]', '["allegory", "allegory"]');
        INSERT INTO artwork_facts VALUES ('c1', 'description', 'A painted sketch.', 'museum');
        INSERT INTO artwork_facts VALUES ('c1', 'depicts', 'Scheldt', 'wikidata');
        INSERT INTO artwork_facts VALUES ('c1', 'iconclass', '25H', 'rkd');
    """)
    card = sj.work_card(conn, "c1")
    assert card.splitlines() == [
        "Title: Allegory of Antwerp", "Artist: Rubens", "Date: 1610", "Culture: Flemish",
        "Classification: Painting", "Technique/medium: oil on panel", "Museum subject/department tags: allegory",
        "Curator description [museum]: A painted sketch.", "Fact depicts: Scheldt [wikidata]",
    ]
    assert sj.work_card(conn, "missing") == "(no catalogue record available)"


# ------------------------------------------------------------------ configuration
def test_config_defaults_to_off(monkeypatch):
    monkeypatch.delenv("ARTFOLIO_SELECTION_JUDGE", raising=False)
    assert sj.judge_config_from_env().mode == "off"


@pytest.mark.parametrize("raw, offline, expected", [
    ("live", False, "live"), ("live", True, "cache_only"), ("cache", False, "cache_only"),
    ("cache_only", True, "cache_only"), ("off", False, "off"), ("yes please", False, "off"),
])
def test_config_modes(monkeypatch, raw, offline, expected):
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE", raw)
    assert sj.judge_config_from_env(offline=offline).mode == expected


def test_config_resolves_an_unavailable_model_to_its_fallback(monkeypatch):
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE", "live")
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE_MODEL", "gemini-2.5-flash-lite")
    cfg = sj.judge_config_from_env()
    assert cfg.model == "gemini-3.5-flash-lite"
    assert cfg.model_fallback_reason == "model_unavailable:gemini-2.5-flash-lite->gemini-3.5-flash-lite"


def test_default_prompt_is_the_measured_v3(monkeypatch):
    # Owner decision 2026-12-09: v3.1 is unmeasured, so production uses v3 unless asked.
    monkeypatch.delenv("ARTFOLIO_SELECTION_JUDGE_PROMPT", raising=False)
    assert sj.DEFAULT_PROMPT_VERSION == "v3"
    assert sj.JudgeConfig().prompt_version == "v3"
    assert sj.judge_config_from_env(mode="live").prompt_version == "v3"


def test_unknown_prompt_override_falls_back_to_v3(monkeypatch):
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE_PROMPT", "v9")
    assert sj.judge_config_from_env().prompt_version == "v3"


def test_config_cache_path_and_opt_in_v3_1(monkeypatch, tmp_path):
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE_CACHE", str(tmp_path / "c.jsonl"))
    monkeypatch.setenv("ARTFOLIO_SELECTION_JUDGE_PROMPT", "v3.1")
    cfg = sj.judge_config_from_env()
    assert cfg.cache_path == tmp_path / "c.jsonl" and cfg.prompt_version == "v3.1"


# ------------------------------------------------------------------ judging
def test_live_judging_is_one_batch_call_per_topic_and_is_cached(tmp_path):
    client = fake_client(verdicts={"w2": "does_not_fit"})
    cfg = live_config(tmp_path)
    out = sj.judge_works(FLEMISH, ["w1", "w2", "w3"], config=cfg, cards=CARDS, client=client)
    assert len(client.models.calls) == 1
    assert [out[c]["flag"] for c in ("w1", "w2", "w3")] == ["ok", "warn", "ok"]
    assert out["w2"]["reason"] == "reason for w2" and out["w2"]["source"] == "model"
    rows = [r for r in ledger_rows() if r["purpose"] == sj.PURPOSE]
    assert len(rows) == 1 and rows[0]["model"] == "gemini-3.5-flash-lite" and rows[0]["outcome"] == "ok"
    # The same evaluation is never paid for twice.
    again = sj.judge_works(FLEMISH, ["w1", "w2", "w3"], config=cfg, cards=CARDS, client=client)
    assert len(client.models.calls) == 1
    assert {c: again[c]["verdict"] for c in again} == {c: out[c]["verdict"] for c in out}
    assert all(again[c]["source"] == "cache" for c in again)


def test_cache_key_includes_prompt_version_and_topic(tmp_path):
    client = fake_client()
    sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path, prompt_version="v3"), cards=CARDS, client=client)
    sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path, prompt_version="v3.1"), cards=CARDS, client=client)
    other_topic = {**FLEMISH, "topic_id": "other"}
    sj.judge_works(other_topic, ["w1"], config=live_config(tmp_path), cards=CARDS, client=client)
    assert len(client.models.calls) == 3
    assert "Structured topic profile" not in client.models.calls[0]["contents"]
    assert "Structured topic profile" in client.models.calls[1]["contents"]
    keys = [(r["prompt_version"], r["topic_id"], r["canonical_id"])
            for r in map(json.loads, (tmp_path / "judge_cache.jsonl").read_text().splitlines())]
    assert keys == [("v3", FLEMISH["topic_id"], "w1"), ("v3.1", FLEMISH["topic_id"], "w1"), ("v3", "other", "w1")]


def test_experiment_cache_rows_are_readable(tmp_path):
    seed = tmp_path / "experiment.jsonl"
    seed.write_text(json.dumps({"prompt_key": "v3", "topic_id": FLEMISH["topic_id"], "canonical_id": "w1",
                                "verdict": "does_not_fit", "unmet_promise": "scene", "reason": "r",
                                "served_model": "gemini-3.5-flash-lite", "batch_size": 9}) + "\n")
    cfg = live_config(tmp_path, prompt_version="v3", mode="cache_only", extra_cache_paths=(seed,))
    out = sj.judge_works(FLEMISH, ["w1", "w2"], config=cfg, cards=CARDS)
    assert out["w1"]["flag"] == "warn" and out["w1"]["source"] == "cache"
    assert out["w2"]["flag"] == "not_evaluated" and out["w2"]["not_evaluated_reason"] == "judge_cache_miss"


def test_cache_only_mode_never_calls_the_model(tmp_path):
    client = fake_client()
    out = sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path, mode="cache_only"), cards=CARDS, client=client)
    assert client.models.calls == [] and out["w1"]["flag"] == "not_evaluated"


def test_monthly_budget_exhausted_marks_not_evaluated_without_calling(tmp_path, monkeypatch):
    monkeypatch.setenv("ARTFOLIO_MODEL_MONTHLY_CAP_USD", "0")
    client = fake_client()
    out = sj.judge_works(FLEMISH, ["w1", "w2"], config=live_config(tmp_path), cards=CARDS, client=client)
    assert client.models.calls == []
    assert {v["flag"] for v in out.values()} == {"not_evaluated"}
    assert out["w1"]["not_evaluated_reason"] == "model_cost_cap"


def test_review_cost_cap_too_small_skips_the_call(tmp_path):
    client = fake_client()
    out = sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path, review_cost_cap_usd=0.0000001),
                         cards=CARDS, client=client)
    assert client.models.calls == [] and out["w1"]["not_evaluated_reason"] == "model_run_budget"


def test_unreachable_model_marks_not_evaluated_and_does_not_raise(tmp_path):
    client = fake_client(error=RuntimeError("404 NOT_FOUND model is no longer available"))
    out = sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path), cards=CARDS, client=client)
    assert out["w1"]["flag"] == "not_evaluated" and out["w1"]["not_evaluated_reason"] == "model_not_found"
    assert not (tmp_path / "judge_cache.jsonl").exists()


def test_invalid_model_output_is_not_cached(tmp_path):
    client = fake_client(text="not json")
    out = sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path), cards=CARDS, client=client)
    assert out["w1"]["not_evaluated_reason"] == "model_output_invalid"
    assert not (tmp_path / "judge_cache.jsonl").exists()


def test_missing_api_key_marks_not_evaluated(tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_GEMINI_API_KEY", raising=False)
    out = sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path), cards=CARDS)
    assert out["w1"]["not_evaluated_reason"] == "judge_api_key_missing"


def test_open_circuit_of_the_active_guard_is_respected(tmp_path):
    from src.model_usage import ModelBudget, ModelCallGuard, use_guard

    outer = ModelCallGuard(ModelBudget())
    outer.circuit_open_reason = "model_quota"
    client = fake_client()
    with use_guard(outer):
        out = sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path), cards=CARDS, client=client)
    assert client.models.calls == [] and out["w1"]["not_evaluated_reason"] == "model_circuit_open:model_quota"


def test_judge_calls_do_not_use_the_active_guard_call_allowance(tmp_path):
    from src.model_usage import ModelBudget, ModelCallGuard, use_guard

    outer = ModelCallGuard(ModelBudget(max_calls_per_package=2))
    with use_guard(outer):
        sj.judge_works(FLEMISH, ["w1"], config=live_config(tmp_path), cards=CARDS, client=fake_client())
        assert outer.check("caption", "gemini-3.5-flash-lite") is None
        assert outer.check("caption", "gemini-3.5-flash-lite") is None


# ------------------------------------------------------------------ review flags and backups
def test_review_off_is_disabled_and_flags_nothing(tmp_path):
    review = sj.review_selection(FLEMISH, ["w1"], ["w7"], config=live_config(tmp_path, mode="off"), cards=CARDS)
    assert review == {"enabled": False, "status": "disabled", "needs_human_review": False, "blocks_publish": False}


def test_review_warn_suggests_the_next_fitting_backup_which_is_also_judged(tmp_path):
    client = fake_client(verdicts={"w2": "does_not_fit", "w7": "does_not_fit"})
    review = sj.review_selection(FLEMISH, ["w1", "w2", "w3"], ["w7", "w8"], config=live_config(tmp_path),
                                 cards=CARDS, client=client)
    assert len(client.models.calls) == 2  # one batch for the selection, one for the backups
    assert "w7" in client.models.calls[1]["contents"] and "w1" not in client.models.calls[1]["contents"]
    assert review["needs_human_review"] is True and review["blocks_publish"] is False
    assert review["counts"] == {"ok": 2, "warn": 1, "unsure": 0, "not_evaluated": 0}
    assert [w["flag"] for w in review["works"]] == ["ok", "warn", "ok"]
    assert [b["canonical_id"] for b in review["backups"]] == ["w7", "w8"]
    assert review["suggestions"] == [{"replace": "w2", "with": "w8", "backup_flag": "ok", "reason": "next_fitting_backup"}]
    assert "judge_warn:1" in review["review_reasons"]


def test_review_without_a_fitting_backup_says_so(tmp_path):
    client = fake_client(verdicts={"w1": "does_not_fit", "w2": "does_not_fit", "w7": "does_not_fit"})
    review = sj.review_selection(FLEMISH, ["w1", "w2"], ["w7"], config=live_config(tmp_path),
                                 cards=CARDS, client=client)
    assert review["suggestions"] == [
        {"replace": "w1", "with": None, "backup_flag": None, "reason": "no_fitting_backup"},
        {"replace": "w2", "with": None, "backup_flag": None, "reason": "no_fitting_backup"},
    ]


def test_review_all_fit_needs_no_human_review_and_judges_no_backups(tmp_path):
    client = fake_client()
    review = sj.review_selection(FLEMISH, ["w1", "w2"], ["w7"], config=live_config(tmp_path), cards=CARDS, client=client)
    assert len(client.models.calls) == 1
    assert review["needs_human_review"] is False and review["review_reasons"] == []
    assert review["status"] == "evaluated" and review["backups"] == [] and review["suggestions"] == []


def test_review_not_evaluated_raises_the_review_flag(tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_GEMINI_API_KEY", raising=False)
    review = sj.review_selection(FLEMISH, ["w1", "w2"], ["w7"], config=live_config(tmp_path), cards=CARDS)
    assert review["status"] == "not_evaluated" and review["needs_human_review"] is True
    assert review["review_reasons"] == ["judge_not_evaluated:2"]
    assert review["blocks_publish"] is False


def test_review_unsure_raises_the_flag_but_proposes_no_backup(tmp_path):
    client = fake_client(verdicts={"w1": "unsure"})
    review = sj.review_selection(FLEMISH, ["w1"], ["w7"], config=live_config(tmp_path), cards=CARDS, client=client)
    assert review["needs_human_review"] is True and review["suggestions"] == []
    assert review["review_reasons"] == ["judge_unsure:1"]


def test_backups_exclude_selected_and_duplicate_ids(tmp_path):
    client = fake_client(verdicts={"w1": "does_not_fit"})
    review = sj.review_selection(FLEMISH, ["w1", "w2"], ["w2", "w7", "w7"], config=live_config(tmp_path),
                                 cards=CARDS, client=client)
    assert [b["canonical_id"] for b in review["backups"]] == ["w7"]
