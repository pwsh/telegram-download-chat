"""Tests for min-size filtering, repair mode, --media-ids restriction, and
the --exclude-users message filter."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.cli.commands import filter_out_excluded_users
from telegram_download_chat.core.media import MediaMixin, MediaStats


def _mixin(**attrs):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    d._media_stats = MediaStats()
    d.get_filename = lambda media: "x.bin"
    d._get_media_category = lambda media: "documents"
    d._serialize_synthetic_media = lambda media, target: False
    for k, v in attrs.items():
        setattr(d, k, v)
    return d


# ---------------------------------------------------------------------------
# CLI parsing
# ---------------------------------------------------------------------------


def test_parse_new_flags():
    a = parse_args(
        [
            "@c",
            "--media",
            "--media-min-size-mb",
            "2",
            "--media-ids",
            "1,2,3",
            "--exclude-users",
            "12,user34",
            "--repair",
        ]
    )
    assert a.media_min_size_mb == 2.0
    assert a.media_ids == "1,2,3"
    assert a.exclude_users == "12,user34"
    assert a.repair is True


# ---------------------------------------------------------------------------
# Min-size skip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_min_size_skips_tiny_files(tmp_path):
    d = _mixin(_media_min_size_mb=1)
    d._extract_binary_object = MagicMock(return_value=(object(), 1024))  # 1 KB
    d._download_binary_media = AsyncMock()

    _, status, size = await d._download_message_media_detailed(
        {"id": 1, "media": {"k": 1}}, tmp_path / "att"
    )
    assert status == "skipped"
    assert d._media_stats.skipped_files == 1
    d._download_binary_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_min_size_allows_large_files(tmp_path):
    d = _mixin(_media_min_size_mb=1)
    d._extract_binary_object = MagicMock(return_value=(object(), 5 * 1024 * 1024))

    async def fake(msg, media, to, mid):
        to.write_bytes(b"x" * 16)
        return to

    d._download_binary_media = fake
    _, status, _ = await d._download_message_media_detailed(
        {"id": 2, "media": {"k": 1}}, tmp_path / "att"
    )
    assert status == "downloaded"


# ---------------------------------------------------------------------------
# Repair mode: re-validate cached files
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_repair_redownloads_wrong_size(tmp_path):
    d = _mixin(_repair_mode=True)
    d._extract_binary_object = MagicMock(return_value=(object(), 100))

    ad = tmp_path / "att"
    existing = ad / "documents" / "3_x.bin"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"tiny")  # 4 bytes, declared 100 → invalid

    async def fake(msg, media, to, mid):
        to.write_bytes(b"y" * 100)
        return to

    d._download_binary_media = fake
    path, status, _ = await d._download_message_media_detailed(
        {"id": 3, "media": {"k": 1}}, ad
    )
    assert status == "downloaded"  # re-downloaded, not cached
    assert existing.read_bytes() == b"y" * 100


@pytest.mark.asyncio
async def test_repair_keeps_valid_cached(tmp_path):
    d = _mixin(_repair_mode=True)
    d._extract_binary_object = MagicMock(return_value=(object(), 4))

    ad = tmp_path / "att"
    existing = ad / "documents" / "4_x.bin"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"good")  # 4 bytes matches declared 4

    _, status, _ = await d._download_message_media_detailed(
        {"id": 4, "media": {"k": 1}}, ad
    )
    assert status == "cached"


def test_repair_off_by_default():
    assert _mixin()._resolve_repair_mode() is False
    assert _mixin(_repair_mode=True)._resolve_repair_mode() is True


# ---------------------------------------------------------------------------
# --media-ids restriction
# ---------------------------------------------------------------------------


def test_media_only_ids_inline():
    d = _mixin(_media_ids="5, 6, 7")
    assert d._resolve_media_only_ids() == {"5", "6", "7"}


def test_media_only_ids_from_file(tmp_path):
    f = tmp_path / "ids.txt"
    f.write_text("10\n11\n12\n", encoding="utf-8")
    d = _mixin(_media_ids=f"@{f}")
    assert d._resolve_media_only_ids() == {"10", "11", "12"}


def test_media_only_ids_none_by_default():
    assert _mixin()._resolve_media_only_ids() is None


@pytest.mark.asyncio
async def test_media_ids_restricts_downloads(tmp_path):
    events = []
    d = _mixin(_media_ids="2")
    d._progress_sink = events.append
    d._stop_requested = False
    d._premium_checked = True
    d._is_premium = False
    d._fast_dl_settings = (False, 1, 0)

    async def fake(msg, ad):
        return ad / "documents" / f"{msg['id']}_x.bin", "downloaded", 1

    d._download_message_media_detailed = AsyncMock(side_effect=fake)
    messages = [{"id": i, "media": object()} for i in (1, 2, 3)]
    await d.download_all_media(messages, tmp_path / "att")

    media_events = [e for e in events if e.get("type") == "media"]
    assert len(media_events) == 1  # only id 2 downloaded
    assert media_events[0]["total"] == 1


# ---------------------------------------------------------------------------
# Exclude users
# ---------------------------------------------------------------------------


def test_exclude_users_filter():
    messages = [
        {"id": 1, "from_id": {"user_id": 12}},
        {"id": 2, "from_id": {"user_id": 99}},
        {"id": 3, "from_id": {"user_id": 34}},
    ]
    kept = filter_out_excluded_users(messages, "12, user34")
    assert [m["id"] for m in kept] == [2]


def test_exclude_users_empty_keeps_all():
    messages = [{"id": 1, "from_id": {"user_id": 12}}]
    assert filter_out_excluded_users(messages, "") == messages
