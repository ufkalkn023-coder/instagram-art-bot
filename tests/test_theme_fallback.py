from src.carousel_themes import ThemeEvidenceMode, get_default_theme_registry
from src.theme_fallback import ThemeAttemptPlanner


def test_production_plan_excludes_hybrid_and_image_themes_and_keeps_top_five_metadata():
    registry = get_default_theme_registry()
    winter = registry.by_id("winter_light")
    image_only = registry.by_id("study_in_blue").model_copy(
        update={"evidence_mode": ThemeEvidenceMode.IMAGE}
    )
    metadata = [
        registry.by_id(theme_id)
        for theme_id in (
            "women_reading",
            "landscape_across_centuries",
            "what_watercolor_can_do",
            "portrait_gaze",
            "flowers_in_painting",
            "gardens",
        )
    ]
    ranked = [winter, metadata[0], image_only, *metadata[1:]]

    plan = ThemeAttemptPlanner(ranked, attempt_limit=5).preview()

    assert plan == tuple(metadata[:5])
    assert all(theme.evidence_mode is ThemeEvidenceMode.METADATA for theme in plan)


def test_failures_walk_ranked_metadata_themes_in_deterministic_order():
    registry = get_default_theme_registry()
    ranked = [
        registry.by_id("women_reading"),
        registry.by_id("winter_light"),
        registry.by_id("landscape_across_centuries"),
        registry.by_id("what_watercolor_can_do"),
        registry.by_id("portrait_gaze"),
        registry.by_id("flowers_in_painting"),
        registry.by_id("gardens"),
    ]
    expected = tuple(theme for theme in ranked if theme.evidence_mode is ThemeEvidenceMode.METADATA)[:5]
    planner = ThemeAttemptPlanner(ranked, attempt_limit=5)
    attempted = []
    while theme := planner.next_theme():
        attempted.append(theme)
        planner.record_failure(theme, "unavailable")

    assert tuple(attempted) == expected
    assert ThemeAttemptPlanner(ranked, attempt_limit=5).preview() == expected
