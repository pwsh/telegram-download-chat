"""Tests for the redesigned main-interface GUI elements.

Covers:
* multi-chat input parsing (one per line / comma-separated) and the combined
  positional argument;
* the download-mode combo (only new messages vs. overwrite) and the media
  max-file-size spin driving the CLI flags;
* the live command preview: form sync, quoting, manual-edit override, parsing;
* the files panel: per-file media status rows, the live stats bar
  (files done/total, bytes, speed, ETA), and the run summary;
* the log viewer's smart autoscroll (only follows when at the bottom).
"""

import os
from unittest.mock import patch

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    for widget in app.allWidgets():
        widget.close()
        widget.deleteLater()
    app.processEvents()


def _make_tab():
    from telegram_download_chat.gui.tabs.download_tab import DownloadTab

    with patch.object(DownloadTab, "_load_settings", lambda self: None):
        return DownloadTab()


# ---------------------------------------------------------------------------
# Per-chat configurations (add/remove, enable, per-chat settings/location)
# ---------------------------------------------------------------------------


def test_add_and_remove_chats(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    tab.add_chat()
    tab.chat_id_edit.setText("@two")
    assert tab.chat_combo.count() == 2
    assert [c["chat"] for c in tab._chats] == ["@one", "@two"]

    tab.remove_chat()
    assert tab.chat_combo.count() == 1
    assert [c["chat"] for c in tab._chats] == ["@one"]

    # Removing the last chat leaves one blank config, never an empty list.
    tab.remove_chat()
    assert tab.chat_combo.count() == 1
    assert tab._chats[0]["chat"] == ""


def test_each_chat_keeps_its_own_settings(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    tab.media_chk.setChecked(True)
    tab.media_max_size_spin.setValue(50)

    tab.add_chat()
    tab.chat_id_edit.setText("@two")
    assert not tab.media_chk.isChecked()  # new chat starts from defaults
    tab.limit_spin.setValue(100)

    # Switching back restores the first chat's settings.
    tab.chat_combo.setCurrentIndex(0)
    assert tab.chat_id_edit.text() == "@one"
    assert tab.media_chk.isChecked()
    assert tab.media_max_size_spin.value() == 50
    assert tab.limit_spin.value() == 0

    jobs = tab._build_jobs()
    assert len(jobs) == 2
    assert "--media-max-size-mb" in jobs[0]["args"]
    assert "--limit" in jobs[1]["args"]


def test_disabled_chat_is_skipped(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    tab.add_chat()
    tab.chat_id_edit.setText("@two")
    tab.enabled_chk.setChecked(False)

    jobs = tab._build_jobs()
    assert [j["chat"] for j in jobs] == ["@one"]
    # The combo label marks the disabled chat.
    assert "disabled" in tab.chat_combo.itemText(1)


def test_per_chat_output_folder(qapp, tmp_path):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    tab.chat_output_edit.setText(str(tmp_path))

    jobs = tab._build_jobs()
    args = jobs[0]["args"]
    out = args[args.index("--output") + 1]
    assert out.startswith(str(tmp_path))
    assert out.endswith("messages.json")
    assert jobs[0]["output"] == str(tmp_path)

    # Empty folder = default per-chat subfolder (no --output flag).
    tab.chat_output_edit.setText("")
    jobs = tab._build_jobs()
    assert "--output" not in jobs[0]["args"]


def test_no_enabled_chats_builds_no_jobs(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("")
    assert tab._build_jobs() == []


# ---------------------------------------------------------------------------
# Download mode + media size limit flags
# ---------------------------------------------------------------------------


def test_default_mode_is_only_new_messages(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    assert tab.mode_combo.currentData() == "resume"
    assert "--overwrite" not in tab._build_jobs()[0]["args"]


def test_overwrite_mode_adds_flag(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    tab._set_download_mode(True)
    assert "--overwrite" in tab._build_jobs()[0]["args"]


def test_media_max_size_flag(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    tab.media_chk.setChecked(True)
    tab.media_max_size_spin.setValue(50)
    args = tab._build_jobs()[0]["args"]
    assert "--media" in args
    assert args[args.index("--media-max-size-mb") + 1] == "50"

    # 0 (= "No limit") omits the flag.
    tab.media_max_size_spin.setValue(0)
    assert "--media-max-size-mb" not in tab._build_jobs()[0]["args"]

    # Without --media the size limit is not emitted either.
    tab.media_max_size_spin.setValue(50)
    tab.media_chk.setChecked(False)
    assert "--media-max-size-mb" not in tab._build_jobs()[0]["args"]


def test_max_size_spin_enabled_only_with_media(qapp):
    tab = _make_tab()
    assert not tab.media_max_size_spin.isEnabled()
    tab.media_chk.setChecked(True)
    assert tab.media_max_size_spin.isEnabled()


def test_media_type_selection_flag(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    images = tab.media_type_chks["media_images"]
    assert not images.isEnabled()  # disabled until media is on
    tab.media_chk.setChecked(True)
    assert images.isEnabled()

    # All types on -> no skip list.
    assert "--media-skip-types" not in tab._build_jobs()[0]["args"]

    # Unchecking Images maps to --media-skip-types images.
    images.setChecked(False)
    args = tab._build_jobs()[0]["args"]
    assert args[args.index("--media-skip-types") + 1] == "images"

    # Unchecking "Other files" adds its categories too.
    tab.media_type_chks["media_other"].setChecked(False)
    skip = tab._build_jobs()[0]["args"]
    value = skip[skip.index("--media-skip-types") + 1].split(",")
    assert "images" in value and "other" in value and "contacts" in value

    # Round-trips through per-chat settings.
    settings = {}
    tab.save_settings(settings)
    assert settings["chats"][0]["media_images"] is False
    assert settings["chats"][0]["media_videos"] is True


def test_media_skip_extensions_flag(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    tab.media_chk.setChecked(True)
    tab.media_skip_ext_edit.setText("webp, tgs")
    args = tab._build_jobs()[0]["args"]
    assert args[args.index("--media-skip-extensions") + 1] == "webp, tgs"
    settings = {}
    tab.save_settings(settings)
    assert settings["chats"][0]["media_skip_extensions"] == "webp, tgs"


def test_settings_round_trip_chats(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@a")
    tab._set_download_mode(True)
    tab.media_max_size_spin.setValue(25)
    tab.add_chat()
    tab.chat_id_edit.setText("@b")
    tab.enabled_chk.setChecked(False)

    settings = {}
    tab.save_settings(settings)
    assert [c["chat"] for c in settings["chats"]] == ["@a", "@b"]
    assert settings["chats"][0]["overwrite"] is True
    assert settings["chats"][0]["media_max_size_mb"] == 25
    assert settings["chats"][1]["enabled"] is False

    other = _make_tab()
    other.load_settings(settings)
    assert [c["chat"] for c in other._chats] == ["@a", "@b"]
    assert other._chats[0]["overwrite"] is True
    assert other._chats[1]["enabled"] is False


def test_legacy_settings_migrate_to_chats(qapp):
    """Old single-field settings (chat + shared flags) become chat configs."""
    tab = _make_tab()
    tab.load_settings(
        {
            "chat": "@one\n@two",
            "media": True,
            "media_max_size_mb": 10,
            "overwrite": True,
        }
    )
    assert [c["chat"] for c in tab._chats] == ["@one", "@two"]
    for cfg in tab._chats:
        assert cfg["media"] is True
        assert cfg["media_max_size_mb"] == 10
        assert cfg["overwrite"] is True
        assert cfg["enabled"] is True


# ---------------------------------------------------------------------------
# Collapsible configuration section
# ---------------------------------------------------------------------------


def test_config_section_collapses_and_expands(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    assert tab.is_config_expanded()
    assert "▼" in tab.config_toggle_btn.text()

    toggles = []
    tab.config_toggled.connect(toggles.append)

    tab.toggle_config()
    assert not tab.is_config_expanded()
    assert tab.config_widget.isHidden()
    assert "▶" in tab.config_toggle_btn.text()
    assert "@one" in tab.config_summary_label.text()
    assert toggles == [False]

    # Buttons and progress bar stay outside the collapsed section.
    assert tab.start_btn.parentWidget() is not tab.config_widget

    tab.toggle_config()
    assert tab.is_config_expanded()
    assert tab.config_summary_label.text() == ""
    assert toggles == [False, True]


def test_config_section_summary_counts_enabled(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    tab.add_chat()
    tab.chat_id_edit.setText("@two")
    tab.enabled_chk.setChecked(False)
    tab.set_config_expanded(False)
    assert "1 of 2 chats enabled" in tab.config_summary_label.text()


def test_download_start_auto_collapses_config(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    assert tab.is_config_expanded()
    tab._set_download_in_progress(True)
    assert not tab.is_config_expanded()


def test_config_expanded_state_round_trips(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    tab.set_config_expanded(False)
    settings = {}
    tab.save_settings(settings)
    assert settings["config_expanded"] is False

    other = _make_tab()
    other.load_settings(settings)
    assert not other.is_config_expanded()


# ---------------------------------------------------------------------------
# Command preview
# ---------------------------------------------------------------------------


def test_command_preview_follows_form(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    tab.limit_spin.setValue(100)
    text = tab.command_preview.text_edit.toPlainText()
    assert text.startswith("telegram-download-chat @chat")
    assert "--limit 100" in text


def test_command_preview_shows_selected_chat_only(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@one")
    tab.add_chat()
    tab.chat_id_edit.setText("@two")
    # Preview shows only the currently selected chat's command.
    lines = [
        ln for ln in tab.command_preview.text_edit.toPlainText().splitlines() if ln
    ]
    assert len(lines) == 1
    assert "@two" in lines[0]
    tab.chat_combo.setCurrentIndex(0)
    assert "@one" in tab.command_preview.text_edit.toPlainText()


def test_command_preview_quotes_spaces(qapp):
    from telegram_download_chat.gui.widgets.command_preview import format_command

    assert (
        format_command(["C:/My Files/result.json"])
        == 'telegram-download-chat "C:/My Files/result.json"'
    )


def test_command_preview_parse_strips_program(qapp):
    from telegram_download_chat.gui.widgets.command_preview import parse_command

    assert parse_command("telegram-download-chat @c --limit 5") == [
        "@c",
        "--limit",
        "5",
    ]
    assert parse_command("python -m telegram_download_chat @c") == ["@c"]
    assert parse_command("@c --media") == ["@c", "--media"]
    assert parse_command('"C:/My Files/x.json" --html') == [
        "C:/My Files/x.json",
        "--html",
    ]
    assert parse_command("") is None


def test_command_preview_edit_overrides_form(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    preview = tab.command_preview
    assert not preview.is_user_modified()

    preview.text_edit.setPlainText("telegram-download-chat @edited --limit 7")
    assert preview.is_user_modified()

    # Form changes no longer overwrite the edited command…
    tab.limit_spin.setValue(3)
    assert "@edited" in preview.text_edit.toPlainText()

    captured = {}
    tab.download_started.connect(lambda jobs: captured.setdefault("jobs", jobs))
    with patch.object(tab, "_save_settings", lambda: None):
        tab.start_download()
    assert captured["jobs"][0]["args"] == ["@edited", "--limit", "7"]

    # …until Reset re-syncs it with the form.
    preview.reset_to_auto()
    assert not preview.is_user_modified()
    assert "@chat" in preview.text_edit.toPlainText()


def test_command_preview_edited_multi_line_makes_multiple_jobs(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    preview = tab.command_preview
    preview.text_edit.setPlainText(
        "telegram-download-chat @one --media\ntelegram-download-chat @two --limit 5"
    )

    captured = {}
    tab.download_started.connect(lambda jobs: captured.setdefault("jobs", jobs))
    with patch.object(tab, "_save_settings", lambda: None):
        tab.start_download()
    jobs = captured["jobs"]
    assert [j["args"] for j in jobs] == [["@one", "--media"], ["@two", "--limit", "5"]]


# ---------------------------------------------------------------------------
# Files panel: status rows + stats bar
# ---------------------------------------------------------------------------


def _media_event(current, total, file, status, size, downloaded_bytes):
    return {
        "type": "media",
        "current": current,
        "total": total,
        "file": file,
        "status": status,
        "bytes": size,
        "downloaded_bytes": downloaded_bytes,
    }


def test_file_panel_media_rows(qapp):
    from telegram_download_chat.gui.widgets.file_list import FileListWidget

    panel = FileListWidget()
    panel.begin_media_run()
    panel.update_media_progress(
        _media_event(1, 3, "images/1_a.jpg", "downloaded", 2048, 2048)
    )
    panel.update_media_progress(
        _media_event(2, 3, "videos/2_b.mp4", "skipped", 900 * 1024 * 1024, 2048)
    )
    panel.update_media_progress(
        _media_event(3, 3, "docs/3_c.pdf", "failed", None, 2048)
    )

    tree = panel.file_list
    assert tree.topLevelItemCount() == 3
    rows = {
        tree.topLevelItem(i).text(0): tree.topLevelItem(i).text(2)
        for i in range(tree.topLevelItemCount())
    }
    assert rows["images/1_a.jpg"] == "Downloaded"
    assert rows["videos/2_b.mp4"] == "Skipped (size limit)"
    assert rows["docs/3_c.pdf"] == "Failed"


def test_file_panel_stats_bar(qapp):
    from telegram_download_chat.gui.widgets.file_list import FileListWidget

    panel = FileListWidget()
    panel.begin_media_run()
    panel._run_start -= 10  # pretend 10s elapsed for speed/ETA math
    panel.update_media_progress(
        _media_event(5, 20, "images/5.jpg", "downloaded", 1024, 10 * 1024 * 1024)
    )
    text = panel.stats_label.text()
    assert "5/20 files" in text
    assert "10.0 MB" in text
    assert "/s" in text  # live speed
    assert "ETA" in text


def test_file_panel_summary(qapp):
    from telegram_download_chat.gui.widgets.file_list import FileListWidget

    panel = FileListWidget()
    panel.set_media_summary(
        {
            "type": "media_summary",
            "total_files": 10,
            "downloaded_files": 7,
            "cached_files": 3,
            "skipped_files": 2,
            "failed_files": 1,
            "total_bytes": 5 * 1024 * 1024,
            "speed_mbps": 1.5,
        }
    )
    text = panel.stats_label.text()
    assert "10 files" in text
    assert "7 downloaded, 3 cached" in text
    assert "2 skipped (size limit)" in text
    assert "1 failed" in text
    assert "1.50 MB/s" in text


def test_file_panel_output_files_after_media_rows(qapp, tmp_path):
    from telegram_download_chat.gui.widgets.file_list import FileListWidget

    out = tmp_path / "messages.json"
    out.write_text("[]", encoding="utf-8")

    panel = FileListWidget()
    panel.begin_media_run()
    panel.update_media_progress(
        _media_event(1, 1, "images/1_a.jpg", "downloaded", 10, 10)
    )
    panel.add_file(str(out))

    tree = panel.file_list
    assert tree.topLevelItemCount() == 2
    saved = tree.topLevelItem(1)
    assert saved.text(0) == "messages.json"
    assert saved.text(2) == "Saved"
    # Only real output rows carry a selectable path.
    panel.select_first()
    assert panel.get_selected_file() is None
    tree.setCurrentItem(saved)
    assert panel.get_selected_file() == str(out)


# ---------------------------------------------------------------------------
# Missing-cryptg warning banner
# ---------------------------------------------------------------------------


def _make_main_window(qapp, crypto_available: bool):
    import telegram_download_chat.core.media as media_mod
    from telegram_download_chat.gui.windows.main_window import MainWindow

    with patch.object(
        media_mod, "accelerated_crypto_available", lambda: crypto_available
    ):
        return MainWindow()


def test_crypto_banner_shown_when_cryptg_missing(qapp):
    w = _make_main_window(qapp, crypto_available=False)
    assert not w.crypto_banner.isHidden()
    # The banner names the module and points at a fix.
    from PySide6.QtWidgets import QLabel, QPushButton

    label_texts = " ".join(c.text() for c in w.crypto_banner.findChildren(QLabel))
    assert "cryptg" in label_texts
    button_texts = [b.text() for b in w.crypto_banner.findChildren(QPushButton)]
    assert "How to fix" in button_texts

    # Dismiss hides it for the session.
    dismiss = [b for b in w.crypto_banner.findChildren(QPushButton) if b.text() == "×"]
    dismiss[0].click()
    assert w.crypto_banner.isHidden()


def test_crypto_banner_hidden_when_cryptg_present(qapp):
    w = _make_main_window(qapp, crypto_available=True)
    assert w.crypto_banner.isHidden()


# ---------------------------------------------------------------------------
# Staged progress display
# ---------------------------------------------------------------------------


def test_verify_button_appends_verify_flag(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")

    captured = {}
    tab.download_started.connect(lambda jobs: captured.setdefault("jobs", jobs))
    with patch.object(tab, "_save_settings", lambda: None):
        tab.start_verify()
    assert all("--verify" in j["args"] for j in captured["jobs"])

    # Plain Start never adds --verify, and both buttons disable during a run.
    captured.clear()
    tab._set_download_in_progress(False)
    with patch.object(tab, "_save_settings", lambda: None):
        tab.start_download()
    assert all("--verify" not in j["args"] for j in captured["jobs"])
    assert not tab.verify_btn.isEnabled()
    tab._set_download_in_progress(False)
    assert tab.verify_btn.isEnabled()


def test_job_stage_plan_follows_args(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    stages = MainWindow._job_stages(["@chat"])
    assert [k for k, _ in stages] == ["messages"]

    # Verify: server scan stage plus (with media) a local file-audit stage.
    stages = MainWindow._job_stages(["@chat", "--media", "--verify"])
    assert [k for k, _ in stages] == ["messages", "media"]
    assert all("Verifying" in label for _, label in stages)

    stages = MainWindow._job_stages(["@chat", "--media", "--html"])
    assert [k for k, _ in stages] == ["messages", "media", "export"]

    stages = MainWindow._job_stages(["@chat", "--comments", "--media", "--pdf"])
    assert [k for k, _ in stages] == ["messages", "comments", "media", "export"]


def test_stage_label_and_busy_bar(qapp):
    tab = _make_tab()
    header = tab.status_header
    tab.set_stage("Stage 1/3: Fetching messages — 3,800 messages")
    assert "Fetching messages" in header.stage_label.text()

    # Unknown totals show a busy bar, never a fake percentage.
    tab.show_busy_progress()
    assert header.progress.maximum() == 0

    # Known totals show a labeled determinate bar.
    tab.update_progress(45, 120, "Media files")
    assert header.progress.maximum() == 120
    assert header.progress.value() == 45
    assert "Media files 45/120" in header.progress.format()


def test_view_toggles_persist_through_save(qapp):
    """Each tab's show/hide state must round-trip through the config."""
    from unittest.mock import MagicMock

    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        w._set_tab_visible("log", False)
        w.toggle_log_action.setChecked(False)
        w._set_tab_visible("preview", False)
        w.toggle_preview_action.setChecked(False)

        saved = {}
        stub = MagicMock()
        stub.set.side_effect = lambda key, value: saved.__setitem__(key, value)
        w.config = stub
        w._save_settings()

        assert saved["window.tab_log"] is False
        assert saved["window.tab_preview"] is False
        assert saved["window.tab_files"] is True
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_edit_menu_removed(qapp):
    from unittest.mock import MagicMock

    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        menu_titles = [
            action.text().replace("&", "") for action in w.menuBar().actions()
        ]
        assert "Edit" not in menu_titles
        assert "View" in menu_titles
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_preview_tab_can_be_hidden(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        assert w.tab_widget.indexOf(w.preview_widget) != -1
        w._set_tab_visible("preview", False)
        assert w.tab_widget.indexOf(w.preview_widget) == -1
        w._set_tab_visible("preview", True)
        assert w.tab_widget.indexOf(w.preview_widget) != -1
    finally:
        from unittest.mock import MagicMock

        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_format_helpers(qapp):
    from telegram_download_chat.gui.widgets.file_list import format_eta, format_size

    assert format_size(None) == ""
    assert format_size(512) == "512 B"
    assert format_size(2048) == "2.0 KB"
    assert format_size(5 * 1024 * 1024) == "5.0 MB"
    assert format_eta(None) == ""
    assert format_eta(42) == "0:42"
    assert format_eta(3700) == "1:01:40"


# ---------------------------------------------------------------------------
# Log viewer smart autoscroll
# ---------------------------------------------------------------------------


def test_log_autoscroll_follows_at_bottom(qapp):
    from telegram_download_chat.gui.widgets.log_viewer import LogViewer

    viewer = LogViewer()
    viewer.resize(400, 120)
    viewer.show()
    for i in range(200):
        viewer.append(f"line {i}")
    bar = viewer.log_text.verticalScrollBar()
    assert bar.value() == bar.maximum()


def test_log_autoscroll_stops_when_scrolled_up(qapp):
    from telegram_download_chat.gui.widgets.log_viewer import LogViewer

    viewer = LogViewer()
    viewer.resize(400, 120)
    viewer.show()
    for i in range(200):
        viewer.append(f"line {i}")
    bar = viewer.log_text.verticalScrollBar()
    # Reader scrolls up to inspect earlier output…
    bar.setValue(0)
    viewer.append("new line while reading")
    # …and the view must not jump back to the bottom.
    assert bar.value() < bar.maximum()


# ---------------------------------------------------------------------------
# Repair mode, min size, exclude users, selective download
# ---------------------------------------------------------------------------


def test_action_bar_persists_outside_tabs(qapp):
    """Start/Verify/Stop live under the status header, not inside a tab, so
    they show on every tab. The old '...' loading label is gone."""
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        tab = w.download_tab
        assert not hasattr(tab, "loading_label")
        # The action bar is not a descendant of the tab widget.
        assert w.tab_widget.indexOf(tab.action_bar) == -1
        bar = tab.action_bar
        # It hosts all three run buttons.
        assert tab.start_btn.parent() is bar
        assert tab.verify_btn.parent() is bar
        assert tab.stop_btn.parent() is bar
    finally:
        from unittest.mock import MagicMock

        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_per_chat_settings_persist_via_schedule_and_close(qapp, tmp_path, monkeypatch):
    """Download mode / verify hashes / dedup must persist even without
    starting a download — saved on change (debounced) and on close."""
    from telegram_download_chat.gui.utils.config import ConfigManager

    cfg_path = tmp_path / "config.yml"
    orig = ConfigManager.__init__
    monkeypatch.setattr(
        ConfigManager, "__init__", lambda self, config_path=None: orig(self, cfg_path)
    )

    from telegram_download_chat.gui.tabs.download_tab import DownloadTab

    tab = DownloadTab()
    tab._set_chats([{"chat": "@keep"}])
    tab.chat_id_edit.setText("@keep")
    tab.mode_combo.setCurrentIndex(tab.mode_combo.findData("repair"))
    tab.media_chk.setChecked(True)
    tab.verify_hashes_chk.setChecked(True)
    tab.dedup_chk.setChecked(True)
    # The debounced timer would fire on its own; save now to assert directly.
    tab._save_settings()

    fresh = DownloadTab()
    cfg = next(c for c in fresh._chats if c.get("chat") == "@keep")
    assert cfg["repair"] is True
    assert cfg["verify_hashes"] is True
    assert cfg["dedup"] is True

    # The change also schedules a debounced persist (survives a plain close).
    assert tab._persist_timer is not None


def test_global_settings_collapse(qapp):
    tab = _make_tab()
    # Collapsed by default, arrow toggle expands and collapses the form.
    assert tab.global_settings_widget.isHidden()
    assert "▶" in tab.global_toggle_btn.text()
    tab._toggle_global_settings()
    assert not tab.global_settings_widget.isHidden()
    assert "▼" in tab.global_toggle_btn.text()
    tab._toggle_global_settings()
    assert tab.global_settings_widget.isHidden()


def test_repair_mode_maps_to_flag(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@c")
    idx = tab.mode_combo.findData("repair")
    tab.mode_combo.setCurrentIndex(idx)
    args = tab._build_jobs()[0]["args"]
    assert "--repair" in args and "--overwrite" not in args


def test_min_size_and_exclude_users_flags(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@c")
    tab.media_chk.setChecked(True)
    tab.media_min_size_spin.setValue(2)
    tab.exclude_users_edit.setText("12, user34")
    args = tab._build_jobs()[0]["args"]
    assert args[args.index("--media-min-size-mb") + 1] == "2"
    assert args[args.index("--exclude-users") + 1] == "12, user34"


def test_mode_repair_round_trips(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@c")
    tab.mode_combo.setCurrentIndex(tab.mode_combo.findData("repair"))
    settings = {}
    tab.save_settings(settings)
    assert settings["chats"][0]["repair"] is True
    other = _make_tab()
    other.load_settings(settings)
    assert other.mode_combo.currentData() == "repair"


def test_file_manager_selective_download(qapp):
    from telegram_download_chat.gui.widgets.file_list import FileListWidget

    panel = FileListWidget()
    panel.begin_file_list()
    panel.add_file_entry(
        {
            "id": "5",
            "name": "5_a.mp4",
            "category": "videos",
            "size": 5_000_000,
            "date": "2026-01-01",
            "author": "99",
            "downloaded": False,
        }
    )
    panel.add_file_entry(
        {
            "id": "6",
            "name": "6_b.jpg",
            "category": "images",
            "size": 100,
            "date": "2026-01-02",
            "author": "42",
            "downloaded": True,
        }
    )
    panel.end_file_list(2)
    # Missing checked by default, present unchecked.
    assert panel.selected_message_ids() == ["5"]

    # Filter by type hides the image row.
    idx = panel.f_type.findData("videos")
    panel.f_type.setCurrentIndex(idx)
    assert not panel._entry_items["5"].isHidden()
    assert panel._entry_items["6"].isHidden()

    # Select-all respects the filter (only the visible video).
    panel._check_filtered(True)
    assert set(panel.selected_message_ids()) == {"5"}

    captured = {}
    panel.download_requested.connect(lambda ids: captured.setdefault("ids", ids))
    panel._emit_download_selected()
    assert captured["ids"] == ["5"]


def test_program_and_name_filters_round_trip(qapp):
    tab = _make_tab()
    tab.chat_id_edit.setText("@chat")
    tab.media_chk.setChecked(True)
    assert "--skip-programs" not in tab._build_jobs()[0]["args"]

    assert not tab.keep_encrypted_chk.isEnabled()
    tab.skip_programs_chk.setChecked(True)
    assert tab.keep_encrypted_chk.isEnabled()
    assert "--keep-encrypted" not in tab._build_jobs()[0]["args"]
    tab.keep_encrypted_chk.setChecked(True)
    tab.media_skip_names_edit.setText("cracked, unlocked")
    args = tab._build_jobs()[0]["args"]
    assert "--skip-programs" in args
    assert "--keep-encrypted" in args
    assert args[args.index("--media-skip-names") + 1] == "cracked, unlocked"

    settings = {}
    tab.save_settings(settings)
    assert settings["chats"][0]["skip_programs"] is True
    assert settings["chats"][0]["keep_encrypted"] is True
    assert settings["chats"][0]["media_skip_names"] == "cracked, unlocked"
    tab._chat_to_form({"chat": "@other"})
    assert not tab.skip_programs_chk.isChecked()
    assert not tab.keep_encrypted_chk.isChecked()
    assert tab.media_skip_names_edit.text() == ""
