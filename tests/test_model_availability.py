"""Model availability: an unavailable model is never the default or cheapest choice."""

from __future__ import annotations

import pytest

from src import model_usage
from src.model_usage import (
    MODEL_AVAILABILITY,
    MODEL_PRICES_PER_MTOK,
    ModelUnavailableError,
    cheapest_available_model,
    is_model_available,
    is_model_not_found_error,
    resolve_model,
)


def test_gemini_2_5_flash_lite_is_marked_unavailable_with_a_source_and_fallback():
    entry = MODEL_AVAILABILITY["gemini-2.5-flash-lite"]
    assert entry["status"] == "unavailable"
    assert entry["fallback"] == "gemini-3.5-flash-lite"
    assert entry["observed"] == "2026-12-09"
    assert "404" in entry["source"]
    assert not is_model_available("gemini-2.5-flash-lite")


def test_routed_model_is_not_offered_as_its_own_option():
    # gemini-2.5-flash was shut down 2026-12-01; its requests route to 3.5-flash-lite.
    assert MODEL_AVAILABILITY["gemini-2.5-flash"]["status"] == "routed"
    assert MODEL_AVAILABILITY["gemini-2.5-flash"]["fallback"] == "gemini-3.5-flash-lite"
    assert not is_model_available("gemini-2.5-flash")


def test_cheapest_available_model_skips_unavailable_and_routed_models():
    assert cheapest_available_model() == "gemini-3.5-flash-lite"
    # Even when the unavailable model is the only cheaper priced entry it is never chosen.
    assert MODEL_PRICES_PER_MTOK["gemini-2.5-flash-lite"][:2] < MODEL_PRICES_PER_MTOK["gemini-3.5-flash-lite"][:2]


def test_cheapest_available_model_only_considers_confirmed_prices(monkeypatch):
    prices = dict(MODEL_PRICES_PER_MTOK)
    prices["gemini-cheap-unconfirmed"] = (0.01, 0.01, False)
    monkeypatch.setattr(model_usage, "MODEL_PRICES_PER_MTOK", prices)
    assert cheapest_available_model() == "gemini-3.5-flash-lite"


def test_cheapest_available_model_respects_a_candidate_list():
    assert cheapest_available_model(["gemini-4-hydrogen", "gemini-3.8-flash"]) == "gemini-3.8-flash"
    with pytest.raises(ModelUnavailableError):
        cheapest_available_model(["gemini-2.5-flash-lite"])


def test_resolve_available_model_is_unchanged():
    choice = resolve_model("gemini-3.5-flash-lite")
    assert choice.model == "gemini-3.5-flash-lite"
    assert choice.requested == "gemini-3.5-flash-lite"
    assert choice.fallback_reason is None


def test_resolve_unavailable_model_falls_back_with_a_clear_reason():
    choice = resolve_model("gemini-2.5-flash-lite")
    assert choice.model == "gemini-3.5-flash-lite"
    assert choice.requested == "gemini-2.5-flash-lite"
    assert choice.fallback_reason == "model_unavailable:gemini-2.5-flash-lite->gemini-3.5-flash-lite"


def test_resolve_unavailable_model_without_fallback_raises_a_readable_error(monkeypatch):
    table = dict(MODEL_AVAILABILITY)
    table["gemini-gone"] = {"status": "unavailable", "observed": "2026-12-09", "source": "404 test", "fallback": None}
    monkeypatch.setattr(model_usage, "MODEL_AVAILABILITY", table)
    with pytest.raises(ModelUnavailableError) as exc:
        resolve_model("gemini-gone")
    message = str(exc.value)
    assert "gemini-gone" in message and "not available" in message and "no fallback" in message


def test_resolve_model_refuses_a_fallback_cycle(monkeypatch):
    table = dict(MODEL_AVAILABILITY)
    table["gemini-a"] = {"status": "unavailable", "observed": "x", "source": "404", "fallback": "gemini-b"}
    table["gemini-b"] = {"status": "unavailable", "observed": "x", "source": "404", "fallback": "gemini-a"}
    monkeypatch.setattr(model_usage, "MODEL_AVAILABILITY", table)
    with pytest.raises(ModelUnavailableError):
        resolve_model("gemini-a")


def test_unknown_unpriced_model_is_available_but_priced_conservatively():
    # Availability is only asserted from observations; price stays the conservative default.
    assert is_model_available("gemini-future")
    assert model_usage.estimate_cost_usd("gemini-future", 1_000_000, 0) == (1.5, False)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("404 NOT_FOUND. models/gemini-2.5-flash-lite is no longer available to new users", True),
        ("ClientError: 404 Not Found", True),
        ("429 RESOURCE_EXHAUSTED", False),
        ("Deadline exceeded", False),
    ],
)
def test_is_model_not_found_error(text, expected):
    assert is_model_not_found_error(RuntimeError(text)) is expected


def test_classify_model_error_is_unchanged_for_not_found():
    # The guard's existing reason (and circuit breaker) for a 404 stays "model_unavailable".
    assert model_usage.classify_model_error(RuntimeError("404 NOT_FOUND")) == "model_unavailable"
