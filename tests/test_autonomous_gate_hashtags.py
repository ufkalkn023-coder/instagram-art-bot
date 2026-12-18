"""Instagram allows five hashtags a post since December 2025 (owner decision 2026-12-18)."""
from src.autonomous_gate import HASHTAG_RE, INSTAGRAM_MAX_HASHTAGS, failure_category


def test_hashtags_are_counted_and_the_limit_is_five():
    caption = "Prose.\n\n#monet #giverny #impressionism #waterlilies #arthistory #extra"
    assert len(HASHTAG_RE.findall(caption)) == 6 and INSTAGRAM_MAX_HASHTAGS == 5
    assert HASHTAG_RE.findall("A&#39;s entity") == []
    assert failure_category("hashtag_limit:6") == "text"


def test_poster_drops_hashtags_after_the_fifth_and_nothing_else():
    from src.instagram_poster import limit_hashtags

    caption = "Degas copied himself.\n\nCredits.\n\n#degas #pastel #impressionism #horseracing #ballet #arthistory"
    assert limit_hashtags(caption) == caption.rsplit(" #arthistory", 1)[0]
    assert limit_hashtags("Five #a #b #c #d #e") == "Five #a #b #c #d #e"
    assert limit_hashtags(None) is None
