from typing import Any, Callable, Optional, Sequence
import logging
import re
import time
from urllib.parse import quote

import requests

import config
from src.carousel_policy import MAX_TOTAL_SLIDES, MIN_TOTAL_SLIDES

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 30
MEDIA_STATUS_TIMEOUT_SECONDS = 120
MEDIA_STATUS_POLL_INTERVAL_SECONDS = 5
MAX_TRANSIENT_RETRIES = 2
TRANSIENT_RETRY_ATTEMPTS = MAX_TRANSIENT_RETRIES + 1
TRANSIENT_RETRY_BASE_DELAY_SECONDS = 1
TRANSIENT_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}
# "Action blocked" (code 4): other publishers found the post live after this answer to media_publish,
# with HTTP 403 as well as 429. Meta documents it with 400.
ACTION_BLOCKED_SUBCODE = 2207051
# (code, subcode) of the limits Meta documents as a refused call: the daily publishing limit, then the
# user, custom and Instagram account call limits. Code 4 is left out on purpose: an answer without its
# subcode could be "action blocked".
PUBLISH_LIMIT_REFUSALS = frozenset({(9, 2207042), (17, None), (613, None), (80002, None)})
RECONCILIATION_HTTP_TIMEOUT_SECONDS = 10
RECONCILIATION_RETRY_ATTEMPTS = 2
MAX_CAROUSEL_ITEMS = MAX_TOTAL_SLIDES
MIN_CAROUSEL_ITEMS = min(4, MIN_TOTAL_SLIDES)
# Meta IG User Media reference: alt_text accepts up to 1000 characters.
MAX_ALT_TEXT_CHARS = 1000


class InstagramAPIError(RuntimeError):
    """A permanent or otherwise non-retryable Instagram API failure."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        error_code: int | None = None,
        error_type: str | None = None,
        error_subcode: int | None = None,
        fbtrace_id: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.error_type = error_type
        self.error_subcode = error_subcode
        self.fbtrace_id = fbtrace_id


class InstagramTransientError(InstagramAPIError):
    """A retryable failure after retries have been exhausted."""

    def __init__(self, *args: Any, retries_exhausted: bool = False, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.retries_exhausted = retries_exhausted


class InstagramAuthError(InstagramAPIError):
    """An authentication or permission failure that must not be retried."""


class InstagramMediaProcessingError(InstagramAPIError):
    """A media container did not become ready for publishing."""


class InstagramContainerAlreadyPublishedError(InstagramMediaProcessingError):
    """Meta reports PUBLISHED for a container this attempt never published: not proof of non-publication."""

    def __init__(self, message: str, container_id: str):
        super().__init__(message)
        self.container_id = container_id


class InstagramPublishAmbiguousError(InstagramAPIError):
    """Publishing may have succeeded but no media ID was safely obtained."""


class InstagramPrePublishBoundaryError(InstagramAPIError):
    """The durable pre-publish callback failed before media_publish began."""


class InstagramCredentialFormatError(ValueError):
    """Instagram credentials are missing or unsafe for an HTTP request."""


def _contains_control_character(value: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def validate_instagram_credentials(
    account_id: str | None,
    access_token: str | None,
) -> tuple[str, str]:
    """Normalize credentials without ever including their values in errors."""
    if not isinstance(account_id, str) or not isinstance(access_token, str):
        raise InstagramCredentialFormatError(
            "Instagram account ID and access token must be provided."
        )
    normalized_account_id = account_id.strip()
    normalized_access_token = access_token.strip()
    if not normalized_account_id or not normalized_access_token:
        raise InstagramCredentialFormatError(
            "Instagram account ID and access token must not be empty."
        )
    if _contains_control_character(normalized_account_id):
        raise InstagramCredentialFormatError(
            "Instagram account ID contains an invalid control character."
        )
    if _contains_control_character(normalized_access_token):
        raise InstagramCredentialFormatError(
            "Instagram access token contains an invalid control character."
        )
    return normalized_account_id, normalized_access_token


BeforePublishCallback = Callable[[str, tuple[str, ...]], None]


def _auth_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


def _backoff(attempt: int) -> None:
    time.sleep(TRANSIENT_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)))


def _parse_json(response: requests.Response, operation: str) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as error:
        raise InstagramAPIError(
            f"Instagram {operation} returned malformed JSON.",
            status_code=response.status_code,
        ) from error

    if not isinstance(payload, dict):
        raise InstagramAPIError(
            f"Instagram {operation} returned an unexpected JSON payload.",
            status_code=response.status_code,
        )
    return payload


def _error_from_response(response: requests.Response, payload: dict[str, Any], operation: str,
                         *, retryable: bool = True) -> InstagramAPIError:
    error = payload.get("error")
    error = error if isinstance(error, dict) else {}
    message = error.get("message") if isinstance(error.get("message"), str) else "Unknown Graph API error"
    error_code = error.get("code") if isinstance(error.get("code"), int) else None
    error_type = error.get("type") if isinstance(error.get("type"), str) else None
    error_subcode = error.get("error_subcode") if isinstance(error.get("error_subcode"), int) else None
    fbtrace_id = error.get("fbtrace_id") if isinstance(error.get("fbtrace_id"), str) else None
    status_code = response.status_code

    if error_code == 190:
        return InstagramAuthError(
            f"Instagram {operation} failed: access token is expired or invalid.",
            status_code=status_code,
            error_code=error_code,
            error_type=error_type,
            error_subcode=error_subcode,
            fbtrace_id=fbtrace_id,
        )

    transient = retryable and status_code in TRANSIENT_HTTP_STATUS_CODES
    exception_type = InstagramTransientError if transient else InstagramAPIError
    return exception_type(
        f"Instagram {operation} failed (HTTP {status_code}, code {error_code}): {message}",
        status_code=status_code,
        error_code=error_code,
        error_type=error_type,
        error_subcode=error_subcode,
        fbtrace_id=fbtrace_id,
    )


def _request_json(
    request: Callable[..., requests.Response],
    operation: str,
    *,
    retry_transient: bool,
    max_attempts: int = TRANSIENT_RETRY_ATTEMPTS,
    timeout_seconds: int = HTTP_TIMEOUT_SECONDS,
    **kwargs: Any,
) -> dict[str, Any]:
    for attempt in range(1, max_attempts + 1):
        try:
            response = request(timeout=timeout_seconds, **kwargs)
        except (requests.Timeout, requests.ConnectionError) as error:
            if retry_transient and attempt < max_attempts:
                logger.warning(
                    "Instagram %s transient network failure; retry=%s/%s",
                    operation,
                    attempt + 1,
                    max_attempts,
                )
                _backoff(attempt)
                continue
            raise InstagramTransientError(
                f"Instagram {operation} timed out or lost its connection.",
                retries_exhausted=retry_transient and attempt >= max_attempts,
            ) from error

        payload = _parse_json(response, operation)
        if 200 <= response.status_code < 300:
            return payload

        api_error = _error_from_response(response, payload, operation)
        if isinstance(api_error, InstagramTransientError) and retry_transient and attempt < max_attempts:
            logger.warning(
                "Instagram %s transient HTTP %s; retry=%s/%s",
                operation,
                response.status_code,
                attempt + 1,
                max_attempts,
            )
            _backoff(attempt)
            continue
        if isinstance(api_error, InstagramTransientError) and retry_transient and attempt >= max_attempts:
            api_error.retries_exhausted = True
        raise api_error

    raise AssertionError("unreachable")


def _require_id(payload: dict[str, Any], operation: str) -> str:
    identifier = payload.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise InstagramAPIError(f"Instagram {operation} response did not include a valid id.")
    return identifier


def _create_container(account_id: str, access_token: str, payload: dict[str, str], operation: str) -> str:
    url = f"{config.GRAPH_API_BASE_URL}/{account_id}/media"
    response_payload = _request_json(
        requests.post,
        operation,
        retry_transient=True,
        url=url,
        data=payload,
        headers=_auth_headers(access_token),
    )
    return _require_id(response_payload, operation)


def _wait_until_finished(container_id: str, access_token: str) -> None:
    url = f"{config.GRAPH_API_BASE_URL}/{container_id}"
    deadline = time.monotonic() + MEDIA_STATUS_TIMEOUT_SECONDS

    while True:
        payload = _request_json(
            requests.get,
            "container status check",
            retry_transient=True,
            url=url,
            params={"fields": "status_code,status"},
            headers=_auth_headers(access_token),
        )
        status = payload.get("status_code")
        if not isinstance(status, str):
            raise InstagramMediaProcessingError("Instagram container status is missing or malformed.")

        if status == "FINISHED":
            return
        if status in {"ERROR", "EXPIRED"}:
            raise InstagramMediaProcessingError(f"Instagram container entered {status} state.")
        if status == "PUBLISHED":
            raise InstagramContainerAlreadyPublishedError(
                "Instagram container was already published before this publish attempt.", container_id
            )
        if status != "IN_PROGRESS":
            raise InstagramMediaProcessingError(f"Instagram container returned unknown status: {status}.")
        if time.monotonic() >= deadline:
            raise InstagramMediaProcessingError("Instagram container did not reach FINISHED before polling timed out.")

        time.sleep(MEDIA_STATUS_POLL_INTERVAL_SECONDS)


def _proves_not_published(status_code: int, payload: dict[str, Any]) -> bool:
    """Whether a parsed 4xx answer to ``media_publish`` proves that nothing was published."""
    details = payload.get("error")
    details = details if isinstance(details, dict) else {}
    code, subcode = details.get("code"), details.get("error_subcode")
    if subcode == ACTION_BLOCKED_SUBCODE or not isinstance(subcode, (int, type(None))):
        return False
    return status_code != 429 or (isinstance(code, int) and (code, subcode) in PUBLISH_LIMIT_REFUSALS)


def _publish_container(account_id: str, access_token: str, container_id: str) -> str:
    url = f"{config.GRAPH_API_BASE_URL}/{account_id}/media_publish"
    payload = {"creation_id": container_id}

    try:
        response = requests.post(
            url,
            data=payload,
            headers=_auth_headers(access_token),
            timeout=HTTP_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    except (requests.Timeout, requests.ConnectionError) as error:
        raise InstagramPublishAmbiguousError(
            "Instagram publish outcome is unknown after a network failure; do not retry automatically."
        ) from error

    if 300 <= response.status_code < 400:
        raise InstagramPublishAmbiguousError(
            "Instagram publish outcome is unknown after a redirect response; do not retry automatically."
        )

    try:
        response_payload = _parse_json(response, "media publish")
    except InstagramAPIError as error:
        raise InstagramPublishAmbiguousError(
            "Instagram publish outcome is unknown because the response was malformed."
        ) from error

    if 200 <= response.status_code < 300:
        try:
            return _require_id(response_payload, "media publish")
        except InstagramAPIError as error:
            raise InstagramPublishAmbiguousError(
                "Instagram publish outcome is unknown because no media id was returned."
            ) from error

    # Not retryable: media_publish is never sent twice, not even after a 429 as other Graph calls are.
    api_error = _error_from_response(response, response_payload, "media publish", retryable=False)
    if response.status_code >= 500:
        raise InstagramPublishAmbiguousError(
            "Instagram publish outcome is unknown after a server failure; do not retry automatically."
        ) from api_error
    if not _proves_not_published(response.status_code, response_payload):
        raise InstagramPublishAmbiguousError(
            f"Instagram publish outcome is unknown after HTTP {response.status_code} "
            f"(code {api_error.error_code}, subcode {api_error.error_subcode}); do not retry automatically."
        ) from api_error
    raise api_error


def get_container_status(container_id: str, access_token: str) -> str:
    """Read the authoritative Meta publishing status for one creation container."""
    if not container_id or not access_token:
        raise ValueError("Container ID and Instagram access token are required")
    payload = _request_json(
        requests.get,
        "container reconciliation status check",
        retry_transient=True,
        max_attempts=RECONCILIATION_RETRY_ATTEMPTS,
        timeout_seconds=RECONCILIATION_HTTP_TIMEOUT_SECONDS,
        url=f"{config.GRAPH_API_BASE_URL}/{container_id}",
        params={"fields": "status_code"},
        headers=_auth_headers(access_token),
    )
    status = payload.get("status_code")
    if not isinstance(status, str) or status not in {
        "EXPIRED",
        "ERROR",
        "FINISHED",
        "IN_PROGRESS",
        "PUBLISHED",
    }:
        raise InstagramAPIError("Instagram container reconciliation status is missing or unknown.")
    return status


def get_instagram_media_id(media_id: str, access_token: str) -> str:
    """Read the identity of one explicitly supplied Instagram media node."""
    if not isinstance(media_id, str) or media_id != media_id.strip() or not media_id:
        raise ValueError("Instagram media ID must be a non-empty trimmed string")
    if _contains_control_character(media_id):
        raise ValueError("Instagram media ID contains an invalid control character")
    _, access_token = validate_instagram_credentials(
        "media_identity_lookup", access_token
    )
    payload = _request_json(
        requests.get,
        "explicit media identity lookup",
        retry_transient=True,
        max_attempts=RECONCILIATION_RETRY_ATTEMPTS,
        timeout_seconds=RECONCILIATION_HTTP_TIMEOUT_SECONDS,
        url=f"{config.GRAPH_API_BASE_URL}/{quote(media_id, safe='')}",
        params={"fields": "id"},
        headers=_auth_headers(access_token),
    )
    return _require_id(payload, "explicit media identity lookup")


def validate_instagram_account_access(account_id: str, access_token: str) -> None:
    """Read account identity before carousel production without Graph mutation."""
    account_id, access_token = validate_instagram_credentials(
        account_id, access_token
    )
    try:
        payload = _request_json(
            requests.get,
            "account preflight",
            retry_transient=True,
            max_attempts=RECONCILIATION_RETRY_ATTEMPTS,
            timeout_seconds=RECONCILIATION_HTTP_TIMEOUT_SECONDS,
            url=f"{config.GRAPH_API_BASE_URL}/{quote(account_id, safe='')}",
            params={"fields": "id"},
            headers=_auth_headers(access_token),
        )
    except InstagramAPIError as error:
        raise type(error)(
            "Instagram account preflight failed "
            f"(HTTP {error.status_code}, code {error.error_code}); "
            "check the account, token, and permissions.",
            status_code=error.status_code,
            error_code=error.error_code,
            error_type=error.error_type,
            error_subcode=error.error_subcode,
            fbtrace_id=error.fbtrace_id,
        ) from None
    if _require_id(payload, "account preflight") != account_id:
        raise InstagramAPIError("Instagram account identity does not match configuration.")


def _validate_credentials(account_id: str, access_token: str) -> None:
    validate_instagram_credentials(account_id, access_token)


def post_to_instagram_graph_api(
    media_url: str,
    caption: str,
    account_id: str,
    access_token: str,
    alt_text: Optional[str] = None,
    media_type: str = "IMAGE",
    before_publish: BeforePublishCallback | None = None,
) -> str:
    """Create, wait for, and publish one Instagram media container."""
    account_id, access_token = validate_instagram_credentials(
        account_id, access_token
    )

    payload = {"caption": limit_hashtags(caption)}
    if media_type == "REELS":
        payload.update({"video_url": media_url, "media_type": "REELS"})
    else:
        payload["image_url"] = media_url
        cleaned_alt_text = _clean_alt_text(alt_text)
        if cleaned_alt_text:
            payload["alt_text"] = cleaned_alt_text

    container_id = _create_container(account_id, access_token, payload, f"{media_type} container creation")
    logger.info(
        "instagram_container_created media_type=%s container_id=%s",
        media_type,
        container_id,
    )
    _wait_until_finished(container_id, access_token)
    if before_publish is not None:
        try:
            before_publish(container_id, ())
        except Exception as error:
            raise InstagramPrePublishBoundaryError(
                "The durable pre-publish callback failed before media_publish."
            ) from error
    media_id = _publish_container(account_id, access_token, container_id)
    logger.info(f"Successfully published {media_type} post. Media ID: {media_id}")
    return media_id


def post_story_to_instagram_graph_api(
    image_url: str,
    account_id: str,
    access_token: str,
    before_publish: BeforePublishCallback | None = None,
) -> str:
    """Create, wait for, and publish an Instagram story container."""
    account_id, access_token = validate_instagram_credentials(
        account_id, access_token
    )
    container_id = _create_container(
        account_id,
        access_token,
        {"image_url": image_url, "media_type": "STORIES"},
        "Story container creation",
    )
    _wait_until_finished(container_id, access_token)
    if before_publish is not None:
        try:
            before_publish(container_id, ())
        except Exception as error:
            raise InstagramPrePublishBoundaryError(
                "The durable pre-publish callback failed before media_publish."
            ) from error
    return _publish_container(account_id, access_token, container_id)


def get_live_stories(account_id: str, access_token: str) -> list[dict[str, Any]]:
    """Read the account's Stories of the last 24 hours (read-only)."""
    account_id, access_token = validate_instagram_credentials(account_id, access_token)
    payload = _request_json(
        requests.get,
        "live stories",
        retry_transient=True,
        url=f"{config.GRAPH_API_BASE_URL}/{account_id}/stories",
        params={"fields": "id,media_type,timestamp,permalink"},
        headers=_auth_headers(access_token),
    )
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise InstagramAPIError("Instagram live stories response did not include a list.")
    return rows


def get_recent_media(account_id: str, access_token: str) -> list[dict[str, Any]]:
    """Read the account's newest posts, Reels included and Stories not (read-only, one page)."""
    account_id, access_token = validate_instagram_credentials(account_id, access_token)
    payload = _request_json(
        requests.get,
        "recent media",
        retry_transient=True,
        url=f"{config.GRAPH_API_BASE_URL}/{account_id}/media",
        params={"fields": "id,media_type,timestamp", "limit": 100},
        headers=_auth_headers(access_token),
    )
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise InstagramAPIError("Instagram recent media response did not include a list.")
    return rows


def post_comment(media_id: str, message: str, access_token: str) -> str:
    """Comment once on our own media (``POST /{ig-media-id}/comments``); never retried.

    A comment POST that timed out may still have been created, so a retry could duplicate it.
    Needs ``instagram_manage_comments`` on the token.
    """
    payload = _request_json(
        requests.post,
        "comment",
        retry_transient=False,
        max_attempts=1,
        url=f"{config.GRAPH_API_BASE_URL}/{media_id}/comments",
        data={"message": message},
        headers=_auth_headers(access_token),
    )
    return _require_id(payload, "comment")


def get_instagram_permalink(media_id: str, access_token: str) -> str | None:
    """Fetch a permalink without placing the access token in the request URL."""
    if not media_id or not access_token:
        return None
    _, access_token = validate_instagram_credentials(
        "permalink_lookup", access_token
    )

    try:
        payload = _request_json(
            requests.get,
            "permalink lookup",
            retry_transient=True,
            url=f"{config.GRAPH_API_BASE_URL}/{media_id}",
            params={"fields": "permalink"},
            headers=_auth_headers(access_token),
        )
    except InstagramAPIError as error:
        logger.warning(f"Instagram permalink lookup failed: {error}")
        return None
    permalink = payload.get("permalink")
    return permalink if isinstance(permalink, str) else None


def limit_hashtags(caption: str, limit: int = 5) -> str:
    """Keep the first ``limit`` hashtags (Instagram's cap since December 2025) and drop the rest.

    Owner decision 2026-12-18. The gate now refuses more than five, but packages approved
    before that are still queued; dropping the extra tags at send time is safer than an API
    error on an approved post. Only hashtags after the limit are removed, with the space
    before them; nothing else in the caption changes.
    """
    if not isinstance(caption, str):
        return caption
    # Same pattern as src/autonomous_gate.HASHTAG_RE; kept local so the publish path imports nothing new.
    matches = list(re.finditer(r"(?<![\w&])#\w+", caption))
    if len(matches) <= limit:
        return caption
    out, last = [], 0
    for match in matches[limit:]:
        start = match.start()
        while start > last and caption[start - 1] == " ":
            start -= 1
        out.append(caption[last:start])
        last = match.end()
    out.append(caption[last:])
    return "".join(out)


def _clean_alt_text(alt_text: Optional[str]) -> Optional[str]:
    """Return alt text Meta accepts (single line, at most 1000 characters) or None."""
    if not isinstance(alt_text, str):
        return None
    cleaned = " ".join(alt_text.split())
    if not cleaned:
        return None
    if len(cleaned) > MAX_ALT_TEXT_CHARS:
        cleaned = cleaned[: MAX_ALT_TEXT_CHARS - 1].rstrip() + "\u2026"
    return cleaned


def _is_location_refusal(error: InstagramAPIError) -> bool:
    """A definitive refusal of the tagged parent (a 4xx request error, or the parent container
    ending in ERROR), not a transient, auth, rate-limit or ambiguous failure: only then is the
    parent rebuilt without location_id."""
    if isinstance(error, (InstagramTransientError, InstagramAuthError, InstagramPublishAmbiguousError,
                          InstagramPrePublishBoundaryError)):
        return False
    if isinstance(error, InstagramMediaProcessingError):
        return "ERROR" in str(error)
    return error.status_code == 400


def post_carousel_to_instagram_graph_api(
    media_urls: list[str],
    caption: str,
    account_id: str,
    access_token: str,
    before_publish: BeforePublishCallback | None = None,
    alt_texts: Sequence[Optional[str]] | None = None,
    location_id: Optional[str] = None,
) -> str:
    """Publish a carousel only after every child and parent container is FINISHED.

    ``alt_texts`` is optional and aligned with ``media_urls``; Meta accepts ``alt_text``
    on image carousel children only, so each slide carries its own description.
    ``location_id`` (museum tagging, off by default) goes on the CAROUSEL parent only, where
    Graph API v27.0 documents it. If Meta refuses the parent with it, the parent is created
    again without it: a location tag never stops a publication.
    """
    account_id, access_token = validate_instagram_credentials(
        account_id, access_token
    )
    if not MIN_CAROUSEL_ITEMS <= len(media_urls) <= MAX_CAROUSEL_ITEMS:
        raise ValueError(f"Instagram carousels require {MIN_CAROUSEL_ITEMS}-{MAX_CAROUSEL_ITEMS} media items.")

    if alt_texts is not None and len(alt_texts) != len(media_urls):
        raise ValueError("Carousel alt_texts must align one-to-one with media_urls.")

    child_container_ids = []
    for index, media_url in enumerate(media_urls, start=1):
        child_payload = {"image_url": media_url, "is_carousel_item": "true"}
        slide_alt_text = _clean_alt_text(alt_texts[index - 1]) if alt_texts is not None else None
        if slide_alt_text:
            child_payload["alt_text"] = slide_alt_text
        child_id = _create_container(
            account_id,
            access_token,
            child_payload,
            f"carousel item {index} creation",
        )
        _wait_until_finished(child_id, access_token)
        child_container_ids.append(child_id)

    parent_payload = {"media_type": "CAROUSEL", "children": ",".join(child_container_ids),
                      "caption": limit_hashtags(caption)}

    def create_parent(payload: dict[str, str]) -> str:
        container_id = _create_container(account_id, access_token, payload, "carousel container creation")
        logger.info("instagram_container_created media_type=CAROUSEL container_id=%s", container_id)
        _wait_until_finished(container_id, access_token)
        return container_id

    if location_id:
        try:
            carousel_id = create_parent({**parent_payload, "location_id": str(location_id)})
        except InstagramAPIError as error:
            if not _is_location_refusal(error):
                raise
            logger.warning(
                "carousel_location_refused status=%s code=%s; creating the container without location_id",
                error.status_code, error.error_code,
            )
            carousel_id = create_parent(parent_payload)
    else:
        carousel_id = create_parent(parent_payload)
    if before_publish is not None:
        try:
            before_publish(carousel_id, tuple(child_container_ids))
        except Exception as error:
            raise InstagramPrePublishBoundaryError(
                "The durable pre-publish callback failed before media_publish."
            ) from error
    media_id = _publish_container(account_id, access_token, carousel_id)
    logger.info(f"Successfully published carousel. Media ID: {media_id}")
    return media_id
