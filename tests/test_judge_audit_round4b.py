"""Round 4b: judge accuracy audit on real cached verdicts (no paid calls; the client is fake).

tests/fixtures/judge_audit_round4b.jsonl holds 45 real rows of
data/production/selection_judge_cache.jsonl (prompt v3), unchanged except for an ``audit``
field: the 30 Persian-garden rejections and 15 random other round 4 rejections, each labelled
right / wrong / unclear by reading the cached reason against the catalogue record
(output/launch_prep_2026-12/round4b/judge_audit.md).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import selection_judge as sj
from src.curatorial_topics import load_topic_pool

FIXTURE = Path(__file__).parent / "fixtures" / "judge_audit_round4b.jsonl"
ROWS = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]
TOPICS = {t["topic_id"]: t for t in load_topic_pool()}
PERSIAN = "cross_persian_miniature_gardens"
ERROR_THRESHOLD = 0.15  # owner brief 2026-12-09: above this the topic criterion in the prompt is fixed


def _ids(topic_id: str) -> list[str]:
    return [r["canonical_id"] for r in ROWS if r["topic_id"] == topic_id]


def _config(tmp_path: Path, **overrides) -> sj.JudgeConfig:
    cache = tmp_path / "judge_cache.jsonl"
    if not cache.exists():
        shutil.copy(FIXTURE, cache)
    base = dict(mode="cache_only", prompt_version="v3", model=sj.JUDGE_MODEL, cache_path=cache)
    base.update(overrides)
    return sj.JudgeConfig(**base)


class _FakeModels:
    def __init__(self):
        self.calls: list[str] = []

    def generate_content(self, *, model, contents, config):
        self.calls.append(contents)
        ids = [line.split("canonical_id: ")[1].strip() for line in contents.splitlines() if "| canonical_id: " in line]
        body = json.dumps({"works": [{"canonical_id": cid, "verdict": "fits", "unmet_promise": "none",
                                      "reason": "new version verdict"} for cid in ids]})
        return SimpleNamespace(text=body, model_version=model,
                               usage_metadata=SimpleNamespace(prompt_token_count=1000, candidates_token_count=200,
                                                              thoughts_token_count=0))


def test_fixture_holds_the_audited_real_cache_rows():
    groups = [r["audit"]["group"] for r in ROWS]
    assert groups.count("persian") == 30 and groups.count("sample") == 15
    assert all(r["prompt_version"] == "v3" and r["verdict"] in {"does_not_fit", "unsure"} for r in ROWS)
    assert all(r["audit"]["label"] in {"right", "wrong", "unclear"} for r in ROWS)
    assert len({(r["topic_id"], r["canonical_id"]) for r in ROWS}) == 45
    assert {r["topic_id"] for r in ROWS} <= set(TOPICS)


def test_audited_error_rate_is_below_the_prompt_fix_threshold():
    labels = [r["audit"]["label"] for r in ROWS]
    assert labels.count("wrong") / len(labels) <= ERROR_THRESHOLD
    # Even counting every unclear case as an error, the rate stays under the threshold.
    assert (labels.count("wrong") + labels.count("unclear")) / len(labels) <= ERROR_THRESHOLD


def test_cached_v3_rejections_keep_the_persian_works_out_of_selection(tmp_path):
    out = sj.judge_works(TOPICS[PERSIAN], _ids(PERSIAN), config=_config(tmp_path), cards={})
    assert len(out) == 30
    assert all(entry["source"] == "cache" for entry in out.values())
    assert {entry["flag"] for entry in out.values()} <= {"warn", "unsure"}


@pytest.mark.parametrize("topic_id", sorted({r["topic_id"] for r in ROWS}))
def test_a_new_prompt_version_does_not_reuse_v3_verdicts(tmp_path, topic_id):
    ids = _ids(topic_id)
    out = sj.judge_works(TOPICS[topic_id], ids, config=_config(tmp_path, prompt_version="v3.1"), cards={})
    assert {e["flag"] for e in out.values()} == {"not_evaluated"}
    assert {e["not_evaluated_reason"] for e in out.values()} == {"judge_cache_miss"}


def test_live_judging_under_a_new_version_asks_again_and_keeps_the_old_rows(tmp_path):
    ids = _ids(PERSIAN)[:6]
    cfg = _config(tmp_path, prompt_version="v3.1", mode="live")
    fake = SimpleNamespace(models=_FakeModels())
    cards = {cid: f"Title: {cid}" for cid in ids}
    out = sj.judge_works(TOPICS[PERSIAN], ids, config=cfg, cards=cards, client=fake)
    assert len(fake.models.calls) == 1 and all(e["source"] == "model" for e in out.values())
    lines = cfg.cache_path.read_text(encoding="utf-8").splitlines()
    assert lines[: len(ROWS)] == FIXTURE.read_text(encoding="utf-8").splitlines()  # append-only, nothing deleted
    new = [json.loads(line) for line in lines[len(ROWS):]]
    assert {r["prompt_version"] for r in new} == {"v3.1"} and {r["canonical_id"] for r in new} == set(ids)
    # The v3 verdicts are still served for v3.
    again = sj.judge_works(TOPICS[PERSIAN], ids, config=_config(tmp_path), cards={})
    assert {e["flag"] for e in again.values()} <= {"warn", "unsure"}
