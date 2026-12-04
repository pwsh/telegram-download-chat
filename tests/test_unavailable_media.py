"""Tests for recording permanently-unavailable media and verify's handling.

When a download fails terminally — above all an expired file reference whose
refetch restores nothing (deleted / self-destructing media) — the file is
recorded in ``attachments/.unavailable.json``; --verify reports such files
separately instead of flagging the archive incomplete forever.
"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon.errors import FileReferenceExpiredError

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.hashes import UnavailableManifest
from telegram_download_chat.core.media import MediaMixin, MediaStats
from telegram_download_chat.core.verify import verify_download

# ---------------------------------------------------------------------------
# UnavailableManifest
# ---------------------------------------------------------------------------


def test_unavailable_manifest_round_trip(tmp_path):
    m = UnavailableManifest(tmp_path)
    m.record("videos\\5410_clip.mp4", 5410, "expired", permanent=True)
    m.record("videos/5410_clip.mp4", 5410, "expired again", permanent=False)
    m.save()

    m2 = UnavailableManifest(tmp_path)
    entry = m2.get("videos/5410_clip.mp4")
    assert entry["message_id"] == 5410
    assert entry["attempts"] == 2
    # Once marked permanent, a later non-permanent failure keeps the flag.
    assert entry["permanent"] is True

    m2.clear("videos/5410_clip.mp4")
    m2.save()
    assert UnavailableManifest(tmp_path).get("videos/5410_clip.mp4") is None


# ---------------------------------------------------------------------------
# Recording during downloads
# ---------------------------------------------------------------------------


def _make_media_mixin():
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.client = MagicMock()
    d.config = {"settings": {}}
    d._media_stats = MediaStats()
    d.get_filename = lambda media: "x.bin"
    d._get_media_category = lambda media: "documents"
    d._serialize_synthetic_media = lambda media, target: False
    d._extract_binary_object = lambda media: (None, None)
    return d


@pytest.mark.asyncio
async def test_expired_reference_records_permanent_unavailable(tmp_path):
    d = _make_media_mixin()

    async def boom(message, media, download_to, message_id):
        raise FileReferenceExpiredError(request=None)

    d._download_binary_media = boom

    ad = tmp_path / "attachments"
    path, status, _ = await d._download_message_media_detailed(
        {"id": 5410, "media": {"k": 1}}, ad
    )
    assert path is None
    assert status == "unavailable"
    # Permanently unavailable is tracked separately from failures: it can
    # never succeed, so it must not block the min-date advance forever.
    assert d._media_stats.failed_files == 0
    assert d._media_stats.unavailable_files == 1

    entry = d._get_unavailable_manifest(ad).get("documents/5410_x.bin")
    assert entry["permanent"] is True
    assert entry["message_id"] == "5410"


@pytest.mark.asyncio
async def test_generic_failure_records_transient(tmp_path):
    d = _make_media_mixin()

    async def boom(message, media, download_to, message_id):
        raise RuntimeError("network blip")

    d._download_binary_media = boom

    ad = tmp_path / "attachments"
    _, status, _ = await d._download_message_media_detailed(
        {"id": 7, "media": {"k": 1}}, ad
    )
    assert status == "failed"
    entry = d._get_unavailable_manifest(ad).get("documents/7_x.bin")
    assert entry["permanent"] is False
    assert "network blip" in entry["reason"]


@pytest.mark.asyncio
async def test_successful_download_clears_unavailable_entry(tmp_path):
    d = _make_media_mixin()
    ad = tmp_path / "attachments"

    # Previously recorded as failed…
    manifest = d._get_unavailable_manifest(ad)
    manifest.record("documents/9_x.bin", 9, "was failing", permanent=False)

    async def ok(message, media, download_to, message_id):
        download_to.write_bytes(b"data")
        return download_to

    d._download_binary_media = ok

    _, status, _ = await d._download_message_media_detailed(
        {"id": 9, "media": {"k": 1}}, ad
    )
    assert status == "downloaded"
    assert manifest.get("documents/9_x.bin") is None


# ---------------------------------------------------------------------------
# Verify treats recorded-unavailable files as informational
# ---------------------------------------------------------------------------


def _server_msg(mid, day, media=None):
    return SimpleNamespace(
        id=mid, date=datetime(2026, 1, day, 12, 0, tzinfo=timezone.utc), media=media
    )


def _make_verify_downloader(server_msgs):
    d = MagicMock()
    d.logger = MagicMock()
    d.get_entity = AsyncMock(return_value=object())
    d.get_entity_name = AsyncMock(return_value="chat")
    d.get_filename = lambda media: "x.bin" if media else None
    d._get_media_category = lambda media: "documents"
    d._extract_binary_object = lambda media: (media, 4)
    d._resolve_media_skip_types = lambda: set()
    d._resolve_media_max_size_bytes = lambda: None
    d.get_predicted_attachment_path = lambda media, mid, ad: f"documents/{mid}_x.bin"

    async def fake_iter(entity):
        for m in server_msgs:
            yield m

    d.client.iter_messages = fake_iter
    return d


VERIFY_ARGS = [
    "@chat",
    "--verify",
    "--media",
    "--min-date",
    "2026-01-01",
    "--max-date",
    "2026-01-31",
]


@pytest.mark.asyncio
async def test_verify_reports_recorded_unavailable_as_complete(tmp_path):
    media = object()
    d = _make_verify_downloader([_server_msg(1, 5, media)])
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir(parents=True)
    (chat_dir / "messages.json").write_text(
        json.dumps([{"id": 1, "date": "2026-01-05T12:00:00+00:00"}]),
        encoding="utf-8",
    )
    manifest = UnavailableManifest(chat_dir / "attachments")
    manifest.record("documents/1_x.bin", 1, "expired reference", permanent=True)
    manifest.save()

    result = await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)
    assert result["attachments_unavailable_ids"] == [1]
    assert result["attachments_missing"] == 0
    assert result["complete"] is True


@pytest.mark.asyncio
async def test_verify_unrecorded_missing_file_still_fails(tmp_path):
    media = object()
    d = _make_verify_downloader([_server_msg(1, 5, media)])
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir(parents=True)
    (chat_dir / "messages.json").write_text(
        json.dumps([{"id": 1, "date": "2026-01-05T12:00:00+00:00"}]),
        encoding="utf-8",
    )

    result = await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)
    assert result["attachments_missing_ids"] == [1]
    assert result["complete"] is False
