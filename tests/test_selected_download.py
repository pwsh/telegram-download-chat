"""Tests for the targeted --media-ids download path.

Selecting files in the GUI must NOT re-download the message history: the CLI
fetches only the chosen messages by id (batched), downloads their media, and
patches attachment_path into the existing messages.json.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.commands import (
    _update_attachment_paths,
    download_media_by_ids,
)


def _make_downloader(tmp_path, fetched_ids):
    d = MagicMock()
    d.logger = MagicMock()
    d.get_entity = AsyncMock(return_value=object())
    d.get_entity_name = AsyncMock(return_value="chat")
    d.get_attachments_dir = lambda output: output.parent / "attachments"
    d._resolve_media_only_ids = lambda: {str(i) for i in fetched_ids}

    async def fake_get_messages(entity, ids):
        return [SimpleNamespace(id=i, media=object()) for i in ids]

    d.client.get_messages = AsyncMock(side_effect=fake_get_messages)
    d.download_all_media = AsyncMock(
        return_value={str(i): f"documents/{i}_x.bin" for i in fetched_ids}
    )
    return d


def _args(chat="@chat"):
    return SimpleNamespace(chat=chat, output=None, media_ids="ignored")


@pytest.mark.asyncio
async def test_by_ids_skips_history_walk(tmp_path):
    d = _make_downloader(tmp_path, [5, 6])
    (tmp_path / "chat").mkdir(parents=True)

    result = await download_media_by_ids(d, _args(), tmp_path)

    assert result["selected"] == 2
    assert result["found"] == 2
    assert result["files"] == 2
    # Only the by-id fetch ran — never iter_messages / a full history walk.
    d.client.get_messages.assert_awaited()
    d.client.iter_messages.assert_not_called()
    # Present files get validated instead of blindly re-downloaded.
    assert d._repair_mode is True


@pytest.mark.asyncio
async def test_by_ids_batches_requests(tmp_path):
    ids = list(range(1, 251))  # 250 ids -> 3 batches of <=100
    d = _make_downloader(tmp_path, ids)
    (tmp_path / "chat").mkdir(parents=True)

    await download_media_by_ids(d, _args(), tmp_path)
    assert d.client.get_messages.await_count == 3


@pytest.mark.asyncio
async def test_by_ids_updates_messages_json(tmp_path):
    d = _make_downloader(tmp_path, [5])
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir(parents=True)
    (chat_dir / "messages.json").write_text(
        json.dumps(
            [
                {"id": 5, "date": "2026-01-01T00:00:00+00:00"},
                {"id": 6, "attachment_path": "documents/6_y.bin"},
            ]
        ),
        encoding="utf-8",
    )

    await download_media_by_ids(d, _args(), tmp_path)

    data = json.loads((chat_dir / "messages.json").read_text(encoding="utf-8"))
    assert data[0]["attachment_path"] == "documents/5_x.bin"
    assert data[1]["attachment_path"] == "documents/6_y.bin"  # untouched


@pytest.mark.asyncio
async def test_by_ids_no_valid_ids_errors(tmp_path):
    d = _make_downloader(tmp_path, [])
    d._resolve_media_only_ids = lambda: {"abc"}
    result = await download_media_by_ids(d, _args(), tmp_path)
    assert "error" in result


def test_update_attachment_paths_edge_cases(tmp_path):
    out = tmp_path / "messages.json"
    # Missing file is a no-op.
    assert _update_attachment_paths(out, {"1": "a"}) == 0
    # Comments are never touched (separate id space).
    out.write_text(
        json.dumps([{"id": 1, "comment_of": 9}, {"id": 1}]), encoding="utf-8"
    )
    assert _update_attachment_paths(out, {"1": "documents/1_x.bin"}) == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "attachment_path" not in data[0]
    assert data[1]["attachment_path"] == "documents/1_x.bin"


def test_gui_selected_download_has_no_overwrite():
    pytest.importorskip("PySide6")
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        w.download_tab._set_chats([{"chat": "@x", "overwrite": True}])
        captured = {}
        w._start_download = lambda jobs: captured.setdefault("jobs", jobs)
        w._download_selected_files(["5", "6"])
        args = captured["jobs"][0]["args"]
        assert "--media-ids" in args
        assert args[args.index("--media-ids") + 1] == "5,6"
        # No full-history overwrite — the CLI fetches only these ids.
        assert "--overwrite" not in args
        # Stage plan reflects the targeted mode.
        stages = MainWindow._job_stages(args)
        assert "selected" in stages[0][1].lower() or "selected" in stages[1][1].lower()
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
