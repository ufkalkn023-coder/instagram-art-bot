"""Production refuses what the publisher refuses (publication_state), instead of queueing it.

The publisher drops a package with a work that was ever published or whose source is embargoed
(Met, Smithsonian: sixteen old posts could not be traced to a work). Production used to look at
the last 90 days only, so such packages were approved and then quarantined without a word.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import scripts.spec_writer as cli
from src import publication_state
from src.autonomous_gate import GateContext, failure_category, repetition_failures
from src.autopilot import AutopilotConfig, is_infra_failure
from src.autopilot_simulation import SimulatedStudio
from src.carousel_studio_server import StudioError
from src.history_tracker import ProtectedArtworkIds
from src.spec_writer import build_brief
from tests.test_autopilot import _good_spec, _pilot
from tests.test_feed_queue_sync import approve  # noqa: F401 - fixture

BLOCKED = ProtectedArtworkIds({"aic_old"}, publication_state.EMBARGOED_SOURCES)


# ---------------------------------------------------------------- gate

def test_gate_refuses_inner_works_and_covers_the_publisher_blocks():
    manifest = {"cover_artwork": {"id": "met_1"},
                "artworks": [{"id": "aic_old"}, {"id": "aic_new"}, {"id": "aic_recent"}]}
    ctx = GateContext(recent_published_ids=frozenset({"aic_recent"}),
                      protected_ids=ProtectedArtworkIds({"aic_old", "aic_recent"}, {"met"}))
    failures = repetition_failures(manifest, ctx)
    assert sorted(failures) == ["published_within_90_days:aic_recent", "publisher_blocks:aic_old",
                                "publisher_blocks:met_1"]
    assert failure_category("publisher_blocks:met_1") == "publisher_block"


def test_embargo_constant_is_the_one_the_safety_state_is_validated_against():
    assert publication_state.EMBARGOED_SOURCES == {"met", "smithsonian"}
    assert publication_state.source_embargoed("met_436106") and publication_state.source_embargoed("smithsonian_x")
    assert not publication_state.source_embargoed("wikidata_Q1") and not publication_state.source_embargoed("metro_1")


# ---------------------------------------------------------------- autopilot

def _works_of(studio, package_id):
    return [a["id"] for a in studio.manifests[package_id]["artworks"]]


def test_autopilot_refuses_a_blocked_spec_once_and_packages_the_next(tmp_path):
    specs = [_good_spec("s-1", "series_barok_01", 1), _good_spec("s-2", "series_renk_01", 2)]
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=20, curated=specs, config=AutopilotConfig(
        rotation=("barok", "renk", "goya", "dans")))
    reads = []
    blocked = set()
    pilot.protected = lambda: reads.append(1) or ProtectedArtworkIds(blocked, set())
    recheck = studio.recheck

    def block_first(package_id):
        recheck(package_id)
        if studio.manifests[package_id]["topic"]["topic_id"] == "series_barok_01":
            blocked.add(_works_of(studio, package_id)[0])
            pilot._protected = ProtectedArtworkIds(blocked, set())

    studio.recheck = block_first
    summary = pilot.run()
    assert summary["spec_skips"] == ["s-1"] and summary["failure_reasons"] == {"publisher_block": 1}
    assert [a["topic_id"] for a in summary["approved"]] == ["series_renk_01"]
    assert len(reads) == 1  # one R2 read for the run, not one per package


def test_unreadable_publication_state_stops_the_run_instead_of_disabling_the_rule(tmp_path):
    studio = SimulatedStudio(fault_every=0)
    pilot, _, _ = _pilot(tmp_path, studio, stock_days=20, curated=[_good_spec("s-1", "series_barok_01", 1)])

    def unreadable():
        raise publication_state.StateValidationError("Required durable state object is unreadable")

    pilot.protected = unreadable
    with pytest.raises(publication_state.StateValidationError):
        pilot.run()
    assert studio.manifests == {}


# ---------------------------------------------------------------- approval

def test_approval_names_the_works_the_publisher_would_drop(approve):  # noqa: F811
    approve.protected = lambda: ProtectedArtworkIds({"aic_1-2"}, {"met"})
    with pytest.raises(StudioError, match="publisher blocks.*aic_1-2") as error:
        approve("pkg-1", 1)
    assert error.value.status == 422 and not is_infra_failure(error.value)
    assert not approve.local.manifest.exists()
    approve("pkg-2", 2)


def test_approval_waits_when_the_publication_state_cannot_be_read(approve):  # noqa: F811
    def unreadable():
        raise OSError("read timed out")

    approve.protected = unreadable
    with pytest.raises(StudioError, match="Queue approval sync failed") as error:
        approve("pkg-1", 1)
    assert is_infra_failure(error.value)  # the next run tries again; no brake, no skipped spec
    assert not approve.local.manifest.exists()


# ---------------------------------------------------------------- spec writer

def test_brief_never_offers_a_blocked_work():
    works = [{"canonical_id": cid, "id": cid, "title": cid, "rights_state": "verified_open_usable",
              "is_public_domain": True, "image_license": "CC0-1.0"}
             for cid in ("met_1", "aic_old", "aic_queued", "aic_new")]
    brief = build_brief({"topic_id": "t", "title_en": "T"}, works, lambda _id: [], blocked_ids={"aic_queued"},
                        protected_ids=BLOCKED)
    assert [c["canonical_id"] for c in brief["candidates"]] == ["aic_new"]


def test_spec_writer_reads_the_publishers_own_block_list(monkeypatch):
    class Queue:
        def stock_status(self):
            return {"excluded_artwork_ids": ["nga_9"]}

    monkeypatch.setattr("scripts.autopilot._r2_queue", lambda: Queue())
    monkeypatch.setattr("src.history_tracker.get_posted_ids", lambda: BLOCKED)
    protected, queued, note = cli._blocked_ids(offline=False)
    assert "met_77" in protected and "aic_old" in protected and "aic_new" not in protected
    assert queued == {"nga_9"} and note == "r2"
    protected, queued, _ = cli._blocked_ids(offline=True)
    assert "met_77" in protected and queued == set()  # the embargo needs no R2 read


def test_work_first_groups_leave_blocked_works_out(monkeypatch, tmp_path):
    import sqlite3

    from scripts import work_first_groups

    db = tmp_path / "library.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE artwork_facts (canonical_id, field, value, verification_status)")
    con.commit()
    seen = {}
    record = {"rights_state": "verified_open_usable", "is_public_domain": True, "image_license": "CC0-1.0"}
    monkeypatch.setattr(cli, "_library", lambda _db: (None, {cid: {**record, "canonical_id": cid, "id": cid}
                                                            for cid in ("met_1", "aic_old", "aic_new")}))
    monkeypatch.setattr(work_first_groups, "eligible_groups",
                        lambda records, rows: seen.update(records=set(records)) or {})
    work_first_groups.library_groups(db, count=1, seed=1, max_per_field=1, protected=BLOCKED)
    assert seen["records"] == {"aic_new"}


# ---------------------------------------------------------------- library views

def test_topic_coverage_and_candidates_leave_embargoed_sources_out(monkeypatch):
    import scripts.studio as studio_cli
    from scripts.refresh_library_coverage import library_candidates_fn

    rows = [{"id": cid, "canonical_id": cid, "title": "x"} for cid in ("met_1", "aic_1", "smithsonian_2")]
    monkeypatch.setattr(studio_cli, "_load_archive_candidates", lambda *a, **k: (rows, None))
    monkeypatch.setattr(studio_cli, "topic_archive_candidates", lambda *a, **k: rows)
    candidates, size = library_candidates_fn(Path("library.sqlite3"))
    assert size == 1 and [c["id"] for c in candidates({"topic_id": "t"})] == ["aic_1"]


def test_studio_replacement_never_suggests_an_embargoed_work(monkeypatch, tmp_path):
    import scripts.studio as studio_cli

    rows = [{"id": cid, "canonical_id": cid, "title": "x"} for cid in ("met_1", "aic_1")]
    offered = []
    monkeypatch.setattr(studio_cli, "_load_archive_candidates", lambda *a, **k: (rows, None))
    monkeypatch.setattr(studio_cli, "_load_local_pool_candidates", lambda *a, **k: [])
    monkeypatch.setattr(studio_cli, "suggest_replacement_artwork",
                        lambda topic, *, candidates, **k: offered.append([c["id"] for c in candidates]))
    replace = studio_cli.build_studio_replacement_provider(tmp_path, library_db=tmp_path / "library.sqlite3")
    replace(topic={}, current_ids=set(), excluded_ids=set())
    assert offered[0] == ["aic_1"]


# ---------------------------------------------------------------- review findings, 2026-12-19

def test_unreadable_publication_state_during_the_gate_is_infrastructure():
    error = publication_state.StateValidationError(
        "Required durable state object is unreadable: publication_safety_state.v2.json")
    assert is_infra_failure(error)
    assert not is_infra_failure(publication_state.StateValidationError("Production recovery source embargo is incomplete"))


def test_daily_report_names_the_publisher_block():
    from src.feed_daily_report import REASON_LABELS_TR

    assert "Met" in REASON_LABELS_TR[failure_category("publisher_blocks:met_1")]


def _pool(directory: Path, *ids: str) -> None:
    import json

    from PIL import Image

    (directory / "images").mkdir(parents=True)
    rows = []
    for cid in ids:
        path = directory / "images" / f"{cid}.jpg"
        Image.new("RGB", (1200, 1500), "navy").save(path)
        rows.append({"id": cid, "canonical_id": cid, "title": f"Moonlight {cid}", "artist": "Known artist",
                     "image_path": str(path), "is_public_domain": True, "license": "CC0-1.0"})
    (directory / "pool_index.json").write_text(json.dumps({"artworks": rows}), encoding="utf-8")


def test_studio_fallback_rows_and_topic_list_leave_embargoed_works_out(tmp_path):
    """The service asks this provider when the replacement provider found nothing."""
    import scripts.studio as studio_cli

    _pool(tmp_path / "pool", "met_1", "aic_1")
    service = studio_cli.build_studio_service(studio_cli.parse_args([
        "--studio-dir", str(tmp_path / "studio"), "--pool-dir", str(tmp_path / "pool"), "--offline",
        "--library-db", str(tmp_path / "missing.sqlite3"), "--queue-dir", str(tmp_path / "queue"), "--no-review-memory"]))
    assert [r["id"] for r in service._local_artworks_provider()] == ["aic_1"]


def test_local_pool_drafts_leave_embargoed_works_out(tmp_path, monkeypatch):
    import scripts.studio as studio_cli

    _pool(tmp_path / "pool", *(f"met_{n}" for n in range(8)))
    generate = studio_cli.build_studio_draft_generator(
        tmp_path / "pool", allow_image_download=False,
        fetcher=lambda *a, **k: pytest.fail("offline"))
    with pytest.raises(StudioError, match="0/"):
        generate(use_gemini=False)


@pytest.mark.parametrize("apply", [False, True])
def test_sync_script_never_uploads_a_package_the_publisher_would_drop(tmp_path, monkeypatch, capsys, apply):
    import scripts.sync_studio_queue_to_r2 as sync
    from tests.test_feed_queue_sync import _queues, _remote

    local, client, ids = _queues(tmp_path, "blocked", "fine")  # works aic_1-n and aic_2-n
    monkeypatch.setattr(sync, "load_keychain_credentials", lambda profile: {"CLOUDFLARE_X": True})
    monkeypatch.setattr("src.history_tracker.get_posted_ids", lambda: ProtectedArtworkIds({"aic_1-3"}, {"met"}))
    remote = _remote(tmp_path / "r2", client)
    uploaded = []
    monkeypatch.setattr("src.r2_feed_queue.R2PreparedFeedQueue", lambda path: remote)
    monkeypatch.setattr(remote, "enqueue_package", lambda queue, package_id: uploaded.append(package_id))
    monkeypatch.setattr(remote, "stock_status", dict)
    monkeypatch.setattr("sys.argv", ["sync", "--queue-dir", str(local.directory), *(["--apply"] if apply else [])])
    assert sync.main() == 0
    assert uploaded == ([ids["fine"]] if apply else [])
    assert f"refused {ids['blocked']}  studio=blocked  publisher blocks: aic_1-3" in capsys.readouterr().out
