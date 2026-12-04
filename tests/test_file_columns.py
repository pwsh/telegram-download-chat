"""Files panel column behavior: fixed (non-jumping) widths during a download,
and the scan-only Type/Date/Author columns hidden unless a file list is shown.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _widget(qapp):
    from telegram_download_chat.gui.widgets.file_list import FileListWidget

    return FileListWidget()


def _detail_hidden(w):
    from telegram_download_chat.gui.widgets.file_list import (
        _COL_AUTHOR,
        _COL_DATE,
        _COL_TYPE,
    )

    return [w.file_list.isColumnHidden(c) for c in (_COL_TYPE, _COL_DATE, _COL_AUTHOR)]


def test_detail_columns_hidden_by_default(qapp):
    w = _widget(qapp)
    assert _detail_hidden(w) == [True, True, True]


def test_status_column_is_not_resize_to_contents(qapp):
    from PySide6.QtWidgets import QHeaderView

    from telegram_download_chat.gui.widgets.file_list import _COL_STATUS

    w = _widget(qapp)
    mode = w.file_list.header().sectionResizeMode(_COL_STATUS)
    assert mode == QHeaderView.Interactive
    assert mode != QHeaderView.ResizeToContents


def test_status_width_stable_across_progress_updates(qapp):
    from telegram_download_chat.gui.widgets.file_list import _COL_STATUS

    w = _widget(qapp)
    w.begin_media_run()
    w.update_media_progress(
        {"current": 1, "total": 2, "file": "a.bin", "status": "cached", "bytes": 12}
    )
    before = w.file_list.columnWidth(_COL_STATUS)
    # A much longer status string must not widen the column.
    w.update_media_file_progress(
        {"file": "b.bin", "received": 5_000_000, "total": 9_000_000}
    )
    w.update_media_progress(
        {
            "current": 2,
            "total": 2,
            "file": "b.bin",
            "status": "downloaded",
            "bytes": 9_000_000,
        }
    )
    assert w.file_list.columnWidth(_COL_STATUS) == before


def test_detail_columns_shown_only_for_file_list(qapp):
    w = _widget(qapp)
    w.begin_file_list()
    assert _detail_hidden(w) == [False, False, False]  # scan reveals them
    w.begin_media_run()
    assert _detail_hidden(w) == [True, True, True]  # live run hides them again
    w.begin_file_list()
    w.clear_files()
    assert _detail_hidden(w) == [True, True, True]  # reset hides them


def test_default_column_widths(qapp):
    """Size fits full progress text (was cutting off); Status narrowed; the
    File column stretches into whatever remains."""
    from PySide6.QtWidgets import QHeaderView

    from telegram_download_chat.gui.widgets.file_list import (
        _COL_NAME,
        _COL_SIZE,
        _COL_STATUS,
    )

    w = _widget(qapp)
    assert w.file_list.columnWidth(_COL_SIZE) == 127
    assert w.file_list.columnWidth(_COL_STATUS) == 90
    assert w.file_list.header().sectionResizeMode(_COL_NAME) == QHeaderView.Stretch
