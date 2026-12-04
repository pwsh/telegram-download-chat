"""Tests for the download-control settings: concurrency, speed limit, theme.

Covers the async token-bucket ``RateLimiter``, the config resolution of
``settings.media_concurrency`` / ``settings.media_speed_limit_mbps`` in the
media mixin, and the light/dark app theme stylesheets.
"""

import asyncio
import time
from unittest.mock import MagicMock

import pytest

from telegram_download_chat.core.media import MediaMixin
from telegram_download_chat.core.rate_limiter import RateLimiter


def _make_media_mixin(settings=None) -> MediaMixin:
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": settings or {}}
    return d


# ---------------------------------------------------------------------------
# RateLimiter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rate_limiter_disabled_never_sleeps():
    limiter = RateLimiter(0)
    start = time.monotonic()
    for _ in range(100):
        await limiter.acquire(10**9)
    assert time.monotonic() - start < 0.5


@pytest.mark.asyncio
async def test_rate_limiter_paces_transfers():
    # 1 MB/s with a small burst: 3 x 256 KB beyond the burst should take
    # roughly (768KB - burst 256KB) / 1MBps ~ 0.5s.
    limiter = RateLimiter(1024 * 1024, burst_bytes=256 * 1024)
    start = time.monotonic()
    for _ in range(3):
        await limiter.acquire(256 * 1024)
    elapsed = time.monotonic() - start
    assert elapsed >= 0.4


@pytest.mark.asyncio
async def test_rate_limiter_shared_across_tasks():
    """The limit bounds the total across concurrent acquirers."""
    limiter = RateLimiter(1024 * 1024, burst_bytes=128 * 1024)

    async def consume():
        await limiter.acquire(256 * 1024)

    start = time.monotonic()
    await asyncio.gather(consume(), consume(), consume())
    # 768 KB at 1 MB/s with a 128 KB burst -> at least ~0.5s.
    assert time.monotonic() - start >= 0.4


@pytest.mark.asyncio
async def test_throttle_callback_tracks_deltas():
    limiter = RateLimiter(10**9)  # effectively unlimited, just check accounting
    acquired = []
    original = limiter.acquire

    async def spy(nbytes):
        acquired.append(nbytes)
        await original(nbytes)

    limiter.acquire = spy
    cb = limiter.throttle_callback()
    await cb(1000, 5000)
    await cb(3500, 5000)
    await cb(5000, 5000)
    assert acquired == [1000, 2500, 1500]


# ---------------------------------------------------------------------------
# Settings resolution
# ---------------------------------------------------------------------------


def test_concurrency_default_and_clamp():
    assert _make_media_mixin()._resolve_media_concurrency() == 5
    assert _make_media_mixin({"media_concurrency": 3})._resolve_media_concurrency() == 3
    assert (
        _make_media_mixin({"media_concurrency": 99})._resolve_media_concurrency() == 10
    )
    assert _make_media_mixin({"media_concurrency": 0})._resolve_media_concurrency() == 1
    assert (
        _make_media_mixin({"media_concurrency": "x"})._resolve_media_concurrency() == 5
    )


def test_rate_limiter_resolution():
    assert _make_media_mixin()._resolve_rate_limiter() is None
    assert (
        _make_media_mixin({"media_speed_limit_mbps": 0})._resolve_rate_limiter() is None
    )

    limiter = _make_media_mixin({"media_speed_limit_mbps": 2})._resolve_rate_limiter()
    assert isinstance(limiter, RateLimiter)
    assert limiter.rate == 2 * 1024 * 1024

    assert (
        _make_media_mixin({"media_speed_limit_mbps": "bad"})._resolve_rate_limiter()
        is None
    )


# ---------------------------------------------------------------------------
# App theme
# ---------------------------------------------------------------------------


def test_theme_stylesheets_differ_and_carry_accent():
    pytest.importorskip("PySide6")
    from telegram_download_chat.gui.utils.styles import ACCENT, app_theme_stylesheet

    light = app_theme_stylesheet(dark=False)
    dark = app_theme_stylesheet(dark=True)
    assert light != dark
    assert ACCENT in light and ACCENT in dark
    for selector in ("QTabBar::tab", "QSplitter::handle", "QGroupBox::title"):
        assert selector in light and selector in dark
