"""Hard-throttle and storage-outage resilience.

When Telegram keeps throttling at minimum parallelism the run pauses globally
(escalating backoff) instead of hammering; an explicit FLOOD_WAIT is honored
rather than failing the file; and a dead download folder (network share
offline) is waited out instead of being mistaken for a Telegram failure.
"""

import asyncio
import logging
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon.errors import FloodWaitError

from telegram_download_chat.core.fast_download import _ServerClosedRewriteFilter
from telegram_download_chat.core.media import MediaMixin


def _mixin(tmp_path=None):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.client = MagicMock()
    d.client.is_connected = MagicMock(return_value=True)
    d.ensure_connected = AsyncMock(return_value=True)
    d._cooldown_until = 0.0
    d._cooldown_step = 0
    return d


# ---------------------------------------------------------------------------
# Global cooldown
# ---------------------------------------------------------------------------


def test_cooldown_escalates_and_caps():
    d = _mixin()
    d._escalate_cooldown()
    first = d._cooldown_until - time.monotonic()
    assert 25 <= first <= 31  # ~30s base
    d._cooldown_until = 0.0
    for _ in range(10):
        d._escalate_cooldown()
        d._cooldown_until = 0.0  # allow each escalation to apply
    d._escalate_cooldown()
    capped = d._cooldown_until - time.monotonic()
    assert capped <= MediaMixin._GLOBAL_COOLDOWN_MAX + 1


def test_cooldown_never_shrinks():
    d = _mixin()
    d._set_global_cooldown(100, "test")
    until = d._cooldown_until
    d._set_global_cooldown(5, "smaller must not cut the pause short")
    assert d._cooldown_until == until


def test_in_cooldown():
    d = _mixin()
    assert d._in_cooldown() is False
    d._set_global_cooldown(60, "test")
    assert d._in_cooldown() is True


# ---------------------------------------------------------------------------
# FloodWait: honored, retried, cooldown shared
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_flood_wait_is_waited_out_and_retried(tmp_path, monkeypatch):
    d = _mixin()
    d._sleep_with_stop = AsyncMock(return_value=True)
    target = tmp_path / "5_x.bin"
    calls = {"n": 0}

    async def flaky(message, media, dl_to, message_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise FloodWaitError(request=None, capture=42)
        dl_to.write_bytes(b"ok")
        return dl_to

    d._download_binary_media_once = flaky
    result = await d._download_binary_media({}, {}, target, "5")
    assert result == target
    d._sleep_with_stop.assert_awaited_once_with(43)  # seconds + 1
    assert d._in_cooldown()  # other workers pause too
    assert d._cooldown_step == 0  # success reset the escalation ladder


# ---------------------------------------------------------------------------
# Destination (network share) outage
# ---------------------------------------------------------------------------


def test_destination_available_probe(tmp_path):
    assert MediaMixin._destination_available(tmp_path) is True
    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    # A path *under a file* cannot be created -> unavailable.
    assert MediaMixin._destination_available(blocker / "sub") is False


@pytest.mark.asyncio
async def test_storage_outage_waits_and_retries_without_burning_budget(tmp_path):
    """OSErrors caused by a dead download folder must wait for the folder,
    not count against the while-connected failure budget (which previously
    failed the file after 3 attempts even though Telegram was fine)."""
    d = _mixin()
    target = tmp_path / "docs" / "5_x.bin"
    target.parent.mkdir(parents=True)
    calls = {"n": 0}
    outage = {"active": True}

    async def flaky(message, media, dl_to, message_id):
        calls["n"] += 1
        if outage["active"]:
            raise OSError(64, "The specified network name is no longer available")
        dl_to.write_bytes(b"ok")
        return dl_to

    def probe(directory):
        return not outage["active"]

    async def wait_for_dest(directory):
        outage["active"] = False  # the share comes back while waiting
        return True

    d._download_binary_media_once = flaky
    d._destination_available = probe
    d._wait_for_destination = wait_for_dest

    result = await d._download_binary_media({}, {}, target, "5")
    assert result == target
    assert calls["n"] == 2  # failed once during the outage, retried once after
    d.ensure_connected.assert_not_awaited()  # Telegram was never the problem


@pytest.mark.asyncio
async def test_wait_for_destination_backs_off_then_returns(monkeypatch, tmp_path):
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    d = _mixin()
    states = iter([False, False, True])
    d._destination_available = lambda directory: next(states)
    assert await d._wait_for_destination(tmp_path) is True
    assert sleeps == [5.0, 10.0]  # exponential backoff


# ---------------------------------------------------------------------------
# Log-spam suppression
# ---------------------------------------------------------------------------


def _record(msg):
    logger = logging.getLogger("test.connection")
    return logger.makeRecord(
        name=logger.name,
        level=logging.WARNING,
        fn=__file__,
        lno=0,
        msg=msg,
        args=(),
        exc_info=None,
    )


def test_server_closed_spam_is_rate_limited():
    f = _ServerClosedRewriteFilter()
    r1 = _record("Server closed the connection: 0 bytes read")
    assert f.filter(r1) is True
    assert r1.getMessage().startswith("Rate limited by Telegram")

    # A burst within the window is suppressed…
    for _ in range(50):
        assert f.filter(_record("Server closed the connection: reset")) is False

    # …and the next emitted line reports the suppressed count.
    f._last_emit = time.monotonic() - 999
    r2 = _record("Server closed the connection: reset")
    assert f.filter(r2) is True
    assert "50 similar" in r2.getMessage()

    # Unrelated records always pass untouched.
    r3 = _record("Connecting to dc 2...")
    assert f.filter(r3) is True
    assert r3.getMessage() == "Connecting to dc 2..."
