"""A run that finds nothing new must not redo the expensive work."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import telegram_download_chat.cli.commands as commands
from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.citations import fetch_cited_messages


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A saved chat plus a ``run(*cli_args, new=[...])`` helper."""
    folder = tmp_path / "chat"
    folder.mkdir()
    messages = folder / "messages.json"
    messages.write_text(json.dumps([{"id": 5, "date": "2026-01-01"}]), "utf-8")

    async def fake_save(downloader, msgs, output_file, *a, export_html=False, **k):
        messages.write_text(json.dumps([{"id": 5, "date": "2026-01-01"}]), "utf-8")
        messages.with_suffix(".txt").write_text("x")
        if export_html:
            messages.with_suffix(".html").write_text("x")

    save = AsyncMock(side_effect=fake_save)
    cited = AsyncMock(return_value=[])
    retry = AsyncMock(return_value=(0, 0))
    monkeypatch.setattr(commands, "save_messages_with_status", save)
    monkeypatch.setattr(commands, "fetch_outside_window_citations", cited)
    monkeypatch.setattr(commands, "retry_pending_media", retry)
    events = []

    async def run(*extra, new=()):
        save.reset_mock(), cited.reset_mock(), events.clear()
        d = MagicMock()
        d.get_entity_name = AsyncMock(return_value="chat")
        d.get_entity_full_name = AsyncMock(return_value="Chat")
        d.get_entity = AsyncMock(
            return_value=SimpleNamespace(forum=False, broadcast=True, id=1)
        )
        d.download_chat = AsyncMock(return_value=list(new))
        d._stop_requested = False
        d._outstanding_media = 0
        d._progress_sink = events.append
        args = parse_args(["@c", "--media", *extra])
        return await commands.process_chat_download(d, "@c", args, tmp_path)

    return SimpleNamespace(
        run=run, save=save, cited=cited, retry=retry, events=events, json=messages
    )


@pytest.mark.asyncio
async def test_second_run_without_news_skips_exports_and_lookups(chat):
    await chat.run("--html")
    assert chat.save.await_count == 1
    result = await chat.run("--html")
    assert chat.save.await_count == 0
    assert chat.cited.await_count == 0
    assert result["messages"] == 1 and result["result_html"]


@pytest.mark.asyncio
async def test_skipped_run_still_certifies_media_completeness(chat):
    """The GUI clears a chat's "incomplete" flag from this event."""
    await chat.run()
    await chat.run()
    summary = [e for e in chat.events if e["type"] == "media_summary"]
    assert [e["run_complete"] for e in summary] == [True]


@pytest.mark.asyncio
async def test_new_message_triggers_export(chat):
    await chat.run()
    await chat.run(new=[{"id": 6, "date": "2026-01-02"}])
    assert chat.save.await_count == 1


@pytest.mark.asyncio
async def test_recovered_file_triggers_export(chat):
    await chat.run()
    chat.retry.return_value = (1, 1)
    await chat.run()
    assert chat.save.await_count == 1


@pytest.mark.asyncio
async def test_changed_options_trigger_export(chat):
    await chat.run()
    await chat.run("--html")
    assert chat.save.await_count == 1


@pytest.mark.asyncio
async def test_deleted_or_edited_output_triggers_export(chat):
    await chat.run()
    chat.json.with_suffix(".txt").unlink()
    await chat.run()
    assert chat.save.await_count == 1
    chat.json.write_text(json.dumps([{"id": 5, "x": "edited"}]), "utf-8")
    await chat.run()
    assert chat.save.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [["--comments"], ["--repair"], ["--overwrite"]])
async def test_modes_that_refresh_old_content_never_skip(chat, flag, monkeypatch):
    monkeypatch.setattr(commands, "fetch_channel_comments", AsyncMock(return_value=[]))
    await chat.run()
    await chat.run(*flag, new=[{"id": 5}] if flag != ["--comments"] else [])
    assert chat.save.await_count == 1


@pytest.mark.asyncio
async def test_deleted_citations_are_asked_for_once():
    client = MagicMock()
    client.get_messages = AsyncMock(return_value=[None])
    d = SimpleNamespace(client=client, logger=MagicMock())
    msgs = [{"id": 9, "reply_to": {"reply_to_msg_id": 3}}]
    gone = set()
    await fetch_cited_messages(d, object(), msgs, known_missing=gone)
    assert gone == {3}
    await fetch_cited_messages(d, object(), msgs, known_missing=gone)
    assert client.get_messages.await_count == 1


@pytest.mark.asyncio
async def test_failed_citation_request_is_not_remembered():
    client = MagicMock()
    client.get_messages = AsyncMock(side_effect=ConnectionError)
    d = SimpleNamespace(client=client, logger=MagicMock())
    gone = set()
    msgs = [{"id": 9, "reply_to": {"reply_to_msg_id": 3}}]
    await fetch_cited_messages(d, object(), msgs, known_missing=gone)
    assert gone == set()


@pytest.mark.asyncio
async def test_deleted_citations_persist_between_runs(chat):
    def remember(downloader, chat_id, messages, known_missing):
        seen.append(set(known_missing))
        known_missing.add(3)
        return []

    seen = []
    chat.cited.side_effect = remember
    await chat.run()
    await chat.run(new=[{"id": 6}])
    assert seen == [set(), {3}]
