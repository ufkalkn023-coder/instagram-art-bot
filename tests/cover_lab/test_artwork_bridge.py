"""Tests for ArtworkLibraryBridge read-only archive access and strict rights enforcement."""

from __future__ import annotations

from src.cover_lab.artwork_bridge import ArtworkLibraryBridge, ArtworkRecord


def test_artwork_bridge_reads_sqlite_and_local_pool() -> None:
    bridge = ArtworkLibraryBridge()
    stats = bridge.stats()
    assert stats["sqlite_available"] is True
    assert stats["sqlite_total_records"] > 10_000
    assert stats["sqlite_publish_ready"] > 1_000
    assert stats["local_pool_verified_images"] > 50

    local_hits = bridge.search(query="Monet", local_only=True, limit=5)
    assert len(local_hits) >= 1
    assert all(r.rights_verified for r in local_hits)
    assert all(r.local_path is not None and r.local_path.is_file() for r in local_hits)


def test_rights_verification_blocks_restricted_and_unverified_works() -> None:
    restricted = ArtworkRecord(
        canonical_id="test_copyrighted",
        title="Modern Work",
        artist="Protected Artist",
        date_display="1962",
        museum="Museum",
        museum_url="",
        image_url="https://example.com/x.jpg",
        rights_status="in_copyright",
        license_text="All rights reserved © 1962",
    )
    assert restricted.rights_verified is False

    unverified = ArtworkRecord(
        canonical_id="test_unknown",
        title="Unknown Rights",
        artist="Unknown",
        date_display="1900",
        museum="Museum",
        museum_url="",
        image_url="https://example.com/y.jpg",
        rights_status="",
    )
    assert unverified.rights_verified is False

    open_pd = ArtworkRecord(
        canonical_id="nga_32589",
        title="Entrance to the Grand Canal",
        artist="Canaletto",
        date_display="1742/1744",
        museum="National Gallery of Art",
        museum_url="",
        image_url="https://example.com/z.jpg",
        rights_status="verified_open_usable",
        license_text="CC0",
    )
    assert open_pd.rights_verified is True
