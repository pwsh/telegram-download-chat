"""Live progress during --verify: the audit emits structured `verify` events
(server scan + local file check) and verify-context `connections` telemetry,
the worker maps them to signals/status text, and the GUI drives the status
header, stage line, and footer from them (instead of sitting silent while the
status bar claims "Downloading...")."""

import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.verify import verify_download

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# ---------------------------------------------------------------------------
# Helpers (mirroring test_verify.py's downloader stub)
# ---------------------------------------------------------------------------


def _server_msg(mid, day, media=None):
    return SimpleNamespace(
        id=mid, date=datetime(2026, 1, day, 12, 0, tzinfo=timezone.utc), media=media
    )


def _make_verify_downloader(server_msgs, events):
    d = MagicMock()
    d.logger = MagicMock()
    d.get_entity = AsyncMock(return_value=object())
    d.get_entity_name = AsyncMock(return_value="chat")
    d.get_filename = lambda media: "x.bin" if media else None
    d._get_media_category = lambda media: "documents"
    d._extract_binary_object = lambda media: (media, None)
    d._resolve_media_skip_types = lambda: set()
    d._resolve_media_max_size_bytes = lambda: None
    d.get_predicted_attachment_path = lambda media, mid, root: f"documents/{mid}_x.bin"
    d._progress_sink = events.append

    async def fake_iter(entity):
        for m in server_msgs:
            yield m

    d.client.iter_messages = fake_iter
    return d


def _write_local(downloads_dir, messages):
    chat_dir = downloads_dir / "chat"
    chat_dir.mkdir(parents=True, exist_ok=True)
    (chat_dir / "messages.json").write_text(json.dumps(messages), encoding="utf-8")
    return chat_dir


VERIFY_ARGS = [
    "@chat",
    "--verify",
    "--min-date",
    "2026-01-01",
    "--max-date",
    "2026-01-31",
]


# ---------------------------------------------------------------------------
# Core: verify_download emits progress + connection telemetry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_verify_emits_scan_and_files_progress(tmp_path):
    media = object()
    msgs = [_server_msg(1, 5, media), _server_msg(2, 6, media)]
    events = []
    d = _make_verify_downloader(msgs, events)
    chat_dir = _write_local(
        tmp_path,
        [
            {
                "id": 1,
                "date": "2026-01-05T12:00:00+00:00",
                "attachment_path": "documents/1_x.bin",
            },
            {"id": 2, "date": "2026-01-06T12:00:00+00:00"},
        ],
    )
    attach = chat_dir / "attachments" / "documents"
    attach.mkdir(parents=True)
    (attach / "1_x.bin").write_bytes(b"data")

    await verify_download(d, parse_args(VERIFY_ARGS + ["--media"]), tmp_path)

    scans = [e for e in events if e.get("type") == "verify" and e["stage"] == "scan"]
    assert scans, "expected scan progress events"
    assert scans[0]["scanned"] == 1  # first message emits immediately
    assert scans[-1]["scanned"] == 2  # final scan event after the walk

    files = [e for e in events if e.get("type") == "verify" and e["stage"] == "files"]
    assert files and files[-1] == {
        "type": "verify",
        "stage": "files",
        "checked": 2,
        "total": 2,
    }


@pytest.mark.asyncio
async def test_verify_emits_verify_context_connections(tmp_path):
    events = []
    d = _make_verify_downloader([_server_msg(1, 5)], events)
    _write_local(tmp_path, [{"id": 1, "date": "2026-01-05T12:00:00+00:00"}])

    await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)

    conns = [e for e in events if e.get("type") == "connections"]
    assert conns and all(e["context"] == "verify" for e in conns)
    assert conns[0]["active_files"] == 1 and conns[0]["files_limit"] == 1
    assert conns[-1]["active_files"] == 0  # released at the end


# ---------------------------------------------------------------------------
# Worker: `verify` events -> verify_progress signal + status-bar text
# ---------------------------------------------------------------------------


def test_worker_maps_verify_events():
    from telegram_download_chat.gui.worker import WorkerThread

    w = WorkerThread([], None)
    got, statuses = [], []
    w.verify_progress.connect(got.append)
    w.status_update.connect(statuses.append)

    w._handle_progress_event(
        {"type": "verify", "stage": "scan", "scanned": 1000, "total": 5000}
    )
    w._handle_progress_event(
        {"type": "verify", "stage": "files", "checked": 25, "total": 300}
    )

    assert [e["stage"] for e in got] == ["scan", "files"]
    assert statuses[0] == "Verifying: scanned 1,000/5,000 messages"
    assert statuses[1] == "Verifying files 25/300"


# ---------------------------------------------------------------------------
# GUI: stage plan, status verb, header movement, footer connections
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_verify_stage_plan_and_status_verb():
    from telegram_download_chat.gui.windows.main_window import MainWindow

    stages = MainWindow._job_stages(["@c", "--verify", "--media"])
    assert [k for k, _ in stages] == ["messages", "media"]
    assert "Verifying" in stages[0][1] and "local files" in stages[1][1]
    # Without media in scope there is no file-audit stage.
    assert len(MainWindow._job_stages(["@c", "--verify"])) == 1

    assert MainWindow._status_verb(["@c", "--verify"]) == "Verifying"
    assert MainWindow._status_verb(["@c", "--media"]) == "Downloading"


def test_gui_verify_progress_drives_header_and_footer(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        w._stages = MainWindow._job_stages(["@c", "--verify", "--media"])
        w._current_chat_name = "examplechat"

        w._on_verify_progress({"stage": "scan", "scanned": 200, "total": 1000})
        assert "scanning messages" in w.status_header.stage_label.text()
        assert "200 messages scanned" in w.status_header.stage_label.text()
        assert w.status_header.progress.maximum() == 1000
        assert w.status_header.progress.value() == 200

        w._on_verify_progress({"stage": "files", "checked": 50, "total": 400})
        assert "checking local files" in w.status_header.stage_label.text()
        assert w.status_header.progress.maximum() == 400
        assert w.status_header.progress.value() == 50

        # Verify-context connections reach the footer but must not overwrite
        # the download-settings live labels.
        w._on_connections_event(
            {
                "type": "connections",
                "context": "verify",
                "files_limit": 1,
                "per_file": 1,
                "active_files": 1,
            }
        )
        assert w.connections_label.text() == "conn 1/1"
        assert w.download_tab.aggregate_conn_label.text() == ""
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()
