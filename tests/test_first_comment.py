"""Source comment on a published carousel: off by default, never fatal, never retried (2026-12-15)."""
import pytest
import requests

from src import instagram_poster
from src.first_comment import COMMENT_LIMIT, build_first_comment, first_comment_enabled, post_first_comment

ON = {"ARTFOLIO_FIRST_COMMENT": "true"}


def _art(title, museum="National Gallery of Art", url="https://www.nga.gov/collection/art-object-page.1228.html"):
    return {"title": title, "museum": museum, "artwork_url": url}


ARTWORKS = [
    _art("The Betrayal of Christ", "Minneapolis Institute of Art", "https://collections.artsmia.org/art/1/"),
    _art("Giovanni Vincenzo Imperiale"),
    _art("Maddalena Cattaneo", url=""),
    _art("Filippo Cattaneo — study #2 @home"),
]


@pytest.mark.parametrize("value,expected", [(None, False), ("false", False), ("1", False), ("true", True)])
def test_flag_is_off_by_default(value, expected):
    assert first_comment_enabled({} if value is None else {"ARTFOLIO_FIRST_COMMENT": value}) is expected


def test_comment_lists_record_pages_in_slide_order_with_viewer_text():
    text = build_first_comment(ARTWORKS)
    lines = text.splitlines()
    assert lines[0] == "Sources, in slide order:"
    assert lines[1] == "Cover: The Betrayal of Christ, Minneapolis Institute of Art: collections.artsmia.org/art/1"
    assert lines[2] == "1. Giovanni Vincenzo Imperiale, National Gallery of Art: nga.gov/collection/art-object-page.1228.html"
    # a work without a record page is left out; numbering follows the caption's credit lines
    assert lines[3].startswith("3. Filippo Cattaneo, study 2 home, National Gallery of Art:")
    assert "—" not in text and "@" not in text and "#" not in text
    assert lines[-1].startswith("Images: public domain")


def test_composite_cover_numbers_every_work():
    text = build_first_comment(ARTWORKS[:2], composite_cover=True)
    assert text.splitlines()[1].startswith("1. The Betrayal of Christ")
    assert text.splitlines()[2].startswith("2. Giovanni Vincenzo Imperiale")


def test_comment_stays_under_the_limit_and_none_without_pages():
    many = [_art(f"Work {i} " + "x" * 200) for i in range(20)]
    assert len(build_first_comment(many)) <= COMMENT_LIMIT
    assert build_first_comment([_art("A", url="")]) is None


def test_off_posts_nothing():
    calls = []
    record = post_first_comment("1789", ARTWORKS, access_token="t", environ={},
                                post=lambda *a: calls.append(a) or "c1")
    assert record == {"status": "off"} and calls == []


def test_on_posts_once_and_records_the_comment():
    calls = []
    record = post_first_comment("1789", ARTWORKS, access_token="t", environ=ON,
                                post=lambda *a: calls.append(a) or "c1")
    assert record == {"status": "posted", "comment_id": "c1", "lines": 3}
    assert len(calls) == 1 and calls[0][0] == "1789"


def test_failure_is_recorded_never_raised():
    def boom(*_):
        raise instagram_poster.InstagramAPIError("Instagram comment failed: (#10) permission")
    record = post_first_comment("1789", ARTWORKS, access_token="t", environ=ON, post=boom)
    assert record["status"] == "failed" and "permission" in record["error"]


def test_post_comment_sends_one_request_and_never_retries_a_timeout(monkeypatch):
    calls = []

    def timeout(**kwargs):
        calls.append(kwargs)
        raise requests.Timeout("slow")

    monkeypatch.setattr(instagram_poster.requests, "post", timeout)
    with pytest.raises(instagram_poster.InstagramTransientError):
        instagram_poster.post_comment("1789", "hello", "t")
    assert len(calls) == 1
    assert calls[0]["url"].endswith("/1789/comments") and calls[0]["data"] == {"message": "hello"}
