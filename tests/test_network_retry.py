"""Continuous retry with backoff when the network drops.

Covers the reconnect-wait helper, network-error classification, the per-file
media retry, the message-fetch loop retry, and the initial-connect backoff.
"""

import asyncio
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.core.auth import AuthMixin
from telegram_download_chat.core.auth_utils import TelegramAuth, TelegramAuthError
from telegram_download_chat.core.download import DownloadMixin
from telegram_download_chat.core.media import MediaMixin


def _auth_mixin(connected=True, stop=None):
    d = AuthMixin.__new__(AuthMixin)
    d.logger = MagicMock()
    d.client = MagicMock()
    d.client.is_connected = MagicMock(return_value=connected)
    d.client.connect = AsyncMock()
    if stop is not None:
        d._check_stop_signal = stop
    return d


# ---------------------------------------------------------------------------
# ensure_connected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ensure_connected_immediate_when_connected():
    d = _auth_mixin(connected=True)
    assert await d.ensure_connected() is True


@pytest.mark.asyncio
async def test_ensure_connected_waits_then_reconnects(monkeypatch):
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    d = _auth_mixin(connected=False)
    # is_connected: False (check), False (post-connect recheck), then True.
    d.client.is_connected = MagicMock(side_effect=[False, False, False, True])

    assert await d.ensure_connected("test") is True
    assert sleeps  # waited at least once
    assert sleeps == sorted(sleeps)  # backoff never shrinks


@pytest.mark.asyncio
async def test_ensure_connected_aborts_on_stop(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    d = _auth_mixin(connected=False, stop=lambda: "now")
    assert await d.ensure_connected() is False


def test_is_network_error_classification():
    assert AuthMixin._is_network_error(ConnectionError("x"))
    assert AuthMixin._is_network_error(ConnectionResetError("x"))
    assert AuthMixin._is_network_error(TimeoutError("x"))
    assert AuthMixin._is_network_error(OSError("socket down"))
    assert not AuthMixin._is_network_error(PermissionError("denied"))
    assert not AuthMixin._is_network_error(ValueError("nope"))


# ---------------------------------------------------------------------------
# Per-file media retry
# ---------------------------------------------------------------------------


def _media_mixin():
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.client = MagicMock()
    d.ensure_connected = AsyncMock(return_value=True)
    # Provided by AuthMixin on the real composed downloader class.
    d._is_network_error = AuthMixin._is_network_error
    return d


@pytest.mark.asyncio
async def test_media_download_retries_through_outage(tmp_path):
    d = _media_mixin()
    d.client.is_connected = MagicMock(return_value=False)  # outage
    target = tmp_path / "5_x.bin"
    calls = {"n": 0}

    async def flaky(message, media, dl_to, message_id):
        calls["n"] += 1
        if calls["n"] < 3:
            dl_to.touch()  # dead transfer leaves a partial
            raise ConnectionError("link down")
        dl_to.write_bytes(b"ok")
        return dl_to

    d._download_binary_media_once = flaky
    result = await d._download_binary_media({}, {}, target, "5")
    assert result == target
    assert target.read_bytes() == b"ok"
    assert d.ensure_connected.await_count == 2  # waited during the outage


@pytest.mark.asyncio
async def test_media_download_gives_up_when_connected_and_failing(tmp_path):
    d = _media_mixin()
    d.client.is_connected = MagicMock(return_value=True)  # NOT an outage

    async def always_fails(message, media, dl_to, message_id):
        raise OSError("disk problem")

    d._download_binary_media_once = always_fails
    with pytest.raises(OSError):
        await d._download_binary_media({}, {}, tmp_path / "x.bin", "5")
    # Bounded retries while connected — no infinite loop.
    assert (
        d.ensure_connected.await_count
        == MediaMixin._NETWORK_RETRY_LIMIT_WHILE_CONNECTED - 1
    )


@pytest.mark.asyncio
async def test_media_download_non_network_error_raises_immediately(tmp_path):
    d = _media_mixin()

    async def bad(message, media, dl_to, message_id):
        raise ValueError("not a network problem")

    d._download_binary_media_once = bad
    with pytest.raises(ValueError):
        await d._download_binary_media({}, {}, tmp_path / "x.bin", "5")
    assert d.ensure_connected.await_count == 0


# ---------------------------------------------------------------------------
# Message-fetch loop retry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_download_chat_rides_out_network_error(tmp_path):
    d = DownloadMixin.__new__(DownloadMixin)
    d.logger = MagicMock()
    d.get_entity = AsyncMock(return_value=MagicMock())
    d._check_stop_signal = lambda: None
    d.ensure_connected = AsyncMock(return_value=True)
    d._is_network_error = AuthMixin._is_network_error

    empty = MagicMock()
    empty.messages = []
    client = MagicMock()
    client.__call__ = AsyncMock()
    calls = {"n": 0}

    async def flaky_request(req):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("dropped")
        return empty

    d.client = MagicMock(side_effect=flaky_request)
    d.client.is_connected = MagicMock(return_value=True)

    messages = await d.download_chat("@c", output_file=None, save_partial=False)
    assert messages == []
    assert calls["n"] == 2  # failed once, retried, completed
    d.ensure_connected.assert_awaited_once()


# ---------------------------------------------------------------------------
# Initial connect backoff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_initial_connect_retries_network_errors(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    auth = TelegramAuth.__new__(TelegramAuth)
    auth.client = MagicMock()
    auth._set_session_busy_timeout = lambda ms: None
    auth.client.connect = AsyncMock(
        side_effect=[ConnectionError("net down"), OSError("still down"), None]
    )
    await auth._connect_with_lock_retry()
    assert auth.client.connect.await_count == 3


@pytest.mark.asyncio
async def test_initial_connect_gives_up_after_backoff_schedule(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    auth = TelegramAuth.__new__(TelegramAuth)
    auth.client = MagicMock()
    auth._set_session_busy_timeout = lambda ms: None
    auth.client.connect = AsyncMock(side_effect=ConnectionError("net down"))
    with pytest.raises(TelegramAuthError) as exc:
        await auth._connect_with_lock_retry()
    assert "network" in str(exc.value).lower()
    # One attempt per backoff slot plus the final failing attempt.
    assert auth.client.connect.await_count == len(TelegramAuth._NETWORK_BACKOFF) + 1


@pytest.mark.asyncio
async def test_initial_connect_lock_retry_still_works(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    auth = TelegramAuth.__new__(TelegramAuth)
    auth.client = MagicMock()
    auth._set_session_busy_timeout = lambda ms: None
    locked = sqlite3.OperationalError("database is locked")
    auth.client.connect = AsyncMock(side_effect=[locked, None])
    await auth._connect_with_lock_retry()
    assert auth.client.connect.await_count == 2
