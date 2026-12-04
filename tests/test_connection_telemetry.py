"""Live connection telemetry: the core emits `connections` events (configured
vs throttle-reduced vs in-use), the worker forwards them, and the GUI shows
them next to the settings and in the footer."""

import os
from unittest.mock import MagicMock

import pytest

from telegram_download_chat.core.media import MediaMixin

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _mixin(events):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {"media_concurrency": 4}}
    d._progress_sink = events.append
    d._live_concurrency_limit = lambda: 4
    d._read_concurrency_setting = lambda: 4
    d._fast_dl_settings = (True, 8, 0)
    d._current_connections = 8
    d._active_transfers = 2
    return d


def test_connections_event_shape_and_dedup():
    events = []
    d = _mixin(events)
    d._emit_connections_event()
    d._emit_connections_event()  # identical -> deduplicated
    assert len(events) == 1
    e = events[0]
    assert e["type"] == "connections"
    assert e["configured_files"] == 4 and e["files_limit"] == 4
    assert e["configured_per_file"] == 8 and e["per_file"] == 8
    assert e["active_files"] == 2

    # A change re-emits.
    d._current_connections = 4
    d._emit_connections_event()
    assert len(events) == 2
    assert events[1]["per_file"] == 4


@pytest.mark.asyncio
async def test_throttle_reduction_emits_event():
    import asyncio

    events = []
    d = _mixin(events)
    d._threads_lock = asyncio.Lock()
    d._media_stats = MagicMock()
    await d._reduce_threads_on_throttle(8)
    assert d._current_connections == 4
    assert events and events[-1]["per_file"] == 4


def test_parallel_connections_zero_means_auto():
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {"media_parallel_connections": 0}}
    d._premium_checked = True
    d._is_premium = True
    # 0 (the GUI's "Auto") must not clamp to 1 — premium default applies.
    assert d._resolve_fast_download_settings()[1] == 8


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_gui_shows_connection_telemetry(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        event = {
            "type": "connections",
            "configured_files": 4,
            "files_limit": 2,  # throttled down from 4
            "configured_per_file": 8,
            "per_file": 4,  # halved by rate limiting
            "active_files": 2,
        }
        w._on_connections_event(event)
        tab = w.download_tab
        assert "2" in tab.concurrency_live_label.text()
        assert "rate limiting" in tab.concurrency_live_label.text()
        assert "4" in tab.parallel_live_label.text()
        agg = tab.aggregate_conn_label.text()
        assert "configured 32" in agg  # 4 × 8
        assert "current limit 8" in agg  # 2 × 4
        assert "in use 8" in agg  # 2 active × 4
        assert w.connections_label.text() == "conn 8/8"

        # Run finished -> telemetry cleared.
        w._on_worker_finished([], was_stopped=False)
        assert w.connections_label.text() == ""
        assert tab.aggregate_conn_label.text() == ""
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_parallel_conn_spin_persists(qapp, tmp_path, monkeypatch):
    from telegram_download_chat.gui.utils.config import ConfigManager

    cfg_path = tmp_path / "config.yml"
    orig = ConfigManager.__init__
    monkeypatch.setattr(
        ConfigManager, "__init__", lambda self, config_path=None: orig(self, cfg_path)
    )
    from unittest.mock import patch

    from telegram_download_chat.gui.tabs.download_tab import DownloadTab

    with patch.object(DownloadTab, "_load_settings", lambda self: None):
        tab = DownloadTab()
    tab.parallel_conn_spin.setValue(6)  # triggers save-on-change
    check = ConfigManager()
    check.load()
    assert int(check.get("settings.media_parallel_connections")) == 6
