"""Publish-side diversity limits: 35% museum, 40% art type (owner decision 2026-12-11)."""
from datetime import datetime, timedelta, timezone

from src.autopilot import Autopilot, AutopilotConfig, LocalStateStore
from src.autopilot_simulation import SimulatedStudio
from src.publish_diversity import MIN_WINDOW_WORKS, DiversityWindow, museum_of, package_ids

NOW = datetime(2026, 12, 17, 6, tzinfo=timezone.utc)


def _profile(cid):
    # museum from the id prefix; art type from a marker in the id ("p" print, otherwise painting)
    return museum_of(cid), ("print" if "_p" in cid else "painting")


def _ids(prefix, n, start=0):
    return [f"{prefix}_{i}" for i in range(start, start + n)]


def test_small_window_is_never_judged():
    window = DiversityWindow.from_ids(_ids("nga", 10), _profile)
    assert window.total + 6 < MIN_WINDOW_WORKS
    assert window.violations(_ids("nga", 6, 100), _profile) == []


def test_package_that_raises_an_over_limit_share_is_a_violation():
    window = DiversityWindow.from_ids(_ids("nga", 12) + _ids("smk_p", 12) + _ids("aic_p", 12), _profile)
    found = window.violations(_ids("nga", 6, 100), _profile)
    assert {(v["dim"], v["key"]) for v in found} == {("museum", "nga"), ("art_type", "painting")}
    museum = next(v for v in found if v["dim"] == "museum")
    assert museum["after"] == round(18 / 42, 3) and museum["limit"] == 0.35
    assert window.overshoot(_ids("nga", 6, 100), _profile) > 0


def test_a_saturated_share_that_stays_saturated_is_a_violation():
    window = DiversityWindow.from_ids(_ids("nga", 30), _profile)  # 100% nga paintings
    assert {v["key"] for v in window.violations(_ids("nga", 6, 100), _profile)} == {"nga", "painting"}


def test_package_that_lowers_an_over_limit_share_is_fine():
    window = DiversityWindow.from_ids(_ids("nga", 30) + _ids("smk_p", 6), _profile)
    # nga is far above 35%; a package of smk prints lowers both nga and painting shares
    assert window.violations(_ids("cleveland_p", 6), _profile) == []
    assert window.overshoot(_ids("cleveland_p", 6), _profile) == 0


def test_unknown_works_are_not_judged_and_package_ids_dedupe():
    window = DiversityWindow.from_ids(_ids("nga", 40), lambda c: ("unknown", "unknown"))
    assert window.violations(_ids("x", 6), lambda c: ("unknown", "unknown")) == []
    manifest = {"cover_artwork": {"canonical_id": "nga_1"}, "artworks": [{"id": "nga_1"}, {"id": "smk_2"}, {}]}
    assert package_ids(manifest) == ["nga_1", "smk_2"]


class MuseumStudio(SimulatedStudio):
    """Simulated packages whose works come from one museum chosen by the topic's series."""

    def __init__(self, museums):
        super().__init__(fault_every=0)
        self.museums = museums

    def generate(self, topic, *, pinned_ids=None, use_model):
        package_id = super().generate(topic, pinned_ids=pinned_ids, use_model=use_model)
        museum = self.museums.get(topic.get("series_id"), "nga")
        manifest = self.manifests[package_id]
        for art in [manifest["cover_artwork"], *manifest["artworks"]]:
            art["id"] = art["canonical_id"] = art["canonical_id"].replace("nga_", f"{museum}_")
        return package_id


def _topic(tid, series):
    return {"topic_id": tid, "title_en": tid.title(), "series_id": series, "episode": 1, "cover_terms": [series],
            "verification_status": "verified_ready", "editorial_score": 90, "library_coverage": 20,
            "library_coverage_total": 20}


POOL = [_topic("series_barok_01", "barok"), _topic("series_renk_01", "renk"), _topic("series_goya_01", "goya")]


def _pilot(tmp_path, studio, history, stock_days=6):
    stock = {"stock_days": stock_days, "ready_count": stock_days, "excluded_artwork_ids": [], "reason": None}
    return Autopilot(AutopilotConfig(rotation=("barok", "renk", "goya"), max_packages_per_run=1), studio=studio,
                     stock=lambda: stock, history=lambda: history, pool=POOL, store=LocalStateStore(tmp_path / "r2"),
                     state_dir=tmp_path / "state", safe_composition_ids={"qe_monograph_plate"},
                     now_fn=lambda: NOW, profile=_profile)


def _history(museum, n):
    return [{"posted_at": (NOW - timedelta(days=2)).isoformat(), "artwork_ids": _ids(f"{museum}_h", n)}]


def test_over_limit_museum_package_is_held_and_a_fitting_topic_wins(tmp_path):
    studio = MuseumStudio({"barok": "nga", "renk": "smk_p", "goya": "nga"})  # renk: smk prints
    pilot = _pilot(tmp_path, studio, _history("nga", 30))
    summary = pilot.run()
    assert [a["series"] for a in summary["approved"]] == ["renk"]
    assert summary["diversity_holds"] == ["series_barok_01"] and summary["diversity_relaxed"] == []
    assert summary["gate_failures"] == 0  # a hold is not a quality failure
    held = next(p for p, m in studio.manifests.items() if m["topic"]["topic_id"] == "series_barok_01")
    assert held in studio.rejected and held not in studio.approved
    assert summary["diversity_shares"]["museum"]["nga"] < 1.0
    state = pilot.load_state()
    assert "series_barok_01" in state["diversity_deferred"] and state["consecutive_gate_failures"] == 0


def test_when_nothing_fits_the_least_overshooting_package_is_approved(tmp_path):
    studio = MuseumStudio({"barok": "nga", "renk": "nga", "goya": "nga"})
    summary = _pilot(tmp_path, studio, _history("nga", 30)).run()
    assert len(summary["approved"]) == 1 and len(summary["diversity_relaxed"]) == 1
    assert len(studio.approved) == 1 and len(studio.rejected) == 2  # publishing never stops for diversity
    assert summary["gate_failures"] == 0


def test_without_a_profile_nothing_is_held(tmp_path):
    studio = MuseumStudio({})
    pilot = _pilot(tmp_path, studio, _history("nga", 30))
    pilot.profile = None
    summary = pilot.run()
    assert summary["approved"] and summary["diversity_holds"] == []


def test_daily_report_counts_holds_and_relaxations():
    from src.feed_daily_report import build_daily_report, render_daily_markdown

    report = build_daily_report(
        now=NOW, history=[{"id": "p", "posted_at": (NOW - timedelta(hours=3)).isoformat()}],
        stock={"stock_days": 9, "ready_count": 9},
        production={"last_run_at": NOW.isoformat(), "runs": [{
            "started_at": NOW.isoformat(), "attempts": 3, "gate_failures": 0, "approved": [{"title": "X"}],
            "diversity_holds": ["a", "b"], "diversity_relaxed": ["c"]}]},
        brake={"engaged": False}, schedule={"status": "WAITING_WINDOW"},
        library={"finished_at": NOW.isoformat(), "promote": {}, "library": {}})
    text = render_daily_markdown(report)
    assert "Çeşitlilik: 2 paket müze/tür payı sınırı yüzünden bekletildi; 1 kez" in text
