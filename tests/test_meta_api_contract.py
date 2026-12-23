"""Contract with Meta's documented Instagram Graph API surface (checked 2026-12-13).

Sources: IG User Media reference (v27.0 page) and the Instagram Platform changelog.
Every field this repo sends when it creates a media container, and every insights
metric it requests, must be on these lists. When Meta renames or removes a field,
update the list from the docs first; a failing test here means the publisher would
otherwise send something Meta ignores or rejects.
"""
import re

import config
from src import instagram_insights, instagram_poster

# IG User Media (POST /{ig-user-id}/media) parameters this repo may use.
DOCUMENTED_CONTAINER_FIELDS = frozenset({
    "image_url", "video_url", "media_type", "caption", "children", "is_carousel_item",
    "alt_text", "share_to_feed", "cover_url", "thumb_offset", "collaborators",
    "location_id", "user_tags", "audio_name", "trial_params",
})
# Media insights metrics still listed for IG media.
DOCUMENTED_MEDIA_METRICS = frozenset({
    "views", "reach", "likes", "comments", "saved", "shares", "total_interactions",
    "ig_reels_video_view_total_time", "ig_reels_avg_watch_time", "reposts", "follows",
    "profile_visits", "profile_activity", "navigation", "replies", "reels_skip_rate",
})
# Media insights metrics listed for STORY (checked 2026-12-23, page updated 2026-12-17).
DOCUMENTED_STORY_METRICS = frozenset({
    "facebook_views", "follows", "link_clicks", "navigation", "profile_activity", "profile_visits",
    "reach", "replies", "reposts", "shares", "total_interactions", "total_viewers", "total_views",
    "viewers", "views",
})


class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _capture(monkeypatch):
    sent = []
    counter = iter(range(1000))

    def post(*args, **kwargs):
        sent.append(dict(kwargs.get("data") or {}))
        return _Response({"id": f"id-{next(counter)}"})

    monkeypatch.setattr(instagram_poster.requests, "post", post)
    monkeypatch.setattr(instagram_poster.requests, "get", lambda *a, **k: _Response({"status_code": "FINISHED"}))
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _s: None)
    return sent


def test_graph_api_version_is_pinned_to_a_live_version():
    # 2026-12-13: Meta answered v22.0 and v25.0 requests as v26.0, so anything older than
    # v26.0 is already expired and silently upgraded.
    match = re.fullmatch(r"v(\d+)\.0", config.DEFAULT_GRAPH_API_VERSION)
    assert match and int(match.group(1)) >= 26


def test_single_carousel_and_reel_containers_send_only_documented_fields(monkeypatch):
    sent = _capture(monkeypatch)
    instagram_poster.post_to_instagram_graph_api("https://x/a.jpg", "caption", "acct", "tok", alt_text="alt")
    instagram_poster.post_to_instagram_graph_api("https://x/a.mp4", "caption", "acct", "tok", media_type="REELS")
    instagram_poster.post_carousel_to_instagram_graph_api(
        [f"https://x/{i}.jpg" for i in range(4)], "caption", "acct", "tok", alt_texts=["a", "b", "c", "d"],
    )
    container_payloads = [payload for payload in sent if "creation_id" not in payload]
    assert container_payloads
    for payload in container_payloads:
        assert set(payload) <= DOCUMENTED_CONTAINER_FIELDS, set(payload) - DOCUMENTED_CONTAINER_FIELDS


def test_insights_request_only_documented_live_metrics():
    requested = set(instagram_insights.TARGET_METRICS) | set(instagram_insights.FEED_DISCOVERY_METRICS)
    assert requested <= DOCUMENTED_MEDIA_METRICS, requested - DOCUMENTED_MEDIA_METRICS
    assert not requested & instagram_insights.DEPRECATED_MEDIA_METRICS


def test_story_insights_request_only_metrics_documented_for_stories():
    assert set(instagram_insights.STORY_METRICS) <= DOCUMENTED_STORY_METRICS
