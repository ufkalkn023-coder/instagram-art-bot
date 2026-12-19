"""Day-based stock for the carousel-only daily Feed (owner decision 2026-12-11)."""
from datetime import timedelta

from src.r2_feed_queue import R2PreparedFeedQueue
from tests.test_feed_queue import NOW


def _package(index, *, fmt="carousel", approval="approved", ttl_days=14, age_days=0, state="READY"):
    created = NOW - timedelta(days=age_days)
    return {
        "id": f"pkg-{index}",
        "state": state,
        "reason": None,
        "owner": None,
        "created_at": created.isoformat(),
        "expires_at": (created + timedelta(days=ttl_days)).isoformat(),
        "content": {
            "publication_format": fmt,
            "artworks": [{"id": f"aic_{index}"}],
            "publication_metadata": {"approval_status": approval},
        },
    }


def _status(packages, **kwargs):
    return R2PreparedFeedQueue._stock_status({"packages": packages}, '"etag"', NOW, **kwargs)


def test_consecutive_carousels_are_valid_stock():
    result = _status([_package(i) for i in range(4)], min_stock_days=7)
    assert result["reason"] != "RETAINED_FORMAT_ORDER_INVALID"
    assert result["ready_count"] == 4
    assert result["stock_days"] == 4
    assert result["next_format"] == "carousel"
    # The legacy single/carousel batch still expects alternation after a carousel.
    assert _status([_package(i) for i in range(4)])["next_format"] == "single"


def test_consecutive_singles_still_break_order():
    result = _status([_package(1, fmt="single"), _package(2, fmt="single")])
    assert result["refill_needed"] is False and result["reason"] == "RETAINED_FORMAT_ORDER_INVALID"
    assert result["queue_etag"] == '"etag"' and "stock_days" not in result


def test_day_threshold_triggers_refill_below_seven_days():
    low = _status([_package(i) for i in range(6)], min_stock_days=7)
    assert low["refill_needed"] is True
    assert low["reason"] == "LOW_STOCK_DAYS"
    assert low["stock_days"] == 6
    enough = _status([_package(i) for i in range(7)], min_stock_days=7)
    assert enough["refill_needed"] is False
    assert enough["reason"] == "READY_PRESENT"


def test_legacy_rule_is_unchanged_without_day_threshold():
    assert _status([_package(i) for i in range(3)])["refill_needed"] is False
    assert _status([_package(i) for i in range(2)])["refill_needed"] is True


def test_drafts_do_not_count_as_stock_days():
    packages = [_package(1), _package(2, approval="draft"), _package(3)]
    assert _status(packages)["stock_days"] == 2


def test_package_expiring_before_its_publication_day_does_not_count():
    # Third in line would publish on day 2 but expires after 1 day of remaining life.
    packages = [_package(1), _package(2), _package(3, ttl_days=14, age_days=13), _package(4)]
    assert _status(packages)["stock_days"] == 3


def test_empty_queue_needs_refill_with_day_threshold():
    result = _status([], min_stock_days=7)
    assert result["refill_needed"] is True
    assert result["stock_days"] == 0
    assert result["next_format"] is None


def test_four_posts_a_day_divides_stock_days():
    packages = [_package(i) for i in range(30)]
    result = _status(packages, min_stock_days=7, posts_per_day=4)
    assert result["stock_days"] == 7 and result["posts_per_day"] == 4
    assert result["refill_needed"] is False
    assert _status(packages[:27], min_stock_days=7, posts_per_day=4)["refill_needed"] is True


def test_expiry_is_checked_against_the_day_at_four_posts():
    # Ninth in line publishes on day 2 at four a day; it expires after one more day.
    packages = [_package(i) for i in range(8)] + [_package(8, ttl_days=14, age_days=13)]
    assert _status(packages, posts_per_day=4)["stock_days"] == 2


def test_production_default_is_the_feed_rate():
    from src.feed_cadence import FEED_POSTS_PER_DAY
    from src.r2_feed_queue import R2PreparedFeedQueue as Queue
    import inspect
    assert inspect.signature(Queue.stock_status).parameters["posts_per_day"].default == FEED_POSTS_PER_DAY == 4
