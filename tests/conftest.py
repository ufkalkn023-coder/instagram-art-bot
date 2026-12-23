import os as _os
import platform as _platform
import subprocess as _subprocess
from pathlib import Path as _Path
from types import SimpleNamespace as _SimpleNamespace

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


# --- Local-environment tests ------------------------------------------------------------
# Some tests render real covers or read the local artwork library. Both exist only on the
# owner's machine: data/pool and the SQLite archive are git-ignored, and CI installs the
# playwright package without downloading Chromium. Those tests are skipped, with a stated
# reason, when either is missing, so CI (and the publish workflow that runs the suite)
# checks everything else instead of failing on the environment.
_ROOT = _Path(__file__).resolve().parents[1]
_LOCAL_POOL_FILES = (
    _ROOT / "data" / "pool" / "pool_index.json",
    _ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3",
)

# (test file relative to tests/, test function name)
_NEEDS_LOCAL_POOL = {
    ("cover_lab/test_artwork_bridge.py", "test_artwork_bridge_reads_sqlite_and_local_pool"),
    ("test_editorial_research_packet.py", "test_verified_artfolio_example_loads_local_pool_and_produces_both_formats"),
    ("test_editorial_research_packet.py", "test_cli_builds_packet_from_local_pool_selection"),
    ("test_editorial_research_packet.py", "test_cli_example_and_subprocess_end_to_end"),
    ("test_editorial_research_packet.py", "test_cli_reports_clear_errors_for_ambiguous_or_missing_input"),
}
_NEEDS_POOL_AND_CHROMIUM = {
    ("cover_lab/test_font_var_resolution.py", "test_probe_reports_undefined_font_vars"),
    ("cover_lab/test_font_var_resolution.py", "test_cover_with_undefined_font_var_fails_qa"),
    ("cover_lab/test_font_var_resolution.py", "test_design_library_font_renders_with_resolved_stack"),
    ("cover_lab/test_font_var_resolution.py", "test_typography_locked_cover_keeps_own_font"),
    ("cover_lab/test_headline_font_pool.py", "test_italic_connectors_use_headline_font_without_design_library"),
    ("cover_lab/test_headline_font_pool.py", "test_italic_connectors_use_design_library_headline_font"),
    ("cover_lab/test_headline_font_pool.py", "test_locked_composition_with_serif_type_takes_the_sans_headline_font"),
    ("cover_lab/test_headline_font_pool.py", "test_locked_composition_with_sans_type_keeps_its_own_voice"),
    ("cover_lab/test_headline_typesetting.py", "test_single_word_last_line_fails_technical_qa"),
    ("cover_lab/test_letter_legibility.py", "test_illegible_brand_fails_technical_qa"),
    ("cover_lab/test_renderer_and_qa.py", "test_real_render_across_five_distinct_families_passes_technical_qa"),
    ("cover_lab/test_renderer_and_qa.py", "test_two_render_engines_in_one_thread_both_render"),
    ("cover_lab/test_headline_visibility.py", "test_real_veronese_annunciation_regression"),
    ("cover_lab/test_studio_server.py", "test_cover_lab_server_end_to_end_generate_preview_feedback_and_security"),
}
_NEEDS_CHROMIUM = {
    ("cover_lab/test_headline_typesetting.py", "test_space_after_synthesized_italic_matches_a_normal_word_space"),
    ("cover_lab/test_headline_typesetting.py", "test_last_line_never_holds_a_single_word"),
    ("cover_lab/test_headline_typesetting.py", "test_last_line_rule_keeps_an_italic_last_word_with_its_neighbour"),
    ("cover_lab/test_headline_typesetting.py", "test_explicit_line_breaks_do_not_glue_words"),
    ("cover_lab/test_headline_typesetting.py", "test_punctuation_after_an_italic_word_stays_part_of_it"),
    ("cover_lab/test_headline_typesetting.py", "test_last_two_words_bind_across_an_inline_picture"),
    ("cover_lab/test_headline_typesetting.py", "test_designed_one_word_column_is_not_rebound"),
    ("cover_lab/test_headline_typesetting.py", "test_vertical_headline_lines_are_columns_in_reading_order"),
    ("cover_lab/test_headline_visibility.py", "test_cutout_over_type_block_is_flagged_then_repaired_in_family"),
    ("cover_lab/test_headline_visibility.py", "test_layered_cover_without_occlusion_passes_unchanged"),
    ("cover_lab/test_headline_visibility.py", "test_bridge_art_plane_tuck_is_allowed_and_swap_respects_pinning"),
    ("cover_lab/test_headline_visibility.py", "test_single_word_last_line_tries_the_next_family_composition"),
    ("cover_lab/test_letter_legibility.py", "test_brand_on_clear_ground_is_legible"),
    ("cover_lab/test_letter_legibility.py", "test_brand_dissolving_into_bright_patch_is_flagged"),
    ("cover_lab/test_letter_legibility.py", "test_brand_covered_by_layer_above_is_flagged"),
    ("test_studio_cover_lab.py", "test_real_cover_lab_render_produces_studio_cover"),
    ("test_studio_editorial_inner.py", "test_real_chromium_render_is_clean"),
    ("test_artist_timeline.py", "test_slide_renders_and_passes_slide_qa"),
}


def _local_pool_available() -> bool:
    return all(path.exists() for path in _LOCAL_POOL_FILES)


def _chromium_available() -> bool:
    """True when Playwright can find its Chromium binary, without launching it."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as pw:
            return _Path(pw.chromium.executable_path).exists()
    except Exception:  # noqa: BLE001 - any failure means no usable browser
        return False


def pytest_collection_modifyitems(config, items):
    tests_dir = _Path(__file__).resolve().parent
    keyed = []
    for item in items:
        try:
            rel = _Path(str(item.fspath)).resolve().relative_to(tests_dir).as_posix()
        except ValueError:
            continue
        keyed.append((item, (rel, getattr(item, "originalname", None) or item.name)))
    wanted = [(i, k) for i, k in keyed if k in _NEEDS_LOCAL_POOL | _NEEDS_POOL_AND_CHROMIUM | _NEEDS_CHROMIUM]
    if not wanted:
        return
    pool = _local_pool_available()
    chromium = _chromium_available() if any(
        k in _NEEDS_CHROMIUM | _NEEDS_POOL_AND_CHROMIUM for _, k in wanted) else True
    for item, key in wanted:
        missing = []
        if key in _NEEDS_LOCAL_POOL | _NEEDS_POOL_AND_CHROMIUM and not pool:
            missing.append("local artwork pool (data/pool, SQLite archive)")
        if key in _NEEDS_CHROMIUM | _NEEDS_POOL_AND_CHROMIUM and not chromium:
            missing.append("Playwright Chromium")
        if missing:
            item.add_marker(pytest.mark.skip(reason="needs " + " and ".join(missing)))


@pytest.fixture(autouse=True)
def _one_vision_request_at_a_time(monkeypatch, tmp_path_factory):
    """Under pytest-xdist, let one worker at a time run an Apple Vision tool.

    With a cold cache macOS compiles the OCR model for every waiting request in turn, about 20 s
    each (four took 108 s), close to ``RUN_TIMEOUT_S``; one after another only the first pays.
    """
    if "PYTEST_XDIST_WORKER" not in _os.environ or _platform.system() != "Darwin":
        return
    import fcntl

    from src import vision_tools

    lock = tmp_path_factory.getbasetemp().parent / "apple-vision.lock"  # one per suite run
    run = _subprocess.run

    def run_alone(*args, **kwargs):
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            return run(*args, **kwargs)

    monkeypatch.setattr(vision_tools, "subprocess",
                        _SimpleNamespace(run=run_alone, SubprocessError=_subprocess.SubprocessError))


@pytest.fixture(autouse=True)
def _isolated_heavy_job_lock(monkeypatch, tmp_path):
    """Never take the production Mac's heavy-job lock from a test."""
    monkeypatch.setenv("ARTFOLIO_HEAVY_JOB_LOCK", str(tmp_path / "heavy-job.lock"))
