"""Tests for expired-file-reference recovery in MediaMixin.

Cover the standard-downloader retry path: when a stale file reference raises
``FileReferenceExpiredError``, the message is refetched by id for a fresh
reference and the download is retried once.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon.errors import FileReferenceExpiredError
from telethon.tl.types import PeerChannel

from telegram_download_chat.core.media import MediaMixin, MediaStats


def _make_media_mixin() -> MediaMixin:
    """A minimal MediaMixin instance without running heavy __init__."""
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.client = MagicMock()
    d._current_entity = None
    return d


@pytest.mark.asyncio
async def test_refetch_message_uses_current_entity():
    d = _make_media_mixin()
    d._current_entity = object()
    fresh = MagicMock()
    fresh.media = object()
    d.client.get_messages = AsyncMock(return_value=fresh)

    result = await d._refetch_message(MagicMock(), "42")

    assert result is fresh
    d.client.get_messages.assert_awaited_once_with(d._current_entity, ids=42)


@pytest.mark.asyncio
async def test_refetch_message_returns_none_without_entity_or_peer():
    d = _make_media_mixin()
    message = MagicMock()
    message.peer_id = None
    d.client.get_messages = AsyncMock()

    result = await d._refetch_message(message, "42")

    assert result is None
    d.client.get_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_refetch_message_falls_back_to_peer_id():
    d = _make_media_mixin()
    peer = object()
    message = MagicMock()
    message.peer_id = peer
    fresh = MagicMock()
    fresh.media = object()
    d.client.get_messages = AsyncMock(return_value=fresh)

    result = await d._refetch_message(message, "7")

    assert result is fresh
    d.client.get_messages.assert_awaited_once_with(peer, ids=7)


@pytest.mark.asyncio
async def test_refetch_message_returns_none_when_no_media():
    d = _make_media_mixin()
    d._current_entity = object()
    fresh = MagicMock()
    fresh.media = None
    d.client.get_messages = AsyncMock(return_value=fresh)

    result = await d._refetch_message(MagicMock(), "9")

    assert result is None


@pytest.mark.asyncio
async def test_refetch_message_accepts_matching_media_identity():
    d = _make_media_mixin()
    d._current_entity = object()
    original = MagicMock()
    original.media = object()
    fresh = MagicMock()
    fresh.media = object()
    d.client.get_messages = AsyncMock(return_value=fresh)
    # Same underlying document/photo id on both sides.
    d._extract_binary_object = MagicMock(return_value=(MagicMock(id=111), 10))

    result = await d._refetch_message(original, "42")

    assert result is fresh


@pytest.mark.asyncio
async def test_refetch_message_rejects_changed_media_identity():
    d = _make_media_mixin()
    d._current_entity = object()
    original = MagicMock()
    original.media = object()
    fresh = MagicMock()
    fresh.media = object()
    d.client.get_messages = AsyncMock(return_value=fresh)
    # Original document id 111, refetched message now carries a different id 222.
    d._extract_binary_object = MagicMock(
        side_effect=[(MagicMock(id=111), 10), (MagicMock(id=222), 10)]
    )

    result = await d._refetch_message(original, "42")

    assert result is None


@pytest.mark.asyncio
async def test_refetch_message_returns_none_on_failure():
    d = _make_media_mixin()
    d._current_entity = object()
    d.client.get_messages = AsyncMock(side_effect=RuntimeError("boom"))

    result = await d._refetch_message(MagicMock(), "9")

    assert result is None


@pytest.mark.asyncio
async def test_standard_path_retries_after_expired_reference(tmp_path, monkeypatch):
    d = _make_media_mixin()
    d._current_entity = object()
    # Disable fast path so we go straight to the standard downloader.
    d._resolve_fast_download_settings = MagicMock(return_value=(False, 1, 0))
    d._extract_binary_object = MagicMock(return_value=(None, None))

    fresh = MagicMock()
    fresh.media = object()
    d._refetch_message = AsyncMock(return_value=fresh)

    download_to = tmp_path / "file.bin"
    message = MagicMock()
    message.peer_id = object()

    d.client.download_media = AsyncMock(
        side_effect=[FileReferenceExpiredError(request=None), str(download_to)]
    )

    result = await d._download_binary_media(message, object(), download_to, "55")

    assert result == download_to
    assert d.client.download_media.await_count == 2
    # Second call must use the refetched message.
    second_call = d.client.download_media.await_args_list[1]
    assert second_call.args[0] is fresh
    d._refetch_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_standard_path_propagates_when_refetch_fails(tmp_path):
    d = _make_media_mixin()
    d._resolve_fast_download_settings = MagicMock(return_value=(False, 1, 0))
    d._extract_binary_object = MagicMock(return_value=(None, None))
    d._refetch_message = AsyncMock(return_value=None)

    download_to = tmp_path / "file.bin"
    message = MagicMock()

    d.client.download_media = AsyncMock(
        side_effect=FileReferenceExpiredError(request=None)
    )

    with pytest.raises(FileReferenceExpiredError):
        await d._download_binary_media(message, object(), download_to, "55")

    d._refetch_message.assert_awaited_once()
    assert d.client.download_media.await_count == 1


@pytest.mark.asyncio
async def test_refetch_message_uses_the_comments_own_chat():
    """A comment lives in the discussion group, not in the chat being saved."""
    d = _make_media_mixin()
    d._current_entity = PeerChannel(100)
    comment = MagicMock(peer_id=PeerChannel(200))
    d.client.get_messages = AsyncMock(return_value=None)

    await d._refetch_message(comment, "42")

    d.client.get_messages.assert_awaited_once_with(PeerChannel(200), ids=42)


# ---------------------------------------------------------------------------
# Parallel path: an expired link is renewed without losing the connections
# ---------------------------------------------------------------------------


def _msg(link: str) -> SimpleNamespace:
    return SimpleNamespace(
        peer_id=object(), media=SimpleNamespace(id=1, file_reference=link)
    )


def _parallel_downloader(monkeypatch, valid_links):
    """A downloader whose parallel path only accepts ``valid_links``."""
    d = _make_media_mixin()
    d._current_entity = object()
    d._media_stats = MediaStats()
    d._resolve_fast_download_settings = MagicMock(return_value=(True, 4, 0))
    d._extract_binary_object = lambda media: (media, 4)
    d.client.get_messages = AsyncMock(side_effect=lambda *a, **k: _msg("fresh"))
    d.client.download_media = AsyncMock(
        side_effect=lambda message, file, **k: Path(file).write_bytes(b"slow")
        and str(file)
    )
    d.links = []

    async def fast(client, obj, fh, **kwargs):
        d.links.append(obj.file_reference)
        fh.write(b"half")
        if obj.file_reference not in valid_links:
            raise FileReferenceExpiredError(request=None)
        fh.seek(0)
        fh.write(b"fast")

    monkeypatch.setattr("telegram_download_chat.core.media.fast_download_file", fast)
    return d


async def _fetch(d, tmp_path, message_id="5"):
    message = _msg("old")
    target = tmp_path / f"{message_id}.bin"
    result = await d._download_binary_media(message, message.media, target, message_id)
    assert result == target
    return target.read_bytes()


@pytest.mark.asyncio
async def test_expired_link_is_renewed_and_stays_parallel(tmp_path, monkeypatch):
    d = _parallel_downloader(monkeypatch, {"fresh"})

    assert await _fetch(d, tmp_path) == b"fast"

    assert d.links == ["old", "fresh"]
    d.client.download_media.assert_not_awaited()
    d.logger.warning.assert_not_called()
    assert d._media_stats.expired_reference_retries == 1
    assert d._media_stats.fast_download_fallbacks == 0


@pytest.mark.asyncio
async def test_later_files_get_a_fresh_link_before_they_start(tmp_path, monkeypatch):
    """A failed attempt costs its connections, so it must happen only once."""
    d = _parallel_downloader(monkeypatch, {"fresh"})
    await _fetch(d, tmp_path, "5")
    d.links.clear()

    assert await _fetch(d, tmp_path, "6") == b"fast"

    assert d.links == ["fresh"]


@pytest.mark.asyncio
async def test_working_links_are_not_renewed(tmp_path, monkeypatch):
    d = _parallel_downloader(monkeypatch, {"old"})

    assert await _fetch(d, tmp_path) == b"fast"

    d.client.get_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_falls_back_when_the_renewed_link_fails_too(tmp_path, monkeypatch):
    d = _parallel_downloader(monkeypatch, set())

    assert await _fetch(d, tmp_path) == b"slow"

    assert d.links == ["old", "fresh"]
    assert d._media_stats.fast_download_fallbacks == 1
    # The single connection starts from the newest link.
    assert d.client.download_media.await_args.args[0].media.file_reference == "fresh"


@pytest.mark.asyncio
async def test_falls_back_when_the_link_cannot_be_renewed(tmp_path, monkeypatch):
    d = _parallel_downloader(monkeypatch, {"fresh"})
    d.client.get_messages = AsyncMock(side_effect=RuntimeError("boom"))

    assert await _fetch(d, tmp_path) == b"slow"

    assert d.links == ["old"]
    assert d._media_stats.fast_download_fallbacks == 1
