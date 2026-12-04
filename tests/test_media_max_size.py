"""Tests for the media max-file-size limit (``--media-max-size-mb``).

Oversized files are skipped using Telegram's declared size before any bytes
are transferred; skips are counted separately in ``MediaStats`` and surfaced
in the per-file ``media`` progress events and the ``media_summary`` event.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.media import MediaMixin, MediaStats


def _make_media_mixin() -> MediaMixin:
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.client = MagicMock()
    d._current_entity = None
    d._stop_requested = False
    d._progress_sink = None
    d._premium_checked = True
    d._is_premium = False
    d._fast_dl_settings = (False, 1, 0)
    d.get_filename = lambda media: "x.bin"
    d._get_media_category = lambda media: "documents"
    return d


# ---------------------------------------------------------------------------
# CLI parsing
# ---------------------------------------------------------------------------


def test_parse_args_media_max_size():
    args = parse_args(["chat", "--media", "--media-max-size-mb", "50"])
    assert args.media is True
    assert args.media_max_size_mb == 50.0


def test_parse_args_media_max_size_defaults_to_none():
    args = parse_args(["chat", "--media"])
    assert args.media_max_size_mb is None


# ---------------------------------------------------------------------------
# Limit resolution (CLI attr > config > unlimited)
# ---------------------------------------------------------------------------


def test_limit_from_downloader_attr():
    d = _make_media_mixin()
    d._media_max_size_mb = 2
    assert d._resolve_media_max_size_bytes() == 2 * 1024 * 1024


def test_limit_from_config_fallback():
    d = _make_media_mixin()
    d.config = {"settings": {"media_max_size_mb": 1}}
    assert d._resolve_media_max_size_bytes() == 1024 * 1024


def test_limit_unset_means_unlimited():
    d = _make_media_mixin()
    assert d._resolve_media_max_size_bytes() is None


def test_limit_zero_means_unlimited():
    d = _make_media_mixin()
    d._media_max_size_mb = 0
    assert d._resolve_media_max_size_bytes() is None


def test_limit_garbage_means_unlimited():
    d = _make_media_mixin()
    d._media_max_size_mb = "not-a-number"
    assert d._resolve_media_max_size_bytes() is None


# ---------------------------------------------------------------------------
# Skip behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_oversized_file_is_skipped(tmp_path):
    d = _make_media_mixin()
    d._media_stats = MediaStats()
    d._media_max_size_mb = 1
    d._extract_binary_object = MagicMock(return_value=(object(), 5 * 1024 * 1024))
    d._download_binary_media = AsyncMock()

    path, status, size = await d._download_message_media_detailed(
        {"id": 9, "media": {"k": 1}}, tmp_path / "attachments"
    )

    assert path is None
    assert status == "skipped"
    assert size == 5 * 1024 * 1024
    assert d._media_stats.skipped_files == 1
    assert d._media_stats.skipped_bytes == 5 * 1024 * 1024
    assert d._media_stats.failed_files == 0
    # No transfer was attempted.
    d._download_binary_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_file_under_limit_is_downloaded(tmp_path):
    d = _make_media_mixin()
    d._media_stats = MediaStats()
    d._media_max_size_mb = 10
    d._extract_binary_object = MagicMock(return_value=(object(), 1024))

    def fake_synth(media, target):
        target.write_bytes(b"z" * 1024)
        return True

    d._serialize_synthetic_media = fake_synth

    path, status, size = await d._download_message_media_detailed(
        {"id": 10, "media": {"k": 1}}, tmp_path / "attachments"
    )

    assert status == "downloaded"
    assert path is not None and path.exists()
    assert size == 1024
    assert d._media_stats.skipped_files == 0


@pytest.mark.asyncio
async def test_unknown_size_is_not_skipped(tmp_path):
    """Synthetic media (contacts, polls, …) has no declared size — never skip."""
    d = _make_media_mixin()
    d._media_stats = MediaStats()
    d._media_max_size_mb = 1
    d._extract_binary_object = MagicMock(return_value=(None, None))

    def fake_synth(media, target):
        target.write_bytes(b"v" * 16)
        return True

    d._serialize_synthetic_media = fake_synth

    _, status, _ = await d._download_message_media_detailed(
        {"id": 11, "media": {"k": 1}}, tmp_path / "attachments"
    )
    assert status == "downloaded"


@pytest.mark.asyncio
async def test_cached_file_wins_over_size_limit(tmp_path):
    """A file already on disk is reported cached even when over the limit."""
    d = _make_media_mixin()
    d._media_stats = MediaStats()
    d._media_max_size_mb = 1

    ad = tmp_path / "attachments"
    existing = ad / "documents" / "12_x.bin"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"a" * 2048)

    path, status, size = await d._download_message_media_detailed(
        {"id": 12, "media": {"k": 1}}, ad
    )
    assert path == existing
    assert status == "cached"
    assert size == 2048


# ---------------------------------------------------------------------------
# Event / summary surfacing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_media_event_carries_skip_status(tmp_path):
    events = []
    d = _make_media_mixin()
    d._progress_sink = events.append
    d._media_max_size_mb = 1
    d._extract_binary_object = MagicMock(return_value=(object(), 5 * 1024 * 1024))
    d._download_binary_media = AsyncMock()

    await d.download_all_media(
        [{"id": 13, "media": {"k": 1}}], tmp_path / "attachments"
    )

    media_events = [e for e in events if e.get("type") == "media"]
    assert len(media_events) == 1
    ev = media_events[0]
    assert ev["status"] == "skipped"
    assert ev["bytes"] == 5 * 1024 * 1024
    # The event still names the file via the predicted path.
    assert ev["file"] == "documents/13_x.bin"

    summaries = [e for e in events if e.get("type") == "media_summary"]
    assert summaries[0]["skipped_files"] == 1
    assert summaries[0]["skipped_bytes"] == 5 * 1024 * 1024


def test_summary_line_mentions_skipped():
    s = MediaStats(downloaded_files=1, skipped_files=2, skipped_bytes=3 * 1024 * 1024)
    line = s.summary_line()
    assert "Skipped 2 files over the size limit" in line
    assert "3.0 MB" in line
