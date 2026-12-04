"""advance_only_new_window: after a fully-complete 'only new messages' run the
chat's min date moves to the day before its newest message; a stale max date is
reopened; other download modes are left alone."""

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


def test_advance_sets_min_to_day_before_newest(qapp):
    tab = _tab(qapp)
    with patch.object(tab, "_save_settings", lambda: None):
        tab._set_chats([{"chat": "@c", "until": "", "from_date": ""}])
        changed = tab.advance_only_new_window("@c", "2026-07-05")
    assert changed == ("advanced", "2026-07-04")
    assert tab._chats[0]["until"] == "2026-07-04"


def test_advance_reopens_stale_max_date(qapp):
    from datetime import datetime, timedelta

    tab = _tab(qapp)
    with patch.object(tab, "_save_settings", lambda: None):
        # max date (from_date) is older than the new min date -> empty window.
        tab._set_chats([{"chat": "@c", "until": "", "from_date": "2020-01-01"}])
        tab.advance_only_new_window("@c", "2026-07-05")
    tomorrow = (datetime.now().date() + timedelta(days=1)).strftime("%Y-%m-%d")
    assert tab._chats[0]["until"] == "2026-07-04"
    assert tab._chats[0]["from_date"] == tomorrow


def test_advance_skips_overwrite_and_repair(qapp):
    tab = _tab(qapp)
    with patch.object(tab, "_save_settings", lambda: None):
        tab._set_chats([{"chat": "@c", "overwrite": True, "until": ""}])
        assert tab.advance_only_new_window("@c", "2026-07-05") == ("wrong_mode", None)
        tab._set_chats([{"chat": "@c", "repair": True, "until": ""}])
        assert tab.advance_only_new_window("@c", "2026-07-05") == ("wrong_mode", None)


def test_advance_noop_when_already_current(qapp):
    tab = _tab(qapp)
    with patch.object(tab, "_save_settings", lambda: None):
        tab._set_chats([{"chat": "@c", "until": "2026-07-04"}])
        assert tab.advance_only_new_window("@c", "2026-07-05") == (
            "noop",
            "2026-07-04",
        )


def test_advance_leaves_valid_max_date(qapp):
    tab = _tab(qapp)
    with patch.object(tab, "_save_settings", lambda: None):
        # max date newer than the new min -> window still valid, keep it.
        tab._set_chats([{"chat": "@c", "until": "", "from_date": "2026-12-31"}])
        tab.advance_only_new_window("@c", "2026-07-05")
    assert tab._chats[0]["from_date"] == "2026-12-31"
