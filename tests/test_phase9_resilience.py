"""Phase 9: model-call guard, image cache policy and known editorial regressions.

All model clients here are mocks; nothing in this file calls a real model or museum.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from src import image_cache_policy, museum_pool
from src.autonomous_production import classify_package
from src.carousel_copy import build_curatorial_caption_bundle, is_mechanical_catalogue_caption
from src.curatorial_relevance import REJECTED, assess_artwork_relevance
from src.model_usage import ModelBudget, ModelCallGuard, use_guard

TOPIC = {
    "topic_id": "compare_the_sea_across_centuries",
    "category": "comparative_art",
    "title_en": "The Sea Across Four Centuries of Painting",
    "title_tr": "Dört Yüzyıllık Resimde Deniz",
    "description_en": "How painters handled open water from the 1600s to the 1900s.",
}
WORKS = [
    {"artist": "Ludolf Bakhuizen", "title": "Ships in a Storm", "year": "1695", "medium": "Oil on canvas", "museum": "Rijksmuseum"},
    {"artist": "Winslow Homer", "title": "Northeaster", "year": "1895", "medium": "Oil on canvas", "museum": "The Met"},
    {"artist": "Claude Monet", "title": "The Sea at Pourville", "year": "1882", "medium": "Oil on canvas", "museum": "NGA"},
    {"artist": "J. M. W. Turner", "title": "Seascape", "year": "1835", "medium": "Oil on canvas", "museum": "Tate"},
]


class _Client:
    """google-genai shaped mock that counts calls."""

    def __init__(self, behaviour: Any) -> None:
        self.calls = 0
        self._behaviour = behaviour
        self.models = self

    def generate_content(self, **_: Any) -> Any:
        self.calls += 1
        if isinstance(self._behaviour, BaseException):
            raise self._behaviour
        return SimpleNamespace(
            text=self._behaviour,
            usage_metadata=SimpleNamespace(prompt_token_count=1800, candidates_token_count=400, thoughts_token_count=0),
        )


def _model_json(**overrides: Any) -> str:
    payload = {
        "cover_headline": "Four Centuries of Open Water",
        "opening_hook": "Storm, swell and flat calm: four painters answer the same sea in four centuries.",
        "narrative_paragraph": "Bakhuizen tilts his ships into the wind in 1695, while Homer in 1895 lets one wave fill the canvas.",
        "closing_question": "Which sea would you rather stand beside?",
        "hashtags": ["#seascape", "#arthistory", "#marinepainting"],
        "seo_keywords": ["seascape painting"],
        "caption_tr": "Fırtına, dalga ve durgunluk: dört ressam aynı denize dört yüzyılda cevap veriyor.",
    }
    payload.update(overrides)
    return json.dumps(payload)


def _guard(tmp_path: Path, **budget: Any) -> ModelCallGuard:
    return ModelCallGuard(ModelBudget(ledger_path=tmp_path / "model_usage.jsonl", **budget))


# ------------------------------------------------------------------ model failure modes
@pytest.mark.parametrize(
    "behaviour, reason",
    [
        (ConnectionError("network unreachable"), "model_unavailable"),
        (RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded"), "model_quota"),
        (TimeoutError("The read operation timed out"), "model_timeout"),
        ("this is not json", "model_output_rejected"),
        ("", "model_output_rejected"),
        ('{"cover_headline": "Sea"}', "model_output_rejected"),  # incomplete answer
        (_model_json(narrative_paragraph="Turner painted this sea in 1503, long before steam."), "model_output_rejected"),
        (_model_json(narrative_paragraph="Homer was born in Paris and painted the sea for kings."), "model_output_rejected"),
    ],
    ids=["unreachable", "quota", "timeout", "invalid_json", "empty", "incomplete", "wrong_year", "unsourced_bio"],
)
def test_model_failures_fall_back_to_template_with_reason(tmp_path: Path, behaviour: Any, reason: str) -> None:
    client = _Client(behaviour)
    with use_guard(_guard(tmp_path)):
        result = build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client)
    assert result.used_gemini is False
    assert result.model_fallback_reason == reason
    # Transport failures and unparseable output are never retried. A parsed answer the
    # validator rejects gets exactly one corrective retry (follow-up 2026-12-09).
    validator_rejected = isinstance(behaviour, str) and behaviour.startswith("{")
    assert client.calls == (2 if validator_rejected else 1)


def test_valid_model_output_is_used_and_metered(tmp_path: Path) -> None:
    guard = _guard(tmp_path)
    with use_guard(guard):
        result = build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=_Client(_model_json()))
    assert result.used_gemini is True
    summary = guard.package_summary()
    assert summary["calls"] == 1
    assert (summary["input_tokens"], summary["output_tokens"]) == (1800, 400)
    assert summary["estimated_cost_usd"] > 0
    row = json.loads((tmp_path / "model_usage.jsonl").read_text().splitlines()[-1])
    assert row["purpose"] == "caption" and row["model"] and row["outcome"] == "ok"


def test_outage_opens_circuit_so_later_packages_do_not_call_again(tmp_path: Path) -> None:
    guard = _guard(tmp_path)
    client = _Client(ConnectionError("down"))
    reasons = []
    with use_guard(guard):
        for _ in range(4):  # four slots in one run
            guard.start_package()
            reasons.append(build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client).model_fallback_reason)
    assert client.calls == 1
    assert reasons == ["model_unavailable"] + ["model_circuit_open:model_unavailable"] * 3


def test_cost_cap_and_call_limit_skip_without_calling(tmp_path: Path) -> None:
    ledger = tmp_path / "model_usage.jsonl"
    from datetime import datetime, timezone

    ledger.write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "estimated_cost_usd": 9.99}) + "\n")
    client = _Client(_model_json())
    with use_guard(_guard(tmp_path, monthly_cost_cap_usd=5.0)):
        capped = build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client)
    assert (capped.used_gemini, capped.model_fallback_reason, client.calls) == (False, "model_cost_cap", 0)

    ledger.unlink()
    guard = _guard(tmp_path, max_calls_per_package=1)
    with use_guard(guard):
        guard.start_package()
        first = build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client)
        second = build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client)
    assert first.used_gemini is True
    assert second.model_fallback_reason == "model_call_limit"
    assert client.calls == 1


def test_no_api_key_never_builds_a_default_client(monkeypatch: pytest.MonkeyPatch) -> None:
    import google.genai

    monkeypatch.setattr(google.genai, "Client", lambda *a, **k: pytest.fail("default client built"))
    result = build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True)
    assert (result.used_gemini, result.model_fallback_reason) == (False, "model_unavailable")


def test_awaiting_model_package_is_never_ready_or_queued() -> None:
    manifest = {
        "preflight": {"passed": True},
        "editorial_quality": {"passed": True},
        "cover_design": {"cover_id": "c1"},
        "selection_audit": {"research": {"sufficient": True},
                            "model": {"requested": True, "used": False, "fallback_reason": "model_circuit_open:model_quota"}},
    }
    readiness = classify_package(manifest, model_policy="enabled")
    assert readiness["editorial_status"] == "awaiting_model"
    assert (readiness["review_required"], readiness["publish_status"]) == (True, "not_queued")


# ------------------------------------------------------------------ viewer copy
def test_template_caption_has_no_catalogue_tag_count_and_turkish_characters() -> None:
    works = [dict(w, research_notes={"catalogue_terms": ["ships", "waves"]}) for w in WORKS]
    result = build_curatorial_caption_bundle(TOPIC, works, allow_gemini=False)
    assert "catalogue records tag" not in result.caption_en.lower()
    assert "of these works with" not in result.caption_en
    assert "seçkide" in result.caption_tr.lower() or "Künyeleri" in result.caption_tr
    assert "dogrulanmis" not in result.caption_tr
    assert is_mechanical_catalogue_caption("Museum catalogue records tag 3 of these works with ships.")


# ------------------------------------------------------------------ known Phase 8 false accept
def test_two_donkeys_is_not_a_sea_painting() -> None:
    two_donkeys = {
        "canonical_id": "rijksmuseum_SK-A-3595",
        "title": "Two Donkeys",
        "artist_name": "Isaac Israels",
        "classification": "Painting",
        "description": "Scheveningen's donkeys were not just entertainment for seaside visitors. "
                       "Here the cool hues of the sea and beach predominate.",
    }
    seascape = dict(two_donkeys, canonical_id="x", title="Fishing Boats on a Rough Sea")
    assert assess_artwork_relevance(two_donkeys, TOPIC).tier == REJECTED
    assert assess_artwork_relevance(two_donkeys, TOPIC).rejection_reason.startswith("prose_only_competing_subject")
    assert assess_artwork_relevance(seascape, TOPIC).tier != REJECTED


# ------------------------------------------------------------------ image cache policy
def _jpeg(size: tuple[int, int] = (900, 1100)) -> bytes:
    import io

    buf = io.BytesIO()
    Image.effect_noise(size, 60).convert("RGB").save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class _Resp:
    def __init__(self, status: int, body: bytes = b"", headers: dict | None = None) -> None:
        self.status_code, self.content, self.headers = status, body, headers or {}

    def iter_content(self, chunk_size: int = 0):
        yield self.content

    def close(self) -> None:
        pass


def test_failed_url_is_remembered_and_not_requested_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(museum_pool.requests, "get", lambda url, **k: calls.append(url) or _Resp(403))
    dest = tmp_path / "a.jpg"
    first = museum_pool.download_verified_image_with_reason("https://m.example/a.jpg", dest)
    second = museum_pool.download_verified_image_with_reason("https://m.example/a.jpg", dest)
    assert first[3] == "HTTP 403"
    assert second[3] == "HTTP 403"
    assert len(calls) == 1


def test_gateway_timeouts_are_not_retried_and_open_the_host_circuit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(museum_pool.requests, "get", lambda url, **k: calls.append(url) or _Resp(522, headers={"Retry-After": "0"}))
    for i in range(3):
        ok, *_rest, reason = museum_pool.download_verified_image_with_reason(f"https://slow.example/{i}.jpg", tmp_path / f"{i}.jpg")
        assert not ok and reason == "HTTP 522"
    assert len(calls) == 3  # a 522 is not retried
    skipped = museum_pool.download_verified_image_with_reason("https://slow.example/9.jpg", tmp_path / "9.jpg")
    assert skipped[3] == "host_unavailable: circuit_open"
    assert len(calls) == 3
    other = museum_pool.download_verified_image_with_reason("https://fast.example/1.jpg", tmp_path / "f.jpg")
    assert other[3] == "HTTP 522"  # other museums are unaffected
    # A new process (next scheduled slot) still skips the host: the open state is persisted.
    image_cache_policy.HOST_GATE.reset()
    again = museum_pool.download_verified_image_with_reason("https://slow.example/10.jpg", tmp_path / "10.jpg")
    assert again[3] == "host_unavailable: circuit_open"


def test_partly_working_host_still_opens_the_circuit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = _jpeg()
    responses = {"0": _Resp(522), "1": _Resp(200, body), "2": _Resp(522), "3": _Resp(522)}
    monkeypatch.setattr(museum_pool.requests, "get", lambda url, **k: responses[url.rsplit("/", 1)[1][0]])
    reasons = [museum_pool.download_verified_image_with_reason(f"https://part.example/{i}.jpg", tmp_path / f"{i}.jpg")[3]
               for i in range(4)]
    assert reasons == ["HTTP 522", None, "HTTP 522", "HTTP 522"]
    assert image_cache_policy.HOST_GATE.is_open("https://part.example/x.jpg")


def test_short_429_is_retried_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = _jpeg()
    responses = [_Resp(429, headers={"Retry-After": "0"}), _Resp(200, body)]
    monkeypatch.setattr(museum_pool.requests, "get", lambda url, **k: responses.pop(0))
    ok, *_ = museum_pool.download_verified_image_with_reason("https://busy.example/b.jpg", tmp_path / "b.jpg")
    assert ok and not responses


def test_long_retry_after_is_honoured_not_bypassed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(museum_pool.requests, "get", lambda url, **k: calls.append(url) or _Resp(429, headers={"Retry-After": "120"}))
    t0 = time.monotonic()
    result = museum_pool.download_verified_image_with_reason("https://busy.example/a.jpg", tmp_path / "a.jpg")
    assert result[3] == "HTTP 429" and len(calls) == 1 and time.monotonic() - t0 < 5


def test_success_writes_image_and_corrupt_cache_is_quarantined_not_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = _jpeg()
    monkeypatch.setattr(museum_pool.requests, "get", lambda url, **k: _Resp(200, body))
    dest = tmp_path / "work.jpg"
    dest.write_bytes(b"\xff\xd8" + b"0" * 20_000)  # corrupt cached file
    ok, w, h, reason = museum_pool.download_verified_image_with_reason("https://m.example/w.jpg", dest)
    assert ok and (w, h) == (900, 1100) and reason is None
    quarantined = list((tmp_path / image_cache_policy.QUARANTINE_DIR).glob("work.*.jpg"))
    assert len(quarantined) == 1


def test_sidecar_records_source_licence_and_checksum(tmp_path: Path) -> None:
    img = tmp_path / "nga_1.jpg"
    img.write_bytes(_jpeg())
    image_cache_policy.write_sidecar(img, {"canonical_id": "nga_1", "image_url": "https://x/1.jpg", "museum": "NGA",
                                           "license": "CC0-1.0", "rights_status": "public_domain"}, width=900, height=1100)
    meta = image_cache_policy.read_sidecar(img)
    assert meta["canonical_id"] == "nga_1" and meta["license"] == "CC0-1.0" and len(meta["sha256"]) == 64


def test_prefetch_downloads_primaries_concurrently_and_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import curatorial_selector
    from src.production_metrics import collect_stages

    body = _jpeg()
    all_in_flight = threading.Barrier(4, timeout=10)

    def overlapping_get(url: str, **_: Any) -> _Resp:
        all_in_flight.wait()  # returns only when all four downloads run at once
        return _Resp(200, body)

    monkeypatch.setattr(museum_pool.requests, "get", overlapping_get)
    items = [{"canonical_id": f"m{i}_1", "image_url": f"https://museum{i}.example/1.jpg"} for i in range(4)]
    with collect_stages() as stages:
        curatorial_selector._prefetch_images(items, cache_dir=tmp_path, cache_dirs=())
    assert not all_in_flight.broken
    assert len(list(tmp_path.glob("*.jpg"))) == 4
    assert stages.counters["image_http_requests"] == 4


# ------------------------------------------------------------------ Phase 8 isolation regression
def test_tests_never_point_at_real_memory_brain_or_production_dirs() -> None:
    import os

    repo_data = (Path(__file__).resolve().parents[1] / "data").resolve()
    memory = Path(os.environ["ARTFOLIO_EDITORIAL_MEMORY"]).resolve()
    home = Path(os.environ["ARTFOLIO_COVER_LAB_HOME"]).resolve()
    assert repo_data not in memory.parents
    assert ".worktrees" not in home.parts and repo_data not in home.parents
    from src.cover_lab.paths import resolve_cover_lab_paths

    assert resolve_cover_lab_paths().runtime_home.resolve() == home
