"""The resolved channel/group name is surfaced in the status header stage line
and as the Files panel's first (header) row."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_chat_info_sets_status_and_files_header(qapp):
    from unittest.mock import MagicMock

    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        # Simulate an active single-chat run mid "messages" stage.
        w._stages = [("messages", "Fetching messages"), ("media", "Downloading media")]
        w._stage_index = 0
        w._job_num = 1
        w._job_total = 1

        w._on_chat_info({"chat": "@examplechat", "name": "Example Models"})

        assert "Example Models" in w.status_header.stage_label.text()
        assert w.file_list._channel_header_item is not None
        assert "Example Models" in w.file_list._channel_header_item.text(0)
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_worker_emits_chat_info(qapp):
    from telegram_download_chat.gui.worker import WorkerThread

    worker = WorkerThread(["@c"], "")
    received = []
    worker.chat_info.connect(received.append)
    worker._handle_progress_event({"type": "chat_info", "chat": "@c", "name": "Cool"})
    assert received and received[0]["name"] == "Cool"
