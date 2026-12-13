"""Dry-run simulation of the autopilot and the daily Feed (no Studio, network or R2).

The queue, the publisher and the Studio are in-memory stand-ins; the stock rule
(``R2PreparedFeedQueue._stock_status``), the topic rotation, the autonomous gate, the
brake and the daily report builder are the real code. Some simulated packages are built
to fail the gate (an em-dash, a cropping slide, a non-commercial source) so the run shows
that a failed package is rejected and never reaches the queue.
"""

from __future__ import annotations

import copy
import itertools
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.autopilot import Autopilot, AutopilotConfig, LocalStateStore, _parse_time
from src.feed_daily_report import build_daily_report, publication_title, render_daily_markdown
from src.feed_queue import MAX_PACKAGE_AGE_HOURS
from src.r2_feed_queue import R2PreparedFeedQueue

SAFE_COMPOSITION = "qe_monograph_plate"
PUBLISH_HOUR_UTC = 18  # inside the daily_once window (17:17-23:17 UTC)
AUTOPILOT_HOUR_UTC = 6
FAULTS = ("em_dash", "cropping_slide", "non_commercial")


def _artwork(cid: str, artist: str, museum: str = "National Gallery of Art") -> dict[str, Any]:
    return {"canonical_id": cid, "id": cid, "title": f"Study {cid[-4:]}", "artist": artist, "date": "1650",
            "year": "1650", "museum": museum, "rights_state": "verified_open_usable", "is_public_domain": True,
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN", "image_license": "CC0-1.0", "license": "CC0-1.0"}


class SimulatedStudio:
    """Builds gate-shaped manifests; every ``fault_every``-th package carries one fault."""

    def __init__(self, *, fault_every: int = 3):
        self.fault_every = fault_every
        self.counter = itertools.count(1)
        self.ids = itertools.count(1000)
        self.manifests: dict[str, dict[str, Any]] = {}
        self.approved: list[str] = []
        self.rejected: list[str] = []

    def generate(self, topic: Mapping[str, Any], *, pinned_ids=None, use_model: bool) -> str:
        n = next(self.counter)
        package_id = f"pkg-sim{n:03d}"
        term = (topic.get("cover_terms") or [str(topic.get("title_en") or "Art").split()[0]])[0]
        artist = f"{term} Painter"
        cover = _artwork(f"nga_{next(self.ids)}", artist)
        inner = [_artwork(f"nga_{next(self.ids)}", artist) for _ in range(4)]
        prose = f"{term} returns to one subject across four rooms."
        credits = [f"{a['artist']}, {a['title']}, {a['date']}. {a['museum']}" for a in [cover, *inner]]
        manifest = {
            "id": package_id, "theme_title": str(topic.get("title_en")), "topic": dict(topic),
            "caption": "\n\n".join([prose, "\n".join(credits), "#arthistory #museum #artfolio"]),
            "cover_artwork": cover, "artworks": inner,
            "cover_design": {"engine": "cover_lab", "composition_id": SAFE_COMPOSITION,
                             "crop_mode": "uncropped_plate", "qa_passed": True,
                             "headline": f"{term} in four rooms", "kicker": "", "subline": artist},
            "inner_slides": {"slides": [{"slide": f"slide_{i + 2:02d}.jpg", "design_id": "A01"} for i in range(4)]},
            "editorial_quality": {"passed": True}, "preflight": {"passed": True},
            "selection_audit": {"copy_origin": "existing_gemini"}, "story_similarity": {"blocked": False},
        }
        if self.fault_every and n % self.fault_every == 0:
            fault = FAULTS[(n // self.fault_every - 1) % len(FAULTS)]
            if fault == "em_dash":
                manifest["caption"] = manifest["caption"].replace("returns to", "returns — again — to")
            elif fault == "cropping_slide":
                manifest["inner_slides"]["slides"][1]["design_id"] = "A06"
            else:
                manifest["artworks"][0]["museum"] = "Mauritshuis"
        self.manifests[package_id] = manifest
        return package_id

    def apply_curated_copy(self, package_id, spec):
        # Like Studio's edit_copy: an edited caption is marked as manual copy awaiting revalidation.
        manifest = self.manifests[package_id]
        manifest["caption"] = spec["copy"]["caption"]
        manifest["manual_copy"] = {"fields": ["caption"], "revalidated": False}

    def recheck(self, package_id):
        return None

    def manifest(self, package_id):
        return copy.deepcopy(self.manifests[package_id])

    def approve(self, package_id):
        self.approved.append(package_id)

    def reject(self, package_id, note):
        self.rejected.append(package_id)

    def annotate(self, package_id, record):
        # Like StudioService.annotate_autopilot.
        manifest = self.manifests[package_id]
        manifest["autopilot"] = dict(record)
        if record.get("curated_copy"):
            manifest["autopilot_curated_copy"] = copy.deepcopy(record["curated_copy"])


class SimulatedFeed:
    """Queue manifest entries + one claim per day, like ``claim_approved_or_fallback``."""

    def __init__(self, initial: Sequence[Mapping[str, Any]], studio: SimulatedStudio):
        self.packages = [copy.deepcopy(dict(p)) for p in initial]
        self.studio = studio
        self.history: list[dict[str, Any]] = []
        self.seen_approved = 0

    def sync_approved(self, now: datetime) -> None:
        for package_id in self.studio.approved[self.seen_approved:]:
            manifest = self.studio.manifests[package_id]
            ids = [a["canonical_id"] for a in [manifest["cover_artwork"], *manifest["artworks"]]]
            self.packages.append({
                "id": package_id, "state": "READY", "reason": None, "owner": None,
                "created_at": now.isoformat(), "expires_at": (now + timedelta(hours=MAX_PACKAGE_AGE_HOURS)).isoformat(),
                "content": {"publication_format": "carousel", "artworks": [{"id": i} for i in ids],
                            "publication_metadata": {"approval_status": "approved", "studio_package_id": package_id,
                                                     "title": manifest["theme_title"]}},
            })
        self.seen_approved = len(self.studio.approved)

    def stock(self, now: datetime, min_days: int) -> dict[str, Any]:
        return R2PreparedFeedQueue._stock_status({"packages": self.packages}, '"sim"', now, min_stock_days=min_days)

    def publish(self, now: datetime) -> dict[str, Any] | None:
        for package in self.packages:
            if package["state"] != "READY":
                continue
            if (_parse_time(package["expires_at"]) or now) <= now:
                package.update(state="QUARANTINED", reason="expired")
                continue
            package.update(state="CONSUMED", reason="confirmed_publication")
            meta = package["content"]["publication_metadata"]
            row = {"id": f"pub-{len(self.history) + 1}", "type": "carousel", "posted_at": now.isoformat(),
                   "artwork_ids": [a["id"] for a in package["content"]["artworks"]],
                   "carousel_theme": meta.get("title"), "caption": package["content"].get("caption", ""),
                   "permalink": f"https://www.instagram.com/p/SIM{len(self.history) + 1:03d}/"}
            self.history.append(row)
            return row
        return None


def initial_queue_from_snapshot(path: Path) -> list[dict[str, Any]]:
    """READY approved packages from a local queue.json snapshot (read only)."""
    import json

    if not path.is_file():
        return []
    document = json.loads(path.read_text(encoding="utf-8"))
    return [p for p in document.get("packages", []) if p.get("state") == "READY"]


def simulate(*, days: int, start: datetime, initial: Sequence[Mapping[str, Any]], pool: Sequence[Mapping[str, Any]],
             curated: Sequence[Mapping[str, Any]], rotation: Sequence[str], workdir: Path,
             fault_every: int = 3, config: AutopilotConfig | None = None) -> dict[str, Any]:
    config = config or AutopilotConfig(rotation=tuple(rotation))
    studio = SimulatedStudio(fault_every=fault_every)
    feed = SimulatedFeed(initial, studio)
    store = LocalStateStore(workdir / "r2")
    clock = {"now": start}
    pilot = Autopilot(
        config, studio=studio, stock=lambda: feed.stock(clock["now"], config.min_stock_days),
        history=lambda: feed.history, pool=pool, store=store, state_dir=workdir / "state",
        curated=curated, safe_composition_ids={SAFE_COMPOSITION}, now_fn=lambda: clock["now"])
    timeline = []
    for day in range(days):
        date = (start + timedelta(days=day)).date()
        clock["now"] = datetime(date.year, date.month, date.day, AUTOPILOT_HOUR_UTC, tzinfo=timezone.utc)
        run = pilot.run()
        feed.sync_approved(clock["now"])
        clock["now"] = clock["now"].replace(hour=PUBLISH_HOUR_UTC)
        published = feed.publish(clock["now"])
        stock_after = feed.stock(clock["now"], config.min_stock_days)
        report_time = clock["now"].replace(hour=23, minute=50)
        daily = build_daily_report(
            now=report_time, history=feed.history, stock=stock_after,
            production=store.read("feed-queue/v1/autopilot/production.json")[0],
            brake=store.read("feed-queue/v1/autopilot/brake.json")[0], schedule={"status": "READY"},
            errors=[] if published else ["No approved package was available to publish."])
        timeline.append({
            "date": date.isoformat(),
            "autopilot": run["action"], "stock_days_before": run["stock_days_before"],
            "approved": [a["topic_id"] for a in run["approved"]],
            "gate_failures": run["gate_failures"], "failure_reasons": run["failure_reasons"],
            "published": publication_title(published) if published else None,
            "stock_days_after": stock_after.get("stock_days"),
            "report": render_daily_markdown(daily) if day == days - 1 else None,
        })
    return {"timeline": timeline, "published_days": sum(1 for t in timeline if t["published"]),
            "days": days, "approved": len(studio.approved), "rejected": len(studio.rejected),
            "rejected_ids_never_queued": not set(studio.rejected) & {p["id"] for p in feed.packages}}
