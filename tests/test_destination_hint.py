"""The Configuration tab must show where the selected chat downloads to.

The CLI omits ``--output`` for a chat with no explicit folder (it defaults to
``<global base>/<chat name>/``), so the command preview alone hides the
destination. The ``dest_label`` hint makes the effective path visible.
"""

import os
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _tab(qapp):
    from telegram_download_chat.gui.tabs.download_tab import DownloadTab

    with patch.object(DownloadTab, "_load_settings", lambda self: None):
        return DownloadTab()


def test_hint_uses_global_base_folder_for_default_chat(qapp):
    tab = _tab(qapp)
    tab.base_folder_edit.setText("D:/tgbase")
    tab._set_chats([{"chat": "@marvel", "output_dir": ""}])
    text = tab.dest_label.text()
    assert "D:/tgbase" in text
    assert "<chat name>" in text  # per-chat subfolder is spelled out


def test_hint_shows_explicit_per_chat_folder(qapp):
    tab = _tab(qapp)
    tab.base_folder_edit.setText("D:/tgbase")
    tab._set_chats([{"chat": "@sw", "output_dir": "D:/tgbase/StarWars"}])
    text = tab.dest_label.text()
    assert "D:/tgbase/StarWars" in text
    assert "<chat name>" not in text  # explicit folder, not the default pattern


def test_hint_updates_when_base_folder_changes(qapp):
    tab = _tab(qapp)
    tab._set_chats([{"chat": "@x", "output_dir": ""}])
    tab.base_folder_edit.setText("E:/newbase")
    assert "E:/newbase" in tab.dest_label.text()


def test_hint_cleared_for_chat_without_identifier(qapp):
    tab = _tab(qapp)
    tab._set_chats([{"chat": "", "output_dir": ""}])
    assert tab.dest_label.text() == ""


def test_save_to_folder_placeholder_uses_base_folder(qapp):
    tab = _tab(qapp)
    tab.base_folder_edit.setText("D:/tgbase")
    ph = tab.chat_output_edit.placeholderText()
    assert "D:/tgbase" in ph
    assert "<chat name>" in ph
    # Changing the base folder updates the placeholder live.
    tab.base_folder_edit.setText("E:/other")
    assert "E:/other" in tab.chat_output_edit.placeholderText()
