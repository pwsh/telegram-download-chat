"""The status bar shows a live countdown to the next scheduled refresh."""

import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_refresh_countdown_label(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        # Armed timer -> live countdown in the footer label.
        w._refresh_timer.start(90 * 1000)
        w._update_refresh_countdown()
        text = w.refresh_label.text()
        assert text.startswith("⟳ next refresh in 1:")

        # Hours are rendered H:MM:SS.
        w._refresh_timer.start(2 * 3600 * 1000)
        w._update_refresh_countdown()
        assert "next refresh in 1:59:5" in w.refresh_label.text() or (
            "next refresh in 2:00:00" in w.refresh_label.text()
        )

        # Disarmed -> label cleared.
        w._refresh_timer.stop()
        w._update_refresh_countdown()
        assert w.refresh_label.text() == ""
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_countdown_pauses_while_a_run_is_active(qapp):
    """A refresh that fired mid-run would be skipped anyway, so the interval
    is held: the countdown stops during a run and restarts from a full
    interval once it finishes."""
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        w.config = MagicMock()
        w.config.get = lambda key, default=None: (
            True
            if key == "settings.auto_refresh_enabled"
            else (60 if key == "settings.auto_refresh_interval_minutes" else default)
        )
        w._setup_scheduler()
        assert w._refresh_timer.isActive()
        assert w._countdown_timer.isActive()
        assert "next refresh in" in w.refresh_label.text()

        # A run starts: both timers stop and the label explains the hold.
        w._pause_scheduled_refresh()
        assert not w._refresh_timer.isActive()
        assert not w._countdown_timer.isActive()
        assert w.refresh_label.text() == "⟳ refresh after this run"

        # The run finishes: re-armed from scratch, counting a full interval.
        w._setup_scheduler()
        assert w._refresh_timer.isActive()
        remaining_min = w._refresh_timer.remainingTime() / 60000
        assert 59 < remaining_min <= 60
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_scheduler_disarm_clears_countdown(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        w.refresh_label.setText("⟳ next refresh in 5:00")
        w._countdown_timer.start()
        # Auto-refresh disabled in config -> disarm clears label and ticker.
        w.config = MagicMock()
        w.config.get = lambda key, default=None: (
            False if key == "settings.auto_refresh_enabled" else default
        )
        w._setup_scheduler()
        assert w.refresh_label.text() == ""
        assert not w._countdown_timer.isActive()
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()
