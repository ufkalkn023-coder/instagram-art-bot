import json
from types import SimpleNamespace

import pytest

from src import gemini_ai


def _artwork(index: int) -> dict:
    return {
        "id": f"work_{index}",
        "title": f"Title {index}",
        "artist": f"Artist {index}",
        "date": str(1800 + index),
        "museum": f"Museum {index}",
    }


@pytest.mark.parametrize("featured_count", [5, 6, 8])
def test_gemini_receives_exact_final_featured_list(monkeypatch, featured_count):
    prompts = []

    class Models:
        def generate_content(self, **kwargs):
            prompts.append(kwargs["contents"][0])
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "editorial_intro": "A grounded editorial introduction.",
                        "editorial_subtitle": "A grounded subtitle.",
                        "hashtags": "#Art",
                        "recommended_font_size": 46,
                        "theme_title": "Adaptive Theme",
                    }
                )
            )

    monkeypatch.setattr(gemini_ai.config, "GEMINI_ENABLED", True)
    monkeypatch.setenv("GOOGLE_GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(
        gemini_ai, "_create_client", lambda _api_key: SimpleNamespace(models=Models())
    )
    artworks = [_artwork(index) for index in range(1, featured_count + 1)]

    editorial_facts = {
        "featured_count": featured_count,
        "distinct_museum_count": featured_count,
        "date_span_label": "1801–1808",
    }
    result = gemini_ai.analyze_carousel(
        "Adaptive Theme", artworks, editorial_facts=editorial_facts
    )

    assert result is not None
    prompt = prompts[0]
    assert prompt.count("\nArtwork ") == featured_count
    assert f"Artwork {featured_count}:" in prompt
    assert f"Artwork {featured_count + 1}:" not in prompt
    assert '"featured_count": ' + str(featured_count) in prompt
    assert "READ ONLY" in prompt
    assert "does not prove that every work" in prompt
