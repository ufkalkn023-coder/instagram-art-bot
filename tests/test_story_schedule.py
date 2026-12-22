import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from botocore.exceptions import ClientError
from PIL import Image

from scripts import story_schedule as cli
from src import instagram_poster, story_schedule as schedule
from src.instagram_stories import StoryError
from src.publication_state import StateConfiguration
from tests.test_instagram_stories import META_ANSWERS, answer_media_publish

T0 = datetime(2026, 12, 21, 14, tzinfo=timezone.utc)


class FakeR2:
    def __init__(self):
        self.objects = {}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType, IfNoneMatch=None):
        if IfNoneMatch == "*" and Key in self.objects:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.objects[Key] = Body

    def generate_presigned_url(self, operation, Params, ExpiresIn):
        return "https://signed.example/" + Params["Key"]


def jpeg(color, size=(1080, 1920)):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def write_plan(folder, times, images=None):
    folder.mkdir(exist_ok=True)
    rows = []
    for index, at in enumerate(times):
        image = (images or {}).get(index) or jpeg((index * 20, 60, 60))
        (folder / f"work_{index}.jpg").write_bytes(image)
        rows.append({"id": f"work_{index}", "at": at.isoformat(), "title": f"Work {index}",
                     "sha256": hashlib.sha256(image).hexdigest()})
    path = folder / "plan.json"
    path.write_text(json.dumps(rows))
    return path


@pytest.fixture
def store():
    return schedule.StoryStore(StateConfiguration("account", "state", "key", "secret"), FakeR2())


@pytest.fixture
def stored(tmp_path, store):
    path = write_plan(tmp_path / "plan", [T0, T0 + timedelta(hours=5), T0 + timedelta(hours=11)])
    assert schedule.upload_plan(path, schedule.plan_code(path.read_bytes()), store) == 3
    return store


@pytest.fixture
def meta(monkeypatch):
    state = {"outcome": "media-1", "posts": []}

    def post(url, account_id, access_token, before_publish=None):
        if isinstance(state.get("early"), Exception):
            raise state["early"]
        try:
            before_publish("container-1", ())
        except Exception as error:
            raise instagram_poster.InstagramPrePublishBoundaryError("claim failed") from error
        state["posts"].append(url)
        if isinstance(state["outcome"], Exception):
            raise state["outcome"]
        return state["outcome"]
    monkeypatch.setattr(instagram_poster, "post_story_to_instagram_graph_api", post)
    return state


def run(store, now, **options):
    return schedule.publish_due(store, now, account_id="1", access_token="t", **options)


def test_each_story_is_posted_once_however_often_the_job_runs(stored, meta):
    for minutes in range(-60, 24 * 60, 10):
        run(stored, T0 + timedelta(minutes=minutes))
    assert len(meta["posts"]) == len(set(meta["posts"])) == 3


def test_nothing_is_posted_early_or_more_than_three_hours_late(stored, meta):
    assert run(stored, T0 - timedelta(seconds=1)) is None
    assert run(stored, T0 + timedelta(hours=3)) is None
    assert meta["posts"] == []
    assert [state for _, state in schedule.plan_status(stored, T0 + timedelta(hours=3))] == [
        "missed", "waiting", "waiting"]


def test_two_runs_at_the_same_moment_post_one_story(stored, meta, monkeypatch):
    run(stored, T0)
    monkeypatch.setattr(schedule.StoryStore, "result", lambda self, story: None)  # stale read of a second run
    with pytest.raises(instagram_poster.InstagramPrePublishBoundaryError):
        run(stored, T0)
    assert len(meta["posts"]) == 1


@pytest.mark.parametrize("error, state", [
    (instagram_poster.InstagramPublishAmbiguousError("timeout"), "unknown"),
    (instagram_poster.InstagramAPIError("refused"), "failed"),
    (RuntimeError("process died"), "publishing"),
])
def test_after_the_claim_a_story_is_never_tried_again(stored, meta, error, state):
    meta["outcome"] = error
    with pytest.raises(type(error)):
        run(stored, T0)
    meta["outcome"] = "media-2"
    assert run(stored, T0 + timedelta(minutes=30)) is None
    assert len(meta["posts"]) == 1
    assert schedule.plan_status(stored, T0)[0][1] == state


@META_ANSWERS
def test_a_scheduled_story_that_may_be_live_is_recorded_as_unknown(stored, monkeypatch, status, error, state):
    answer_media_publish(monkeypatch, status, error)
    with pytest.raises(instagram_poster.InstagramAPIError):
        run(stored, T0)
    assert schedule.plan_status(stored, T0)[0][1] == state


def test_an_error_before_the_claim_is_tried_again_by_the_next_run(stored, meta):
    meta["early"] = instagram_poster.InstagramAPIError("container refused")
    with pytest.raises(instagram_poster.InstagramAPIError):
        run(stored, T0)
    meta["early"] = None
    assert run(stored, T0 + timedelta(minutes=30))[1] == "media-1"


def test_an_unreadable_result_stops_the_run_instead_of_counting_as_unposted(stored, meta, monkeypatch):
    def denied(Bucket, Key):
        if "results" in Key:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        return FakeR2.get_object(stored.client, Bucket, Key)
    monkeypatch.setattr(stored.client, "get_object", denied)
    with pytest.raises(StoryError, match="AccessDenied"):
        run(stored, T0)
    assert meta["posts"] == []


def test_a_swapped_image_is_not_posted(stored, meta):
    for key in [key for key in stored.client.objects if key.startswith(schedule.IMAGE_PREFIX)]:
        stored.client.objects[key] = jpeg((1, 2, 3))
    with pytest.raises(StoryError, match="not the approved one"):
        run(stored, T0)
    assert meta["posts"] == []


def test_a_dry_run_posts_and_records_nothing(stored, meta):
    before = dict(stored.client.objects)
    story, media_id = run(stored, T0, dry_run=True)
    assert (story.work_id, media_id) == ("work_0", None)
    assert meta["posts"] == [] and stored.client.objects == before


def test_no_plan_means_nothing_to_do(store, meta):
    assert run(store, T0) is None


def test_upload_needs_the_code_of_this_plan_and_the_planned_images(tmp_path, store):
    path = write_plan(tmp_path / "plan", [T0])
    with pytest.raises(StoryError, match="approval code"):
        schedule.upload_plan(path, "00000000", store)
    (tmp_path / "plan" / "work_0.jpg").write_bytes(jpeg((9, 9, 9)))
    with pytest.raises(StoryError, match="not the approved one"):
        schedule.upload_plan(path, schedule.plan_code(path.read_bytes()), store)
    assert store.client.objects == {}


def test_upload_refuses_an_image_of_the_wrong_size(tmp_path, store):
    path = write_plan(tmp_path / "plan", [T0], {0: jpeg((9, 9, 9), (1080, 1350))})
    with pytest.raises(StoryError, match="1080x1920"):
        schedule.upload_plan(path, schedule.plan_code(path.read_bytes()), store)


@pytest.mark.parametrize("change", [
    {"at": "2026-12-21T09:00:00"}, {"id": "../x"}, {"sha256": "abc"}, {"at": None}])
def test_a_malformed_plan_is_refused(change):
    row = {"id": "a", "at": T0.isoformat(), "sha256": "0" * 64, "title": "A", **change}
    with pytest.raises(StoryError):
        schedule.parse_plan(json.dumps([row]).encode())


def test_two_stories_at_the_same_moment_are_refused_across_time_zones():
    row = {"id": "a", "at": T0.isoformat(), "sha256": "0" * 64, "title": "A"}
    other = {**row, "id": "b", "at": T0.astimezone(timezone(timedelta(hours=-5))).isoformat()}
    with pytest.raises(StoryError, match="same time"):
        schedule.parse_plan(json.dumps([row, other]).encode())


def test_run_refuses_a_pretended_time_without_dry_run(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert cli.main(["run", "--now", "2026-12-21T14:00:00+00:00"]) == 1
    assert "--dry-run" in capsys.readouterr().err


def test_the_workflow_is_off_by_default_and_runs_one_at_a_time():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/instagram_stories.yml"
    workflow = yaml.safe_load(path.read_text())
    job = workflow["jobs"]["publish-due-story"]
    assert job["if"] == "vars.ARTFOLIO_STORY_SCHEDULE_ENABLED == 'true'"
    assert workflow["concurrency"] == {"group": "instagram-stories", "cancel-in-progress": False}
    assert workflow["permissions"] == {"contents": "read"}
