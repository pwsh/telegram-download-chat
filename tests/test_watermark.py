"""Oldest-first media processing emits a day-granular completeness watermark
so the GUI can advance the 'only new messages' min date safely mid-run."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.core.media import MediaMixin


def _mixin(events, statuses=None):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d._detect_premium_once = AsyncMock()
    d._resolve_fast_download_settings = lambda: (False, 1, 0)
    d._resolve_media_skip_types = lambda: set()
    d._resolve_media_skip_extensions = lambda: set()
    d._resolve_media_only_ids = lambda: None
    d.get_filename = lambda m: "x.bin"
    d._get_media_category = lambda m: "documents"
    d._extract_binary_object = lambda m: (object(), 100)
    d._resolve_rate_limiter = lambda: None
    d._warn_if_slow_crypto = lambda: None
    d._live_concurrency_limit = lambda: 1  # serial -> deterministic order
    d._MAX_CONCURRENCY = 1
    d._stop_requested = False
    d._progress_stats = False
    d._resolve_repair_mode = lambda: False
    d._progress_sink = events.append
    d.get_predicted_attachment_path = lambda m, mid, adir: "documents/x.bin"

    statuses = statuses or {}

    async def _dl(msg, adir):
        mid = msg["id"]
        return (Path("x.bin"), statuses.get(mid, "downloaded"), 100)

    d._download_message_media_detailed = _dl
    return d


def _msgs(*day_pairs):
    return [
        {"id": mid, "date": day, "media": {"_": "MessageMediaDocument"}}
        for mid, day in day_pairs
    ]


@pytest.mark.asyncio
async def test_watermark_advances_per_completed_day(tmp_path):
    events = []
    d = _mixin(events)
    msgs = _msgs(
        (1, "2026-07-01"),
        (2, "2026-07-01"),
        (3, "2026-07-02"),
        (4, "2026-07-03"),
    )
    await d.download_all_media(msgs, tmp_path)
    marks = [e["date"] for e in events if e.get("type") == "watermark"]
    # One watermark per completed day, in ascending order.
    assert marks == ["2026-07-01", "2026-07-02", "2026-07-03"]


@pytest.mark.asyncio
async def test_watermark_stops_at_a_failure(tmp_path):
    events = []
    # The 2026-07-02 file fails: the watermark must not advance past it.
    d = _mixin(events, statuses={3: "failed"})
    msgs = _msgs(
        (1, "2026-07-01"),
        (3, "2026-07-02"),
        (4, "2026-07-03"),
    )
    await d.download_all_media(msgs, tmp_path)
    marks = [e["date"] for e in events if e.get("type") == "watermark"]
    # Day 1 completes; day 2 failed so nothing at or beyond it is emitted.
    assert marks == ["2026-07-01"]
