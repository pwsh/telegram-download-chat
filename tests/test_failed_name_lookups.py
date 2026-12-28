"""Unresolvable senders must not cost a Telegram request per message."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon import errors
from telethon.tl.types import Channel, User, UserEmpty

from telegram_download_chat.core.entities import EntitiesMixin
from telegram_download_chat.core.failed_lookups import FailedLookups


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


# --- remembered between runs --------------------------------------------------
#
# Every chat is downloaded by a new process. Without a saved record, a group
# with thousands of unresolvable senders asked Telegram about each one again on
# every run that had new messages.

NOT_FOUND = ValueError("Could not find the input entity for PeerUser(user_id=7)")


def _run(tmp_path, error=NOT_FOUND, account=1):
    """A resolver as a new process would create it, sharing one data folder."""
    m = _resolver(error)
    m.config_path = str(tmp_path / "config.yml")
    m._self_id = account
    return m


@pytest.mark.asyncio
async def test_unknown_user_is_not_looked_up_by_the_next_run(tmp_path):
    first = _run(tmp_path)
    await first._get_user_display_name(7)
    first._save_failed_lookups()

    second = _run(tmp_path)
    assert await second._get_user_display_name(7) == "7"
    second.client.get_entity.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_peer_is_not_looked_up_by_the_next_run(tmp_path):
    first = _run(tmp_path)
    await first._get_peer_display_name(7)
    first._save_failed_lookups()

    second = _run(tmp_path)
    assert await second._get_peer_display_name(7) == "7"
    second.client.get_entity.assert_not_awaited()
    assert second.scans == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("down"),
        RuntimeError("Failed to connect to Telegram"),
        ValueError("Request was unsuccessful 6 time(s)"),
    ],
)
async def test_only_a_definite_not_found_is_remembered(tmp_path, error):
    first = _run(tmp_path, error)
    await first._get_user_display_name(7)
    await first._get_peer_display_name(7)
    first._save_failed_lookups()

    second = _run(tmp_path)
    await second._get_user_display_name(7)
    assert second.client.get_entity.await_count == 1


@pytest.mark.asyncio
async def test_remembered_failure_is_not_used_for_another_account(tmp_path):
    first = _run(tmp_path)
    await first._get_user_display_name(7)
    first._save_failed_lookups()

    other = _run(tmp_path, account=2)
    await other._get_user_display_name(7)
    assert other.client.get_entity.await_count == 1


@pytest.mark.asyncio
async def test_expired_failures_are_retried_a_few_per_run(tmp_path, monkeypatch):
    first = _run(tmp_path)
    for uid in range(1, 6):
        await first._get_user_display_name(uid)
    first._save_failed_lookups()

    monkeypatch.setattr(FailedLookups, "RETRY_AFTER", -1)
    monkeypatch.setattr(FailedLookups, "MAX_RETRIES_PER_RUN", 2)
    second = _run(tmp_path)
    for uid in range(1, 6):
        await second._get_user_display_name(uid)
    assert second.client.get_entity.await_count == 2


@pytest.mark.asyncio
async def test_sender_of_a_new_message_is_looked_up_again(tmp_path):
    """Telegram sends the author along with a new message, so it can resolve."""
    first = _run(tmp_path)
    await first._get_user_display_name(7)
    first._save_failed_lookups()

    second = _run(tmp_path)
    second.client.get_entity = AsyncMock(
        return_value=SimpleNamespace(first_name="Ann", last_name=None, username=None)
    )
    second._forget_failed_senders([SimpleNamespace(sender_id=7), {"sender_id": 8}])
    assert await second._get_user_display_name(7) == "Ann"


def test_damaged_record_is_ignored(tmp_path):
    (tmp_path / "failed_lookups.json").write_text("{oops", encoding="utf-8")
    assert not FailedLookups(tmp_path / "failed_lookups.json", 1).skip("user", 7)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        UserEmpty(7),
        User(7, deleted=True),
        errors.UserIdInvalidError(None),
    ],
    ids=["empty", "deleted", "invalid"],
)
async def test_account_without_a_name_is_not_looked_up_again(tmp_path, reply):
    """Deleted accounts: Telegram knows the id but has no name for it."""
    first = _run(tmp_path)
    first.client.get_entity = AsyncMock(side_effect=[reply])
    assert [await first._get_user_display_name(7) for _ in range(2)] == ["7", "7"]
    first._save_failed_lookups()

    second = _run(tmp_path)
    await second._get_user_display_name(7)
    second.client.get_entity.assert_not_awaited()


@pytest.mark.asyncio
async def test_log_says_how_many_lookups_failed_and_why(tmp_path):
    m = _run(tmp_path)
    m.client.get_entity = AsyncMock(
        side_effect=[UserEmpty(1), UserEmpty(2), RuntimeError("odd")]
    )
    for uid in (1, 2, 3):
        await m._get_user_display_name(uid)
    m._save_failed_lookups()
    m._save_failed_lookups()  # reported once
    lines = [c.args[0] % c.args[1:] for c in m.logger.info.call_args_list]
    assert lines == ["No name found for 3 sender(s): 2 no name, 1 RuntimeError"]
