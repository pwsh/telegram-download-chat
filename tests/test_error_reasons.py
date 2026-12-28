"""The log must say why Telegram refused a request, not only that it did."""

import logging
from unittest.mock import AsyncMock

import pytest
from telethon import errors
from telethon.client.users import UserMethods

from telegram_download_chat.core.client import ReasonedTelegramClient
from telegram_download_chat.core.config import ConfigMixin


def _client(monkeypatch, error):
    monkeypatch.setattr(UserMethods, "_call", AsyncMock(side_effect=error))
    client = object.__new__(ReasonedTelegramClient)
    client.flood_sleep_threshold = 60
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        errors.TimedOutError(None, "TIMEOUT"),
        errors.RpcCallFailError(None),
        errors.FloodWaitError(None, capture=5),
    ],
)
async def test_exhausted_retries_name_the_cause(monkeypatch, error):
    client = _client(monkeypatch, error)
    # Still a ValueError: callers treat "gave up after retries" as before.
    with pytest.raises(ValueError, match=type(error).__name__) as info:
        await client._call(None, None)
    assert info.value.__cause__ is error


@pytest.mark.asyncio
async def test_long_flood_wait_still_reaches_the_caller(monkeypatch):
    client = _client(monkeypatch, errors.FloodWaitError(None, capture=600))
    with pytest.raises(errors.FloodWaitError):
        await client._call(None, None)


@pytest.mark.asyncio
async def test_other_errors_are_untouched(monkeypatch):
    client = _client(monkeypatch, errors.FileReferenceExpiredError(None))
    with pytest.raises(errors.FileReferenceExpiredError):
        await client._call(None, None)


def test_client_keeps_the_last_error():
    client = ReasonedTelegramClient(None, 1, "x")
    assert client._raise_last_call_error is True


def test_telethon_warnings_reach_the_log_file(tmp_path):
    app = ConfigMixin()
    log = tmp_path / "app.log"
    app.config = {"settings": {"log_file": str(log)}}
    telethon = logging.getLogger("telethon")
    saved = telethon.handlers[:], telethon.propagate
    try:
        app._setup_logging()
        app._setup_logging()  # must not duplicate lines
        logging.getLogger("telethon.client.users").warning("internal issues X")
        assert log.read_text(encoding="utf-8").count("internal issues X") == 1
    finally:
        for h in [*telethon.handlers, *app.logger.handlers]:
            h.close()
        telethon.handlers[:], telethon.propagate = saved
        app.logger.handlers.clear()
        app.logger.propagate = True
