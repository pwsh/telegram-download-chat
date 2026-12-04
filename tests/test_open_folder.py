"""Tests for 'Open downloads' resolving the correct chat/configured folder."""

import os
from unittest.mock import MagicMock

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _window(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    return MainWindow()


def _close(qapp, w):
    w.config = MagicMock()
    w.close()
    w.deleteLater()
    qapp.processEvents()


def test_open_uses_selected_files_directory(qapp, tmp_path):
    w = _window(qapp)
    try:
        f = tmp_path / "chatdir" / "messages.json"
        f.parent.mkdir(parents=True)
        f.write_text("[]", encoding="utf-8")
        w.file_list.get_selected_file = lambda: str(f)
        assert w._resolve_open_folder() == f.parent
    finally:
        _close(qapp, w)


def test_open_uses_chat_explicit_folder(qapp, tmp_path):
    w = _window(qapp)
    try:
        w.file_list.get_selected_file = lambda: None
        folder = tmp_path / "my-chat"
        folder.mkdir()
        w.download_tab._set_chats([{"chat": "@x", "output_dir": str(folder)}])
        assert w._resolve_open_folder() == folder
    finally:
        _close(qapp, w)


def test_open_finds_base_subfolder_matching_chat(qapp, tmp_path):
    w = _window(qapp)
    try:
        w.file_list.get_selected_file = lambda: None
        (tmp_path / "DurovChannel").mkdir()
        stub = MagicMock()
        stub.get.side_effect = lambda key, default=None: (
            str(tmp_path) if key == "settings.save_path" else default
        )
        w.config = stub
        w.download_tab._set_chats([{"chat": "@durov", "output_dir": ""}])
        assert w._resolve_open_folder() == tmp_path / "DurovChannel"
    finally:
        _close(qapp, w)


def test_open_falls_back_to_base_folder(qapp, tmp_path):
    w = _window(qapp)
    try:
        w.file_list.get_selected_file = lambda: None
        stub = MagicMock()
        stub.get.side_effect = lambda key, default=None: (
            str(tmp_path) if key == "settings.save_path" else default
        )
        w.config = stub
        w.download_tab._set_chats([{"chat": "@nowhere", "output_dir": ""}])
        assert w._resolve_open_folder() == tmp_path
    finally:
        _close(qapp, w)
