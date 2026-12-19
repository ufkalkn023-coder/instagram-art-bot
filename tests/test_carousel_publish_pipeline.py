"""Tests for the 4x/day scheduled carousel publisher, safe fallback, max-2 retry, and strict CI."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from PIL import Image
import yaml

import main
from src import history_tracker, instagram_poster, r2_media
from src.feed_content import PreparedFeedContent
from src.feed_queue import PreparedFeedQueue

NOW = datetime(2026, 12, 4, 12, 17, 0, tzinfo=timezone.utc)
REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_slide(path: Path, size: tuple[int, int] = (1080, 1350)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=(24, 28, 34))
    img.save(path, format="JPEG", quality=92)
    return path


def _make_carousel_content(
    workdir: Path,
    *,
    prefix: str,
    approval_status: str,
    caption: str | None = None,
    slide_size: tuple[int, int] = (1080, 1350),
    artwork_count: int = 3,
) -> PreparedFeedContent:
    artworks = []
    paths = []

    cover_path = _make_slide(workdir / f"{prefix}_cover.jpg", size=slide_size)
    paths.append(str(cover_path))
    artworks.append(
        {
            "id": f"met_{prefix}_cover",
            "title": f"{prefix.title()} Cover Work",
            "artist": "Master Cover",
            "date": "1650",
            "medium": "Oil on canvas",
            "museum": "The Metropolitan Museum of Art",
            "source": "met",
            "image_url": f"https://example.org/{prefix}-cover.jpg",
            "artwork_url": f"https://example.org/{prefix}-cover",
            "is_public_domain": True,
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        }
    )

    credit_lines = []
    for idx in range(1, artwork_count + 1):
        slide_path = _make_slide(workdir / f"{prefix}_{idx:02d}.jpg", size=slide_size)
        paths.append(str(slide_path))
        art = {
            "id": f"met_{prefix}_{idx}",
            "title": f"Study {prefix} {idx}",
            "artist": f"Artist {prefix} {idx}",
            "date": f"166{idx}",
            "medium": "Oil on canvas",
            "museum": "Rijksmuseum",
            "source": "rijksmuseum",
            "image_url": f"https://example.org/{prefix}-{idx}.jpg",
            "artwork_url": f"https://example.org/{prefix}-{idx}",
            "is_public_domain": True,
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        }
        artworks.append(art)
        credit_lines.append(
            f"{idx}. {art['artist']}, {art['title']}, {art['date']}, {art['medium']}, {art['museum']}"
        )

    final_caption = (
        caption
        if caption is not None
        else (
            f"Close visual study across {artwork_count} museum works.\n\n"
            + "\n".join(credit_lines)
            + "\n\n#ArtHistory #MuseumArt #Artfolio"
        )
    )
    return PreparedFeedContent(
        "carousel",
        tuple(artworks),
        tuple(paths),
        final_caption,
        publication_metadata={"approval_status": approval_status},
        theme_id=f"theme-{prefix}",
        theme_family="subject",
        carousel_format="THEMATIC_COLLECTION",
    )


class _StubQueue:
    """Minimal in-memory queue exercising approval_status selection and finish tracking."""

    def __init__(self, packages: list[tuple[str, PreparedFeedContent]]):
        self.packages = [
            {"id": pkg_id, "state": "READY", "owner": None, "content": content}
            for pkg_id, content in packages
        ]
        self.finished: list[tuple[str, str, bool]] = []

    def claim_approved_or_fallback(
        self,
        *,
        protected_ids: set[str],
        owner: str,
        now: datetime | None = None,
        rights_revalidator=None,
    ):
        from src.feed_queue import (
            ALLOWED_SCHEDULED_APPROVAL_STATUSES,
            QueueClaim,
            package_approval_status,
        )

        expiry = (now or NOW) + timedelta(days=7)
        for target_status in ALLOWED_SCHEDULED_APPROVAL_STATUSES:
            for pkg in self.packages:
                if pkg["state"] != "READY":
                    continue
                content = pkg["content"]
                if package_approval_status(content) != target_status:
                    continue
                if any(pid in protected_ids for pid in content.publication_ids):
                    pkg["state"] = "QUARANTINED"
                    continue
                if rights_revalidator is not None and not rights_revalidator(content):
                    pkg["state"] = "QUARANTINED"
                    continue
                pkg["state"] = "CLAIMED"
                pkg["owner"] = owner
                return QueueClaim(
                    pkg["id"],
                    content,
                    expiry,
                    approval_status=target_status,
                )
        return None

    def finish(self, package_id: str, *, owner: str, successful: bool, reason: str | None = None) -> None:
        self.finished.append((package_id, owner, successful))
        for pkg in self.packages:
            if pkg["id"] == package_id:
                pkg["state"] = "CONSUMED" if successful else "QUARANTINED"


def _stub_publish_env(monkeypatch, tmp_path: Path):
    """Stub R2 media upload and durable history tracker with in-memory state."""
    posted_ids: set[str] = set()
    ambiguous_ids: set[str] = set()
    publications: list[dict] = []
    reserved: list[dict] = []
    uploads: list[str] = []

    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "account-123")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "token-xyz")

    monkeypatch.setattr(history_tracker, "get_posted_ids", lambda: set(posted_ids | ambiguous_ids))
    monkeypatch.setattr(
        history_tracker,
        "has_conflicting_publication_state",
        lambda ids, *, expected_publication_id, now=None: any(
            pid in (posted_ids | ambiguous_ids) for pid in ids
        ),
    )
    monkeypatch.setattr(history_tracker, "get_recent_publications", lambda: list(publications))

    def fake_reserve(cover, featured, **kwargs):
        pub_id = f"pub-{len(reserved) + 1}"
        reserved.append({"publication_id": pub_id, "ids": [cover["id"], *[f["id"] for f in featured]]})
        return pub_id

    def fake_start_attempt(ids, container_id, child_ids, *, expected_publication_id=None, **kwargs):
        return None

    def fake_record_response(ids, media_id, *, expected_publication_id=None):
        return None

    def fake_confirm(cover_id, featured_ids, media_id, *, publication_id=None, **kwargs):
        all_ids = [cover_id, *featured_ids]
        posted_ids.update(all_ids)
        publications.append(
            {
                "id": publication_id,
                "type": "carousel",
                "artwork_ids": all_ids,
                "posted_at": NOW.isoformat().replace("+00:00", "Z"),
            }
        )

    def fake_mark_ambiguous(ids, reason=None, *, expected_publication_id=None):
        ambiguous_ids.update(ids)

    def fake_mark_not_published(ids, reason, *, authoritative=False, expected_publication_id=None):
        return None

    def fake_upload(path, publication_id):
        uploads.append(str(path))
        object_key = f"{r2_media.OWNED_MEDIA_ROOT}/{publication_id}/20261204121700_{len(uploads):032x}.jpg"
        return r2_media.TempMediaUpload(
            publication_id=publication_id,
            object_key=object_key,
            public_url=f"https://media.example/{object_key}",
        )

    monkeypatch.setattr(history_tracker, "reserve_carousel", fake_reserve)
    monkeypatch.setattr(history_tracker, "start_publication_attempt", fake_start_attempt)
    monkeypatch.setattr(history_tracker, "record_publish_response", fake_record_response)
    monkeypatch.setattr(history_tracker, "confirm_carousel_publication", fake_confirm)
    monkeypatch.setattr(history_tracker, "mark_artworks_ambiguous", fake_mark_ambiguous)
    monkeypatch.setattr(history_tracker, "mark_publication_not_published", fake_mark_not_published)
    monkeypatch.setattr(main.image_processor, "upload_temp_media", fake_upload)
    monkeypatch.setattr(r2_media, "cleanup_publication_media", lambda *a, **k: SimpleNamespace(complete=True))
    monkeypatch.setattr(r2_media, "rollback_temp_media_uploads", lambda *a, **k: None)
    monkeypatch.setattr(history_tracker, "acknowledge_staging_media_cleanup", lambda *a, **k: None)
    monkeypatch.setattr(
        instagram_poster,
        "get_instagram_permalink",
        lambda media_id, token: f"https://www.instagram.com/p/{media_id}/",
    )

    return {
        "posted_ids": posted_ids,
        "ambiguous_ids": ambiguous_ids,
        "publications": publications,
        "uploads": uploads,
    }


def _fake_authorization():
    return SimpleNamespace(
        key="schedule:run-101",
        is_scheduled_feed=True,
        run_id=101,
        run_attempt=1,
    )


def test_empty_approved_queue_uses_safe_fallback_never_unapproved_draft(monkeypatch, tmp_path):
    state = _stub_publish_env(monkeypatch, tmp_path)
    draft_content = _make_carousel_content(tmp_path / "draft", prefix="draft", approval_status="draft")
    fallback_content = _make_carousel_content(
        tmp_path / "fallback", prefix="fallback", approval_status="safe_fallback"
    )
    queue = _StubQueue([("pkg-draft-1", draft_content), ("pkg-fallback-1", fallback_content)])

    published_urls: list[list[str]] = []

    def fake_post_carousel(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        published_urls.append(list(media_urls))
        if before_publish is not None:
            before_publish("parent-1", tuple(f"child-{i}" for i in range(len(media_urls))))
        return "ig-media-fallback-1"

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", fake_post_carousel)

    archive_root = tmp_path / "archive"
    status_path = tmp_path / "publish_status.json"

    outcome = main.run_scheduled_carousel_publish(
        queue=queue,
        authorization=_fake_authorization(),
        archive_root=archive_root,
        status_path=status_path,
        now=NOW,
    )

    assert outcome.status == "published"
    assert outcome.package_id == "pkg-fallback-1"
    assert outcome.approval_status == "safe_fallback"
    assert len(published_urls) == 1
    # Draft must remain untouched and never published
    assert queue.packages[0]["state"] == "READY"
    assert "met_draft_1" not in state["posted_ids"]
    assert "met_fallback_1" in state["posted_ids"]

    # Now queue has ONLY the unapproved draft: must wait cleanly without calling Instagram API
    published_urls.clear()
    waiting_outcome = main.run_scheduled_carousel_publish(
        queue=queue,
        authorization=_fake_authorization(),
        archive_root=archive_root,
        status_path=status_path,
        now=NOW,
    )
    assert waiting_outcome.status == "waiting"
    assert published_urls == []
    assert queue.packages[0]["state"] == "READY"


def test_transient_api_error_retries_at_most_twice_without_double_publish(monkeypatch, tmp_path):
    state = _stub_publish_env(monkeypatch, tmp_path)
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _s: None)

    # Case 1: 2 transient errors then success on 3rd attempt (initial + 2 retries)
    approved_ok = _make_carousel_content(tmp_path / "ok", prefix="ok", approval_status="approved")
    queue_ok = _StubQueue([("pkg-ok", approved_ok)])
    attempts = []

    def flaky_then_ok(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        attempts.append(len(attempts) + 1)
        if len(attempts) < 3:
            raise instagram_poster.InstagramTransientError("HTTP 503 temporary outage", status_code=503)
        if before_publish is not None:
            before_publish("parent-ok", ("c1", "c2", "c3", "c4"))
        return "ig-media-ok"

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", flaky_then_ok)
    res_ok = main.run_scheduled_carousel_publish(
        queue=queue_ok,
        authorization=_fake_authorization(),
        archive_root=tmp_path / "archive-ok",
        status_path=tmp_path / "status-ok.json",
        now=NOW,
    )
    assert res_ok.status == "published"
    assert attempts == [1, 2, 3]

    # Case 2: Persistent transient 503 -> halts after 3 attempts total (initial + max 2 retries) and records error
    approved_fail = _make_carousel_content(tmp_path / "fail", prefix="fail", approval_status="approved")
    queue_fail = _StubQueue([("pkg-fail", approved_fail)])
    fail_attempts = []

    def always_transient(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        fail_attempts.append(len(fail_attempts) + 1)
        raise instagram_poster.InstagramTransientError("HTTP 503 persistent", status_code=503)

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", always_transient)
    status_fail_path = tmp_path / "status-fail.json"
    res_fail = main.run_scheduled_carousel_publish(
        queue=queue_fail,
        authorization=_fake_authorization(),
        archive_root=tmp_path / "archive-fail",
        status_path=status_fail_path,
        now=NOW,
    )
    assert res_fail.status == "error"
    assert len(fail_attempts) == 3  # 1 initial + 2 retries max
    saved_fail = json.loads(status_fail_path.read_text(encoding="utf-8"))
    assert saved_fail["status"] == "error"

    # Case 3: Ambiguous post-boundary failure -> NEVER retried (1 attempt only), prevents double publish
    approved_amb = _make_carousel_content(tmp_path / "amb", prefix="amb", approval_status="approved")
    queue_amb = _StubQueue([("pkg-amb", approved_amb)])
    amb_attempts = []

    def ambiguous_publish(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        amb_attempts.append(len(amb_attempts) + 1)
        if before_publish is not None:
            before_publish("parent-amb", ("c1", "c2", "c3", "c4"))
        raise instagram_poster.InstagramPublishAmbiguousError("timeout during media_publish")

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", ambiguous_publish)
    status_amb_path = tmp_path / "status-amb.json"
    res_amb = main.run_scheduled_carousel_publish(
        queue=queue_amb,
        authorization=_fake_authorization(),
        archive_root=tmp_path / "archive-amb",
        status_path=status_amb_path,
        now=NOW,
    )
    assert res_amb.status == "error"
    assert len(amb_attempts) == 1
    assert "met_amb_1" in state["ambiguous_ids"]


def test_preflight_failure_aborts_before_instagram_api_call(monkeypatch, tmp_path):
    state = _stub_publish_env(monkeypatch, tmp_path)
    # Em-dash violation in caption -> must fail run_carousel_preflight
    bad_content = _make_carousel_content(
        tmp_path / "bad",
        prefix="bad",
        approval_status="approved",
        caption=(
            "A study in light \u2014 quiet rooms.\n\n"
            "1. Artist bad 1, Study bad 1, 1661, Oil on canvas, Rijksmuseum\n"
            "2. Artist bad 2, Study bad 2, 1662, Oil on canvas, Rijksmuseum\n"
            "3. Artist bad 3, Study bad 3, 1663, Oil on canvas, Rijksmuseum"
        ),
    )
    queue = _StubQueue([("pkg-bad-preflight", bad_content)])

    ig_mock = MagicMock(side_effect=AssertionError("Instagram API must not be called on preflight failure"))
    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", ig_mock)

    status_path = tmp_path / "status-preflight.json"
    outcome = main.run_scheduled_carousel_publish(
        queue=queue,
        authorization=_fake_authorization(),
        archive_root=tmp_path / "archive",
        status_path=status_path,
        now=NOW,
    )

    assert outcome.status == "error"
    assert outcome.preflight_errors
    assert ig_mock.call_count == 0
    assert state["uploads"] == []
    saved = json.loads(status_path.read_text(encoding="utf-8"))
    assert saved["status"] == "error"


def test_successful_publish_archives_slides_and_updates_status(monkeypatch, tmp_path):
    _stub_publish_env(monkeypatch, tmp_path)
    approved = _make_carousel_content(tmp_path / "good", prefix="good", approval_status="approved")
    queue = _StubQueue([("pkg-good-01", approved)])

    def fake_post_carousel(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        if before_publish is not None:
            before_publish("parent-good", tuple(f"child-{i}" for i in range(len(media_urls))))
        return "ig-media-good-01"

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", fake_post_carousel)

    archive_root = tmp_path / "archive"
    status_path = tmp_path / "publish_status.json"

    outcome = main.run_scheduled_carousel_publish(
        queue=queue,
        authorization=_fake_authorization(),
        archive_root=archive_root,
        status_path=status_path,
        now=NOW,
    )

    assert outcome.status == "published"
    assert outcome.media_id == "ig-media-good-01"
    assert outcome.archive_dir is not None
    assert outcome.archive_dir == archive_root / "2026" / "12" / "2026-12-04_pkg-good-01"
    assert outcome.archive_dir.is_dir()

    archived_slides = sorted(outcome.archive_dir.glob("slide_*.jpg"))
    assert [p.name for p in archived_slides] == [
        "slide_01.jpg",
        "slide_02.jpg",
        "slide_03.jpg",
        "slide_04.jpg",
    ]
    assert (outcome.archive_dir / "caption.txt").read_text(encoding="utf-8") == approved.caption
    meta = json.loads((outcome.archive_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["package_id"] == "pkg-good-01"
    assert meta["instagram_media_id"] == "ig-media-good-01"
    assert meta["status"] == "published"

    saved_status = json.loads(status_path.read_text(encoding="utf-8"))
    assert saved_status["status"] == "published"
    assert saved_status["package_id"] == "pkg-good-01"
    assert saved_status["media_id"] == "ig-media-good-01"
    assert queue.packages[0]["state"] == "CONSUMED"


def test_workflows_and_ci_are_aligned_for_carousel_only_publishing():
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    ci_yaml = yaml.safe_load(ci_text)
    ci_steps = [s.get("name", "") for s in ci_yaml["jobs"]["test"]["steps"]]
    assert "Install FFmpeg" not in ci_steps
    assert "ffmpeg" not in ci_text.lower()
    assert "./scripts/compile_requirements.sh" in ci_text
    assert "ruff check main.py src scripts tests" in ci_text
    assert "pytest -q" in ci_text

    bot_text = (REPO_ROOT / ".github" / "workflows" / "instagram_bot.yml").read_text(encoding="utf-8")
    assert "ARTFOLIO_CAPTION_EXPERIMENT_ENABLED" not in bot_text
    assert "ARTFOLIO_COVER_EXPERIMENT_ENABLED" not in bot_text
    assert "GITHUB_RUN_ATTEMPT" in bot_text
    assert "python main.py --publish-scheduled" in bot_text
    bot_yaml = yaml.safe_load(bot_text)
    upload_steps = [
        s for s in bot_yaml["jobs"]["post-to-instagram"]["steps"]
        if str(s.get("uses", "")).startswith("actions/upload-artifact@v4")
    ]
    assert len(upload_steps) == 1
    assert upload_steps[0]["if"] == "always()"
    assert upload_steps[0]["with"]["if-no-files-found"] == "ignore"
    assert upload_steps[0]["with"]["retention-days"] == 90
    assert "data/archive/" in upload_steps[0]["with"]["path"]
    assert "data/publish_status.json" in upload_steps[0]["with"]["path"]

    prep_text = (REPO_ROOT / ".github" / "workflows" / "prepare_feed_queue.yml").read_text(encoding="utf-8")
    assert "test_editorial_production.py" not in prep_text


def test_prepared_feed_queue_claim_approved_or_fallback_prefers_approved_and_skips_drafts(tmp_path):
    queue = PreparedFeedQueue(tmp_path / "queue")
    draft = _make_carousel_content(tmp_path / "d", prefix="draftq", approval_status="draft")
    fallback = _make_carousel_content(tmp_path / "f", prefix="fallbackq", approval_status="safe_fallback")
    approved = _make_carousel_content(tmp_path / "a", prefix="approvedq", approval_status="approved")
    items = iter([draft, fallback, approved])

    queue.build(
        target=3,
        first_format="carousel",
        prepare=lambda fmt, workdir, excluded: (
            next(items)
            if fmt == "carousel"
            else PreparedFeedContent(
                "single",
                (
                    {
                        "id": f"met_single_{len(excluded)}",
                        "title": "Single",
                        "artist": "Artist",
                        "date": "1650",
                        "medium": "Oil",
                        "museum": "Met",
                        "source": "met",
                        "image_url": "https://example.org/s.jpg",
                        "artwork_url": "https://example.org/s",
                        "is_public_domain": True,
                        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                    },
                ),
                (str(_make_slide(workdir / "single.jpg")),),
                "Single caption",
                publication_metadata={"approval_status": "draft"},
            )
        ),
        now=NOW,
    )

    # First carousel is draft, third is fallback (second is single). Must claim fallback, never draft!
    claim = queue.claim_approved_or_fallback(protected_ids=set(), owner="schedule:1", now=NOW)
    assert claim is not None
    assert claim.approval_status == "safe_fallback"
    assert claim.content.theme_id == "theme-fallbackq"

    # Next claim has only draft carousel left -> returns None!
    second = queue.claim_approved_or_fallback(protected_ids=set(), owner="schedule:2", now=NOW)
    assert second is None


def test_real_history_tracker_4_slide_carousel_retry_with_pending_lock_and_conflict_guard(
    monkeypatch, tmp_path
):
    """Exercise REAL history_tracker reservation, PENDING retry tolerance, and conflict blocking."""
    import copy

    store_doc: dict = {
        "posted_artworks": [],
        "publications": [],
        "consumed_authorizations": [],
        "grid_publication_count": 0,
    }

    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "account-123")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "token-xyz")
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        history_tracker,
        "load_history_with_etag",
        lambda: (copy.deepcopy(store_doc), '"etag-1"'),
    )

    def fake_upload_history(history, etag=None):
        store_doc.clear()
        store_doc.update(copy.deepcopy(history))

    monkeypatch.setattr(history_tracker, "_upload_history", fake_upload_history)

    uploads: list[str] = []

    def fake_upload(path, publication_id):
        uploads.append(str(path))
        object_key = f"{r2_media.OWNED_MEDIA_ROOT}/{publication_id}/20261204121700_{len(uploads):032x}.jpg"
        return r2_media.TempMediaUpload(
            publication_id=publication_id,
            object_key=object_key,
            public_url=f"https://media.example/{object_key}",
        )

    monkeypatch.setattr(main.image_processor, "upload_temp_media", fake_upload)
    monkeypatch.setattr(r2_media, "cleanup_publication_media", lambda *a, **k: SimpleNamespace(complete=True))
    monkeypatch.setattr(r2_media, "rollback_temp_media_uploads", lambda *a, **k: None)
    monkeypatch.setattr(history_tracker, "acknowledge_staging_media_cleanup", lambda *a, **k: None)
    monkeypatch.setattr(
        instagram_poster,
        "get_instagram_permalink",
        lambda media_id, token: f"https://www.instagram.com/p/{media_id}/",
    )

    # 4-slide (1 cover + 3 featured) carousel with simplified non-experiment metadata
    four_slide = _make_carousel_content(
        tmp_path / "four", prefix="four", approval_status="approved", artwork_count=3
    )
    queue = _StubQueue([("pkg-four-01", four_slide)])

    attempts = []

    def flaky_post(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        attempts.append(len(attempts) + 1)
        if len(attempts) < 3:
            # Verify our own PENDING reservation is active in real history_tracker
            # and does NOT falsely trigger has_conflicting_publication_state.
            assert any(item.get("status") == "PENDING" for item in store_doc["posted_artworks"])
            raise instagram_poster.InstagramTransientError("HTTP 503 temporary", status_code=503)
        if before_publish is not None:
            before_publish("parent-four", ("c1", "c2", "c3", "c4"))
        return "ig-media-four-01"

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", flaky_post)

    outcome = main.run_scheduled_carousel_publish(
        queue=queue,
        authorization=None,
        archive_root=tmp_path / "archive-real",
        status_path=tmp_path / "status-real.json",
        now=NOW,
    )

    assert outcome.status == "published"
    assert outcome.media_id == "ig-media-four-01"
    assert attempts == [1, 2, 3]
    assert len(store_doc["publications"]) == 1
    assert len(store_doc["publications"][0]["artwork_ids"]) == 4

    # Verify conflicting PUBLISHED / PUBLISHING state still blocks retries
    assert history_tracker.has_conflicting_publication_state(
        four_slide.publication_ids,
        expected_publication_id="some-other-pub",
        now=NOW,
    ) is True


def test_archive_failure_after_confirmed_publish_still_finishes_queue_and_records_published_status(
    monkeypatch, tmp_path
):
    _stub_publish_env(monkeypatch, tmp_path)
    approved = _make_carousel_content(tmp_path / "archfail", prefix="archfail", approval_status="approved")
    queue = _StubQueue([("pkg-archfail-01", approved)])

    def fake_post_carousel(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        if before_publish is not None:
            before_publish("parent-archfail", tuple(f"child-{i}" for i in range(len(media_urls))))
        return "ig-media-archfail-01"

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", fake_post_carousel)
    monkeypatch.setattr(
        main,
        "archive_published_carousel",
        lambda **kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    status_path = tmp_path / "status-archfail.json"
    outcome = main.run_scheduled_carousel_publish(
        queue=queue,
        authorization=_fake_authorization(),
        archive_root=tmp_path / "archive-fail",
        status_path=status_path,
        now=NOW,
    )

    assert outcome.status == "published"
    assert outcome.media_id == "ig-media-archfail-01"
    assert outcome.archive_dir is None
    assert outcome.error is not None and "OSError" in outcome.error
    # Queue MUST be marked CONSUMED despite archive I/O failure
    assert queue.packages[0]["state"] == "CONSUMED"
    saved = json.loads(status_path.read_text(encoding="utf-8"))
    assert saved["status"] == "published"
    assert saved["media_id"] == "ig-media-archfail-01"
    assert "OSError" in saved["error"]


def test_has_conflicting_publication_state_fails_closed_on_unrecognized_status(monkeypatch):
    for bad_status in ("UNKNOWN", "QUARANTINED", "", None):
        monkeypatch.setattr(
            history_tracker,
            "load_history_with_etag",
            lambda s=bad_status: (
                {
                    "posted_artworks": [
                        {
                            "id": "met_1",
                            "publication_id": "other-pub",
                            "status": s,
                        }
                    ],
                    "publications": [],
                },
                '"etag-1"',
            ),
        )
        assert (
            history_tracker.has_conflicting_publication_state(
                ["met_1"], expected_publication_id="my-pub", now=NOW
            )
            is True
        )


def test_legacy_preflight_never_skips_cover_artwork_id(monkeypatch, tmp_path):
    from src.carousel_preflight import run_carousel_preflight
    from src.feed_queue import QueueClaim

    state = _stub_publish_env(monkeypatch, tmp_path)
    legacy_content = _make_carousel_content(
        tmp_path / "cov", prefix="cov", approval_status="approved", artwork_count=3
    )
    cover_id = legacy_content.artworks[0]["id"]

    # Direct preflight check with cover_artwork catches cover_id in published_ids
    direct_res = run_carousel_preflight(
        slide_paths=[Path(p) for p in legacy_content.media_paths],
        caption=legacy_content.caption,
        artworks=legacy_content.artworks[1:],
        published_ids={cover_id},
        cover_artwork=legacy_content.artworks[0],
    )
    assert direct_res.passed is False
    assert f"already_published_artwork:{cover_id}" in direct_res.errors

    # Also verify run_scheduled_carousel_publish passes cover_artwork to preflight and aborts
    class _UncheckedCoverQueue(_StubQueue):
        def claim_approved_or_fallback(self, *, protected_ids, owner, now=None, rights_revalidator=None):
            pkg = self.packages[0]
            pkg["state"] = "CLAIMED"
            pkg["owner"] = owner
            return QueueClaim(pkg["id"], pkg["content"], (now or NOW) + timedelta(days=7), "approved")

    monkeypatch.setattr(history_tracker, "get_posted_ids", lambda: {cover_id})
    ig_mock = MagicMock(side_effect=AssertionError("Instagram API must not be called"))
    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", ig_mock)

    outcome = main.run_scheduled_carousel_publish(
        queue=_UncheckedCoverQueue([("pkg-cov-skip", legacy_content)]),
        authorization=_fake_authorization(),
        archive_root=tmp_path / "archive-cov",
        status_path=tmp_path / "status-cov.json",
        now=NOW,
    )
    assert outcome.status == "error"
    assert any(cover_id in err for err in outcome.preflight_errors)
    assert ig_mock.call_count == 0
    assert state["uploads"] == []


def test_end_to_end_studio_composite_3_work_4_slide_to_queue_publish_and_history(
    monkeypatch, tmp_path
):
    """End-to-end: Studio -> PreparedFeedQueue -> run_scheduled_carousel_publish -> real history_tracker."""
    import copy
    from PIL import Image as PILImage
    from scripts.studio import build_studio_draft_generator, build_studio_on_approve
    from src.carousel_studio_server import CarouselStudioService
    from tests._helpers import confirm_manual_copy

    store_doc: dict = {
        "posted_artworks": [],
        "publications": [],
        "consumed_authorizations": [],
        "grid_publication_count": 0,
    }
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "account-123")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "token-xyz")
    monkeypatch.setattr(
        history_tracker,
        "load_history_with_etag",
        lambda: (copy.deepcopy(store_doc), '"etag-1"'),
    )

    def fake_upload_history(history, etag=None):
        store_doc.clear()
        store_doc.update(copy.deepcopy(history))

    monkeypatch.setattr(history_tracker, "_upload_history", fake_upload_history)

    uploads: list[str] = []

    def fake_upload(path, publication_id):
        uploads.append(str(path))
        object_key = f"{r2_media.OWNED_MEDIA_ROOT}/{publication_id}/20261204121700_{len(uploads):032x}.jpg"
        return r2_media.TempMediaUpload(
            publication_id=publication_id,
            object_key=object_key,
            public_url=f"https://media.example/{object_key}",
        )

    monkeypatch.setattr(main.image_processor, "upload_temp_media", fake_upload)
    monkeypatch.setattr(r2_media, "cleanup_publication_media", lambda *a, **k: SimpleNamespace(complete=True))
    monkeypatch.setattr(r2_media, "rollback_temp_media_uploads", lambda *a, **k: None)
    monkeypatch.setattr(history_tracker, "acknowledge_staging_media_cleanup", lambda *a, **k: None)
    monkeypatch.setattr(
        instagram_poster,
        "get_instagram_permalink",
        lambda media_id, token: f"https://www.instagram.com/p/{media_id}/",
    )

    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    pool_rows = []
    for idx in range(1, 4):
        img_path = pool_dir / f"src_{idx}.jpg"
        PILImage.new("RGB", (1200, 1500), color=(40 * idx, 90, 140)).save(img_path, format="JPEG", quality=92)
        pool_rows.append(
            {
                "canonical_id": f"aic_comp_{idx}",
                "source": "aic",
                "title": f"The Moon over the Harbor {idx}",  # on topic for a pool motif
                "artist": f"Artist {idx}",
                "date": f"189{idx}",
                "medium": "Oil on canvas",
                "institution": "Art Institute of Chicago",
                "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                "image_path": str(img_path),
                "width": 1200,
                "height": 1500,
            }
        )
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": pool_rows}), encoding="utf-8")

    queue_dir = tmp_path / "queue"
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=build_studio_draft_generator(pool_dir),
        on_approve=build_studio_on_approve(queue_dir),
    )
    draft = service.generate_drafts(count=1, use_gemini=False)[0]
    assert len(draft["artworks"]) == 3
    assert len(draft["slides"]) == 4
    confirm_manual_copy(service, draft)
    service.approve_package(draft["id"])

    published_urls: list[list[str]] = []

    def fake_post_carousel(*, media_urls, caption, account_id, access_token, before_publish=None, **kwargs):
        published_urls.append(list(media_urls))
        if before_publish is not None:
            before_publish("parent-comp", tuple(f"child-{i}" for i in range(len(media_urls))))
        return "ig-media-comp-1"

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", fake_post_carousel)

    queue = PreparedFeedQueue(queue_dir)
    outcome = main.run_scheduled_carousel_publish(
        queue=queue,
        authorization=None,
        archive_root=tmp_path / "archive-comp",
        status_path=tmp_path / "status-comp.json",
        now=datetime.now(timezone.utc),
    )

    assert outcome.status == "published"
    assert outcome.media_id == "ig-media-comp-1"
    assert len(published_urls[0]) == 4
    assert len(store_doc["publications"]) == 1
    assert store_doc["publications"][0]["artwork_ids"] == ["aic_comp_1", "aic_comp_2", "aic_comp_3"]
    assert all(row["status"] == "PUBLISHED" for row in store_doc["posted_artworks"])
    assert outcome.archive_dir is not None
    assert len(list(outcome.archive_dir.glob("slide_*.jpg"))) == 4


