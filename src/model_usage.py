"""Bounded, traceable model calls for autonomous production.

Every Gemini call in the copy path (cover headline, caption) asks the active
``ModelCallGuard`` first and reports back afterwards. The guard enforces:

* a per-package call limit (no unbounded retries of the same request),
* a circuit breaker: after a quota/unavailable error the model is skipped for the
  rest of the run instead of being called again for every package,
* a monthly estimated-cost cap read from an append-only usage ledger,
* optionally (Phase 10) a hard per-run budget: a call count cap and a USD cap that a
  call may only use when its worst case (bounded input tokens plus ``max_output_tokens``
  at the published rate) still fits. Calls without a bound are refused under that cap.

Each call (allowed, skipped or failed) is recorded with model, purpose, token counts
from the response's ``usage_metadata`` and an estimated cost. No call runs unguarded:
outside an active guard (``use_guard``) each call gets a one-call guard on the shared
default ledger (``default_ledger_path``) and the default monthly cap, so manual Studio,
Cover Lab and CLI calls count against the same monthly budget as autonomous runs.

Prices are estimates for cost reporting only; they never authorise a call.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# USD per 1M tokens (input, output incl. thinking, confirmed). Standard paid tier, non-batch,
# from https://ai.google.dev/gemini-api/docs/pricing (served from aistudio.google.com/docs/pricing),
# read 2026-12-07. gemini-2.5-flash was shut down on 2026-12-01 and its requests route to
# gemini-3.5-flash-lite (deprecations page, same date), so it is billed at that rate.
# gemini-3.8-flash is introductory until 2026-12-31 ($0.75 / $3.75); the 2027 rate is used.
MODEL_PRICES_PER_MTOK: dict[str, tuple[float, float, bool]] = {
    "gemini-2.5-flash": (0.30, 2.50, True),  # routed to gemini-3.5-flash-lite
    "gemini-3.5-flash-lite": (0.30, 2.50, True),
    # Kept only so historical ledger rows stay priced; the model is unavailable (see below)
    # and the rate was not re-checked after the 404. Never a selectable option.
    "gemini-2.5-flash-lite": (0.10, 0.40, True),
    "gemini-3.8-flash": (1.50, 7.50, True),
    "gemini-4-hydrogen": (1.50, 7.50, True),
}
UNKNOWN_MODEL_PRICE = (1.50, 7.50, False)  # conservative assumption, reported as unconfirmed

# Observed availability. A price in the table above says nothing about whether the model
# can still be called; only an observation listed here marks a model as not selectable.
# Models absent from this table are treated as available (no observation against them).
MODEL_AVAILABILITY: dict[str, dict[str, Any]] = {
    "gemini-2.5-flash-lite": {
        "status": "unavailable",
        "observed": "2026-12-09",
        "source": "generateContent returned 404 NOT_FOUND ('no longer available to new users'), "
        "output/curation/judge_2026-12/REPORT.md section 1",
        "fallback": "gemini-3.5-flash-lite",
    },
    "gemini-2.5-flash": {
        "status": "routed",
        "observed": "2026-12-07",
        "source": "shut down 2026-12-01; requests route to gemini-3.5-flash-lite (deprecations page)",
        "fallback": "gemini-3.5-flash-lite",
    },
}


class ModelUnavailableError(RuntimeError):
    """The requested model cannot be called and no usable fallback is defined."""


@dataclass(frozen=True)
class ModelChoice:
    requested: str
    model: str
    fallback_reason: str | None = None


def is_model_available(model: str) -> bool:
    return MODEL_AVAILABILITY.get(model, {}).get("status", "available") == "available"


def resolve_model(model: str) -> ModelChoice:
    """The model to call for ``model``: itself, or its defined fallback when unavailable.

    Raises ``ModelUnavailableError`` with a readable message when the model is known to be
    unavailable and no available fallback is defined (fallback chains are followed, cycles refused).
    """
    current, seen = model, [model]
    while not is_model_available(current):
        entry = MODEL_AVAILABILITY.get(current, {})
        nxt = entry.get("fallback")
        if not nxt:
            raise ModelUnavailableError(
                f"Model {current!r} is not available ({entry.get('status')}, observed {entry.get('observed')}: "
                f"{entry.get('source')}); no fallback model is defined."
            )
        if nxt in seen:
            raise ModelUnavailableError(f"Model fallback cycle for {model!r}: {' -> '.join([*seen, nxt])}")
        seen.append(nxt)
        current = nxt
    reason = None if current == model else f"model_unavailable:{model}->{current}"
    return ModelChoice(requested=model, model=current, fallback_reason=reason)


def cheapest_available_model(candidates: list[str] | tuple[str, ...] | None = None) -> str:
    """Cheapest model with a confirmed price that is not marked unavailable or routed."""
    names = list(candidates) if candidates is not None else list(MODEL_PRICES_PER_MTOK)
    priced = [
        (MODEL_PRICES_PER_MTOK[m][0] + MODEL_PRICES_PER_MTOK[m][1], m)
        for m in names
        if m in MODEL_PRICES_PER_MTOK and MODEL_PRICES_PER_MTOK[m][2] and is_model_available(m)
    ]
    if not priced:
        raise ModelUnavailableError(f"No available model with a confirmed price among {names}.")
    return min(priced)[1]


def is_model_not_found_error(error: BaseException) -> bool:
    """True for a 404 / NOT_FOUND model response (model retired or not offered to this key)."""
    text = f"{type(error).__name__} {error}".lower()
    return "404" in text or "not_found" in text or "not found" in text

# Conservative input bound. Measured 2026-12-07 with countTokens on gemini-4-hydrogen and
# gemini-3.5-flash-lite: ~3 characters per token for English/JSON text and a fixed 1154
# tokens per attached image (512 px previews and 1024 px alike).
CHARS_PER_TOKEN_LOWER_BOUND = 2.5
IMAGE_TOKEN_BOUND = 1300

CIRCUIT_REASONS = frozenset({"model_quota", "model_unavailable", "model_timeout"})

# Owner decision (Artfolio 1.0 closure, 2026-12-07): default monthly model budget is 5 USD.
DEFAULT_MONTHLY_COST_CAP_USD = 5.0
DEFAULT_MAX_CALLS_PER_PACKAGE = 2
# Follow-up 2026-12-09: a caption the validator rejected gets one corrective retry with the
# violated rules named. It has its own allowance so a draft's 2 calls (headline + caption)
# do not silently block it; run, monthly and circuit limits still apply.
RETRY_PURPOSES = frozenset({"caption_retry"})
DEFAULT_MAX_RETRIES_PER_PACKAGE = 1
_REPO_ROOT = Path(__file__).resolve().parents[1]


def default_ledger_path() -> Path:
    """Shared usage ledger; the same file AutonomousProducer uses by default."""
    override = os.environ.get("ARTFOLIO_MODEL_USAGE_LEDGER")
    return Path(override) if override else _REPO_ROOT / "data" / "production" / "model_usage.jsonl"


def default_monthly_cap_usd() -> float:
    raw = os.environ.get("ARTFOLIO_MODEL_MONTHLY_CAP_USD")
    try:
        value = float(raw) if raw else DEFAULT_MONTHLY_COST_CAP_USD
    except ValueError:
        value = DEFAULT_MONTHLY_COST_CAP_USD
    # The cap can be lowered, never disabled or raised above the default without a code change.
    return value if 0.0 <= value <= DEFAULT_MONTHLY_COST_CAP_USD else DEFAULT_MONTHLY_COST_CAP_USD


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> tuple[float, bool]:
    in_rate, out_rate, confirmed = MODEL_PRICES_PER_MTOK.get(model, UNKNOWN_MODEL_PRICE)
    return round((input_tokens * in_rate + output_tokens * out_rate) / 1e6, 6), confirmed


def input_token_bound(text: str, *, images: int = 0) -> int:
    """Upper bound on prompt tokens for ``text`` plus ``images`` attached pictures."""
    return int(len(text) / CHARS_PER_TOKEN_LOWER_BOUND) + 64 + images * IMAGE_TOKEN_BOUND


def usage_tokens(response: Any) -> tuple[int, int]:
    """(input, output) tokens from a google-genai response; (0, 0) when absent."""
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return 0, 0
    prompt = int(getattr(meta, "prompt_token_count", 0) or 0)
    output = int(getattr(meta, "candidates_token_count", 0) or 0) + int(
        getattr(meta, "thoughts_token_count", 0) or 0
    )
    return prompt, output


@dataclass
class ModelBudget:
    max_calls_per_package: int = DEFAULT_MAX_CALLS_PER_PACKAGE
    monthly_cost_cap_usd: float = DEFAULT_MONTHLY_COST_CAP_USD
    ledger_path: Path | None = None
    run_cost_cap_usd: float | None = None
    max_calls_per_run: int | None = None
    max_retries_per_package: int = DEFAULT_MAX_RETRIES_PER_PACKAGE


@dataclass
class ModelCallGuard:
    budget: ModelBudget
    calls: list[dict[str, Any]] = field(default_factory=list)
    circuit_open_reason: str | None = None
    _package_calls: int = 0
    _package_retries: int = 0

    # ---------------------------------------------------------------- lifecycle
    def start_package(self) -> None:
        self._package_calls = 0
        self._package_retries = 0

    def month_spend_usd(self) -> float:
        path = self.budget.ledger_path
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        total = 0.0
        if path is not None and path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if str(row.get("at", "")).startswith(month):
                    total += float(row.get("estimated_cost_usd") or 0.0)
        return round(total + sum(c.get("estimated_cost_usd", 0.0) for c in self.calls if not c.get("persisted")), 6)

    def run_calls(self) -> int:
        return sum(1 for c in self.calls if c.get("outcome") != "skipped")

    def run_spend_usd(self) -> float:
        """Spend of this run: reported cost, or the worst case when a call failed without usage."""
        total = 0.0
        for c in self.calls:
            if c.get("outcome") == "skipped":
                continue
            cost = float(c.get("estimated_cost_usd") or 0.0)
            if c.get("outcome") == "error" and not (c.get("input_tokens") or c.get("output_tokens")):
                cost = max(cost, float(c.get("worst_case_usd") or 0.0))
            total += cost
        return round(total, 6)

    # ---------------------------------------------------------------- decisions
    def check(self, purpose: str, model: str, *, worst_case_usd: float | None = None) -> str | None:
        """None when the call may proceed, otherwise the stable skip reason."""
        budget = self.budget
        if self.circuit_open_reason:
            reason = f"model_circuit_open:{self.circuit_open_reason}"
        elif self._package_calls >= budget.max_calls_per_package and not (
            purpose in RETRY_PURPOSES and self._package_retries < budget.max_retries_per_package
        ):
            reason = "model_call_limit"
        elif budget.max_calls_per_run is not None and self.run_calls() >= budget.max_calls_per_run:
            reason = "model_run_call_cap"
        elif budget.run_cost_cap_usd is not None and worst_case_usd is None:
            reason = "model_run_budget_unbounded"
        elif budget.run_cost_cap_usd is not None and self.run_spend_usd() + worst_case_usd > budget.run_cost_cap_usd:
            reason = "model_run_budget"
        elif self.month_spend_usd() >= budget.monthly_cost_cap_usd:
            reason = "model_cost_cap"
        else:
            if purpose in RETRY_PURPOSES and self._package_calls >= budget.max_calls_per_package:
                self._package_retries += 1
            else:
                self._package_calls += 1
            return None
        self._log({"purpose": purpose, "model": model, "outcome": "skipped", "reason": reason})
        return reason

    def record(
        self,
        *,
        purpose: str,
        model: str,
        outcome: str,
        response: Any = None,
        latency_s: float | None = None,
        reason: str | None = None,
        worst_case_usd: float | None = None,
    ) -> dict[str, Any]:
        input_tokens, output_tokens = usage_tokens(response)
        cost, confirmed = estimate_cost_usd(model, input_tokens, output_tokens)
        row = {
            "purpose": purpose,
            "model": model,
            "outcome": outcome,
            "reason": reason,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "estimated_cost_usd": cost,
            "price_confirmed": confirmed,
            "latency_s": round(latency_s, 3) if latency_s is not None else None,
        }
        if worst_case_usd is not None:
            row["worst_case_usd"] = round(worst_case_usd, 6)
        if reason in CIRCUIT_REASONS:
            self.circuit_open_reason = reason
        self._log(row)
        return row

    def _log(self, row: dict[str, Any]) -> None:
        row = {"at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), **row}
        path = self.budget.ledger_path
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            row["persisted"] = True
        self.calls.append(row)

    def package_summary(self, since: int = 0) -> dict[str, Any]:
        rows = [{k: v for k, v in r.items() if k != "persisted"} for r in self.calls[since:]]
        called = [r for r in rows if r["outcome"] != "skipped"]
        return {
            "calls": len(called),
            "skipped": len(rows) - len(called),
            "input_tokens": sum(r.get("input_tokens", 0) for r in called),
            "output_tokens": sum(r.get("output_tokens", 0) for r in called),
            "estimated_cost_usd": round(sum(r.get("estimated_cost_usd", 0.0) for r in called), 6),
            "circuit_open_reason": self.circuit_open_reason,
            "events": rows,
        }


_ACTIVE: ContextVar[ModelCallGuard | None] = ContextVar("artfolio_model_guard", default=None)


def active_guard() -> ModelCallGuard | None:
    return _ACTIVE.get()


def default_budget(*, max_calls_per_package: int = DEFAULT_MAX_CALLS_PER_PACKAGE) -> ModelBudget:
    return ModelBudget(
        max_calls_per_package=max_calls_per_package,
        monthly_cost_cap_usd=default_monthly_cap_usd(),
        ledger_path=default_ledger_path(),
    )


def default_guard(*, max_calls_per_package: int = DEFAULT_MAX_CALLS_PER_PACKAGE) -> ModelCallGuard:
    """A guard on the shared ledger and default monthly cap (Studio actions, CLI tools)."""
    return ModelCallGuard(default_budget(max_calls_per_package=max_calls_per_package))


@contextmanager
def use_guard(guard: ModelCallGuard) -> Iterator[ModelCallGuard]:
    token = _ACTIVE.set(guard)
    try:
        yield guard
    finally:
        _ACTIVE.reset(token)


@contextmanager
def guarded_call(
    purpose: str,
    model: str,
    *,
    input_tokens: int | None = None,
    max_output_tokens: int | None = None,
) -> Iterator[dict[str, Any]]:
    """Wrap one model request. Yields a dict: set ``skip`` reason or record the response.

    Usage::

        with guarded_call("caption", model) as call:
            if call["skip"]:
                return fallback(call["skip"])
            call["response"] = client.models.generate_content(...)
            call["outcome"] = "ok"            # or "rejected" + call["reason"]

    ``input_tokens`` (an upper bound, see ``input_token_bound``) and ``max_output_tokens``
    give the call's worst-case cost, which a per-run USD cap needs before it lets the call
    through. Exceptions propagate after being recorded with their classified reason.
    """
    # Never unguarded: without an active guard this one call gets its own one-call guard
    # on the shared ledger, so the monthly cap and the usage record still apply.
    guard = _ACTIVE.get() or default_guard(max_calls_per_package=1)
    call: dict[str, Any] = {"skip": None, "response": None, "outcome": "ok", "reason": None}
    worst_case: float | None = None
    if input_tokens is not None and max_output_tokens is not None:
        worst_case, _ = estimate_cost_usd(model, input_tokens, max_output_tokens)
    call["skip"] = guard.check(purpose, model, worst_case_usd=worst_case)
    if call["skip"]:
        yield call
        return
    started = time.perf_counter()
    try:
        yield call
    except Exception as error:
        guard.record(
            purpose=purpose,
            model=model,
            outcome="error",
            response=call["response"],
            latency_s=time.perf_counter() - started,
            reason=classify_model_error(error),
            worst_case_usd=worst_case,
        )
        raise
    guard.record(
        purpose=purpose,
        model=model,
        outcome=call["outcome"],
        response=call["response"],
        latency_s=time.perf_counter() - started,
        reason=call["reason"],
        worst_case_usd=worst_case,
    )


def classify_model_error(error: BaseException) -> str:
    """Map a model client failure to a stable reason without exposing its message."""
    text = f"{type(error).__name__} {error}".lower()
    if any(token in text for token in ("429", "resource_exhausted", "quota", "rate limit", "ratelimit")):
        return "model_quota"
    if any(token in text for token in ("timeout", "timed out", "deadline")):
        return "model_timeout"
    if isinstance(error, (ValueError, json.JSONDecodeError)) or "validation" in text:
        return "model_output_invalid"
    return "model_unavailable"
