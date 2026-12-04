"""Unresolvable senders must not cost a Telegram request per message."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon.tl.types import Channel

from telegram_download_chat.core.entities import EntitiesMixin


def _resolver(error):
    m = EntitiesMixin()
    m.config = {}
    m.logger = MagicMock()
    m._fetched_usernames_count = m._fetched_chatnames_count = 0
    m.client = MagicMock()
    m.client.is_connected.return_value = True
    m.client.get_entity = AsyncMock(side_effect=error)

    async def dialogs():
        m.scans += 1
        for d in ():
            yield d

    m.scans = 0
    m.client.iter_dialogs = dialogs
    return m


@pytest.mark.asyncio
async def test_unknown_user_is_looked_up_once():
    m = _resolver(ValueError("no such user"))
    assert [await m._get_user_display_name(7) for _ in range(3)] == ["7"] * 3
    assert m.client.get_entity.await_count == 1
    assert m.config.get("users_map", {}) == {}  # never persisted as a name


@pytest.mark.asyncio
async def test_unknown_peer_scans_dialogs_once():
    m = _resolver(ValueError("no such peer"))
    assert [await m._get_peer_display_name(7) for _ in range(3)] == ["7"] * 3
    assert m.scans == 1


@pytest.mark.asyncio
async def test_network_failure_is_retried():
    m = _resolver(ConnectionError("down"))
    await m._get_user_display_name(7)
    m.client.get_entity = AsyncMock(
        return_value=SimpleNamespace(first_name="Ann", last_name=None, username=None)
    )
    assert await m._get_user_display_name(7) == "Ann"


@pytest.mark.asyncio
async def test_failed_lookup_expires(monkeypatch):
    m = _resolver(ValueError("no such user"))
    await m._get_user_display_name(7)
    monkeypatch.setattr(EntitiesMixin, "_FAILED_LOOKUP_TTL", -1)
    await m._get_user_display_name(7)
    await m._get_user_display_name(7)
    assert m.client.get_entity.await_count >= 2


@pytest.mark.asyncio
async def test_failed_user_lookup_does_not_hide_channel_with_same_id():
    m = _resolver(ValueError("not a user"))
    await m._get_user_display_name(7)
    channel = MagicMock(spec=Channel)
    channel.title = "My Channel"
    m.get_entity = AsyncMock(return_value=channel)
    assert await m._get_peer_display_name(7) == "My Channel"
