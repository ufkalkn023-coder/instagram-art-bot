"""The reach lines of the daily report: Reels, Stories and the follower split."""
from datetime import datetime, timedelta, timezone

import pytest

from src import reach_report, story_insights
from src.feed_daily_report import build_daily_report, render_daily_markdown

NOW = datetime(2026, 12, 24, 5, 10, tzinfo=timezone.utc)


def reel(number, hours, **extra):
    return {"reel_id": f"reel-{number}", "instagram_media_id": str(number), "match_method": "account_media",
            "title": f"Reel {number}", "permalink": f"https://www.instagram.com/reel/{number}/",
            "published_at": (NOW - timedelta(hours=hours)).isoformat(), "matched_at": NOW.isoformat(), **extra}


def snapshot(number, age, metrics, published_hours):
    captured = NOW - timedelta(hours=published_hours - age)
    return {"media_id": str(number), "publication_id": f"reel-{number}", "target_age_hours": 6, "metrics": metrics,
            "captured_at": captured.isoformat(), "actual_age_hours": age}


def lines(reels, snapshots=(), checked=NOW - timedelta(hours=2)):
    document = {"schema_version": 1, "associations": reels, **({"media_checked_at": checked.isoformat()} if checked else {})}
    return reach_report.reel_lines(document, snapshots, NOW)


def test_a_reel_shows_its_newest_numbers_and_their_age():
    metrics = {"reach": 120, "views": 180, "ig_reels_avg_watch_time": 6240, "saved": 3, "shares": 1, "likes": 9}
    found = lines([reel(1, 15)], [snapshot(1, 1.2, {"reach": 9}, 15), snapshot(1, 7.1, metrics, 15),
                                  snapshot(2, 7.1, {"reach": 999}, 15)])
    assert found == ["- Reel: [Reel 1](https://www.instagram.com/reel/1/), 7. saatte erişim 120, görüntülenme 180, "
                     "ort. izleme 6.2 sn, kaydetme 3, paylaşım 1."]


def test_missing_reel_metrics_are_left_out_not_shown_as_zero():
    assert lines([reel(1, 15)], [snapshot(1, 7, {"views": 5, "follows": 2}, 15)]) == [
        "- Reel: [Reel 1](https://www.instagram.com/reel/1/), 7. saatte görüntülenme 5, takip 2."]
    assert lines([reel(1, 2)], [snapshot(1, 1, {}, 2)]) == [
        "- Reel: [Reel 1](https://www.instagram.com/reel/1/), henüz ölçüm yok."]


def test_watch_time_is_shown_only_when_its_unit_is_certain():
    # Meta does not document the unit. A thousand or more cannot be seconds for a Reel.
    assert "izleme" not in lines([reel(1, 15)], [snapshot(1, 7, {"views": 5, "ig_reels_avg_watch_time": 8}, 15)])[0]


def test_yesterdays_reels_and_those_before_appear_newest_first_and_older_ones_do_not():
    found = lines([reel(1, 40), reel(2, 10), reel(3, 49)])
    assert [line.split("]")[0] for line in found] == ["- Reel: [Reel 2", "- Reel: [Reel 1"]
    many = lines([reel(n, n) for n in range(1, 9)])
    assert len(many) == reach_report.MAX_REELS + 1 and many[-1] == "- … ve 4 Reel daha."
    assert lines([]) == ["- Reel: son 48 saatte paylaşılmadı."]


def test_a_caption_cannot_break_the_report_or_mention_anybody():
    line = lines([reel(1, 3, title="Look at [this](x) @someone | *now*")])[0]
    assert "@" not in line and "](x)" not in line and "|" not in line


@pytest.mark.parametrize("checked, said", [(NOW - timedelta(hours=23), False), (NOW - timedelta(hours=25), True), (None, True)])
def test_a_reel_list_nobody_could_read_for_a_day_is_a_problem(checked, said):
    # The list went unread from 2026-11-23 and every report looked normal.
    document = {"schema_version": 1, "associations": [], **({"media_checked_at": checked.isoformat()} if checked else {})}
    assert bool(reach_report.reel_list_problem(document, NOW)) is said


class Storage:
    def __init__(self, broken=False):
        self.broken = broken

    def load_associations(self):
        if self.broken:
            raise RuntimeError("R2 is down")
        return {"schema_version": 1, "associations": [reel(1, 3)], "media_checked_at": NOW.isoformat()}, "e"

    def load_all_snapshots(self):
        return []


class State:
    def read(self, key):
        return b'{"schema_version": 1, "status": "no_split", "days": []}'


def test_one_unreadable_part_never_costs_the_others_or_the_report(monkeypatch):
    monkeypatch.setattr(story_insights, "daily_lines", lambda now, store: (_ for _ in ()).throw(ValueError("malformed")))
    reach = reach_report.reach_section(NOW, storage=lambda: Storage(broken=True), state=State)
    assert reach["lines"] == ["- Reel ölçümleri okunamadı (RuntimeError).", "- Story ölçümleri okunamadı (ValueError).",
                              "- Erişim ayrımı: Meta bu hesap için takipçi / takipçi olmayan ayrımını döndürmedi."]

    def no_storage():
        raise RuntimeError("no credentials")
    assert len(reach_report.reach_section(NOW, storage=no_storage, state=no_storage)["lines"]) == 3


def test_the_daily_report_carries_the_reach_lines_and_the_problem(monkeypatch):
    monkeypatch.setattr(story_insights, "daily_lines", lambda now, store: ["- Story, son 24 saat: x."])
    reach = reach_report.reach_section(NOW, storage=Storage, state=State)
    assert reach["problems"] == []
    options = dict(now=NOW, history=[], stock={}, production=None, brake=None, schedule={"status": "READY"})
    text = render_daily_markdown(build_daily_report(**options, reach=reach))
    assert "- Reel: [Reel 1](https://www.instagram.com/reel/1/), henüz ölçüm yok.\n- Story, son 24 saat: x." in text
    stale = build_daily_report(**options, reach={"lines": [], "problems": ["Reel listesi okunamadı."]})
    assert "Reel listesi okunamadı." in stale["problems"]
    assert "Reel" not in render_daily_markdown(build_daily_report(**options))


def test_from_metas_answers_to_the_report_line(monkeypatch, capsys):
    """The real collector script, client and storage; only HTTP and R2 are in memory."""
    import io
    import sys

    from botocore.exceptions import ClientError

    from scripts import collect_insights
    from src import instagram_insights, story_schedule
    from src.insights_storage import InsightsStorage
    from src.publication_state import StateConfiguration

    posted = datetime.now(timezone.utc) - timedelta(hours=26)

    class R2:
        objects = {"posted_history.json": b'{"publications": []}'}

        def get_object(self, Bucket, Key):
            if Key not in self.objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            return {"Body": io.BytesIO(self.objects[Key]), "ETag": '"1"'}

        def put_object(self, Bucket, Key, Body, **_):
            self.objects[Key] = Body

        def list_objects_v2(self, **_):
            return {"Contents": [{"Key": key} for key in self.objects], "IsTruncated": False}

    class Answer:
        headers: dict = {}

        def __init__(self, payload, status=200):
            self.payload, self.status_code = payload, status

        def json(self):
            return self.payload

    def get(url, params, timeout):
        if url.endswith("/42/media"):
            return Answer({"data": [
                {"id": "900", "media_type": "VIDEO", "media_product_type": "REELS", "caption": "A swan at war.\nMore.",
                 "permalink": "https://www.instagram.com/reel/900/", "timestamp": posted.strftime("%Y-%m-%dT%H:%M:%S+0000")},
                {"id": "901", "media_type": "CAROUSEL_ALBUM", "media_product_type": "FEED", "timestamp": "2026-12-22T10:00:00+0000"}]})
        if url.endswith("/900/insights"):
            names = params["metric"].split(",")
            if "follows" in names or "profile_visits" in names:  # documented for posts and Stories, not Reels
                return Answer({"error": {"code": 100, "message": "(#100) not available for this media"}}, 400)
            values = {"reach": 71, "views": 93, "ig_reels_avg_watch_time": 5400, "saved": 2, "shares": 1}
            return Answer({"data": [{"name": name, "values": [{"value": values[name]}]} for name in names if name in values]})
        return Answer({"data": []})

    monkeypatch.delenv("CLOUDFLARE_STATE_R2_BUCKET_NAME", raising=False)
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "42")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "secret")
    monkeypatch.setattr(instagram_insights.requests, "get", get)
    monkeypatch.setattr(collect_insights, "load_keychain_credentials", lambda profile: {})
    monkeypatch.setattr(collect_insights, "active_collector_r2_credential_matches_audit_profile", lambda: False)
    storage = InsightsStorage(R2(), "bucket")
    monkeypatch.setattr(collect_insights, "InsightsStorage", lambda: storage)
    state = story_schedule.StoryStore(StateConfiguration("account", "state", "key", "secret"), R2())
    monkeypatch.setattr(story_schedule, "StoryStore", lambda: state)
    monkeypatch.setattr(sys, "argv", ["collect_insights.py"])
    monkeypatch.setattr(story_insights, "daily_lines", lambda now, store: [])

    assert collect_insights.main() == 0
    log = capsys.readouterr().out
    assert "media_discovered=1" in log and "matched_new=1" in log and "reach_split=no_split" in log
    assert "71" not in log and "93" not in log  # the log is public

    reach = reach_report.reach_section(datetime.now(timezone.utc), storage=lambda: storage, state=lambda: state)
    assert reach["lines"][0] == ("- Reel: [A swan at war.](https://www.instagram.com/reel/900/), 26. saatte erişim 71, "
                                 "görüntülenme 93, ort. izleme 5.4 sn, kaydetme 2, paylaşım 1.")
    assert reach["problems"] == []
