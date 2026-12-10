"""Round 4, task 2: the selection judge's topic-level verdict acts inside selection.

Every work that ends up selected or pre-selected as a fallback (an image-resolution or download
replacement included) must not carry a ``does_not_fit`` verdict. The verdicts here are the real
cached verdicts of the round 3 drafts (tests/fixtures/judge_cache_round4.jsonl); ids starting with
``synthetic_`` are test-only works.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from src import selection_judge as sj
from src.curatorial_selector import SelectionResult

FIXTURE = Path(__file__).parent / "fixtures" / "judge_cache_round4.jsonl"

NARCISSUS = {"topic_id": "philosophy_narcissus_reflection", "title_en": "Narcissus at the Pool: Reflection and Self-Deception"}
PERSIAN = {"topic_id": "cross_persian_miniature_gardens", "title_en": "Paradise Gardens in Persian and Mughal Painting"}
HOKUSAI = {"topic_id": "artist_hokusai_waves_peaks", "title_en": "Katsushika Hokusai Beyond the Great Wave"}
GOLD = {"topic_id": "tech_gold_leaf_tempera",
        "title_en": "Gold Leaf and Egg Tempera on Medieval and Early Renaissance Panels"}
DAOIST = {"topic_id": "religion_chinese_immortals_daoism", "title_en": "Daoist Immortals and Cloud Mountains in Chinese Art"}


def _config(tmp_path: Path, mode: str = "cache_only") -> sj.JudgeConfig:
    cache = tmp_path / "judge_cache.jsonl"
    cache.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    return sj.JudgeConfig(mode=mode, cache_path=cache)


class RankedSelector:
    """Stand-in for select_artworks_for_topic: first ``n`` unblocked ids, then 3 fallbacks.

    ``broken_images`` simulates the resolution check: such a work is replaced by the first
    pre-selected fallback, exactly like the real selector's replacement path.
    """

    def __init__(self, topic: dict, ranked: list[str], n: int = 6, broken_images: tuple[str, ...] = ()):
        self.topic, self.ranked, self.n, self.broken = topic, ranked, n, set(broken_images)
        self.calls: list[set[str]] = []

    def __call__(self, blocked: set[str]) -> SelectionResult:
        self.calls.append(set(blocked))
        free = [c for c in self.ranked if c not in blocked]
        planned, fallbacks = free[: self.n], free[self.n: self.n + 3]
        selected, replacements = [], []
        queue = list(fallbacks)
        for cid in planned:
            if cid in self.broken and queue:
                sub = queue.pop(0)
                replacements.append({"replaced_artwork": {"canonical_id": cid},
                                     "selected_artwork": {"canonical_id": sub},
                                     "reason_code": "invalid_image"})
                selected.append({"canonical_id": sub})
            elif cid not in self.broken:
                selected.append({"canonical_id": cid})
        return SelectionResult(topic_id=self.topic["topic_id"], sufficient=len(selected) >= self.n,
                               selected=tuple(selected), fallbacks=tuple({"canonical_id": c} for c in queue),
                               replacements=tuple(replacements))


def _ids(res: SelectionResult) -> list[str]:
    return [w["canonical_id"] for w in res.selected]


NARCISSUS_RANKED = [
    "stadel_184", "wikidata_Q3870403", "wikidata_Q26691952", "wikidata_Q5817081",
    "rijksmuseum_SK-A-2428",        # Willem Maris, Meadow with Cows (normal slot)
    "wikidata_Q28797619",           # Monet Water Lilies: fails the resolution check
    "aic_27992",                    # Seurat, the first pre-selected fallback
    "aic_110507", "walters_83727",  # the other fallbacks, both judged does_not_fit
    "synthetic_narcissus_fit_1", "synthetic_narcissus_fit_2", "synthetic_narcissus_fit_3",
    "synthetic_narcissus_fit_4",
]


def _with_synthetic_fits(config: sj.JudgeConfig, topic: dict, ids: list[str]) -> None:
    with config.cache_path.open("a", encoding="utf-8") as fh:
        for cid in ids:
            fh.write(json.dumps({"prompt_version": "v3", "topic_id": topic["topic_id"], "canonical_id": cid,
                                 "verdict": "fits", "unmet_promise": "none", "reason": "test"}) + "\n")


def test_narcissus_cow_meadow_and_resolution_fallback_seurat_are_excluded(tmp_path):
    config = _config(tmp_path)
    _with_synthetic_fits(config, NARCISSUS, [c for c in NARCISSUS_RANKED if c.startswith("synthetic_")])
    select = RankedSelector(NARCISSUS, NARCISSUS_RANKED, broken_images=("wikidata_Q28797619",))
    first = select(set())
    assert "aic_27992" in _ids(first) and "rijksmuseum_SK-A-2428" in _ids(first)  # the round 3 outcome

    res, rejected = sj.judge_filtered_selection(NARCISSUS, select, set(), config=config)
    chosen = _ids(res) + [f["canonical_id"] for f in res.fallbacks]
    for bad in ("rijksmuseum_SK-A-2428", "aic_27992", "aic_110507", "walters_83727"):
        assert bad not in chosen
    assert {r["canonical_id"] for r in rejected} == {"rijksmuseum_SK-A-2428", "aic_27992", "aic_110507", "walters_83727"}
    assert all(r["reason_code"] == "judge_does_not_fit" for r in rejected)
    assert res.sufficient and _ids(res)[:4] == NARCISSUS_RANKED[:4]
    assert res.rejected_counts.get("judge_does_not_fit") == 4


def test_persian_battle_scenes_are_excluded_from_a_garden_topic(tmp_path):
    config = _config(tmp_path)
    ranked = ["cleveland_149083", "cleveland_125579", "cleveland_170831", "mia_1225", "met_756811", "mia_1203",
              "vam_O1263518", "vam_O79810", "synthetic_garden_1", "synthetic_garden_2", "synthetic_garden_3",
              "synthetic_garden_4"]
    _with_synthetic_fits(config, PERSIAN, [c for c in ranked if c.startswith("synthetic_")])
    res, rejected = sj.judge_filtered_selection(PERSIAN, RankedSelector(PERSIAN, ranked), set(), config=config)
    assert "cleveland_125579" not in _ids(res) and "cleveland_170831" not in _ids(res)
    assert "met_756811" in _ids(res)  # unsure is a review question, never an exclusion
    assert {r["canonical_id"] for r in rejected} >= {"cleveland_125579", "cleveland_170831"}


@pytest.mark.parametrize("topic,ids,fallbacks", [
    (HOKUSAI, ["aic_24645", "cleveland_111654", "aic_87008", "aic_100626", "aic_100627", "aic_21720"],
     ["aic_23650", "aic_2885", "aic_2906"]),
    (GOLD, ["cleveland_115783", "cleveland_122223", "cleveland_130982", "mia_3632", "cleveland_134237",
            "cleveland_168322"], ["cleveland_129218", "synthetic_gold_fb_1", "synthetic_gold_fb_2"]),
    (DAOIST, ["cleveland_149613", "mia_5048", "cleveland_138542", "mia_121131", "cleveland_163106", "aic_150406"],
     ["cleveland_163107", "cleveland_163108", "cleveland_163109"]),
])
def test_round3_clean_selections_do_not_change(tmp_path, topic, ids, fallbacks):
    select = RankedSelector(topic, [*ids, *fallbacks])
    res, rejected = sj.judge_filtered_selection(topic, select, set(), config=_config(tmp_path))
    assert _ids(res) == ids and rejected == [] and len(select.calls) == 1


def test_judge_off_runs_the_plain_selection_once(tmp_path):
    select = RankedSelector(NARCISSUS, NARCISSUS_RANKED)
    res, rejected = sj.judge_filtered_selection(NARCISSUS, select, {"x"}, config=sj.JudgeConfig(mode="off"))
    assert rejected == [] and len(select.calls) == 1 and select.calls[0] == {"x"}
    assert "rijksmuseum_SK-A-2428" in _ids(res)


def test_cache_miss_offline_never_excludes(tmp_path):
    config = sj.JudgeConfig(mode="cache_only", cache_path=tmp_path / "empty.jsonl")
    select = RankedSelector(NARCISSUS, NARCISSUS_RANKED)
    res, rejected = sj.judge_filtered_selection(NARCISSUS, select, set(), config=config)
    assert rejected == [] and _ids(res) == _ids(select(set()))


def test_no_fitting_supply_ends_insufficient_and_never_keeps_an_excluded_work(tmp_path):
    ranked = NARCISSUS_RANKED[:9]  # no synthetic fitting works: only 4 Narcissus works fit
    select = RankedSelector(NARCISSUS, ranked)
    res, rejected = sj.judge_filtered_selection(NARCISSUS, select, set(), config=_config(tmp_path))
    assert res.sufficient is False
    assert not ({"rijksmuseum_SK-A-2428", "aic_27992"} & set(_ids(res)))


def test_rounds_are_bounded_and_the_final_selection_is_still_clean(tmp_path):
    config = _config(tmp_path)
    bad = [f"synthetic_bad_{i}" for i in range(12)]
    with config.cache_path.open("a", encoding="utf-8") as fh:
        for cid in bad:
            fh.write(json.dumps({"prompt_version": "v3", "topic_id": NARCISSUS["topic_id"], "canonical_id": cid,
                                 "verdict": "does_not_fit", "unmet_promise": "main_subject", "reason": "t"}) + "\n")
    select = RankedSelector(NARCISSUS, [*NARCISSUS_RANKED[:4], *bad, "synthetic_late_fit"])
    res, _ = sj.judge_filtered_selection(NARCISSUS, select, set(), config=config, max_rounds=2)
    assert not (set(bad) & set(_ids(res)))
    assert not (set(bad) & {f["canonical_id"] for f in res.fallbacks})
    assert res.sufficient is False
    # The Studio 422 message reads the shortfall: it must name the dropped works, not "0 missing".
    assert res.shortfall["missing_works"] == res.target_works - len(res.selected) > 0
    assert res.shortfall["judge_excluded"] >= res.shortfall["missing_works"]


def test_live_mode_judges_only_new_works_each_round(tmp_path, monkeypatch):
    seen: list[list[str]] = []

    def fake_judge_works(topic, cids, **kwargs):
        seen.append(list(cids))
        return {c: {"canonical_id": c, "verdict": "does_not_fit" if c == "rijksmuseum_SK-A-2428" else "fits",
                    "flag": "x", "unmet_promise": None, "reason": None} for c in cids}

    monkeypatch.setattr(sj, "judge_works", fake_judge_works)
    config = replace(_config(tmp_path), mode="live")
    sj.judge_filtered_selection(NARCISSUS, RankedSelector(NARCISSUS, NARCISSUS_RANKED), set(), config=config)
    # judge_works reads the cache itself; the loop must still hand it every selected/fallback id.
    assert "rijksmuseum_SK-A-2428" in seen[0] and "rijksmuseum_SK-A-2428" not in seen[1]
