"""Artfolio Design Harvest Engine V1 — Orchestrator, Background Job Runner, and Second Brain Sync.

Coordinates pilot harvests, scaled multi-source harvests, pause/stop/resume lifecycle,
on-demand local asset retrieval, and durable Second Brain design-knowledge extraction.
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

import requests

from src.design_harvest.classifier import analyze_local_image_features
from src.design_harvest.database import DesignLibraryDB
from src.design_harvest.dedup import DeduplicationIndex
from src.design_harvest.license_guard import utc_now_iso
from src.design_harvest.paths import DesignLibraryPaths, resolve_design_library_paths
from src.design_harvest.sources.ambientcg import AmbientCGHarvester
from src.design_harvest.sources.base import (
    USER_AGENT,
    BaseHarvester,
    SourceHarvestResult,
)
from src.design_harvest.sources.cooper_hewitt import CooperHewittHarvester
from src.design_harvest.sources.europeana import EuropeanaHarvester
from src.design_harvest.sources.extra_open_sources import (
    ArtInstituteDesignHarvester,
    SmithsonianDesignHarvester,
)
from src.design_harvest.sources.google_fonts import GoogleFontsHarvester
from src.design_harvest.sources.loc import LibraryOfCongressHarvester
from src.design_harvest.sources.opentempl import OpenTemplHarvester
from src.design_harvest.sources.openverse import OpenverseHarvester
from src.design_harvest.sources.wikimedia import WikimediaCommonsHarvester
from src.design_harvest.storage import StorageManager

HARVESTER_REGISTRY: dict[str, type[BaseHarvester]] = {
    "opentempl": OpenTemplHarvester,
    "google_fonts": GoogleFontsHarvester,
    "ambientcg": AmbientCGHarvester,
    "cooper_hewitt": CooperHewittHarvester,
    "wikimedia_commons": WikimediaCommonsHarvester,
    "openverse": OpenverseHarvester,
    "library_of_congress": LibraryOfCongressHarvester,
    "europeana": EuropeanaHarvester,
    "smithsonian_design": SmithsonianDesignHarvester,
    "artic_design": ArtInstituteDesignHarvester,
}

# Small pilot limits per source to empirically evaluate yield, license rate, quality & storage
PILOT_LIMITS: dict[str, int] = {
    "opentempl": 40,
    "google_fonts": 25,
    "ambientcg": 30,
    "cooper_hewitt": 60,
    "wikimedia_commons": 60,
    "openverse": 30,
    "library_of_congress": 40,
    "europeana": 25,
    "smithsonian_design": 40,
    "artic_design": 40,
}

# Balanced Stage-1 scaling targets (~10,000+ quality records across all 8 categories)
SCALE_LIMITS: dict[str, int] = {
    "opentempl": 400,
    "google_fonts": 265,
    "ambientcg": 560,
    "cooper_hewitt": 3400,
    "wikimedia_commons": 2200,
    "openverse": 350,
    "library_of_congress": 1100,
    "europeana": 500,
    "smithsonian_design": 2400,
    "artic_design": 1100,
}


class DesignHarvestEngine:
    """Thread-safe orchestrator powering both CLI harvesting and Cover Lab Studio UI controls."""

    def __init__(
        self,
        *,
        paths: DesignLibraryPaths | None = None,
        db: DesignLibraryDB | None = None,
        storage: StorageManager | None = None,
    ):
        self.paths = paths or resolve_design_library_paths()
        self.db = db or DesignLibraryDB(paths=self.paths)
        self.storage = storage or StorageManager(paths=self.paths)
        self._job_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._active_thread: threading.Thread | None = None
        self._job_state: dict[str, Any] = {
            "running": False,
            "run_id": "",
            "mode": "",
            "current_source": "",
            "completed_sources": [],
            "started_at": "",
            "finished_at": "",
            "last_error": "",
        }

    def job_status(self) -> dict[str, Any]:
        with self._job_lock:
            return dict(self._job_state)

    def stop_harvest(self) -> dict[str, Any]:
        self._stop_event.set()
        with self._job_lock:
            if self._job_state["running"]:
                self._job_state["mode"] = f"{self._job_state['mode']} (stopping)"
            return dict(self._job_state)

    def run_sync(
        self,
        *,
        mode: str = "pilot",
        sources: list[str] | None = None,
        custom_limits: dict[str, int] | None = None,
        resume: bool = True,
    ) -> dict[str, Any]:
        """Run a synchronous harvest across selected sources and return a comprehensive report."""
        selected = [s for s in (sources or list(HARVESTER_REGISTRY.keys())) if s in HARVESTER_REGISTRY]
        limits_map = dict(PILOT_LIMITS if mode == "pilot" else SCALE_LIMITS)
        if custom_limits:
            limits_map.update(custom_limits)

        run_id = f"harvest-{mode}-{uuid.uuid4().hex[:8]}"
        started_at = utc_now_iso()
        self._stop_event.clear()
        with self._job_lock:
            self._job_state.update(
                {
                    "running": True,
                    "run_id": run_id,
                    "mode": mode,
                    "current_source": "",
                    "completed_sources": [],
                    "started_at": started_at,
                    "finished_at": "",
                    "last_error": "",
                }
            )
        self.db.record_harvest_run(
            run_id=run_id, mode=mode, sources=selected, status="running", started_at=started_at
        )

        dedup = DeduplicationIndex(self.db, paths=self.paths, load_museum_index=True)
        results: dict[str, dict[str, Any]] = {}
        final_status = "completed"

        try:
            for src_key in selected:
                if self._stop_event.is_set():
                    final_status = "stopped"
                    break
                with self._job_lock:
                    self._job_state["current_source"] = src_key

                cls = HARVESTER_REGISTRY[src_key]
                harvester = cls(
                    db=self.db,
                    dedup=dedup,
                    storage=self.storage,
                    paths=self.paths,
                    stop_event=self._stop_event,
                )
                lim = int(limits_map.get(src_key, 50))
                if src_key == "ambientcg":
                    cap = 10 if mode == "pilot" else 56
                    res: SourceHarvestResult = harvester.harvest(limit=lim, resume=resume, local_download_cap=cap)  # type: ignore[call-arg]
                elif src_key == "wikimedia_commons":
                    pages = 1 if mode == "pilot" else 4
                    svg_cap = 12 if mode == "pilot" else 90
                    res = harvester.harvest(limit=lim, resume=resume, pages_per_query=pages, local_svg_cap=svg_cap)  # type: ignore[call-arg]
                elif src_key == "openverse":
                    pages = 1 if mode == "pilot" else 2
                    res = harvester.harvest(limit=lim, resume=resume, pages_per_query=pages)  # type: ignore[call-arg]
                elif src_key == "artic_design":
                    pages = 1 if mode == "pilot" else 3
                    res = harvester.harvest(limit=lim, resume=resume, pages_per_query=pages)  # type: ignore[call-arg]
                else:
                    res = harvester.harvest(limit=lim, resume=resume)

                results[src_key] = {
                    **res.to_status_dict(),
                    "elapsed_seconds": res.elapsed_seconds,
                    "license_acceptance_rate_pct": round(
                        (res.accepted_count / max(1, res.found_count)) * 100.0, 1
                    ),
                }
                with self._job_lock:
                    self._job_state["completed_sources"].append(src_key)
                if res.connection_status == "stopped":
                    final_status = "stopped"
                    break
        except Exception as exc:
            final_status = "error"
            with self._job_lock:
                self._job_state["last_error"] = f"{type(exc).__name__}: {exc}"
        finally:
            finished_at = utc_now_iso()
            summary = {
                "run_id": run_id,
                "mode": mode,
                "status": final_status,
                "started_at": started_at,
                "finished_at": finished_at,
                "sources": results,
                "storage": self.storage.snapshot().to_dict(),
                "library_stats": self.db.stats(),
            }
            self.db.record_harvest_run(
                run_id=run_id,
                mode=mode,
                sources=selected,
                status=final_status,
                started_at=started_at,
                finished_at=finished_at,
                summary=summary,
            )
            self.paths.harvest_state_path.parent.mkdir(parents=True, exist_ok=True)
            self.paths.harvest_state_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            with self._job_lock:
                self._job_state.update(
                    {
                        "running": False,
                        "current_source": "",
                        "finished_at": finished_at,
                    }
                )
        return summary

    def start_background(
        self,
        *,
        mode: str = "pilot",
        sources: list[str] | None = None,
        resume: bool = True,
    ) -> dict[str, Any]:
        with self._job_lock:
            if self._job_state["running"]:
                return {"started": False, "reason": "harvest_already_running", "job": dict(self._job_state)}
            self._stop_event.clear()
            t = threading.Thread(
                target=self.run_sync,
                kwargs={"mode": mode, "sources": sources, "resume": resume},
                daemon=True,
                name=f"design-harvest-{mode}",
            )
            self._active_thread = t
            t.start()
        return {"started": True, "mode": mode, "sources": sources or list(HARVESTER_REGISTRY.keys())}

    def ensure_local_asset(self, record_id: str) -> Path | None:
        """Download an approved Design Library asset on-demand (respecting 5 GB cap) and analyze it locally."""
        rec = self.db.get_asset(record_id)
        if not rec or rec.get("license_status") != "accepted" or not rec.get("commercial_use"):
            return None
        existing = str(rec.get("local_file_path") or "")
        if existing and Path(existing).is_file():
            return Path(existing)
        url = str(rec.get("original_image_url") or rec.get("preview_url") or "").strip()
        if not url or url.endswith(".zip"):
            url = str(rec.get("preview_url") or "").strip()
        if not url:
            return None

        safe_id = "".join(c if c.isalnum() or c in "._-" else "_" for c in record_id)[:90]
        ext = ".svg" if "svg" in url.lower() else (".png" if ".png" in url.lower() else ".jpg")
        dest = self.paths.downloads_dir / f"{safe_id}{ext}"
        sess = requests.Session()
        sess.headers.update({"User-Agent": USER_AGENT})
        saved, sz, sha = self.storage.download_file(url, dest, session=sess, max_bytes=12 * 1024 * 1024, timeout=25)
        dom_colors = None
        contrast = None
        phash = ""
        w = int(rec.get("width") or 0)
        h = int(rec.get("height") or 0)
        if ext in (".jpg", ".jpeg", ".png", ".webp"):
            try:
                feats = analyze_local_image_features(saved)
                dom_colors = feats["dominant_colors"]
                contrast = feats["contrast_score"]
                phash = feats["perceptual_hash"]
                w = feats["width"]
                h = feats["height"]
            except Exception:
                pass
        self.db.update_local_file(
            record_id,
            local_file_path=str(saved),
            file_size_bytes=sz,
            content_hash=sha,
            perceptual_hash=phash,
            dominant_colors=dom_colors,
            contrast_score=contrast,
            width=w,
            height=h,
            usability_status="ready",
        )
        return saved
