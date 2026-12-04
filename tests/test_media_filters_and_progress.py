"""Tests for media type skipping (--media-skip-types) and per-file progress.

Covers the skip-types resolution/filtering in the media mixin, the CLI flag,
the throttled in-flight ``media_file`` events, and the GUI translation
(worker signal + Files-panel live rows).
"""

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.media import MEDIA_CATEGORIES, MediaMixin

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _make_media_mixin(events=None) -> MediaMixin:
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    d._stop_requested = False
    d._progress_sink = events.append if events is not None else None
    d._premium_checked = True
    d._is_premium = False
    d._fast_dl_settings = (False, 1, 0)
    d.get_filename = lambda media: "x.bin"
    return d


# ---------------------------------------------------------------------------
# Skip-types resolution
# ---------------------------------------------------------------------------


def test_skip_types_from_cli_attr():
    d = _make_media_mixin()
    d._media_skip_types = "images, videos"
    assert d._resolve_media_skip_types() == {"images", "videos"}


def test_skip_types_from_config_list():
    d = _make_media_mixin()
    d.config = {"settings": {"media_skip_types": ["images"]}}
    assert d._resolve_media_skip_types() == {"images"}


def test_skip_types_unknown_names_ignored_with_warning():
    d = _make_media_mixin()
    d._media_skip_types = "images,bogus"
    assert d._resolve_media_skip_types() == {"images"}
    assert d.logger.warning.called


def test_skip_types_empty_by_default():
    assert _make_media_mixin()._resolve_media_skip_types() == set()
    assert "images" in MEDIA_CATEGORIES


def test_parse_args_media_skip_types():
    args = parse_args(["chat", "--media", "--media-skip-types", "images"])
    assert args.media_skip_types == "images"
    assert parse_args(["chat"]).media_skip_types is None


# ---------------------------------------------------------------------------
# Skip-types filtering in download_all_media
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skipped_types_never_download_or_count(tmp_path):
    events = []
    d = _make_media_mixin(events)
    d._media_skip_types = "images"

    image, video = object(), object()
    d._get_media_category = lambda media: "images" if media is image else "videos"

    async def fake_download(msg, ad):
        return ad / "videos" / f"{msg['id']}.mp4", "downloaded", 10

    d._download_message_media_detailed = AsyncMock(side_effect=fake_download)

    messages = [
        {"id": 1, "media": image},
        {"id": 2, "media": video},
        {"id": 3, "media": image},
    ]
    await d.download_all_media(messages, tmp_path / "attachments")

    media_events = [e for e in events if e.get("type") == "media"]
    # Only the video is attempted and counted; images are excluded upfront.
    assert len(media_events) == 1
    assert media_events[0]["total"] == 1
    assert d._download_message_media_detailed.await_count == 1


# ---------------------------------------------------------------------------
# Per-file in-flight progress events
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_file_progress_callback_emits_throttled_events(tmp_path):
    events = []
    d = _make_media_mixin(events)
    cb = d._make_file_progress_callback(
        tmp_path / "attachments" / "videos" / "5_movie.mp4", 1000, None
    )

    await cb(100, 1000)  # first event emits
    await cb(200, 1000)  # within throttle window -> suppressed
    file_events = [e for e in events if e.get("type") == "media_file"]
    assert len(file_events) == 1
    assert file_events[0]["file"] == "videos/5_movie.mp4"
    assert file_events[0]["received"] == 100
    assert file_events[0]["total"] == 1000

    await cb(1000, 1000)  # completion always emits
    file_events = [e for e in events if e.get("type") == "media_file"]
    assert len(file_events) == 2
    assert file_events[-1]["received"] == 1000


@pytest.mark.asyncio
async def test_file_progress_callback_wraps_throttle(tmp_path):
    acquired = []

    async def fake_throttle(current, total):
        acquired.append(current)

    d = _make_media_mixin([])
    cb = d._make_file_progress_callback(tmp_path / "a" / "b.bin", 10, fake_throttle)
    await cb(5, 10)
    assert acquired == [5]


def test_worker_emits_media_file_signal():
    pytest.importorskip("PySide6")
    from telegram_download_chat.gui.worker import WorkerThread

    w = WorkerThread([], None)
    received = []
    w.media_file_progress.connect(received.append)
    event = {"type": "media_file", "file": "videos/1.mp4", "received": 10, "total": 20}
    w._handle_progress_event(event)
    assert received == [event]


# ---------------------------------------------------------------------------
# Files panel live rows
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_file_panel_live_row_shows_pct_bytes_speed(qapp):
    from telegram_download_chat.gui.widgets.file_list import FileListWidget

    panel = FileListWidget()
    panel.begin_media_run()

    panel.update_media_file_progress(
        {
            "type": "media_file",
            "file": "videos/9_x.mp4",
            "received": 25 * 1024 * 1024,
            "total": 100 * 1024 * 1024,
        }
    )
    item = panel._media_items["videos/9_x.mp4"]
    assert "25.0 MB / 100.0 MB" in item.text(1)
    assert "Downloading 25%" in item.text(2)

    # Fake an earlier sample so the next event computes a speed.
    t, b = panel._file_progress["videos/9_x.mp4"]
    panel._file_progress["videos/9_x.mp4"] = (t - 1.0, b)
    panel.update_media_file_progress(
        {
            "type": "media_file",
            "file": "videos/9_x.mp4",
            "received": 30 * 1024 * 1024,
            "total": 100 * 1024 * 1024,
        }
    )
    assert "Downloading 30%" in item.text(2)
    assert "/s" in item.text(2)

    # Completion event overwrites the live row with the final status.
    panel.update_media_progress(
        {
            "type": "media",
            "current": 1,
            "total": 1,
            "file": "videos/9_x.mp4",
            "status": "downloaded",
            "bytes": 100 * 1024 * 1024,
            "downloaded_bytes": 100 * 1024 * 1024,
        }
    )
    assert item.text(2) == "Downloaded"
    assert "videos/9_x.mp4" not in panel._file_progress
