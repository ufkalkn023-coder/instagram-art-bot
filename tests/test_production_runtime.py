import logging
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

import main
from src import gemini_ai, history_tracker, image_processor, instagram_poster
from src.production_config import (
    OPTIONAL_INTEGRATION_VARIABLES,
    ProductionConfigurationError,
    REQUIRED_PRODUCTION_VARIABLES,
    validate_production_configuration,
)
from src.production_authorization import ProductionAuthorizationError
from src.rights_policy import RIGHTS_POLICY_ENV, RightsPolicyMode
from tests.test_feed_schedule_runtime import PUBLISHED, SCHEDULED


def _set_required_environment(monkeypatch):
    for name in REQUIRED_PRODUCTION_VARIABLES:
        monkeypatch.setenv(name, "configured")
    monkeypatch.setenv("CLOUDFLARE_STATE_R2_BUCKET_NAME", "state-bucket")
    monkeypatch.setenv("CLOUDFLARE_STATE_R2_ACCESS_KEY_ID", "state-key")
    monkeypatch.setenv(
        RIGHTS_POLICY_ENV,
        RightsPolicyMode.STRICT_PUBLIC_DOMAIN.value,
    )


def _clear_environment(monkeypatch):
    for name in REQUIRED_PRODUCTION_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for names in OPTIONAL_INTEGRATION_VARIABLES.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(RIGHTS_POLICY_ENV, raising=False)


def _production_environment() -> dict[str, str]:
    return {
        **{name: "configured" for name in REQUIRED_PRODUCTION_VARIABLES},
        "CLOUDFLARE_STATE_R2_BUCKET_NAME": "state-bucket",
        "CLOUDFLARE_STATE_R2_ACCESS_KEY_ID": "state-key",
        RIGHTS_POLICY_ENV: RightsPolicyMode.STRICT_PUBLIC_DOMAIN.value,
    }


def _mock_reconciliation(monkeypatch, calls=None):
    monkeypatch.setattr(main, "load_workflow_authorization", lambda: object())
    monkeypatch.setattr(
        main,
        "validate_carousel_production_preflight",
        lambda: {"gemini": "disabled"},
    )
    monkeypatch.setattr(
        main.publication_reconciliation,
        "reconcile_publications",
        lambda **kwargs: (
            calls.append("reconcile") if calls is not None else None
        )
        or SimpleNamespace(
            inspected=0,
            confirmed_published=0,
            confirmed_not_published=0,
            still_ambiguous=0,
            errors=0,
        ),
    )


def test_strict_public_domain_policy_passes_production_validation():
    assert validate_production_configuration(_production_environment()) == {
        "gemini": "disabled"
    }


def test_missing_rights_policy_fails_production_validation():
    environment = _production_environment()
    del environment[RIGHTS_POLICY_ENV]

    with pytest.raises(ProductionConfigurationError, match=RIGHTS_POLICY_ENV):
        validate_production_configuration(environment)


def test_permissive_rights_policy_fails_production_validation():
    environment = _production_environment()
    environment[RIGHTS_POLICY_ENV] = RightsPolicyMode.PERMISSIVE.value

    with pytest.raises(
        ProductionConfigurationError,
        match="strict_public_domain for production publishing",
    ):
        validate_production_configuration(environment)


def test_missing_required_configuration_fails_before_production_path(
    monkeypatch, caplog
):
    _clear_environment(monkeypatch)
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "must-not-appear")
    calls = []
    monkeypatch.setattr(
        main.history_tracker,
        "recover_stale_reservations",
        lambda: calls.append("recover"),
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: calls.append("carousel") or PUBLISHED,
    )
    caplog.set_level(logging.INFO, logger=main.__name__)

    assert main.main(SCHEDULED) == 1
    assert calls == []
    assert "Missing required production configuration" in caplog.text
    assert "must-not-appear" not in caplog.text


def test_optional_integrations_do_not_fail_production_startup(monkeypatch):
    _set_required_environment(monkeypatch)
    for names in OPTIONAL_INTEGRATION_VARIABLES.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)
    calls = []
    _mock_reconciliation(monkeypatch, calls)
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: calls.append("carousel") or PUBLISHED,
    )

    assert main.main(SCHEDULED) == 0
    assert calls == ["reconcile", "carousel"]


def test_invalid_authorization_stops_before_reconciliation_or_claim(monkeypatch):
    _set_required_environment(monkeypatch)
    monkeypatch.setattr(main, "validate_carousel_production_preflight", lambda: {})
    monkeypatch.setattr(
        main, "load_workflow_authorization",
        lambda: (_ for _ in ()).throw(
            ProductionAuthorizationError("PRODUCTION_RERUN_PUBLICATION_BLOCKED")
        ),
    )
    monkeypatch.setattr(
        main.publication_reconciliation, "reconcile_publications",
        lambda **_: pytest.fail("unauthorized run mutated reconciliation state"),
    )
    monkeypatch.setattr(
        main, "run_scheduled_carousel_publish",
        lambda **_: pytest.fail("unauthorized run claimed a package"),
    )
    assert main.main(SCHEDULED) == 1


def test_config_only_gate_exits_before_history_or_claim(monkeypatch):
    _set_required_environment(monkeypatch)
    monkeypatch.setattr(
        main.history_tracker,
        "recover_stale_reservations",
        lambda: pytest.fail("config gate read production history"),
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: pytest.fail("config gate claimed a package"),
    )

    assert main.main(["--validate-production-config"]) == 0


def test_publish_failure_returns_failure_status(monkeypatch, caplog):
    _set_required_environment(monkeypatch)
    _mock_reconciliation(monkeypatch)
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: (_ for _ in ()).throw(
            instagram_poster.InstagramAPIError("publish rejected")
        ),
    )
    caplog.set_level(logging.INFO, logger=main.__name__)

    assert main.main(SCHEDULED) == 1
    assert "production_failure error=InstagramAPIError" in caplog.text


@pytest.mark.parametrize("argv", [[], ["--dry-run"], ["--mode", "single"], ["--prepared-queue", "queue"]])
def test_no_command_publishes_without_the_scheduled_action(monkeypatch, argv):
    """A bare call used to fetch and publish fresh works; now every action is named."""
    monkeypatch.setattr(main, "validate_carousel_production_preflight", lambda: pytest.fail("production started"))
    monkeypatch.setattr(main, "run_scheduled_carousel_publish", lambda **_: pytest.fail("published"))
    with pytest.raises(SystemExit) as error:
        main.main(argv)
    assert error.value.code == 2


def test_cleanup_removes_only_new_production_artifacts(monkeypatch, tmp_path):
    monkeypatch.setattr(main.config, "DATA_DIR", str(tmp_path))
    existing = tmp_path / "output_post.jpg"
    existing.write_bytes(b"preserve")
    existing_single = tmp_path / "single_existing.jpg"
    existing_single.write_bytes(b"preserve")
    snapshot = main._snapshot_generated_artifacts()
    generated = tmp_path / "raw_artwork.jpg"
    generated.write_bytes(b"remove")
    generated_single = tmp_path / "single_new.jpg"
    generated_single.write_bytes(b"remove")
    qc_directory = tmp_path / "qc_carousels" / "review"
    qc_directory.mkdir(parents=True)
    qc_artifact = qc_directory / "carousel_01.jpg"
    qc_artifact.write_bytes(b"preserve")

    main._cleanup_new_generated_artifacts(snapshot)

    assert existing.read_bytes() == b"preserve"
    assert not generated.exists()
    assert not generated_single.exists()
    assert existing_single.read_bytes() == b"preserve"
    assert qc_artifact.read_bytes() == b"preserve"


def test_outbound_sdk_clients_have_explicit_bounded_timeouts(monkeypatch):
    assert history_tracker.R2_CLIENT_CONFIG.connect_timeout == 10
    assert history_tracker.R2_CLIENT_CONFIG.read_timeout == 30
    assert history_tracker.R2_CLIENT_CONFIG.retries["total_max_attempts"] == 1
    assert image_processor.R2_CLIENT_CONFIG.connect_timeout == 10
    assert image_processor.R2_CLIENT_CONFIG.read_timeout == 30
    assert image_processor.R2_CLIENT_CONFIG.retries["total_max_attempts"] == 1

    captured = {}
    sentinel = object()

    def client_factory(**kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(gemini_ai.genai, "Client", client_factory)

    assert gemini_ai._create_client("secret") is sentinel
    options = captured["http_options"]
    assert options.timeout == gemini_ai.GEMINI_HTTP_TIMEOUT_MILLISECONDS
    assert options.retry_options.attempts == 1


def test_r2_upload_retries_only_transient_failures():
    permanent = ClientError(
        {
            "Error": {"Code": "AccessDenied"},
            "ResponseMetadata": {"HTTPStatusCode": 403},
        },
        "PutObject",
    )
    transient = ClientError(
        {
            "Error": {"Code": "ServiceUnavailable"},
            "ResponseMetadata": {"HTTPStatusCode": 503},
        },
        "PutObject",
    )

    assert not image_processor._is_transient_r2_upload_error(permanent)
    assert image_processor._is_transient_r2_upload_error(transient)
