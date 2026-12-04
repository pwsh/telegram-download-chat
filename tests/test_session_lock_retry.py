"""The Telegram session (a SQLite file) can be briefly locked by another
instance. ``_connect_with_lock_retry`` must ride out a transient lock and only
give up — with an actionable message — once retries are exhausted.
"""

import sqlite3
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.core.auth_utils import TelegramAuth, TelegramAuthError


def _auth():
    auth = TelegramAuth.__new__(TelegramAuth)
    auth.client = MagicMock()
    # Neutralize the best-effort busy-timeout poke; the retry loop is the SUT.
    auth._set_session_busy_timeout = lambda ms: None
    return auth


@pytest.mark.asyncio
async def test_connect_succeeds_after_transient_lock(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    auth = _auth()
    locked = sqlite3.OperationalError("database is locked")
    auth.client.connect = AsyncMock(side_effect=[locked, locked, None])

    await auth._connect_with_lock_retry(attempts=5, base_delay=0.0)

    assert auth.client.connect.await_count == 3


@pytest.mark.asyncio
async def test_connect_gives_up_with_actionable_error(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    auth = _auth()
    auth.client.connect = AsyncMock(
        side_effect=sqlite3.OperationalError("database is locked")
    )

    with pytest.raises(TelegramAuthError) as exc:
        await auth._connect_with_lock_retry(attempts=3, base_delay=0.0)

    assert "locked" in str(exc.value).lower()
    assert auth.client.connect.await_count == 3


@pytest.mark.asyncio
async def test_non_lock_operational_error_is_reraised_immediately(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    auth = _auth()
    auth.client.connect = AsyncMock(
        side_effect=sqlite3.OperationalError("no such table: sessions")
    )

    with pytest.raises(sqlite3.OperationalError):
        await auth._connect_with_lock_retry(attempts=3, base_delay=0.0)

    # A non-lock error must not be retried.
    assert auth.client.connect.await_count == 1


@pytest.mark.asyncio
async def test_close_swallows_locked_session():
    # A lock during disconnect (session-file teardown) is harmless and must
    # not propagate — otherwise it surfaces as a validation/connection error.
    auth = TelegramAuth.__new__(TelegramAuth)
    auth.client = MagicMock()
    auth.client.is_connected = MagicMock(return_value=True)
    auth.client.disconnect = AsyncMock(
        side_effect=sqlite3.OperationalError("database is locked")
    )

    await auth.close()  # must not raise

    assert auth.client is None
    assert auth._is_authenticated is False


@pytest.mark.asyncio
async def test_close_reraises_non_lock_error():
    auth = TelegramAuth.__new__(TelegramAuth)
    auth.client = MagicMock()
    auth.client.is_connected = MagicMock(return_value=True)
    auth.client.disconnect = AsyncMock(
        side_effect=sqlite3.OperationalError("disk I/O error")
    )

    with pytest.raises(sqlite3.OperationalError):
        await auth.close()

    # The client reference is still dropped even on a real error.
    assert auth.client is None
