"""Tests for the two stop modes.

Graceful ("finish"): no new activity starts, files already transferring run
to completion. Hard ("now"): in-flight transfers are cancelled and their
partially-written files deleted so resume never mistakes them for complete.
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from telegram_download_chat.core.download import DownloadMixin
from telegram_download_chat.core.media import MediaMixin, MediaStats

# ---------------------------------------------------------------------------
# Stop-signal parsing (DownloadMixin)
# ---------------------------------------------------------------------------


def _make_download_mixin(tmp_path):
    d = DownloadMixin.__new__(DownloadMixin)
    d._stop_requested = False
    d._graceful_stop = False
    d._stop_file = tmp_path / "stop.tmp"
    return d


def test_stop_signal_none_without_file(tmp_path):
    d = _make_download_mixin(tmp_path)
    assert d._check_stop_signal() is None


def test_stop_signal_hard_from_file(tmp_path):
    d = _make_download_mixin(tmp_path)
    d._stop_file.write_text("now")
    assert d._check_stop_signal() == "now"
    assert d._stop_requested is True


def test_stop_signal_graceful_from_file(tmp_path):
    d = _make_download_mixin(tmp_path)
    d._stop_file.write_text("finish")
    assert d._check_stop_signal() == "finish"
    # The mode latches once noticed.
    d._stop_file.unlink()
    assert d._check_stop_signal() == "finish"


def test_stop_method_writes_mode(tmp_path):
    d = _make_download_mixin(tmp_path)
    d._stop_file.touch()
    d.stop(graceful=True)
    assert d._stop_file.read_text() == "finish"
    assert d._check_stop_signal() == "finish"

    d2 = _make_download_mixin(tmp_path)
    d2.stop()
    assert d2._stop_file.read_text() == "now"
    assert d2._check_stop_signal() == "now"


# ---------------------------------------------------------------------------
# Media phase behaviour
# ---------------------------------------------------------------------------


def _make_media_downloader():
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {"media_concurrency": 1}}
    d._stop_requested = False
    d._progress_sink = None
    d._premium_checked = True
    d._is_premium = False
    d._fast_dl_settings = (False, 1, 0)
    d.get_filename = lambda media: "x.bin"
    return d


@pytest.mark.asyncio
async def test_graceful_stop_finishes_inflight_and_skips_queued(tmp_path):
    d = _make_media_downloader()
    d._check_stop_signal = lambda: "finish" if d._stop_requested else None

    finished = []

    async def slow_detailed(msg, ad):
        await asyncio.sleep(0.2)
        finished.append(msg["id"])
        return None, "downloaded", 1

    d._download_message_media_detailed = slow_detailed

    messages = [{"id": i, "media": object()} for i in (1, 2, 3)]

    async def trigger_stop():
        await asyncio.sleep(0.05)
        d._stop_requested = True

    await asyncio.gather(
        d.download_all_media(messages, tmp_path / "attachments"),
        trigger_stop(),
    )
    # The in-flight file (id 1) completed; queued files never started.
    assert finished == [1]


@pytest.mark.asyncio
async def test_hard_stop_cancels_inflight(tmp_path):
    d = _make_media_downloader()
    d._check_stop_signal = lambda: "now" if d._stop_requested else None

    finished = []

    async def slow_detailed(msg, ad):
        await asyncio.sleep(5)
        finished.append(msg["id"])
        return None, "downloaded", 1

    d._download_message_media_detailed = slow_detailed

    async def trigger_stop():
        await asyncio.sleep(0.05)
        d._stop_requested = True

    await asyncio.gather(
        d.download_all_media([{"id": 1, "media": object()}], tmp_path / "attachments"),
        trigger_stop(),
    )
    assert finished == []  # cancelled mid-flight


@pytest.mark.asyncio
async def test_cancelled_transfer_deletes_partial_file(tmp_path):
    d = _make_media_downloader()
    d._media_stats = MediaStats()
    d._get_media_category = lambda media: "documents"
    d._serialize_synthetic_media = lambda media, target: False
    d._extract_binary_object = lambda media: (None, None)

    partial = tmp_path / "attachments" / "documents" / "1_x.bin"

    async def slow_binary(message, media, download_to, message_id):
        download_to.write_bytes(b"partial-bytes")
        await asyncio.sleep(10)

    d._download_binary_media = slow_binary

    task = asyncio.create_task(
        d._download_message_media_detailed(
            {"id": 1, "media": {"k": 1}}, tmp_path / "attachments"
        )
    )
    await asyncio.sleep(0.1)
    assert partial.exists()  # transfer underway
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The half-written file must not survive (resume would trust it).
    assert not partial.exists()


# ---------------------------------------------------------------------------
# GUI worker stop modes
# ---------------------------------------------------------------------------


def test_worker_stop_modes(tmp_path):
    pytest.importorskip("PySide6")
    from telegram_download_chat.gui.worker import WorkerThread

    w = WorkerThread([], None)
    w.process = MagicMock()
    w._stop_file = tmp_path / "stop.tmp"

    w.stop(graceful=True)
    assert w._stop_file.read_text() == "finish"
    assert w._stopped_by_user is True
    # Graceful keeps pumping subprocess output until it exits by itself.
    assert w._is_running is True

    w.stop()
    assert w._stop_file.read_text() == "now"
    assert w._is_running is False


# ---------------------------------------------------------------------------
# GUI stop prompt
# ---------------------------------------------------------------------------


class _FakeBox:
    """Stand-in for QMessageBox: 'clicks' the button matching chosen_label."""

    Question = 4
    AcceptRole = 0
    DestructiveRole = 1
    Cancel = 0x00400000

    chosen_label = "Cancel"

    def __init__(self, parent=None):
        self._by_label = {}
        self._clicked = None

    def setIcon(self, *a):
        pass

    def setWindowTitle(self, *a):
        pass

    def setText(self, *a):
        pass

    def setDefaultButton(self, *a):
        pass

    def addButton(self, *args):
        label = args[0] if isinstance(args[0], str) else "Cancel"
        btn = object()
        self._by_label[label] = btn
        return btn

    def exec(self):
        self._clicked = self._by_label.get(type(self).chosen_label)

    def clickedButton(self):
        return self._clicked


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def prompt_window(qapp, monkeypatch):
    """A MainWindow with a mocked running worker and a fake QMessageBox.

    Cleans up while the QMessageBox patch is still active so the window's
    close during teardown never opens a real modal dialog.
    """
    import telegram_download_chat.gui.windows.main_window as mw

    monkeypatch.setattr(mw, "QMessageBox", _FakeBox)
    w = mw.MainWindow()
    w.worker_thread = MagicMock()
    w.worker_thread.isRunning.return_value = True
    w._job_queue = [{"args": ["@queued"], "output": "", "chat": "@queued"}]
    yield w
    w.worker_thread = None
    w._close_after_finish = False
    w.close()
    w.deleteLater()
    qapp.processEvents()


def test_stop_prompt_finish_current_files(prompt_window):
    w = prompt_window
    _FakeBox.chosen_label = "Finish current files"
    w._stop_download()
    w.worker_thread.stop.assert_called_once_with(graceful=True)
    assert w._job_queue == []


def test_stop_prompt_stop_now(prompt_window):
    w = prompt_window
    _FakeBox.chosen_label = "Stop now"
    w._stop_download()
    w.worker_thread.stop.assert_called_once_with(graceful=False)
    assert w._job_queue == []


def test_stop_prompt_cancel_keeps_running(prompt_window):
    w = prompt_window
    _FakeBox.chosen_label = "Cancel"
    w._stop_download()
    w.worker_thread.stop.assert_not_called()
    assert w._job_queue  # queued chats survive a cancelled stop


def test_close_prompt_finish_then_exit(prompt_window):
    w = prompt_window
    _FakeBox.chosen_label = "Finish downloads, then exit"
    event = MagicMock()
    w.closeEvent(event)
    w.worker_thread.stop.assert_called_once_with(graceful=True)
    event.ignore.assert_called_once()
    assert w._close_after_finish is True


def test_close_prompt_exit_now(prompt_window):
    w = prompt_window
    _FakeBox.chosen_label = "Exit now (delete partial files)"
    event = MagicMock()
    w.closeEvent(event)
    w.worker_thread.shut_down.assert_called_once_with()
    event.accept.assert_called_once()


def test_close_prompt_cancel(prompt_window):
    w = prompt_window
    _FakeBox.chosen_label = "Cancel"
    event = MagicMock()
    w.closeEvent(event)
    w.worker_thread.stop.assert_not_called()
    event.ignore.assert_called_once()
