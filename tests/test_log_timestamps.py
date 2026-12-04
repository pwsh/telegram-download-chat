"""Every Log-tab line carries a date+time stamp: GUI-side messages get one
added; CLI lines that already have one are not double-stamped."""

import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} - ")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_unstamped_lines_get_date_and_time(qapp):
    from telegram_download_chat.gui.widgets.log_viewer import LogViewer

    lv = LogViewer()
    lv.append("Executing: python -m telegram_download_chat @c")
    text = lv.log_text.toPlainText()
    assert _STAMP.match(text)
    assert "Executing:" in text


def test_already_stamped_lines_not_double_stamped(qapp):
    from telegram_download_chat.gui.widgets.log_viewer import LogViewer

    lv = LogViewer()
    line = "2026-07-08 10:00:00 - INFO - Fetched 100 messages"
    lv.append(line)
    text = lv.log_text.toPlainText()
    # The line is unchanged: exactly one stamp (its own), no prefix added.
    assert text.strip() == line


def test_multiline_append_stamps_each_line(qapp):
    from telegram_download_chat.gui.widgets.log_viewer import LogViewer

    lv = LogViewer()
    lv.append("\n=== Chat 1/2: @a ===\nQueuing 3 selected file(s)…")
    lines = [l for l in lv.log_text.toPlainText().splitlines() if l.strip()]
    assert all(_STAMP.match(l) for l in lines)
