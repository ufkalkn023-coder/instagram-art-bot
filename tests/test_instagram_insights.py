import requests
import pytest

from src.instagram_insights import (
    InstagramInsightsAuthenticationError,
    InstagramInsightsClient,
    InstagramInsightsConfigurationError,
    InstagramInsightsNotEnoughViewersError,
    InstagramInsightsPermissionError,
    InstagramInsightsRequestError,
    OPTIONAL_METRICS,
    STORY_METRICS,
    TARGET_METRICS,
    parse_rate_limit_headers,
)


class FakeResponse:
    def __init__(self, status_code, payload=None, json_error=False, headers=None):
        self.status_code = status_code
        self.payload = payload
        self.json_error = json_error
        self.headers = headers or {}

    def json(self):
        if self.json_error:
            raise ValueError("invalid json")
        return self.payload


def test_full_response_uses_configured_endpoint_and_requested_metrics():
    calls = []

    class Session:
        def get(self, *args, **kwargs):
            calls.append((args, kwargs))
            return FakeResponse(
                200,
                {"data": [{"name": metric, "values": [{"value": index}]} for index, metric in enumerate(TARGET_METRICS)],},
            )

    response = InstagramInsightsClient("secret-token", Session()).fetch_media_insights("parent-media")

    assert response.metrics["views"] == 0
    assert response.returned_metrics == TARGET_METRICS
    assert response.missing_metrics == ()
    assert calls[0][0][0].endswith("/v27.0/parent-media/insights")
    assert calls[0][1]["params"] == {"metric": ",".join(TARGET_METRICS), "access_token": "secret-token"}


def test_partial_and_malformed_values_remain_missing():
    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(
                200,
                {
                    "data": [
                        {"name": "views", "values": [{"value": 123}]},
                        {"name": "saved", "values": [{"value": 0}]},
                        {"name": "shares", "values": [{"value": "not-a-number"}]},
                        {"name": "impressions", "values": [{"value": 999}]},
                    ]
                },
            )

    response = InstagramInsightsClient("token", Session()).fetch_media_insights("media")

    assert response.metrics == {"views": 123, "saved": 0}
    assert response.returned_metrics == ("views", "saved")
    assert "shares" in response.missing_metrics
    assert "impressions" not in response.metrics


def test_unsupported_optional_metric_is_isolated_without_losing_core_metrics():
    calls = []

    class Session:
        def get(self, *args, **kwargs):
            requested = tuple(kwargs["params"]["metric"].split(","))
            calls.append(requested)
            if "ig_reels_avg_watch_time" in requested:
                return FakeResponse(400, {"error": {"code": 100, "message": "unsupported"}})
            return FakeResponse(200, {"data": [{"name": name, "values": [{"value": 1}]} for name in requested]})

    response = InstagramInsightsClient("token", Session()).fetch_media_insights("media")
    assert response.metrics["views"] == 1
    assert "ig_reels_avg_watch_time" not in response.metrics
    assert "ig_reels_avg_watch_time" in response.missing_metrics
    assert response.api_calls == len(calls) > 1
    assert set(OPTIONAL_METRICS).intersection(response.requested_metrics)
    assert response.permanently_unavailable is False
    assert response.permanently_failed_metrics == ("ig_reels_avg_watch_time",)
    assert response.diagnostics


def test_multiple_unsupported_metrics_are_retained_while_other_metrics_succeed():
    unsupported = {"saved", "ig_reels_video_view_total_time"}

    class Session:
        def get(self, *args, **kwargs):
            requested = tuple(kwargs["params"]["metric"].split(","))
            if unsupported.intersection(requested):
                return FakeResponse(400, {"error": {"code": 100, "message": "unsupported"}})
            return FakeResponse(200, {
                "data": [{"name": name, "values": [{"value": 1}]} for name in requested]
            })

    response = InstagramInsightsClient("token", Session()).fetch_media_insights("media")

    assert response.metrics["reach"] == 1
    assert set(response.permanently_failed_metrics) == unsupported
    assert response.permanently_unavailable is False
    assert len(response.diagnostics) == 2


def test_all_code_100_metric_failures_are_explicit_permanent_and_sanitized(caplog):
    secret = "very-secret-token"

    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(400, {"error": {
                "type": "OAuthException",
                "code": 100,
                "message": f"unsupported access_token={secret}",
            }})

    response = InstagramInsightsClient(secret, Session()).fetch_media_insights("media")

    assert response.metrics == {}
    assert response.permanently_unavailable is True
    assert response.permanent_failure_category == "all_metrics_permanently_unavailable"
    assert response.permanently_failed_metrics == TARGET_METRICS
    assert len(response.diagnostics) == len(TARGET_METRICS)
    assert all("code=100" in diagnostic for diagnostic in response.diagnostics)
    assert secret not in str(response.diagnostics)
    assert secret not in caplog.text


def test_server_error_is_not_misreported_as_an_unsupported_metric():
    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(503, {"error": {"code": 2, "message": "temporary"}})

    with pytest.raises(InstagramInsightsRequestError, match="HTTP 503"):
        InstagramInsightsClient("token", Session()).fetch_media_insights("media")


def test_discovery_filters_reels_and_uses_get_only():
    calls = []

    class Session:
        def get(self, *args, **kwargs):
            calls.append((args, kwargs))
            return FakeResponse(200, {"data": [
                {"id": "reel", "media_type": "VIDEO", "media_product_type": "REELS", "caption": "safe", "timestamp": "2026-08-25T10:00:00+0000"},
                {"id": "photo", "media_type": "IMAGE", "media_product_type": "FEED", "timestamp": "2026-08-25T09:00:00+0000"},
            ]})

    response = InstagramInsightsClient("token", Session()).discover_recent_media("account")
    assert [item.id for item in response.media] == ["reel"]
    assert calls[0][0][0].endswith("/v27.0/account/media")
    assert not hasattr(Session(), "post")


def _reel_entry(identifier):
    return {"id": identifier, "media_type": "VIDEO", "media_product_type": "REELS",
            "timestamp": "2026-08-25T10:00:00+0000"}


def test_discovery_uses_cursor_on_trusted_endpoint_deduplicates_and_bounds_pages():
    calls = []
    pages = [
        {"data": [_reel_entry("first"), _reel_entry("shared")],
         "paging": {"cursors": {"after": "cursor-1"}, "next": "https://untrusted.example/next"}},
        {"data": [_reel_entry("shared"), _reel_entry("second")],
         "paging": {"cursors": {"after": "cursor-2"}, "next": "https://untrusted.example/more"}},
    ]

    class Session:
        def get(self, url, **kwargs):
            calls.append((url, dict(kwargs["params"])))
            return FakeResponse(200, pages[len(calls) - 1])

    result = InstagramInsightsClient("token", Session()).discover_recent_media("account")

    assert [item.id for item in result.media] == ["first", "shared", "second"]
    assert result.api_calls == len(calls) == 2
    assert calls[0][0] == calls[1][0] == "https://graph.facebook.com/v27.0/account/media"
    assert "after" not in calls[0][1]
    assert calls[1][1]["after"] == "cursor-1"
    assert calls[0][1]["fields"] == calls[1][1]["fields"]
    assert calls[0][1]["limit"] == calls[1][1]["limit"]


@pytest.mark.parametrize("paging", [
    None, [], {}, {"next": "https://graph.facebook.com/next"},
    {"cursors": {"after": "cursor"}},
    {"cursors": {"after": ""}, "next": "https://graph.facebook.com/next"},
    {"cursors": {"after": 1}, "next": "https://graph.facebook.com/next"},
    {"cursors": {"after": "cursor"}, "next": "http://graph.facebook.com/next"},
])
def test_discovery_stops_when_pagination_is_missing_or_malformed(paging):
    class Session:
        def get(self, url, **kwargs):
            assert "after" not in kwargs["params"], "Malformed paging triggered another request"
            return FakeResponse(200, {"data": [_reel_entry("only")], "paging": paging})

    result = InstagramInsightsClient("token", Session()).discover_recent_media("account")
    assert [item.id for item in result.media] == ["only"]
    assert result.api_calls == 1


@pytest.mark.parametrize("field", ["values", "total_value"])
@pytest.mark.parametrize("value", [True, False, -1, -0.5, float("nan"), float("inf"), float("-inf"), "7"])
def test_invalid_metric_numbers_remain_missing_in_both_response_shapes(field, value):
    metric = {"name": "saved", field: [{"value": value}] if field == "values" else {"value": value}}

    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(200, {"data": [
                {"name": "reach", "values": [{"value": 100}]}, metric]})

    result = InstagramInsightsClient("token", Session()).fetch_media_insights("media")
    assert result.metrics == {"reach": 100}
    assert "saved" in result.missing_metrics and "saved" not in result.returned_metrics


@pytest.mark.parametrize("values", [None, []])
@pytest.mark.parametrize("value", [0, 7, 2.5])
def test_total_only_metric_preserves_valid_numbers_including_zero(values, value):
    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(200, {"data": [
                {"name": "saved", "values": values, "total_value": {"value": value}}]})

    result = InstagramInsightsClient("token", Session()).fetch_media_insights("media")
    assert result.metrics == {"saved": value}
    assert result.returned_metrics == ("saved",)
    assert "saved" not in result.missing_metrics


def test_discovery_rejects_account_id_stored_as_access_token_without_an_api_call():
    class Session:
        def get(self, *args, **kwargs):
            raise AssertionError("Meta must not be called with a known-invalid credential")

    with pytest.raises(InstagramInsightsConfigurationError, match="contains INSTAGRAM_ACCOUNT_ID"):
        InstagramInsightsClient("17841470283853922", Session()).discover_recent_media("17841470283853922")


def test_rate_limit_headers_keep_only_anonymous_numeric_usage():
    usage = parse_rate_limit_headers({
        "x-app-usage": '{"call_count":3,"total_cputime":2,"total_time":4}',
        "x-business-use-case-usage": '{"178-secret":[{"type":"instagram","call_count":5,"estimated_time_to_regain_access":0}]}',
        "authorization": "secret-token",
    })
    assert usage == {
        "app.call_count": 3, "app.total_cputime": 2, "app.total_time": 4,
        "business.call_count": 5, "business.estimated_time_to_regain_access": 0,
    }
    assert "178-secret" not in str(usage)
    assert "secret-token" not in str(usage)


@pytest.mark.parametrize("payload", [{"data": []}, {"data": [{}]}])
def test_empty_or_unusable_data_is_normal_availability_pending(payload):
    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(200, payload)

    response = InstagramInsightsClient("token", Session()).fetch_media_insights("media")
    assert response.metrics == {}
    assert response.missing_metrics == TARGET_METRICS


@pytest.mark.parametrize("response", [FakeResponse(200, json_error=True), FakeResponse(200, {})])
def test_invalid_json_or_shape_is_a_safe_failure(response):
    class Session:
        def get(self, *args, **kwargs):
            return response

    with pytest.raises(InstagramInsightsRequestError):
        InstagramInsightsClient("token", Session()).fetch_media_insights("media")


def test_network_and_permission_errors_do_not_expose_token(caplog):
    secret = "very-secret-token"

    class NetworkSession:
        def get(self, *args, **kwargs):
            raise requests.Timeout(f"request for {secret}")

    with pytest.raises(InstagramInsightsRequestError) as network_error:
        InstagramInsightsClient(secret, NetworkSession()).fetch_media_insights("media-123456")
    assert secret not in str(network_error.value)
    assert secret not in caplog.text


def test_meta_400_diagnostic_is_sanitized_and_identifies_request(caplog):
    secret = "very-secret-token"

    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(400, {"error": {
                "type": "OAuthException",
                "code": 100,
                "error_subcode": 33,
                "message": f"Unsupported get request. access_token={secret}",
            }})

    with pytest.raises(InstagramInsightsRequestError) as caught:
        InstagramInsightsClient(secret, Session()).discover_recent_media("178900000000001")

    diagnostic = str(caught.value)
    assert "type=OAuthException" in diagnostic
    assert "code=100" in diagnostic
    assert "error_subcode=33" in diagnostic
    assert "message=Unsupported get request. access_token=[REDACTED]" in diagnostic
    assert "endpoint=https://graph.facebook.com/v27.0/178900000000001/media" in diagnostic
    assert "api_version=v27.0" in diagnostic
    assert secret not in diagnostic
    assert secret not in caplog.text

    class AuthenticationSession:
        def get(self, *args, **kwargs):
            return FakeResponse(400, {"error": {"code": 190, "message": secret}})

    with pytest.raises(InstagramInsightsAuthenticationError) as authentication_error:
        InstagramInsightsClient(secret, AuthenticationSession()).fetch_media_insights("media-123456")
    assert "replace or refresh" in str(authentication_error.value)
    assert secret not in str(authentication_error.value)
    assert secret not in caplog.text

    class PermissionSession:
        def get(self, *args, **kwargs):
            return FakeResponse(400, {"error": {"code": 200, "message": secret}})

    with pytest.raises(InstagramInsightsPermissionError) as permission_error:
        InstagramInsightsClient(secret, PermissionSession()).fetch_media_insights("media-123456")
    assert "instagram_manage_insights" in str(permission_error.value)
    assert secret not in str(permission_error.value)


def test_feed_discovery_metrics_are_fetched_separately_and_merged():
    from src.instagram_insights import FEED_DISCOVERY_METRICS

    calls = []

    class Session:
        def get(self, *args, **kwargs):
            requested = tuple(kwargs["params"]["metric"].split(","))
            calls.append(requested)
            return FakeResponse(200, {"data": [{"name": m, "values": [{"value": 3}]} for m in requested]})

    response = InstagramInsightsClient("token", Session()).fetch_media_insights("media")

    assert calls == [TARGET_METRICS, FEED_DISCOVERY_METRICS]
    assert response.metrics["follows"] == 3 and response.metrics["profile_visits"] == 3
    assert response.returned_metrics == TARGET_METRICS + FEED_DISCOVERY_METRICS
    assert response.missing_metrics == ()
    assert response.api_calls == 2


@pytest.mark.parametrize("status,error", [(400, {"code": 100, "message": "not for reels"}),
                                          (400, {"code": 1, "message": "An unknown error has occurred"}),
                                          (500, {"code": 2, "message": "server"})])
def test_rejected_feed_discovery_never_costs_the_snapshot(status, error):
    from src.instagram_insights import FEED_DISCOVERY_METRICS

    class Session:
        def get(self, *args, **kwargs):
            requested = tuple(kwargs["params"]["metric"].split(","))
            if set(requested) <= set(FEED_DISCOVERY_METRICS):
                return FakeResponse(status, {"error": error})
            return FakeResponse(200, {"data": [{"name": m, "values": [{"value": 1}]} for m in requested]})

    response = InstagramInsightsClient("token", Session()).fetch_media_insights("reel")

    assert set(response.metrics) == set(TARGET_METRICS)
    assert response.permanent_failure_category is None
    assert response.missing_metrics == ()


def test_feed_discovery_is_skipped_while_insights_are_pending():
    calls = []

    class Session:
        def get(self, *args, **kwargs):
            calls.append(kwargs["params"]["metric"])
            return FakeResponse(200, {"data": []})

    response = InstagramInsightsClient("token", Session()).fetch_media_insights("fresh")

    assert response.metrics == {}
    assert len(calls) == 1


# Meta's answer for a Story metric below five (Media Insights reference, checked 2026-12-23).
TOO_FEW = {"error": {"type": "OAuthException", "code": 10,
                     "message": "(#10) Not enough viewers for the media to show insights"}}


class StorySession:
    """Answers insights requests; metrics in ``small`` are below Meta's limit."""

    def __init__(self, small=(), status=400, error=None):
        self.small, self.status, self.error, self.asked = set(small), status, error, []

    def get(self, url, params, timeout):
        names = params["metric"].split(",")
        self.asked.append(names)
        if self.error:
            return FakeResponse(self.status, self.error)
        if self.small & set(names):
            return FakeResponse(self.status, TOO_FEW)
        return FakeResponse(200, {"data": [{"name": name, "values": [{"value": 7}]} for name in names]})


def test_live_stories_are_read_from_the_stories_edge():
    calls = []

    class Session:
        def get(self, url, params, timeout):
            calls.append((url, params))
            return FakeResponse(200, {"data": [
                {"id": "story-1", "media_type": "IMAGE", "media_product_type": "STORY",
                 "permalink": "https://www.instagram.com/stories/artfolio.db/1", "timestamp": "2026-12-23T14:01:00+0000"},
                {"id": "broken"}]})

    found = InstagramInsightsClient("secret-token", Session()).discover_live_stories("17841400000000000")
    assert [(item.id, item.timestamp) for item in found.media] == [("story-1", "2026-12-23T14:01:00Z")]
    assert calls[0][0].endswith("/17841400000000000/stories")


def test_story_metrics_come_in_one_request():
    session = StorySession()
    assert InstagramInsightsClient("t", session).fetch_story_insights("story") == {name: 7 for name in STORY_METRICS}
    assert len(session.asked) == 1


@pytest.mark.parametrize("status", [400, 403])
def test_a_story_with_too_few_viewers_is_told_apart_from_a_permission_error_and_never_logged(status, caplog):
    # Both are code 10. The logs are public, and this message says how small the audience was.
    caplog.set_level("DEBUG")
    with pytest.raises(InstagramInsightsNotEnoughViewersError):
        InstagramInsightsClient("t", StorySession(STORY_METRICS, status)).fetch_story_insights("story")
    assert caplog.text == ""

    denied = {"error": {"type": "OAuthException", "code": 10, "message": "(#10) Application does not have permission"}}
    with pytest.raises(InstagramInsightsPermissionError):
        InstagramInsightsClient("t", StorySession(status=status, error=denied)).fetch_story_insights("story")


def test_one_small_story_number_does_not_hide_views_and_reach():
    client = InstagramInsightsClient("t", StorySession(["replies"]))
    assert client.fetch_story_insights("story") == {"views": 7, "reach": 7}
    client = InstagramInsightsClient("t", StorySession(["replies", "reach"]))
    assert client.fetch_story_insights("story") == {"views": 7}


def _breakdown(keys, rows):
    return {"data": [{"name": "reach", "period": "day", "total_value": {"value": 9, "breakdowns": [
        {"dimension_keys": keys, "results": [{"dimension_values": list(names), "value": value}
                                             for names, value in rows]}]}}]}


def test_account_reach_is_split_by_the_asked_breakdowns_in_their_order():
    calls = []

    class Session:
        def get(self, url, params, timeout):
            calls.append((url, params))
            return FakeResponse(200, _breakdown(["follow_type", "media_product_type"],
                                                [(("NON_FOLLOWER", "REEL"), 6), (("FOLLOWER", "REEL"), True)]))

    split = InstagramInsightsClient("t", Session()).fetch_reach_by(
        ("media_product_type", "follow_type"), 1000, 2000, "17841400000000000")
    assert split == {("REEL", "NON_FOLLOWER"): 6}
    url, params = calls[0]
    assert url.endswith("/17841400000000000/insights")
    assert {key: params[key] for key in ("metric", "period", "metric_type", "breakdown", "since", "until")} == {
        "metric": "reach", "period": "day", "metric_type": "total_value",
        "breakdown": "media_product_type,follow_type", "since": 1000, "until": 2000}


@pytest.mark.parametrize("payload", [{"data": []}, {"data": [{"name": "reach", "total_value": {"value": 0}}]},
                                     {"data": [{"name": "reach", "total_value": {"breakdowns": [{}]}}]}])
def test_a_missing_reach_split_is_empty_not_zero(payload):
    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(200, payload)

    assert InstagramInsightsClient("t", Session()).fetch_reach_by(("follow_type",), 1, 2, "17841400000000000") == {}


def test_a_refused_reach_split_raises():
    class Session:
        def get(self, *args, **kwargs):
            return FakeResponse(400, {"error": {"code": 100, "message": "(#100) breakdown not supported"}})

    with pytest.raises(InstagramInsightsRequestError):
        InstagramInsightsClient("t", Session()).fetch_reach_by(("follow_type",), 1, 2, "17841400000000000")
