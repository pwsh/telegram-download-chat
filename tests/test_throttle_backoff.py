"""Tests for download-speed diagnostics and adaptive throttle backoff.

Covers the accelerated-crypto (cryptg/libssl) warning, the escalating
parallelism reduction under Telegram rate limiting (connections first, then
file-level concurrency down to individual downloads), and the throttle info
surfaced in the run summary.
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from telegram_download_chat.core.media import MediaMixin, MediaStats


def _make_media_mixin() -> MediaMixin:
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    return d


# ---------------------------------------------------------------------------
# Accelerated-crypto diagnostic
# ---------------------------------------------------------------------------


def test_slow_crypto_warning_when_unaccelerated(monkeypatch):
    d = _make_media_mixin()
    monkeypatch.setattr(
        MediaMixin, "_accelerated_crypto_available", staticmethod(lambda: False)
    )
    d._warn_if_slow_crypto()
    assert d.logger.warning.called
    assert "cryptg" in d.logger.warning.call_args[0][0]


def test_no_crypto_warning_when_accelerated(monkeypatch):
    d = _make_media_mixin()
    monkeypatch.setattr(
        MediaMixin, "_accelerated_crypto_available", staticmethod(lambda: True)
    )
    d._warn_if_slow_crypto()
    assert not d.logger.warning.called


def test_accelerated_crypto_detected_in_this_env():
    # cryptg is now a project dependency, so the venv must have it.
    assert MediaMixin._accelerated_crypto_available() is True


# ---------------------------------------------------------------------------
# Escalating backoff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_throttle_halves_connections_and_counts():
    d = _make_media_mixin()
    d._media_stats = MediaStats()
    d._threads_lock = asyncio.Lock()
    d._current_connections = 4

    await d._reduce_threads_on_throttle(4)
    assert d._current_connections == 2
    await d._reduce_threads_on_throttle(2)
    assert d._current_connections == 1
    assert d._media_stats.throttle_reductions == 2

    # Stale signals from senders that started at a higher count are ignored.
    await d._reduce_threads_on_throttle(4)
    assert d._current_connections == 1


@pytest.mark.asyncio
async def test_persistent_throttle_lowers_live_limit():
    d = _make_media_mixin()
    d.config = {"settings": {"media_concurrency": 3}}
    d._media_stats = MediaStats()
    d._threads_lock = asyncio.Lock()
    d._current_connections = 1
    d._throttle_ceiling = None
    d._concurrency_cache = None
    d._last_shrink = -100.0  # far past the cooldown

    assert d._live_concurrency_limit() == 3
    await d._reduce_threads_on_throttle(1)
    assert d._throttle_ceiling == 2
    assert d._live_concurrency_limit() == 2
    assert d._media_stats.throttle_reductions == 1

    # Within the cooldown window a second signal changes nothing.
    await d._reduce_threads_on_throttle(1)
    assert d._live_concurrency_limit() == 2


@pytest.mark.asyncio
async def test_shrink_stops_at_individual_downloads():
    d = _make_media_mixin()
    d.config = {"settings": {"media_concurrency": 1}}
    d._media_stats = MediaStats()
    d._throttle_ceiling = None
    d._concurrency_cache = None
    d._last_shrink = -100.0

    d._request_concurrency_shrink()
    # Already at one download at a time — nothing more to reduce.
    assert d._live_concurrency_limit() == 1
    assert d._media_stats.throttle_reductions == 0


def test_live_limit_tracks_config_changes():
    """Raising/lowering the setting mid-run changes the live limit."""
    d = _make_media_mixin()
    d.config = {"settings": {"media_concurrency": 5}}
    d._throttle_ceiling = None
    d._concurrency_cache = None
    assert d._live_concurrency_limit() == 5

    # Simulate the settings changing on disk: expire the cache and lower it.
    d.config = {"settings": {"media_concurrency": 2}}
    d._concurrency_cache = None
    assert d._live_concurrency_limit() == 2

    # Raise it again — and a throttle ceiling still caps it.
    d.config = {"settings": {"media_concurrency": 8}}
    d._concurrency_cache = None
    d._throttle_ceiling = 4
    assert d._live_concurrency_limit() == 4


# ---------------------------------------------------------------------------
# Summary surfacing
# ---------------------------------------------------------------------------


def test_summary_line_reports_throttling():
    s = MediaStats(
        downloaded_files=5,
        downloaded_bytes=1024,
        throttle_reductions=3,
        final_connections=1,
        final_concurrency=2,
    )
    line = s.summary_line()
    assert "parallelism reduced 3×" in line
    assert "1 connection(s) × 2 file(s)" in line

    quiet = MediaStats(downloaded_files=5, downloaded_bytes=1024)
    assert "throttled" not in quiet.summary_line()


def test_summary_event_carries_throttle_fields():
    ev = MediaStats(
        throttle_reductions=2, final_connections=1, final_concurrency=1
    ).to_event()
    assert ev["throttle_reductions"] == 2
    assert ev["final_connections"] == 1
    assert ev["final_concurrency"] == 1
