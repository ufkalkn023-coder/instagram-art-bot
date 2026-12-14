"""Follower activity: Meta's online_followers metric, archived and ranked by local hour."""
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from src import follower_activity as fa
from src.insights_storage import FOLLOWER_ACTIVITY_OBJECT_KEY, InsightsStorage, InsightsStorageError
from src.instagram_insights import InstagramInsightsClient, InstagramInsightsPermissionError

UTC = timezone.utc


def _payload(days):
    """Meta shape: Pacific days end at 08:00 UTC in winter; hour keys count from the day start."""
    return {"data": [{"name": "online_followers", "period": "lifetime", "values": [
        {"value": hours, "end_time": end} for end, hours in days]}]}


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.payload = payload
        self.headers = {}

    def json(self):
        return self.payload


class FakeS3:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.put_calls = []

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key].encode()), "ETag": '"etag-1"'}

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        self.objects[kwargs["Key"]] = kwargs["Body"].decode()


def test_parse_turns_pacific_hours_into_utc_hours():
    days = fa.parse_online_followers(_payload([("2026-12-10T08:00:00+0000", {"0": 5, "13": 40, "23": 7})]))
    assert days == [{"end_time": "2026-12-10T08:00:00Z", "hours_utc": {"8": 5, "21": 40, "7": 7}}]


def test_empty_values_below_100_followers_give_no_days():
    assert fa.parse_online_followers(_payload([("2026-12-10T08:00:00+0000", {})])) == []
    assert fa.parse_online_followers({"data": []}) == []
    assert fa.parse_online_followers({"error": {"message": "x"}}) == []


def test_bad_hour_keys_and_counts_are_ignored():
    days = fa.parse_online_followers(_payload([("2026-12-10T08:00:00+0000",
                                                {"24": 1, "x": 2, "1": -3, "2": True, "3": 9})]))
    assert days == [{"end_time": "2026-12-10T08:00:00Z", "hours_utc": {"11": 9}}]


def test_merge_keeps_newest_report_per_day_and_ages_out_old_days():
    now = datetime(2026, 12, 14, tzinfo=UTC)
    archive = {"schema_version": 1, "fetched_at": None,
               "days": [{"end_time": "2026-12-10T08:00:00Z", "hours_utc": {"0": 1}}]}
    merged = fa.merge_days(archive, [{"end_time": "2026-12-10T08:00:00Z", "hours_utc": {"0": 9}},
                                     {"end_time": "2026-12-11T08:00:00Z", "hours_utc": {"0": 2}}], now, keep_days=1)
    assert merged["days"] == [{"end_time": "2026-12-11T08:00:00Z", "hours_utc": {"0": 2}}]
    assert merged["fetched_at"] == "2026-12-14T00:00:00Z"
    assert fa.validate_archive(merged) == merged


def test_profile_ranks_istanbul_hours_and_best_slots_keep_a_gap():
    days = [{"end_time": f"2026-12-{d:02d}T08:00:00Z", "hours_utc": {"18": 90, "6": 60, "12": 50, "19": 85, "0": 10}}
            for d in range(1, 11)]
    profile = fa.hour_profile(days, "Europe/Istanbul")
    assert profile[0] == {"hour": 21, "average": 90.0, "days": 10}  # 18 UTC is 21 in Istanbul
    assert fa.best_slots(profile, 3) == [9, 15, 21]  # 22 is too close to 21
    assert "21:00" in fa.format_profile(profile)
    assert fa.format_profile([]).startswith("No follower activity yet")


def test_client_reads_the_account_metric_with_one_get():
    calls = []

    class Session:
        def get(self, url, params, timeout):
            calls.append((url, params))
            return FakeResponse(200, _payload([("2026-12-10T08:00:00+0000", {"1": 3})]))

    result = InstagramInsightsClient("secret-token", Session()).fetch_online_followers("17841400000000000")
    assert calls[0][0].endswith("/17841400000000000/insights")
    assert calls[0][1]["metric"] == "online_followers" and calls[0][1]["period"] == "lifetime"
    assert result.days == ({"end_time": "2026-12-10T08:00:00Z", "hours_utc": {"9": 3}},) and result.api_calls == 1


def test_client_raises_permission_errors():
    class Session:
        def get(self, url, params, timeout):
            return FakeResponse(403, {"error": {"code": 10, "message": "needs instagram_manage_insights"}})

    with pytest.raises(InstagramInsightsPermissionError):
        InstagramInsightsClient("secret-token", Session()).fetch_online_followers("17841400000000000")


class FakeClient:
    def __init__(self, days):
        self.days = days
        self.calls = 0

    def fetch_online_followers(self):
        self.calls += 1
        from src.instagram_insights import OnlineFollowersResponse
        return OnlineFollowersResponse(days=tuple(self.days), api_calls=1)


def test_collect_fetches_once_a_day_and_writes_conditionally():
    s3 = FakeS3()
    storage = InsightsStorage(s3_client=s3, bucket_name="b")
    client = FakeClient([{"end_time": "2026-12-10T08:00:00Z", "hours_utc": {"9": 3}}])
    now = datetime(2026, 12, 14, 12, tzinfo=UTC)
    first = fa.collect(storage, client, now)
    assert first == {"status": "fetched", "days": 1, "new_days": 1, "api_calls": 1}
    assert s3.put_calls[0]["IfNoneMatch"] == "*" and s3.put_calls[0]["Key"] == FOLLOWER_ACTIVITY_OBJECT_KEY
    assert fa.collect(storage, client, now + timedelta(hours=5))["status"] == "not_due" and client.calls == 1
    again = fa.collect(storage, client, now + timedelta(hours=21))
    assert again["status"] == "fetched" and again["new_days"] == 0 and s3.put_calls[1]["IfMatch"] == "etag-1"


def test_collect_records_no_data_so_it_waits_a_day():
    storage = InsightsStorage(s3_client=FakeS3(), bucket_name="b")
    now = datetime(2026, 12, 14, tzinfo=UTC)
    assert fa.collect(storage, FakeClient([]), now)["status"] == "no_data"
    assert fa.collect(storage, FakeClient([]), now + timedelta(hours=1))["status"] == "not_due"


def test_malformed_archive_fails_closed():
    storage = InsightsStorage(s3_client=FakeS3({FOLLOWER_ACTIVITY_OBJECT_KEY: json.dumps({"schema_version": 9})}),
                              bucket_name="b")
    with pytest.raises(InsightsStorageError):
        storage.load_follower_activity()
