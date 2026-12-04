"""Repair mode must re-walk the server so it obtains *live* message objects
whose media can actually be downloaded — a plain resume keeps only the cached
``messages.json`` dicts, whose serialized media is not downloadable, so it can
never re-fetch missing files.
"""

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import telegram_download_chat.cli.commands as commands
from telegram_download_chat.cli.arguments import parse_args


def _live(mid):
    return SimpleNamespace(
        id=mid,
        media=SimpleNamespace(),  # a live media object (non-dict)
        date=datetime(2026, 1, 1),  # naive, matching the seeded dict date
        comment_of=None,
        cited_outside_window=False,
    )


def _downloader():
    d = MagicMock()
    d.logger = MagicMock()
    d.get_entity_name = AsyncMock(return_value="chat")
    d.get_entity_full_name = AsyncMock(return_value="Chat")
    d.get_entity = AsyncMock(
        return_value=SimpleNamespace(forum=False, broadcast=True, id=1)
    )
    d.download_chat = AsyncMock(return_value=[_live(9000)])
    d._stop_requested = False
    return d


async def _run(tmp_path, monkeypatch, extra_args):
    # Pre-seed an existing export with one already-known message (a dict, as
    # loaded from messages.json — its media is a serialized dict).
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir()
    (chat_dir / "messages.json").write_text(
        json.dumps(
            [{"id": 5, "media": {"_": "MessageMediaDocument"}, "date": "2026-01-01"}]
        ),
        encoding="utf-8",
    )

    captured = {}

    async def fake_save(downloader, messages, *a, **k):
        captured["messages"] = messages

    monkeypatch.setattr(commands, "save_messages_with_status", fake_save)
    monkeypatch.setattr(
        commands, "fetch_outside_window_citations", AsyncMock(return_value=[])
    )

    d = _downloader()
    args = parse_args(["@c", "--media", *extra_args])
    await commands.process_chat_download(d, "@c", args, tmp_path)
    return d, captured


@pytest.mark.asyncio
async def test_repair_rewalks_without_since_id(tmp_path, monkeypatch):
    d, captured = await _run(tmp_path, monkeypatch, ["--repair"])

    # Full re-walk: the resume cursor must NOT be passed.
    _, kwargs = d.download_chat.call_args
    assert "since_id" not in kwargs

    # The fresh, downloadable live object reaches the save/media stage.
    ids_types = {
        (m.id if not isinstance(m, dict) else m["id"]): (
            "live" if not isinstance(m, dict) else "dict"
        )
        for m in captured["messages"]
    }
    assert ids_types.get(9000) == "live"


@pytest.mark.asyncio
async def test_plain_resume_uses_since_id(tmp_path, monkeypatch):
    d, _ = await _run(tmp_path, monkeypatch, [])

    _, kwargs = d.download_chat.call_args
    assert kwargs.get("since_id") == 5


@pytest.mark.asyncio
async def test_repair_prefers_live_over_cached_same_id(tmp_path, monkeypatch):
    # A re-walk returns a live object for an id already cached as a dict; the
    # live copy (downloadable) must win the merge.
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir()
    (chat_dir / "messages.json").write_text(
        json.dumps([{"id": 9000, "media": {"_": "x"}, "date": "2026-01-01"}]),
        encoding="utf-8",
    )
    captured = {}

    async def fake_save(downloader, messages, *a, **k):
        captured["messages"] = messages

    monkeypatch.setattr(commands, "save_messages_with_status", fake_save)
    monkeypatch.setattr(
        commands, "fetch_outside_window_citations", AsyncMock(return_value=[])
    )
    d = _downloader()  # download_chat returns live id 9000
    args = parse_args(["@c", "--media", "--repair"])
    await commands.process_chat_download(d, "@c", args, tmp_path)

    same = [m for m in captured["messages"] if (getattr(m, "id", None)) == 9000]
    assert same and not isinstance(same[0], dict)  # the live copy won


@pytest.mark.asyncio
async def test_repair_removes_stale_partial_file(tmp_path, monkeypatch):
    """A leftover messages.part.jsonl would resume the walk from its oldest
    saved id (fetching nothing); repair must delete it and re-walk fresh."""
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir()
    (chat_dir / "messages.json").write_text(
        json.dumps([{"id": 5, "media": {"_": "x"}, "date": "2026-01-01"}]),
        encoding="utf-8",
    )
    partial = chat_dir / "messages.part.jsonl"
    partial.write_text('{"id": 1}\n', encoding="utf-8")

    async def fake_save(downloader, messages, *a, **k):
        pass

    monkeypatch.setattr(commands, "save_messages_with_status", fake_save)
    monkeypatch.setattr(
        commands, "fetch_outside_window_citations", AsyncMock(return_value=[])
    )
    d = _downloader()
    d.get_temp_file_path = lambda p: partial

    args = parse_args(["@c", "--media", "--repair"])
    await commands.process_chat_download(d, "@c", args, tmp_path)

    assert not partial.exists()  # stale partial removed


@pytest.mark.asyncio
async def test_plain_resume_keeps_partial_file(tmp_path, monkeypatch):
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir()
    partial = chat_dir / "messages.part.jsonl"
    partial.write_text('{"id": 1}\n', encoding="utf-8")

    async def fake_save(downloader, messages, *a, **k):
        pass

    monkeypatch.setattr(commands, "save_messages_with_status", fake_save)
    monkeypatch.setattr(
        commands, "fetch_outside_window_citations", AsyncMock(return_value=[])
    )
    d = _downloader()
    d.get_temp_file_path = lambda p: partial

    args = parse_args(["@c", "--media"])
    await commands.process_chat_download(d, "@c", args, tmp_path)

    assert partial.exists()  # resume relies on it — untouched
