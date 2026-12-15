"""Museum location tag and collection mention: verified rows only, never blocks publishing (2026-12-15)."""
import json
from pathlib import Path

import pytest

from src import instagram_poster
from src.museum_tagging import (
    MuseumAccounts,
    museum_tagging_enabled,
    normalize_museum,
    plan_tagging,
    tagging_for_publication,
)

ACCOUNTS_PATH = Path(__file__).resolve().parents[1] / "data" / "museum_accounts.json"
CAPTION = "A short story.\n\n1. Painter, Work, 1650, oil on canvas, Museum\n\n#ArtHistory"


def _accounts(*rows):
    return MuseumAccounts.from_document({"museums": list(rows)})


def _row(names, handle=None, location=None, status="verified"):
    return {"names": names, "status": status, "instagram": handle, "location_id": location}


ACCOUNTS = _accounts(
    _row(["Rijksmuseum", "Rijksmuseum, Amsterdam"], "rijksmuseum", "108169175874537"),
    _row(["Städel Museum"], "staedelmuseum"),
    _row(["National Gallery, London"], "nationalgallery"),
    _row(["National Gallery of Art"], "nga_guess", "123456789", status="unverified"),
)


@pytest.mark.parametrize("value,expected", [(None, False), ("false", False), ("1", False), ("true", True)])
def test_flag_is_off_by_default(value, expected):
    assert museum_tagging_enabled({} if value is None else {"ARTFOLIO_MUSEUM_TAGGING": value}) is expected


def test_dominant_verified_museum_gives_location_and_mention():
    works = [{"museum": "Rijksmuseum"}, {"museum": "Rijksmuseum, Amsterdam"}, {"museum": "Städel Museum"}]
    plan = plan_tagging(CAPTION, works, ACCOUNTS)
    assert plan.location_id == "108169175874537" and plan.location_museum in {"Rijksmuseum", "Rijksmuseum, Amsterdam"}
    assert plan.mentions == ("rijksmuseum", "staedelmuseum")
    assert plan.caption == CAPTION + "\n\nCollections: @rijksmuseum, @staedelmuseum"
    assert "—" not in plan.caption


def test_single_museum_uses_the_singular_label_and_names_match_loosely():
    plan = plan_tagging(CAPTION, [{"museum_name": "the städel  museum"}], ACCOUNTS)
    assert plan.caption_line == "Collection: @staedelmuseum" and plan.location_id is None


def test_unverified_or_unknown_museum_leaves_the_post_untouched():
    plan = plan_tagging(CAPTION, [{"museum": "National Gallery of Art"}, {"museum": "Unknown Place"}], ACCOUNTS)
    assert plan.caption == CAPTION and plan.location_id is None and plan.mentions == ()
    assert "no verified account: National Gallery of Art" in plan.notes


def test_existing_mention_is_not_repeated_and_mentions_are_capped():
    accounts = _accounts(*(_row([f"M{i}"], f"m{i}") for i in range(5)))
    plan = plan_tagging(CAPTION + " @m0", [{"museum": f"M{i}"} for i in range(5)], accounts)
    assert plan.mentions == ("m1", "m2", "m3")


def test_caption_limit_drops_the_line_but_keeps_the_location():
    long_caption = "x" * 2195
    plan = plan_tagging(long_caption, [{"museum": "Rijksmuseum"}], ACCOUNTS)
    assert plan.caption == long_caption and plan.caption_line is None
    assert plan.location_id == "108169175874537" and "caption line skipped: caption limit" in plan.notes


def test_malformed_handles_and_location_ids_are_ignored():
    accounts = _accounts(_row(["Bad"], "has space", "12ab"))
    plan = plan_tagging(CAPTION, [{"museum": "Bad"}], accounts)
    assert plan.caption == CAPTION and plan.location_id is None


def test_publication_wrapper_is_inert_when_off_and_safe_on_errors(tmp_path):
    works = [{"museum": "Rijksmuseum"}]
    off = tagging_for_publication(CAPTION, works, environ={})
    assert off.caption == CAPTION and off.location_id is None
    broken = tmp_path / "accounts.json"
    broken.write_text("{not json")
    on = tagging_for_publication(CAPTION, works, environ={"ARTFOLIO_MUSEUM_TAGGING": "true"}, accounts_path=broken)
    assert on.caption == CAPTION and on.location_id is None and on.notes[0].startswith("skipped")


def test_mapping_file_holds_only_sourced_verified_rows():
    document = json.loads(ACCOUNTS_PATH.read_text(encoding="utf-8"))
    names = [normalize_museum(n) for row in document["museums"] for n in row["names"]]
    assert len(names) == len(set(names)), "a museum name maps to two rows"
    for row in document["museums"]:
        assert row["status"] in {"verified", "unverified", "never_tag"}
        if row["status"] == "verified":
            assert row["instagram"] and row["instagram_source"].startswith("https://")
        else:
            assert row["instagram"] is None and row["location_id"] is None
        if row["location_id"] is not None:
            assert row["location_source"], "a location id needs its verification evidence"
    accounts = MuseumAccounts.load(ACCOUNTS_PATH)
    assert accounts.lookup("Hermann Göring Collection") is None
    assert accounts.lookup("Rijksmuseum, Amsterdam").instagram == "rijksmuseum"


# ---------------------------------------------------------------- Graph API
class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _capture(monkeypatch, refuse_location=False):
    sent = []
    counter = iter(range(1000))

    def post(*args, **kwargs):
        data = dict(kwargs.get("data") or {})
        sent.append(data)
        if refuse_location and "location_id" in data:
            response = _Response({"error": {"message": "Invalid location", "code": 100}})
            response.status_code = 400
            return response
        return _Response({"id": f"id-{next(counter)}"})

    monkeypatch.setattr(instagram_poster.requests, "post", post)
    monkeypatch.setattr(instagram_poster.requests, "get", lambda *a, **k: _Response({"status_code": "FINISHED"}))
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _s: None)
    return sent


URLS = [f"https://x/{i}.jpg" for i in range(4)]


def test_carousel_without_location_sends_the_same_payloads_as_before(monkeypatch):
    sent = _capture(monkeypatch)
    instagram_poster.post_carousel_to_instagram_graph_api(URLS, "caption", "acct", "tok")
    assert not any("location_id" in payload for payload in sent)
    parent = [p for p in sent if p.get("media_type") == "CAROUSEL"]
    assert parent == [{"media_type": "CAROUSEL", "children": "id-0,id-1,id-2,id-3", "caption": "caption"}]


def test_location_goes_on_the_parent_only(monkeypatch):
    sent = _capture(monkeypatch)
    instagram_poster.post_carousel_to_instagram_graph_api(URLS, "caption", "acct", "tok", location_id="1081691")
    children = [p for p in sent if p.get("is_carousel_item")]
    parent = [p for p in sent if p.get("media_type") == "CAROUSEL"]
    assert children and not any("location_id" in p for p in children)
    assert parent[0]["location_id"] == "1081691"


def test_refused_location_falls_back_to_an_untagged_parent(monkeypatch):
    sent = _capture(monkeypatch, refuse_location=True)
    media_id = instagram_poster.post_carousel_to_instagram_graph_api(URLS, "caption", "acct", "tok",
                                                                     location_id="1081691")
    parents = [p for p in sent if p.get("media_type") == "CAROUSEL"]
    assert len(parents) == 2 and "location_id" in parents[0] and "location_id" not in parents[1]
    assert media_id  # published anyway


def test_scheduled_retry_path_sends_the_same_tagging_on_every_attempt(monkeypatch):
    from types import SimpleNamespace

    import main
    from src.museum_tagging import TaggingPlan

    content = SimpleNamespace(
        publication_metadata={}, is_composite_cover=False, artworks=({"id": "a", "museum": "Rijksmuseum"},),
        theme_id="t", theme_family="f", carousel_format="c", media_paths=("m0", "m1"), publication_ids=("a",),
        featured_ids=("b",), caption="caption", slide_alt_texts=lambda: None)
    monkeypatch.setattr(main.history_tracker, "reserve_carousel", lambda *args, **kwargs: "publication-1")
    monkeypatch.setattr(main.image_processor, "upload_temp_media",
                        lambda path, publication_id: SimpleNamespace(public_url=f"https://x/{path}.jpg"))
    monkeypatch.setattr(main.history_tracker, "start_publication_attempt", lambda *args, **kwargs: 9)
    monkeypatch.setattr(main.history_tracker, "has_conflicting_publication_state", lambda *args, **kwargs: False)
    monkeypatch.setattr(main.history_tracker, "record_publish_response", lambda *args, **kwargs: 9)
    monkeypatch.setattr(main.history_tracker, "confirm_carousel_publication", lambda *args, **kwargs: 9)
    monkeypatch.setattr(main, "_get_published_instagram_permalink", lambda *args: None)
    monkeypatch.setattr(main.instagram_poster, "_backoff", lambda _attempt: None)
    monkeypatch.setattr(main.museum_tagging, "tagging_for_publication",
                        lambda caption, artworks: TaggingPlan(caption=caption + "\n\nCollection: @rijksmuseum",
                                                              location_id="1081691"))
    sent = []

    def publish(**kwargs):
        sent.append(kwargs)
        if len(sent) == 1:
            raise instagram_poster.InstagramTransientError("timeout")
        kwargs["before_publish"]("parent-1", ("child-0", "child-1"))
        return "media-1"

    monkeypatch.setattr(main.instagram_poster, "post_carousel_to_instagram_graph_api", publish)
    assert main._publish_carousel_with_idempotent_retry(content, authorization=None)[1] == "media-1"
    assert len(sent) == 2
    assert all(k["location_id"] == "1081691" and k["caption"].endswith("@rijksmuseum") for k in sent)


@pytest.mark.parametrize("status,code", [(500, 1), (401, 190), (429, 4)])
def test_non_location_errors_never_trigger_the_untagged_retry(monkeypatch, status, code):
    sent = []
    counter = iter(range(1000))

    def post(*args, **kwargs):
        data = dict(kwargs.get("data") or {})
        sent.append(data)
        if data.get("media_type") == "CAROUSEL":
            response = _Response({"error": {"message": "failure", "code": code}})
            response.status_code = status
            return response
        return _Response({"id": f"id-{next(counter)}"})

    monkeypatch.setattr(instagram_poster.requests, "post", post)
    monkeypatch.setattr(instagram_poster.requests, "get", lambda *a, **k: _Response({"status_code": "FINISHED"}))
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _s: None)
    with pytest.raises(instagram_poster.InstagramAPIError):
        instagram_poster.post_carousel_to_instagram_graph_api(URLS, "caption", "acct", "tok", location_id="1081691")
    assert all("location_id" in p for p in sent if p.get("media_type") == "CAROUSEL")


def test_tagged_parent_that_ends_in_error_is_rebuilt_without_location(monkeypatch):
    sent = []
    counter = iter(range(1000))

    def post(*args, **kwargs):
        sent.append(dict(kwargs.get("data") or {}))
        return _Response({"id": f"id-{next(counter)}"})

    def get(url, **kwargs):
        tagged_parent = any(p.get("location_id") for p in sent) and url.endswith("/id-4") and len(sent) == 5
        return _Response({"status_code": "ERROR" if tagged_parent else "FINISHED"})

    monkeypatch.setattr(instagram_poster.requests, "post", post)
    monkeypatch.setattr(instagram_poster.requests, "get", get)
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _s: None)
    assert instagram_poster.post_carousel_to_instagram_graph_api(URLS, "caption", "acct", "tok", location_id="1081691")
    parents = [p for p in sent if p.get("media_type") == "CAROUSEL"]
    assert "location_id" in parents[0] and "location_id" not in parents[1]
