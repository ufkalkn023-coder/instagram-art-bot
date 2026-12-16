"""Seed groups for work-first topics (src/work_first.py, backlog #298)."""
import random

from src.work_first import choose_groups, eligible_groups, group_works, normal_value


def _records(n, *, artists=6, museums=3, prefix="w"):
    return {f"{prefix}{i}": {"artist": f"Artist {i % artists}", "museum": f"Museum {i % museums}"} for i in range(n)}


def test_normal_value_drops_generic_and_institution_values():
    assert normal_value("  Boat ") == "boat"
    assert normal_value("Woman") == ""  # generic
    assert normal_value("The Wallace Collection") == ""  # an institution, not a subject
    assert normal_value("1632") == ""
    assert normal_value("x" * 41) == ""


def test_eligible_groups_need_enough_works_artists_and_museums():
    records = _records(25)
    rows = [(cid, "depicts", "boat") for cid in records]
    rows += [(cid, "depicts", "lute") for cid in list(records)[:10]]  # too few works
    rows += [("missing", "depicts", "boat")]  # not in the library
    one_artist = {f"s{i}": {"artist": "Solo", "museum": f"Museum {i % 3}"} for i in range(25)}
    rows += [(cid, "depicts", "harp") for cid in one_artist]
    groups = eligible_groups({**records, **one_artist}, rows)
    assert set(groups) == {("depicts", "boat")}
    assert groups[("depicts", "boat")] == set(records)


def test_one_group_per_value_from_the_most_specific_field():
    records = _records(25)
    rows = [(cid, "keyword", "dog") for cid in records] + [(cid, "depicts", "dog") for cid in records]
    assert set(eligible_groups(records, rows)) == {("depicts", "dog")}


def test_choose_groups_is_reproducible_skips_used_values_and_caps_fields():
    eligible = {(f, f"v{i}"): {"a"} for f in ("depicts", "subject") for i in range(5)}
    first = choose_groups(eligible, count=4, rng=random.Random(1), max_per_field=2)
    assert first == choose_groups(eligible, count=4, rng=random.Random(1), max_per_field=2)
    assert sum(1 for f, _ in first if f == "depicts") == 2
    again = choose_groups(eligible, count=10, rng=random.Random(1), max_per_field=5, used=set(first))
    assert not set(again) & set(first)


def test_group_works_caps_museum_and_artist_and_size():
    records = _records(60, artists=4, museums=2)
    works = group_works(set(records), records, rng=random.Random(3), size=24, per_museum=6, per_artist=3)
    assert len(works) == 12  # 4 artists x 3, and no museum above 6
    assert max(sum(1 for w in works if records[w]["museum"] == m) for m in ("Museum 0", "Museum 1")) <= 6
    assert len(set(works)) == len(works)


def test_work_first_topic_is_rotation_eligible_and_searches_the_seed_fact():
    from src.library_coverage import rotation_eligible
    from src.work_first import work_first_topic

    spec = {"key": "big-sky-01", "pinned_ids": ["a", "b", "c", "d", "e", "f"],
            "topic": {"title_en": "Big sky, low boats", "description_en": "Six paintings with a low horizon."}}
    topic = work_first_topic(spec, seed_value="boat", library_works=55)
    assert topic["topic_id"] == "work_first_big-sky-01"
    assert topic["title_en"] == "Big sky, low boats" and topic["category"] == "work_first"
    assert topic["selection_criteria"]["search_queries"] == ["boat"]
    assert topic["selection_criteria"].get("artist") is None  # not an artist topic
    assert rotation_eligible(topic)
    five = work_first_topic({**spec, "pinned_ids": spec["pinned_ids"][:5]}, seed_value="boat", library_works=20)
    assert rotation_eligible(five)  # coverage is the seed group's library works, not the pins


def test_embedded_topics_come_only_from_work_first_specs():
    from src.work_first import embedded_topics

    wf = {"key": "x-01", "topic_id": "work_first_x-01",
          "topic": {"topic_id": "work_first_x-01", "title_en": "X", "category": "work_first"}}
    stray = {"key": "y-01", "topic_id": "artist_focus_y", "topic": {"topic_id": "artist_focus_y", "title_en": "Y"}}
    mismatch = {"key": "z-01", "topic_id": "work_first_z-01", "topic": {"topic_id": "work_first_other"}}
    plain = {"key": "v-01", "topic_id": "artist_focus_v"}
    assert [t["topic_id"] for t in embedded_topics([wf, stray, mismatch, plain])] == ["work_first_x-01"]


def test_autopilot_picks_a_work_first_spec_through_its_carried_topic():
    from datetime import datetime, timezone

    from src.autopilot import next_topic
    from src.work_first import embedded_topics, work_first_topic

    spec = {"key": "big-sky-01", "pinned_ids": list("abcdef"), "topic": {"title_en": "Big sky, low boats"}}
    spec["topic"] = work_first_topic(spec, seed_value="boat", library_works=55)
    spec["topic_id"] = spec["topic"]["topic_id"]
    topic, picked = next_topic({}, embedded_topics([spec]), curated=[spec], rotation=(), lane_topics=None,
                               now=datetime(2026, 12, 16, tzinfo=timezone.utc))
    assert picked is spec and topic["topic_id"] == "work_first_big-sky-01"
