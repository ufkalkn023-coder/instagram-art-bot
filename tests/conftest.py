import pytest

from src.aic_image_policy import (
    AICImageRequestPolicy,
    reset_aic_image_request_policy_for_tests,
)


# Credentials that may exist in a developer shell but must never leak into tests.
# Tests that need one set it explicitly with monkeypatch.setenv.
_AMBIENT_CREDENTIAL_VARIABLES = (
    "GOOGLE_GEMINI_API_KEY",
    "INSTAGRAM_ACCOUNT_ID",
    "INSTAGRAM_ACCESS_TOKEN",
    "CLOUDFLARE_R2_ACCOUNT_ID",
    "CLOUDFLARE_R2_ACCESS_KEY_ID",
    "CLOUDFLARE_R2_SECRET_ACCESS_KEY",
    "CLOUDFLARE_R2_BUCKET_NAME",
    "CLOUDFLARE_R2_PUBLIC_URL",
    "CLOUDFLARE_STATE_R2_ACCESS_KEY_ID",
    "CLOUDFLARE_STATE_R2_SECRET_ACCESS_KEY",
    "CLOUDFLARE_STATE_R2_BUCKET_NAME",
    "SMITHSONIAN_API_KEY",
    "EUROPEANA_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolated_credentials(monkeypatch):
    """Make test results independent of credentials in the developer's shell."""
    for name in _AMBIENT_CREDENTIAL_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_aic_image_policy():
    """Keep process-local AIC health state isolated and test runs instantaneous."""
    reset_aic_image_request_policy_for_tests(AICImageRequestPolicy(interval_seconds=0))
    yield
    reset_aic_image_request_policy_for_tests(AICImageRequestPolicy(interval_seconds=0))


@pytest.fixture(autouse=True)
def _isolated_cover_lab_home(monkeypatch, tmp_path_factory):
    """Never let tests read or write the real Cover Lab Second Brain or Design Library."""
    monkeypatch.setenv("ARTFOLIO_COVER_LAB_HOME", str(tmp_path_factory.mktemp("cover_lab_home")))
    # Studio approvals write editorial memory; keep the real data/editorial_memory.json untouched.
    monkeypatch.setenv(
        "ARTFOLIO_EDITORIAL_MEMORY", str(tmp_path_factory.mktemp("editorial_memory") / "editorial_memory.json")
    )


@pytest.fixture(autouse=True)
def _isolated_model_usage_ledger(monkeypatch, tmp_path_factory):
    """Every model call is ledgered; never let tests write the real data/production ledger."""
    monkeypatch.setenv(
        "ARTFOLIO_MODEL_USAGE_LEDGER", str(tmp_path_factory.mktemp("model_usage") / "model_usage.jsonl")
    )
    monkeypatch.delenv("ARTFOLIO_MODEL_MONTHLY_CAP_USD", raising=False)
    # The selection judge is off in tests unless a test turns it on explicitly.
    for name in ("ARTFOLIO_SELECTION_JUDGE", "ARTFOLIO_SELECTION_JUDGE_CACHE", "ARTFOLIO_SELECTION_JUDGE_MODEL",
                 "ARTFOLIO_SELECTION_JUDGE_PROMPT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _legacy_inner_slides_by_default(monkeypatch):
    """Inner slides stay on the legacy Pillow path in tests (no Chromium per package).

    Production defaults to the editorial slide library (config.EDITORIAL_SLIDES_MODE);
    tests that cover it set ARTFOLIO_EDITORIAL_SLIDES or pass editorial_slides explicitly.
    """
    monkeypatch.setenv("ARTFOLIO_EDITORIAL_SLIDES", "off")


@pytest.fixture(autouse=True)
def _isolated_image_host_gate(monkeypatch):
    """Per-host image politeness and circuit state is process-global; reset it per test."""
    from src import image_cache_policy

    monkeypatch.setattr(image_cache_policy, "PER_HOST_MIN_INTERVAL_S", 0.0)
    image_cache_policy.HOST_GATE.reset()
    yield
    image_cache_policy.HOST_GATE.reset()
