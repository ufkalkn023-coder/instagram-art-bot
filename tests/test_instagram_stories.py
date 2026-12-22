import json
import sqlite3
from contextlib import contextmanager
from dataclasses import replace

import pytest
from botocore.exceptions import ConnectionClosedError
from PIL import Image, ImageChops

from scripts import story as cli
from src import instagram_poster, instagram_stories as stories, r2_media
from tests.test_instagram_poster import FakeResponse

WORK = stories.Work("smk_1", "Evening in the Drawing Room", "Vilhelm Hammershøi", "1891",
                    "Statens Museum for Kunst", "PDM-1.0", "https://example.org/1.jpg")


def picture(tmp_path, size, color=(120, 90, 60)):
    path = tmp_path / "work.png"
    Image.new("RGB", size, color).save(path)
    return path


def painted_box(canvas, color):
    """Bounding box of the pixels that carry the work's flat colour."""
    mask = Image.new("L", canvas.size)
    mask.putdata([255 if pixel == color else 0 for pixel in canvas.getdata()])
    return mask.getbbox()


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "library.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE normalized_artworks (canonical_id, title, artist_name, creation_date, "
                   "museum_name, image_license, image_url, archive_tier, curator_score)")
        db.executemany("INSERT INTO normalized_artworks VALUES (?,?,?,?,?,?,?,?,?)", [
            ("smk_1", "Evening", "Vilhelm Hammershøi", "1891", "SMK", "PDM-1.0", "u", "publish_ready", 5),
            ("smk_2", "Evening", "Vilhelm Hammershøi", "1904", "SMK", "PDM-1.0", "u", "research_only", 9),
            ("x_3", "Evening", "Someone", None, "X", "CC-BY-4.0", "u", "publish_ready", 1),
        ])
    return path


# --- library

def test_search_ignores_accents_and_leaves_out_works_that_are_not_publish_ready(library):
    assert [work.canonical_id for work in stories.search_works(library, "HAMMERSHOI evening")] == ["smk_1"]


def test_load_refuses_works_outside_the_publishable_library(library):
    assert stories.load_work(library, "smk_1").artist == "Vilhelm Hammershøi"
    with pytest.raises(stories.StoryError, match="not a publish-ready"):
        stories.load_work(library, "smk_2")
    with pytest.raises(stories.StoryError, match="licence"):
        stories.load_work(library, "x_3")


# --- render

@pytest.mark.parametrize("size", [(1600, 1290), (1648, 2048), (2800, 1123), (900, 2600), (2000, 2000)])
def test_the_whole_work_stays_uncropped_inside_the_safe_area(tmp_path, size):
    color = (200, 150, 90)
    canvas = stories.render_story(picture(tmp_path, size, color), WORK)
    left, top, right, bottom = painted_box(canvas, color)
    assert canvas.size == (1080, 1920)
    assert top >= stories.SAFE_TOP and bottom <= 1920 - stories.SAFE_BOTTOM
    assert (right - left) / (bottom - top) == pytest.approx(size[0] / size[1], rel=0.01)


def test_no_label_pixel_enters_the_areas_instagram_covers(tmp_path):
    long = replace(WORK, title="A View of the Harbour with Many Ships and a Distant Town at Dusk in Winter")
    canvas = stories.render_story(picture(tmp_path, (1600, 2400)), long)
    ground = canvas.getpixel((0, 0))
    for box in ((0, 0, 1080, stories.SAFE_TOP), (0, 1920 - stories.SAFE_BOTTOM, 1080, 1920)):
        assert canvas.crop(box).getcolors() == [((box[2] - box[0]) * (box[3] - box[1]), ground)]


@pytest.mark.parametrize("title", ["Still Life with Asparagus and Red Currants", "Evening",
                                   "A View of the Harbour with Many Ships and a Distant Town at Dusk"])
@pytest.mark.parametrize("size", [(1165, 1600), (1648, 2048), (2586, 3400)])
def test_the_label_starts_at_the_left_edge_of_a_tall_work(tmp_path, size, title):
    color = (200, 150, 90)
    canvas = stories.render_story(picture(tmp_path, size, color), replace(WORK, title=title))
    left, _, _, bottom = painted_box(canvas, color)
    ground = Image.new("RGB", (1080, 1920 - bottom), canvas.getpixel((0, 0)))
    ink = ImageChops.difference(canvas.crop((0, bottom, 1080, 1920)), ground).getbbox()
    assert left <= ink[0] <= left + 8 and ink[2] <= 1080 - stories.MARGIN


def test_a_nearly_full_width_work_keeps_the_margins(tmp_path):
    color = (200, 150, 90)
    left, _, right, _ = painted_box(stories.render_story(picture(tmp_path, (2000, 1990), color), WORK), color)
    assert right - left in (1080, 1080 - 2 * stories.MARGIN)


def test_a_dark_work_gets_a_lighter_ground_that_still_carries_the_label():
    dark = stories.ground_color(Image.new("RGB", (100, 100), (40, 36, 30)))
    light = stories.ground_color(Image.new("RGB", (100, 100), (180, 170, 150)))
    assert max(light) == stories.DARK_GROUND and max(dark) == stories.LIGHTER_GROUND

    def relative(color):
        return stories._luminance(tuple(
            c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in color)))
    for ink in (stories.INK, stories.INK_SOFT):
        assert (relative(ink) + 0.05) / (relative((stories.LIGHTER_GROUND,) * 3) + 0.05) >= 4.5


def test_a_small_image_is_refused_instead_of_enlarged(tmp_path):
    with pytest.raises(stories.StoryError, match="too small"):
        stories.render_story(picture(tmp_path, (600, 500)), WORK)


def test_label_drops_em_dashes_and_refuses_text_the_font_cannot_draw():
    rows = stories._label(replace(WORK, title="Venice — Evening"))
    assert "—" not in " ".join(row[0] for row in rows)
    with pytest.raises(stories.StoryError, match="no glyph"):
        stories._label(replace(WORK, title="雪景"))
    with pytest.raises(stories.StoryError, match="--title"):
        stories._label(replace(WORK, title="Scenes from a very long story " * 8))


# --- publish

@pytest.fixture
def draft(tmp_path):
    path, code = stories.save_draft(Image.new("RGB", (1080, 1920), (50, 50, 50)), WORK, tmp_path / "drafts")
    return path, code


@pytest.fixture
def ledger(tmp_path):
    return stories.Ledger(tmp_path / "stories" / "ledger.jsonl")


@pytest.fixture
def meta(monkeypatch):
    """Stands in for staging and the Graph API; ``outcome`` is the media id or the error raised."""
    state = {"outcome": "media-1", "posts": 0}

    @contextmanager
    def staged(_path):
        yield "https://signed.example/story.jpg"

    def post(url, account_id, access_token, before_publish=None):
        before_publish("container-1", ())
        state["posts"] += 1
        if isinstance(state["outcome"], Exception):
            raise state["outcome"]
        return state["outcome"]

    monkeypatch.setattr(stories, "staged_image", staged)
    monkeypatch.setattr(instagram_poster, "post_story_to_instagram_graph_api", post)
    return state


def publish(draft, ledger, **options):
    path, code = draft
    return stories.publish_story(path, options.pop("confirm", code), ledger,
                                 account_id="1", access_token="t", **options)


def states(ledger):
    return [row["state"] for row in ledger.rows()]


def test_publish_records_the_attempt_before_the_result(draft, ledger, meta):
    assert publish(draft, ledger) == "media-1"
    assert states(ledger) == ["publishing", "published"]


def test_nothing_is_posted_without_the_code_of_this_exact_image(draft, ledger, meta):
    for wrong in ("", "00000000", draft[1][:4]):
        with pytest.raises(stories.StoryError, match="approval code"):
            publish(draft, ledger, confirm=wrong)
    draft[0].write_bytes(draft[0].read_bytes() + b"x")
    with pytest.raises(stories.StoryError, match="changed after"):
        publish(draft, ledger)
    assert meta["posts"] == 0 and ledger.rows() == []


def test_a_repeat_needs_again(draft, ledger, meta):
    publish(draft, ledger)
    with pytest.raises(stories.StoryError, match="--again"):
        publish(draft, ledger)
    publish(draft, ledger, again=True)
    assert meta["posts"] == 2


def test_an_unknown_outcome_blocks_even_a_forced_repeat_until_meta_settles_it(draft, ledger, meta, monkeypatch):
    meta["outcome"] = instagram_poster.InstagramPublishAmbiguousError("timeout")
    with pytest.raises(instagram_poster.InstagramPublishAmbiguousError):
        publish(draft, ledger)
    for again in (False, True):
        with pytest.raises(stories.StoryError, match="status"):
            publish(draft, ledger, again=again)
    assert meta["posts"] == 1

    monkeypatch.setattr(instagram_poster, "get_container_status", lambda container, token: "FINISHED")
    assert [row["canonical_id"] for row in stories.resolve_unknown(ledger, "t")] == ["smk_1"]
    monkeypatch.setattr(instagram_poster, "get_container_status", lambda container, token: "PUBLISHED")
    assert stories.resolve_unknown(ledger, "t") == []
    assert ledger.last()["smk_1"]["state"] == "published"


def test_a_crash_after_the_attempt_was_recorded_also_blocks(draft, ledger, meta):
    meta["outcome"] = RuntimeError("process died")
    with pytest.raises(RuntimeError):
        publish(draft, ledger)
    with pytest.raises(stories.StoryError, match="status"):
        publish(draft, ledger)


def test_a_definite_refusal_can_be_tried_again(draft, ledger, meta):
    meta["outcome"] = instagram_poster.InstagramAPIError("refused")
    with pytest.raises(instagram_poster.InstagramAPIError):
        publish(draft, ledger)
    meta["outcome"] = "media-2"
    assert publish(draft, ledger) == "media-2"


META_ANSWERS = pytest.mark.parametrize("status, error, state", [
    (400, {"code": 4, "error_subcode": 2207051}, "unknown"),
    (403, {"code": 4, "error_subcode": 2207051}, "unknown"),
    (429, {"code": 190}, "unknown"),
    (400, {"code": 9, "error_subcode": 2207042}, "failed"),
])


def answer_media_publish(monkeypatch, status, error):
    """The real client; only ``media_publish`` answers with an error."""
    monkeypatch.setattr(instagram_poster.requests, "post", lambda url, **_: (
        FakeResponse(status, {"error": error}) if url.endswith("/media_publish")
        else FakeResponse(200, {"id": "container-1"})))
    monkeypatch.setattr(instagram_poster.requests, "get", lambda *_, **__: FakeResponse(200, {"status_code": "FINISHED"}))


@META_ANSWERS
def test_a_story_that_may_be_live_is_recorded_as_unknown(draft, ledger, monkeypatch, status, error, state):
    @contextmanager
    def staged(path):
        yield "https://signed.example/story.jpg"

    monkeypatch.setattr(stories, "staged_image", staged)
    answer_media_publish(monkeypatch, status, error)
    with pytest.raises(instagram_poster.InstagramAPIError):
        publish(draft, ledger)
    assert states(ledger) == ["publishing", state]


def test_two_publishers_cannot_run_at_once(draft, ledger, meta):
    with ledger.exclusive(), pytest.raises(stories.StoryError, match="right now"):
        publish(draft, ledger)
    assert meta["posts"] == 0


# --- staging

class FakeR2:
    def __init__(self):
        self.objects = {}
        self.keys = []

    def upload_file(self, path, bucket, key, ExtraArgs):
        with open(path, "rb") as handle:
            self.objects[key] = handle.read()
        self.keys.append(key)

    def generate_presigned_url(self, operation, Params, ExpiresIn):
        return f"https://signed.example/{Params['Key']}"

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)


@pytest.fixture
def r2(monkeypatch):
    client = FakeR2()
    monkeypatch.setattr(r2_media, "_load_configuration", lambda **_: r2_media._R2MediaConfiguration(
        "account", "key", "secret", "bucket", None))
    monkeypatch.setattr(r2_media, "_get_s3_client", lambda *_: client)

    class Response:
        def __init__(self, key):
            self.content = client.objects[key]
            self.status_code = 200
            self.headers = {"Content-Type": "image/jpeg"}
    monkeypatch.setattr(stories.requests, "get", lambda url, timeout: Response(url.split("example/", 1)[1]))
    return client


def test_staged_files_stay_out_of_the_feed_prefixes_and_are_always_deleted(draft, r2):
    with pytest.raises(RuntimeError), stories.staged_image(draft[0]):
        assert len(r2.objects) == 1
        raise RuntimeError("publish failed")
    assert r2.objects == {}
    assert not r2.keys[0].startswith((r2_media.OWNED_MEDIA_ROOT, r2_media.REEL_OWNED_MEDIA_ROOT))


def test_a_failed_upload_posts_nothing_and_leaves_no_attempt_behind(draft, ledger, r2, monkeypatch):
    def broken(*_args, **_options):
        raise ConnectionClosedError(endpoint_url="https://r2.example")
    monkeypatch.setattr(r2, "upload_file", broken)
    monkeypatch.setattr(instagram_poster, "post_story_to_instagram_graph_api",
                        lambda *a, **k: pytest.fail("must not reach Instagram"))
    with pytest.raises(stories.StoryError, match="nothing was posted"):
        publish(draft, ledger)
    assert ledger.rows() == []


# --- command line

def test_render_command_posts_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.stories, "load_work", lambda db, work_id: WORK)
    monkeypatch.setattr(cli, "_local_image", lambda root, work: picture(tmp_path, (1600, 1290)))
    monkeypatch.setattr(cli, "_credentials", lambda: pytest.fail("render must not read credentials"))
    assert cli.main(["--data-root", str(tmp_path), "render", "smk_1", "--title", "Evening"]) == 0
    code = capsys.readouterr().out.split("confirm: ")[1].strip()
    record = json.loads((tmp_path / "output" / "stories" / "smk_1.json").read_text())
    assert record["sha256"].startswith(code) and record["work"]["title"] == "Evening"


def test_publish_command_requires_the_confirm_code(tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["--data-root", str(tmp_path), "publish", "smk_1"])
