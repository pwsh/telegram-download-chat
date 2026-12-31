"""A stuck transfer or a hung process must not block every later download."""

import asyncio
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon.errors import AuthBytesInvalidError

from telegram_download_chat.core import fast_download
from telegram_download_chat.core.fast_download import FastDownloadStalled, SenderPool
from telegram_download_chat.core.media import MediaMixin


def _media_mixin():
    d = MediaMixin()
    d.logger = MagicMock()
    d.client = MagicMock()
    d.client.is_connected.return_value = True
    d.ensure_connected = AsyncMock(return_value=True)
    d._progress_sink = lambda event: None
    d._STALL_TIMEOUT = 0.1
    d._STALL_CHECK_INTERVAL = 0.02
    d._STALL_CLEANUP_TIMEOUT = 0.1
    d._AUTH_RETRY_DELAY = 0
    return d


def _download(d, tmp_path):
    return d._download_binary_media_with_retry(None, None, tmp_path / "a.zip", "1")


@pytest.mark.asyncio
async def test_stalled_transfer_is_retried(tmp_path):
    d = _media_mixin()
    calls = []

    async def once(message, media, download_to, message_id):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(60)
        return download_to

    d._download_binary_media_once = once
    assert await asyncio.wait_for(_download(d, tmp_path), 5) == tmp_path / "a.zip"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_transfer_that_ignores_cancellation_is_abandoned(tmp_path):
    """The five-day hang may have been cleanup that never returned."""
    d = _media_mixin()
    release = asyncio.Event()

    async def once(*a):
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    d._download_binary_media_once = once
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(_download(d, tmp_path), 5)
    release.set()


@pytest.mark.asyncio
async def test_slow_transfer_with_progress_is_left_alone(tmp_path):
    d = _media_mixin()
    calls = []

    async def once(message, media, download_to, message_id):
        calls.append(1)
        progress = d._make_file_progress_callback(download_to, 100, None)
        for i in range(10):
            await asyncio.sleep(0.04)
            await progress(i, 100)
        return download_to

    d._download_binary_media_once = once
    await _download(d, tmp_path)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_user_stop_cancels_the_transfer_itself(tmp_path):
    d = _media_mixin()
    cancelled = []

    async def once(*a):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(1)
            raise

    d._download_binary_media_once = once
    task = asyncio.create_task(_download(d, tmp_path))
    await asyncio.sleep(0.03)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled == [1]


@pytest.mark.asyncio
async def test_authorization_glitch_is_retried(tmp_path):
    d = _media_mixin()
    d._download_binary_media_once = AsyncMock(
        side_effect=[AuthBytesInvalidError(None), tmp_path / "a.zip"]
    )
    assert await _download(d, tmp_path) == tmp_path / "a.zip"


@pytest.mark.asyncio
async def test_persistent_authorization_error_is_reported(tmp_path):
    d = _media_mixin()
    d._download_binary_media_once = AsyncMock(side_effect=AuthBytesInvalidError(None))
    with pytest.raises(AuthBytesInvalidError):
        await _download(d, tmp_path)


@pytest.mark.asyncio
async def test_connection_setup_has_a_time_limit(monkeypatch):
    monkeypatch.setattr(fast_download, "_CONNECT_TIMEOUT_SECONDS", 0.05)
    pool = SenderPool(MagicMock())
    pool._create = lambda dc_id: asyncio.sleep(60)
    with pytest.raises(FastDownloadStalled):
        await asyncio.wait_for(pool.acquire(4), 5)


@pytest.mark.asyncio
async def test_pool_waits_for_telethons_own_authorization(monkeypatch):
    """Telethon exports auth for small files; a second export at the same time
    invalidates the first one (AUTH_BYTES_INVALID)."""
    lock = asyncio.Lock()
    held = []

    class Client:
        session = SimpleNamespace(dc_id=2, auth_key=object())
        _borrow_sender_lock = lock
        _log = _proxy = None
        _init_request = SimpleNamespace(query=None)
        _get_dc = AsyncMock(return_value=SimpleNamespace(ip_address="x", port=1, id=4))

        def _connection(self, *a, **k):
            return None

        async def __call__(self, request):
            held.append(lock.locked())
            return SimpleNamespace(id=1, bytes=b"")

    sender = MagicMock(connect=AsyncMock(), send=AsyncMock())
    monkeypatch.setattr(fast_download, "MTProtoSender", lambda *a, **k: sender)
    monkeypatch.setattr(fast_download, "InvokeWithLayerRequest", MagicMock())
    await SenderPool(Client()).acquire(4)
    assert held == [True]


# --- GUI watchdog -----------------------------------------------------------


def _worker(monkeypatch, tmp_path, script, silence):
    pytest.importorskip("PySide6")
    from telegram_download_chat.gui import worker as mod

    real_popen = mod.subprocess.Popen
    monkeypatch.setattr(
        mod.subprocess,
        "Popen",
        lambda cmd, **kw: real_popen(
            cmd if cmd[0] == "taskkill" else [sys.executable, "-u", "-c", script], **kw
        ),
    )
    monkeypatch.setattr(mod, "SILENCE_LIMIT_SECONDS", silence)
    monkeypatch.setattr(mod, "SILENCE_CHECK_SECONDS", 0.1)
    return mod.WorkerThread(["@c"], str(tmp_path))


@pytest.mark.skipif(sys.platform != "win32", reason="process tree kill is Windows-only")
def test_silent_process_is_ended(monkeypatch, tmp_path):
    # The grandchild mirrors the one-file exe: it inherits the output pipe, so
    # killing only the direct child would leave the GUI waiting on it.
    script = (
        "import subprocess, sys;"
        "subprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'])"
    )
    w = _worker(monkeypatch, tmp_path, script, silence=1)
    start = time.monotonic()
    w.run()
    assert time.monotonic() - start < 15
    assert w.timed_out is True


def test_talking_process_is_left_alone(monkeypatch, tmp_path):
    script = "import time\nfor i in range(8): print(i); time.sleep(0.3)"
    w = _worker(monkeypatch, tmp_path, script, silence=1.5)
    w.run()
    assert w.timed_out is False


def test_timed_out_chat_is_marked_incomplete(monkeypatch):
    pytest.importorskip("PySide6")
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MagicMock()
    w.worker_thread.timed_out = True
    w._job_failed = False
    w._run_files = []
    w._job_queue = [{}]
    MainWindow._on_worker_finished(w, [], False)
    assert w._job_failed is True
    w._start_next_job.assert_called_once()  # the other chats still run


# --- stopping a process that does not react -----------------------------------

_DEAF = "import time; print('hi', flush=True); time.sleep(30)"


def test_closing_ends_a_process_that_ignores_the_stop(monkeypatch, tmp_path):
    w = _worker(monkeypatch, tmp_path, _DEAF, silence=60)
    from telegram_download_chat.gui import worker as mod

    monkeypatch.setattr(mod, "CLOSE_WAIT_MS", 300)
    w.start()
    while w.process is None:
        time.sleep(0.02)
    start = time.monotonic()
    w.shut_down()
    assert time.monotonic() - start < 10
    # Qt aborts the whole app when a thread outlives the window.
    assert w.isFinished()
    assert w.process.poll() is not None


def test_closing_does_not_list_the_download_folder(monkeypatch, tmp_path):
    """On a network share that took longer than the window waited."""
    (tmp_path / "messages.json").write_text("[]")
    w = _worker(monkeypatch, tmp_path, "print('done')", silence=60)
    files = []
    w.finished.connect(lambda f, stopped: files.append(f))
    w._closing = True
    w.run()
    assert files == [[]]


def test_stopped_process_that_stays_silent_is_ended(monkeypatch, tmp_path):
    w = _worker(monkeypatch, tmp_path, _DEAF, silence=60)
    from telegram_download_chat.gui import worker as mod

    monkeypatch.setattr(mod, "STOP_SILENCE_SECONDS", 0.5)
    w.start()
    while w.process is None:
        time.sleep(0.02)
    time.sleep(0.5)
    w.stop()
    assert w.wait(10000)
    assert w.timed_out is False  # the user stopped it; it did not hang
