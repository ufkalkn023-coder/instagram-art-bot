import pytest
import requests

from src import instagram_poster


class FakeResponse:
    def __init__(self, status_code, payload=None, json_error=False):
        self.status_code = status_code
        self.payload = payload
        self.json_error = json_error

    def json(self):
        if self.json_error:
            raise ValueError("invalid json")
        return self.payload


def response_sequence(*responses):
    iterator = iter(responses)

    def request(*args, **kwargs):
        value = next(iterator)
        if isinstance(value, Exception):
            raise value
        return value

    return request


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _seconds: None)


def test_single_publish_requires_finished_and_uses_trimmed_bearer_auth(monkeypatch):
    post = response_sequence(FakeResponse(200, {"id": "container-1"}), FakeResponse(200, {"id": "media-1"}))
    get = response_sequence(FakeResponse(200, {"status_code": "FINISHED"}))
    post_calls = []

    def capture_post(*args, **kwargs):
        post_calls.append((args, kwargs))
        return post(*args, **kwargs)

    monkeypatch.setattr(instagram_poster.requests, "post", capture_post)
    monkeypatch.setattr(instagram_poster.requests, "get", get)

    media_id = instagram_poster.post_to_instagram_graph_api(
        "https://images.example/art.jpg", "caption", " account ", " secret-token ", alt_text="alt"
    )

    assert media_id == "media-1"
    assert post_calls[0][1]["headers"] == {"Authorization": "Bearer secret-token"}


def test_credential_validation_rejects_empty_control_characters_and_never_exposes_token(caplog):
    secret = "very-secret-token"

    assert instagram_poster.validate_instagram_credentials(" account ", " token ") == ("account", "token")

    with pytest.raises(instagram_poster.InstagramCredentialFormatError) as empty:
        instagram_poster.validate_instagram_credentials(" ", " ")
    assert secret not in str(empty.value)

    for account_id, token in [("account", f"{secret}\ninvalid"), ("account\rinvalid", secret)]:
        with pytest.raises(instagram_poster.InstagramCredentialFormatError) as raised:
            instagram_poster.validate_instagram_credentials(account_id, token)
        assert secret not in str(raised.value)

    assert secret not in caplog.text


def test_explicit_media_identity_read_uses_only_the_operator_supplied_media_node(
    monkeypatch,
):
    calls = []

    def get(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeResponse(200, {"id": "media-1"})

    monkeypatch.setattr(instagram_poster.requests, "get", get)
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        lambda *args, **kwargs: pytest.fail("identity validation must not publish media"),
    )

    assert instagram_poster.get_instagram_media_id("media-1", " token ") == "media-1"
    assert len(calls) == 1
    assert calls[0][1]["url"].endswith("/media-1")
    assert calls[0][1]["params"] == {"fields": "id"}
    assert calls[0][1]["headers"] == {"Authorization": "Bearer token"}


def test_account_preflight_checks_read_only_identity_without_publishing(monkeypatch):
    calls = []

    def get(*args, **kwargs):
        calls.append(kwargs)
        return FakeResponse(200, {"id": "account-1"})

    monkeypatch.setattr(instagram_poster.requests, "get", get)
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        lambda *args, **kwargs: pytest.fail("account preflight posted to Graph"),
    )

    instagram_poster.validate_instagram_account_access("account-1", "token")

    assert len(calls) == 1
    assert calls[0]["url"].endswith("/account-1")
    assert calls[0]["params"] == {"fields": "id"}
    assert calls[0]["headers"] == {"Authorization": "Bearer token"}


def test_account_preflight_rejects_wrong_account_identity(monkeypatch):
    monkeypatch.setattr(
        instagram_poster.requests,
        "get",
        response_sequence(FakeResponse(200, {"id": "different-account"})),
    )

    with pytest.raises(instagram_poster.InstagramAPIError, match="account identity"):
        instagram_poster.validate_instagram_account_access("account-1", "token")


def test_account_preflight_does_not_expose_provider_message(monkeypatch):
    monkeypatch.setattr(
        instagram_poster.requests,
        "get",
        response_sequence(
            FakeResponse(
                403,
                {"error": {"code": 10, "message": "secret-must-not-appear"}},
            )
        ),
    )

    with pytest.raises(instagram_poster.InstagramAPIError) as caught:
        instagram_poster.validate_instagram_account_access("account-1", "token")
    assert "secret-must-not-appear" not in str(caught.value)
    assert "HTTP 403" in str(caught.value)
    assert "code 10" in str(caught.value)


@pytest.mark.parametrize("status", ["ERROR", "EXPIRED", "UNEXPECTED"])
def test_non_finished_status_stops_before_publish(monkeypatch, status):
    post_calls = []
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        lambda *args, **kwargs: post_calls.append((args, kwargs)) or FakeResponse(200, {"id": "container-1"}),
    )
    monkeypatch.setattr(instagram_poster.requests, "get", response_sequence(FakeResponse(200, {"status_code": status})))

    with pytest.raises(instagram_poster.InstagramMediaProcessingError):
        instagram_poster.post_to_instagram_graph_api("https://images.example/art.jpg", "caption", "account", "token")

    assert len(post_calls) == 1


def test_in_progress_then_finished_succeeds(monkeypatch):
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        response_sequence(FakeResponse(200, {"id": "container-1"}), FakeResponse(200, {"id": "media-1"})),
    )
    monkeypatch.setattr(
        instagram_poster.requests,
        "get",
        response_sequence(FakeResponse(200, {"status_code": "IN_PROGRESS"}), FakeResponse(200, {"status_code": "FINISHED"})),
    )

    assert instagram_poster.post_to_instagram_graph_api("https://images.example/art.jpg", "caption", "account", "token") == "media-1"


def test_in_progress_timeout_does_not_publish(monkeypatch):
    post_calls = []
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        lambda *args, **kwargs: post_calls.append((args, kwargs)) or FakeResponse(200, {"id": "container-1"}),
    )
    monkeypatch.setattr(instagram_poster.requests, "get", response_sequence(FakeResponse(200, {"status_code": "IN_PROGRESS"})))
    monkeypatch.setattr(instagram_poster.time, "monotonic", response_sequence(0, instagram_poster.MEDIA_STATUS_TIMEOUT_SECONDS))

    with pytest.raises(instagram_poster.InstagramMediaProcessingError, match="timed out"):
        instagram_poster.post_to_instagram_graph_api("https://images.example/art.jpg", "caption", "account", "token")

    assert len(post_calls) == 1


@pytest.mark.parametrize("payload", [{}, {"status_code": None}])
def test_missing_or_malformed_status_is_a_safe_failure(monkeypatch, payload):
    monkeypatch.setattr(instagram_poster.requests, "get", response_sequence(FakeResponse(200, payload)))

    with pytest.raises(instagram_poster.InstagramMediaProcessingError):
        instagram_poster._wait_until_finished("container-1", "token")


def test_malformed_json_is_rejected(monkeypatch):
    monkeypatch.setattr(instagram_poster.requests, "get", response_sequence(FakeResponse(200, json_error=True)))

    with pytest.raises(instagram_poster.InstagramAPIError, match="malformed JSON"):
        instagram_poster._wait_until_finished("container-1", "token")


@pytest.mark.parametrize("status_code", [429, 500])
def test_container_creation_retries_transient_http_errors(monkeypatch, status_code):
    calls = []
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        lambda *args, **kwargs: calls.append((args, kwargs)) or (
            FakeResponse(status_code, {"error": {"message": "temporary"}})
            if len(calls) == 1
            else FakeResponse(200, {"id": "container-1"})
        ),
    )

    assert instagram_poster._create_container("account", "token", {"image_url": "https://images.example/art.jpg"}, "container creation") == "container-1"
    assert len(calls) == 2
    assert calls[0][1]["headers"] == {"Authorization": "Bearer token"}
    assert "access_token" not in calls[0][1]["data"]


def test_container_creation_retries_timeout_but_not_permanent_or_auth_errors(monkeypatch):
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        response_sequence(requests.Timeout(), FakeResponse(200, {"id": "container-1"})),
    )
    assert instagram_poster._create_container("account", "token", {}, "container creation") == "container-1"

    permanent_calls = []
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        lambda *args, **kwargs: permanent_calls.append(1) or FakeResponse(400, {"error": {"message": "bad request"}}),
    )
    with pytest.raises(instagram_poster.InstagramAPIError):
        instagram_poster._create_container("account", "token", {}, "container creation")
    assert len(permanent_calls) == 1

    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        response_sequence(FakeResponse(400, {"error": {"code": 190, "message": "token failure"}})),
    )
    with pytest.raises(instagram_poster.InstagramAuthError):
        instagram_poster._create_container("account", "token", {}, "container creation")


def test_api_error_metadata_is_structured_without_exposing_the_token(monkeypatch):
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        response_sequence(
            FakeResponse(
                400,
                {
                    "error": {
                        "message": "permission denied",
                        "type": "OAuthException",
                        "code": 10,
                        "error_subcode": 200,
                        "fbtrace_id": "trace-1",
                    }
                },
            )
        ),
    )

    with pytest.raises(instagram_poster.InstagramAPIError) as raised:
        instagram_poster._create_container("account", "secret-token", {}, "container creation")

    assert raised.value.error_type == "OAuthException"
    assert raised.value.error_subcode == 200
    assert raised.value.fbtrace_id == "trace-1"
    assert "secret-token" not in str(raised.value)


def test_retry_exhaustion_and_publish_ambiguity_are_distinct(monkeypatch):
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        response_sequence(*[FakeResponse(503, {"error": {"message": "unavailable"}}) for _ in range(3)]),
    )
    with pytest.raises(instagram_poster.InstagramTransientError):
        instagram_poster._create_container("account", "token", {}, "container creation")

    monkeypatch.setattr(instagram_poster.requests, "post", response_sequence(requests.Timeout()))
    with pytest.raises(instagram_poster.InstagramPublishAmbiguousError):
        instagram_poster._publish_container("account", "token", "container-1")


@pytest.mark.parametrize(
    "response",
    [FakeResponse(200, {}), FakeResponse(200, json_error=True)],
)
def test_publish_requires_valid_media_id(monkeypatch, response):
    monkeypatch.setattr(instagram_poster.requests, "post", response_sequence(response))

    with pytest.raises(instagram_poster.InstagramPublishAmbiguousError):
        instagram_poster._publish_container("account", "token", "container-1")


@pytest.mark.parametrize("status_code", [307, 308])
def test_publish_redirect_is_ambiguous_and_never_followed(monkeypatch, status_code):
    calls = []

    def post(*_args, **kwargs):
        calls.append(kwargs)
        return FakeResponse(status_code, {"error": {"message": "redirect"}})

    monkeypatch.setattr(instagram_poster.requests, "post", post)

    with pytest.raises(instagram_poster.InstagramPublishAmbiguousError):
        instagram_poster._publish_container("account", "token", "container-1")

    assert len(calls) == 1
    assert calls[0]["allow_redirects"] is False


@pytest.mark.parametrize(
    ("outcome", "expected_error"),
    [
        (requests.Timeout(), instagram_poster.InstagramPublishAmbiguousError),
        (requests.ConnectionError(), instagram_poster.InstagramPublishAmbiguousError),
        (FakeResponse(200, json_error=True), instagram_poster.InstagramPublishAmbiguousError),
        (FakeResponse(503, {"error": {"message": "unavailable"}}),
         instagram_poster.InstagramPublishAmbiguousError),
        (FakeResponse(400, {"error": {"message": "rejected"}}),
         instagram_poster.InstagramAPIError),
        *[(FakeResponse(status, {"error": {"code": 4, "error_subcode": 2207051}}),
           instagram_poster.InstagramPublishAmbiguousError) for status in (400, 403, 429)],
        (FakeResponse(429, {"error": {"code": 190}}), instagram_poster.InstagramPublishAmbiguousError),
        (FakeResponse(401, {"error": {"code": 190}}), instagram_poster.InstagramAuthError),
        (FakeResponse(429, {"error": {"code": 80002}}), instagram_poster.InstagramAPIError),
    ],
)
def test_media_publish_outcome_is_never_automatically_retried(
    monkeypatch, outcome, expected_error
):
    calls = []

    def post(*_args, **_kwargs):
        calls.append(1)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(instagram_poster.requests, "post", post)
    with pytest.raises(expected_error) as caught:
        instagram_poster._publish_container("account", "token", "container-1")
    assert type(caught.value) is expected_error  # the ambiguous error is also an InstagramAPIError
    assert calls == [1]


def test_unproven_rejection_names_metas_codes(monkeypatch):
    """The operator decides from the log, so the message needs the status, code and subcode."""
    monkeypatch.setattr(instagram_poster.requests, "post", response_sequence(
        FakeResponse(403, {"error": {"code": 4, "error_subcode": 2207051, "message": "blocked"}})))
    with pytest.raises(instagram_poster.InstagramPublishAmbiguousError, match="HTTP 403 .code 4, subcode 2207051"):
        instagram_poster._publish_container("account", "token", "container-1")


def test_carousel_stops_when_child_or_parent_is_not_finished(monkeypatch):
    child_posts = []
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        lambda *args, **kwargs: child_posts.append((args, kwargs)) or FakeResponse(200, {"id": "child-1"}),
    )
    monkeypatch.setattr(instagram_poster.requests, "get", response_sequence(FakeResponse(200, {"status_code": "ERROR"})))
    with pytest.raises(instagram_poster.InstagramMediaProcessingError):
        instagram_poster.post_carousel_to_instagram_graph_api(
            [f"item-{index}" for index in range(6)],
            "caption",
            "account",
            "token",
        )
    assert len(child_posts) == 1

    parent_posts = response_sequence(
        *[FakeResponse(200, {"id": f"child-{index}"}) for index in range(6)],
        FakeResponse(200, {"id": "parent"}),
    )
    monkeypatch.setattr(instagram_poster.requests, "post", parent_posts)
    monkeypatch.setattr(
        instagram_poster.requests,
        "get",
        response_sequence(
            *[FakeResponse(200, {"status_code": "FINISHED"}) for _ in range(6)],
            FakeResponse(200, {"status_code": "ERROR"}),
        ),
    )
    with pytest.raises(instagram_poster.InstagramMediaProcessingError):
        instagram_poster.post_carousel_to_instagram_graph_api(
            [f"item-{index}" for index in range(6)],
            "caption",
            "account",
            "token",
        )


def test_carousel_publishes_only_after_all_children_and_parent_finish(monkeypatch):
    monkeypatch.setattr(
        instagram_poster.requests,
        "post",
        response_sequence(
            *[FakeResponse(200, {"id": f"child-{index}"}) for index in range(6)],
            FakeResponse(200, {"id": "parent"}),
            FakeResponse(200, {"id": "media-1"}),
        ),
    )
    monkeypatch.setattr(
        instagram_poster.requests,
        "get",
        response_sequence(*[FakeResponse(200, {"status_code": "FINISHED"}) for _ in range(7)]),
    )

    assert instagram_poster.post_carousel_to_instagram_graph_api(
        [f"item-{index}" for index in range(6)],
        "caption",
        "account",
        "token",
    ) == "media-1"


@pytest.mark.parametrize("media_urls", [[], ["one"], [str(index) for index in range(11)]])
def test_carousel_item_limits_are_validated_before_requests(monkeypatch, media_urls):
    monkeypatch.setattr(instagram_poster.requests, "post", lambda *args, **kwargs: pytest.fail("request should not be made"))

    with pytest.raises(ValueError):
        instagram_poster.post_carousel_to_instagram_graph_api(media_urls, "caption", "account", "token")


def test_carousel_children_carry_per_slide_alt_text(monkeypatch):
    post_calls = []
    post = response_sequence(
        *[FakeResponse(200, {"id": f"child-{index}"}) for index in range(4)],
        FakeResponse(200, {"id": "parent"}),
        FakeResponse(200, {"id": "media-1"}),
    )

    def capture_post(*args, **kwargs):
        post_calls.append(kwargs["data"])
        return post(*args, **kwargs)

    monkeypatch.setattr(instagram_poster.requests, "post", capture_post)
    monkeypatch.setattr(
        instagram_poster.requests,
        "get",
        response_sequence(*[FakeResponse(200, {"status_code": "FINISHED"}) for _ in range(5)]),
    )

    instagram_poster.post_carousel_to_instagram_graph_api(
        [f"item-{index}" for index in range(4)],
        "caption",
        "account",
        "token",
        alt_texts=["Cover  of\nthe set.", None, "  ", "x" * 1200],
    )

    assert post_calls[0]["alt_text"] == "Cover of the set."
    assert "alt_text" not in post_calls[1]
    assert "alt_text" not in post_calls[2]
    assert len(post_calls[3]["alt_text"]) == instagram_poster.MAX_ALT_TEXT_CHARS
    # Meta rejects alt_text on the carousel container itself.
    assert "alt_text" not in post_calls[4]
    assert all("alt_text_custom" not in call for call in post_calls)


def test_carousel_alt_texts_must_align_with_media(monkeypatch):
    monkeypatch.setattr(instagram_poster.requests, "post", lambda *a, **k: pytest.fail("no request"))
    with pytest.raises(ValueError):
        instagram_poster.post_carousel_to_instagram_graph_api(
            [f"item-{index}" for index in range(4)], "caption", "account", "token", alt_texts=["one"]
        )


def test_single_image_uses_documented_alt_text_field(monkeypatch):
    post_calls = []
    post = response_sequence(FakeResponse(200, {"id": "container-1"}), FakeResponse(200, {"id": "media-1"}))

    def capture_post(*args, **kwargs):
        post_calls.append(kwargs["data"])
        return post(*args, **kwargs)

    monkeypatch.setattr(instagram_poster.requests, "post", capture_post)
    monkeypatch.setattr(
        instagram_poster.requests, "get", response_sequence(FakeResponse(200, {"status_code": "FINISHED"}))
    )
    instagram_poster.post_to_instagram_graph_api("https://images.example/art.jpg", "caption", "a", "t", alt_text="alt")
    assert post_calls[0]["alt_text"] == "alt"


def test_story_callback_runs_between_the_finished_container_and_the_publish(monkeypatch):
    events = []

    def post(url, **kwargs):
        events.append((url.rsplit("/", 1)[1], kwargs["data"]))
        return FakeResponse(200, {"id": "story-container" if url.endswith("/media") else "story-1"})

    monkeypatch.setattr(instagram_poster.requests, "post", post)
    monkeypatch.setattr(instagram_poster.requests, "get",
                        response_sequence(FakeResponse(200, {"status_code": "FINISHED"})))
    media_id = instagram_poster.post_story_to_instagram_graph_api(
        "https://cdn.example/story.jpg", "account", "token",
        before_publish=lambda container, children: events.append(("callback", container)))
    assert media_id == "story-1"
    assert events == [
        ("media", {"image_url": "https://cdn.example/story.jpg", "media_type": "STORIES"}),
        ("callback", "story-container"),
        ("media_publish", {"creation_id": "story-container"}),
    ]


def test_story_is_not_published_when_the_callback_fails(monkeypatch):
    monkeypatch.setattr(instagram_poster.requests, "post",
                        response_sequence(FakeResponse(200, {"id": "story-container"})))
    monkeypatch.setattr(instagram_poster.requests, "get",
                        response_sequence(FakeResponse(200, {"status_code": "FINISHED"})))

    def broken(_container, _children):
        raise OSError("disk full")
    with pytest.raises(instagram_poster.InstagramPrePublishBoundaryError):
        instagram_poster.post_story_to_instagram_graph_api(
            "https://cdn.example/story.jpg", "account", "token", before_publish=broken)


def test_live_stories_are_read_only(monkeypatch):
    monkeypatch.setattr(instagram_poster.requests, "post", lambda *a, **k: pytest.fail("no write"))
    monkeypatch.setattr(instagram_poster.requests, "get",
                        response_sequence(FakeResponse(200, {"data": [{"id": "1"}]})))
    assert instagram_poster.get_live_stories("account", "token") == [{"id": "1"}]
