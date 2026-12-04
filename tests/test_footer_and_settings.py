"""Tests for the download-stats footer, the --progress-stats CLI flag, and
the Settings→Configuration global-settings consolidation."""

import os
from unittest.mock import MagicMock, patch

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.media import MediaMixin, MediaStats

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _window(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    return MainWindow()


def _close(qapp, w):
    w.config = MagicMock()
    w.close()
    w.deleteLater()
    qapp.processEvents()


# ---------------------------------------------------------------------------
# CLI --progress-stats
# ---------------------------------------------------------------------------


def test_parse_args_progress_stats():
    assert parse_args(["@c"]).progress_stats is False
    assert parse_args(["@c", "--progress-stats"]).progress_stats is True


def test_format_progress_stats():
    import time

    d = MediaMixin.__new__(MediaMixin)
    d._media_stats = MediaStats(downloaded_bytes=40 * 1024 * 1024)
    d._planned_bytes = 100 * 1024 * 1024
    d._download_window = [time.monotonic() - 10, time.monotonic()]
    text = d._format_progress_stats()
    assert "40.0/100.0 MB" in text
    assert "MB/s" in text
    assert "ETA" in text


def test_format_progress_stats_no_window():
    d = MediaMixin.__new__(MediaMixin)
    d._media_stats = MediaStats()
    assert d._format_progress_stats() == ""


# ---------------------------------------------------------------------------
# Footer
# ---------------------------------------------------------------------------


def test_footer_shows_remaining_speed_eta(qapp):
    import time

    w = _window(qapp)
    try:
        w._on_media_plan({"total_bytes": 100 * 1024 * 1024})
        # Speed is windowed (recent samples), like the per-file rows: backdate
        # a first sample so the second one yields a rate.
        w._footer_samples = [(time.monotonic() - 5, 0)]
        w._on_media_footer({"downloaded_bytes": 40 * 1024 * 1024})
        text = w.download_stats_label.text()
        assert "left" in text  # remaining size
        assert "/s" in text  # speed
        assert "ETA" in text
    finally:
        _close(qapp, w)


def test_footer_counts_inflight_bytes(qapp):
    import time

    w = _window(qapp)
    try:
        w._on_media_plan({"total_bytes": 100 * 1024 * 1024})
        w._footer_samples = [(time.monotonic() - 5, 0)]
        # No completed files yet — only an in-flight transfer: the footer
        # must still move (previously it only updated on file completion).
        w._on_media_file_footer(
            {"file": "documents/big.bin", "received": 10 * 1024 * 1024}
        )
        text = w.download_stats_label.text()
        assert "90.0 MB left" in text
        assert "/s" in text
        # Completion folds the file into downloaded_bytes and drops in-flight.
        w._on_media_footer(
            {"downloaded_bytes": 10 * 1024 * 1024, "file": "documents/big.bin"}
        )
        assert w._footer_inflight == {}
        assert "90.0 MB left" in w.download_stats_label.text()
    finally:
        _close(qapp, w)


def test_footer_clears_between_runs(qapp):
    w = _window(qapp)
    try:
        w._on_media_plan({"total_bytes": 50 * 1024 * 1024})
        w._on_media_footer({"downloaded_bytes": 10 * 1024 * 1024})
        assert w.download_stats_label.text()
        w._on_worker_finished([], was_stopped=False)
        assert w.download_stats_label.text() == ""
        assert w._dl_total_bytes == 0
    finally:
        _close(qapp, w)


# ---------------------------------------------------------------------------
# Settings → Configuration consolidation
# ---------------------------------------------------------------------------


def test_settings_tab_has_no_downloads_group(qapp):
    w = _window(qapp)
    try:
        # The Downloads group (concurrency/speed/scheduler + Save button) is
        # gone from Settings — moved to Configuration → Global settings.
        assert not hasattr(w.settings_tab, "concurrency_spin")
        assert not hasattr(w.settings_tab, "save_downloads_btn")
        assert not hasattr(w.settings_tab, "auto_refresh_chk")
    finally:
        _close(qapp, w)


def test_global_settings_have_scheduler_and_save_on_change(qapp):
    w = _window(qapp)
    try:
        tab = w.download_tab
        assert hasattr(tab, "auto_refresh_chk")
        assert hasattr(tab, "concurrency_spin")
        # No Save button — changes persist immediately.
        assert not hasattr(tab, "save_downloads_btn")

        fired = []
        tab.global_settings_changed.connect(lambda: fired.append(1))
        with patch.object(
            tab, "_save_global_settings", wraps=tab._save_global_settings
        ):
            tab.concurrency_spin.setValue(7 if tab.concurrency_spin.value() != 7 else 6)
        assert fired  # change emitted the signal (re-arms the scheduler)
    finally:
        _close(qapp, w)


def test_scheduler_rearm_wired_to_config_tab(qapp):
    w = _window(qapp)
    try:
        called = []
        w._setup_scheduler = lambda: called.append(1)
        w.download_tab.global_settings_changed.connect(w._setup_scheduler)
        # Toggle to the opposite of the current state so it actually changes.
        w.download_tab.auto_refresh_chk.setChecked(
            not w.download_tab.auto_refresh_chk.isChecked()
        )
        assert called
    finally:
        _close(qapp, w)


def test_window_save_preserves_global_settings(qapp, tmp_path, monkeypatch):
    """MainWindow._save_settings must not clobber settings written by the
    Configuration tab's separate ConfigManager (base folder, concurrency…)."""
    from telegram_download_chat.gui.utils.config import ConfigManager

    # Point the config at a temp file so the test is isolated.
    cfg_path = tmp_path / "config.yml"
    orig_init = ConfigManager.__init__

    def temp_init(self, config_path=None):
        orig_init(self, config_path=cfg_path)

    monkeypatch.setattr(ConfigManager, "__init__", temp_init)

    seed = ConfigManager()
    seed.load()
    seed.set("settings.save_path", "D:/keepme")
    seed.set("settings.media_concurrency", 8)
    seed.save()

    w = _window(qapp)
    try:
        w._save_settings()  # writes window.* — must merge, not overwrite
        check = ConfigManager()
        check.load()
        assert check.get("settings.save_path") == "D:/keepme"
        assert int(check.get("settings.media_concurrency")) == 8
        # A window key was written too (proves the save ran, not a no-op).
        assert check.get("window.tab_files") is not None
    finally:
        _close(qapp, w)


def test_settings_tab_save_does_not_clobber_other_settings(qapp, tmp_path, monkeypatch):
    """Saving API credentials (settings tab) must merge with, not overwrite,
    the chat list and global settings written by the Configuration tab."""
    import telegram_download_chat.gui.tabs.settings_tab as st
    from telegram_download_chat.gui.utils.config import ConfigManager

    cfg_path = tmp_path / "config.yml"
    orig = ConfigManager.__init__
    monkeypatch.setattr(
        ConfigManager, "__init__", lambda self, config_path=None: orig(self, cfg_path)
    )
    monkeypatch.setattr(st, "QMessageBox", MagicMock())

    w = _window(qapp)
    try:
        w.download_tab._set_chats([{"chat": "@keep", "dedup": True}])
        w.download_tab.base_folder_edit.setText("D:/base")
        w.download_tab._save_settings()
        w.download_tab._save_global_settings()

        with patch.object(w.settings_tab, "_update_telegram_auth", lambda: None):
            w.settings_tab.api_id_edit.setText("999")
            w.settings_tab.api_hash_edit.setText("hash")
            w.settings_tab._save_api_credentials()

        check = ConfigManager()
        check.load()
        chats = check.get("form_settings.chats") or []
        assert chats and chats[0]["chat"] == "@keep"
        assert chats[0]["dedup"] is True
        assert check.get("settings.save_path") == "D:/base"
        assert check.get("settings.api_id") == "999"
    finally:
        _close(qapp, w)


def test_settings_tab_merge_save_helper(qapp, tmp_path, monkeypatch):
    from telegram_download_chat.gui.utils.config import ConfigManager

    cfg_path = tmp_path / "config.yml"
    orig = ConfigManager.__init__
    monkeypatch.setattr(
        ConfigManager, "__init__", lambda self, config_path=None: orig(self, cfg_path)
    )

    # Pre-seed a key that the settings tab's stale in-memory copy would not have.
    seed = ConfigManager()
    seed.load()
    seed.set("settings.save_path", "D:/preseed")
    seed.save()

    w = _window(qapp)
    try:
        w.settings_tab._save_config_keys({"settings.phone": "+123"})
        check = ConfigManager()
        check.load()
        assert check.get("settings.phone") == "+123"
        assert check.get("settings.save_path") == "D:/preseed"  # merged, not lost
    finally:
        _close(qapp, w)
