"""Files that fail (or are cut short) must be retried by later runs.

A resumed run only fetches messages newer than the last saved one, so without
a persistent queue a file that failed once was skipped forever.
"""

import asyncio
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon.tl.types import (
    Document,
    DocumentAttributeFilename,
    MessageMediaDocument,
)

import telegram_download_chat.cli.commands as commands
from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.hashes import UnavailableManifest
from telegram_download_chat.core.media import MediaMixin, MediaStats
from telegram_download_chat.core.verify import verify_download

from .test_unavailable_media import VERIFY_ARGS, _make_verify_downloader, _server_msg

DAY = 24 * 3600


def _media(name="a.zip", size=4, doc_id=1):
    return MessageMediaDocument(
        document=Document(
            id=doc_id,
            access_hash=1,
            file_reference=b"",
            date=None,
            mime_type="application/zip",
            size=size,
            dc_id=2,
            attributes=[DocumentAttributeFilename(name)],
        )
    )


def _live(mid, **kw):
    return SimpleNamespace(
        id=mid,
        media=_media(**kw),
        date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        comment_of=None,
    )


class _Downloader(MediaMixin):
    """Real media code over a fake transfer (``fail`` = ids that error)."""

    def __init__(self, server=(), fail=()):
        self.logger = MagicMock()
        self.config = {}
        self.server = {m.id: m for m in server}
        self.fail = set(fail)
        self.transfers = []
        self.events = []
        self.client = MagicMock()
        self.client.get_messages = AsyncMock(
            side_effect=lambda entity, ids: [self.server.get(i) for i in ids]
        )
        self._stop_requested = False
        self._progress_sink = self.events.append
        self._premium_checked = True
        self.get_entity = AsyncMock(return_value=SimpleNamespace(id=1))

    async def _download_binary_media(self, message, media, download_to, message_id):
        self.transfers.append(int(message_id))
        if int(message_id) in self.fail:
            raise ValueError("Request was unsuccessful 6 time(s)")
        download_to.write_bytes(b"data")
        return download_to


# --- the queue itself -------------------------------------------------------


def test_queue_holds_failed_files_but_not_permanent_ones(tmp_path):
    m = UnavailableManifest(tmp_path)
    m.record("archives/1_a.zip", 1, "boom", permanent=False)
    m.record("archives/2_b.zip", 2, "deleted", permanent=True)
    m.mark_pending("archives/3_c.zip", 3)
    assert m.retryable({1, 2, 3}) == (
        {"archives/1_a.zip": 1, "archives/3_c.zip": 3},
        0,
    )


def test_queue_ignores_ids_that_are_not_posts(tmp_path):
    """Comment media shares the manifest but has its own id space."""
    m = UnavailableManifest(tmp_path)
    m.record("archives/1_a.zip", 1, "boom", permanent=False)
    assert m.retryable({99}) == ({}, 0)


def test_repeatedly_failing_file_backs_off_to_once_a_day(tmp_path):
    m = UnavailableManifest(tmp_path)
    for _ in range(5):
        m.record("archives/1_a.zip", 1, "boom", permanent=False, now=1000)
    assert m.retryable({1}, now=1000 + 3600) == ({}, 1)
    assert m.retryable({1}, now=1000 + DAY) == ({"archives/1_a.zip": 1}, 0)


@pytest.mark.asyncio
async def test_verify_counts_retryable_failure_as_missing(tmp_path):
    d = _make_verify_downloader([_server_msg(1, 5, object())])
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir()
    (chat_dir / "messages.json").write_text(
        json.dumps([{"id": 1, "date": "2026-01-05T12:00:00+00:00"}]), encoding="utf-8"
    )
    m = UnavailableManifest(chat_dir / "attachments")
    m.record("documents/1_x.bin", 1, "server error", permanent=False)
    m.save()
    result = await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)
    assert result["attachments_missing_ids"] == [1]
    assert result["complete"] is False


# --- media code feeding the queue -------------------------------------------


def test_windows_illegal_characters_are_replaced(monkeypatch):
    monkeypatch.setattr("telegram_download_chat.core.media._IS_WINDOWS", True)
    d = _Downloader()
    assert d.get_filename(_media("Some | Model\nname?.rar")) == (
        "Some _ Model_name_.rar"
    )


def test_files_are_queued_before_their_download_starts(tmp_path):
    d = _Downloader()
    d.register_pending_media([_live(7)], tmp_path)
    # Persisted immediately: a killed process must not lose it.
    assert UnavailableManifest(tmp_path).retryable({7})[0] == {"archives/7_a.zip": 7}


def test_excluded_types_are_not_queued(tmp_path):
    d = _Downloader()
    d._media_skip_types = "archives"
    d.register_pending_media([_live(7)], tmp_path)
    assert UnavailableManifest(tmp_path).retryable({7})[0] == {}


@pytest.mark.asyncio
async def test_queue_keeps_only_the_failures_after_a_run(tmp_path):
    msgs = [_live(1), _live(2), _live(3)]
    (tmp_path / "archives").mkdir()
    (tmp_path / "archives" / "3_a.zip").write_bytes(b"data")  # already on disk
    d = _Downloader(fail=[2])
    d.register_pending_media(msgs, tmp_path)
    await d.download_all_media(msgs, tmp_path)
    assert UnavailableManifest(tmp_path).retryable({1, 2, 3})[0] == {
        "archives/2_a.zip": 2
    }


# --- retrying on the next run -----------------------------------------------


def _seed(tmp_path, *entries):
    m = UnavailableManifest(tmp_path / "attachments")
    for key, mid in entries:
        m.record(key, mid, "boom", permanent=False)
    m.save()
    return tmp_path / "messages.json"


@pytest.mark.asyncio
async def test_retry_recovers_file_and_links_it(tmp_path):
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    existing = [{"id": 1, "attachment_path": None}, {"id": 2}]
    d = _Downloader(server=[_live(1)])
    attempted, recovered = await commands.retry_pending_media(
        d, "@c", existing, [], out
    )
    assert (attempted, recovered) == (1, 1)
    assert existing[0]["attachment_path"] == "archives/1_a.zip"
    assert UnavailableManifest(tmp_path / "attachments").retryable({1}) == ({}, 0)
    assert d._outstanding_media == 0


@pytest.mark.asyncio
async def test_retry_replaces_truncated_file(tmp_path):
    """A killed process leaves a partial file that must not count as done."""
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    f = tmp_path / "attachments" / "archives" / "1_a.zip"
    f.parent.mkdir()
    f.write_bytes(b"d")
    d = _Downloader(server=[_live(1)])
    await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out)
    assert f.read_bytes() == b"data"


@pytest.mark.asyncio
async def test_failed_retry_stays_queued_and_blocks_completeness(tmp_path):
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    d = _Downloader(server=[_live(1)], fail=[1])
    assert await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out) == (1, 0)
    assert d._outstanding_media == 1
    # A later clean media phase in the same run must not claim completeness.
    await d.download_all_media([], tmp_path / "attachments")
    assert d.events[-1]["run_complete"] is False


@pytest.mark.asyncio
async def test_message_deleted_on_server_leaves_queue(tmp_path):
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    d = _Downloader(server=[])
    await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out)
    assert d._outstanding_media == 0
    entry = UnavailableManifest(tmp_path / "attachments").get("archives/1_a.zip")
    assert entry["permanent"] is True


@pytest.mark.asyncio
async def test_messages_resumed_from_partial_get_their_media(tmp_path):
    """Partial-file messages are plain dicts whose media cannot download."""
    fresh = [{"id": 5, "media": {"_": "MessageMediaDocument"}}]
    d = _Downloader(server=[_live(5)])
    await commands.retry_pending_media(d, "@c", [], fresh, tmp_path / "messages.json")
    assert d.transfers == [5]
    assert fresh[0]["attachment_path"] == "archives/5_a.zip"


@pytest.mark.asyncio
async def test_retry_survives_fetch_error(tmp_path):
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    d = _Downloader()
    d.client.get_messages = AsyncMock(side_effect=ConnectionError("down"))
    assert await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out) == (0, 0)
    assert d._outstanding_media == 1


@pytest.mark.asyncio
async def test_no_queue_means_no_requests(tmp_path):
    d = _Downloader()
    await commands.retry_pending_media(
        d, "@c", [{"id": 1, "media": {"_": "x"}}], [], tmp_path / "messages.json"
    )
    d.client.get_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_retrying_old_files_does_not_move_the_min_date(tmp_path):
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    d = _Downloader(server=[_live(1)])
    await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out)
    assert "watermark" not in [e["type"] for e in d.events]


# --- files that keep failing --------------------------------------------------


def _hopeless(tmp_path, last_attempt):
    """A queue holding one file that has already failed many times."""
    m = UnavailableManifest(tmp_path / "attachments")
    for _ in range(12):
        m.record("archives/1_a.zip", 1, "boom", permanent=False, now=last_attempt)
    m.save()
    return tmp_path / "messages.json"


def test_hopeless_file_is_retried_weekly(tmp_path):
    _hopeless(tmp_path, last_attempt=1000)
    m = UnavailableManifest(tmp_path / "attachments")
    assert m.retryable({1}, now=1000 + 6 * DAY) == ({}, 0)
    assert m.retryable({1}, now=1000 + 7 * DAY) == ({"archives/1_a.zip": 1}, 0)


@pytest.mark.asyncio
async def test_hopeless_file_no_longer_holds_the_chat_back(tmp_path):
    out = _hopeless(tmp_path, last_attempt=time.time())
    d = _Downloader(server=[_live(1)], fail=[1])
    assert await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out) == (0, 0)
    assert d._outstanding_media == 0


@pytest.mark.asyncio
async def test_weekly_retry_that_fails_keeps_the_chat_complete(tmp_path):
    out = _hopeless(tmp_path, last_attempt=1000)
    d = _Downloader(server=[_live(1)], fail=[1])
    assert await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out) == (1, 0)
    summary = [e for e in d.events if e["type"] == "media_summary"][-1]
    assert summary["run_complete"] is True
    assert (summary["failed_files"], summary["given_up_files"]) == (0, 1)
    assert d._outstanding_media == 0


@pytest.mark.asyncio
async def test_weekly_retry_recovers_the_file(tmp_path):
    out = _hopeless(tmp_path, last_attempt=1000)
    d = _Downloader(server=[_live(1)])
    assert await commands.retry_pending_media(d, "@c", [{"id": 1}], [], out) == (1, 1)
    assert UnavailableManifest(tmp_path / "attachments").get("archives/1_a.zip") is None


def test_repair_report_does_not_call_a_missing_file_complete():
    report = MediaStats(given_up_files=1).repair_summary()
    assert "Result: COMPLETE" not in report


@pytest.mark.asyncio
async def test_leftover_partial_file_does_not_requeue_saved_messages(tmp_path):
    """A stopped run keeps its partial file although messages.json is complete."""
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    media = {"_": "MessageMediaDocument"}
    existing = [
        {"id": 1, "media": media, "attachment_path": None},
        {"id": 2, "media": media, "attachment_path": "archives/2_a.zip"},
    ]
    fresh = [{"id": i, "media": media} for i in (1, 2, 3)]  # only 3 is new
    d = _Downloader(server=[_live(1), _live(2), _live(3)])
    await commands.retry_pending_media(d, "@c", existing, fresh, out)
    assert d.client.get_messages.await_args.kwargs["ids"] == [1, 3]
    # The saved record is the one that is kept, so it must get the link.
    assert existing[0]["attachment_path"] == "archives/1_a.zip"
    assert fresh[2]["attachment_path"] == "archives/3_a.zip"


@pytest.mark.asyncio
async def test_stop_interrupts_the_lookup_of_queued_files(tmp_path):
    """Telegram can make the lookup wait for minutes."""
    out = _seed(tmp_path, ("archives/1_a.zip", 1))
    d = _Downloader(server=[_live(1)])

    async def wait_long(entity, ids):
        await asyncio.sleep(60)

    d.client.get_messages = wait_long
    stop = []
    d._check_stop_signal = lambda: "now" if stop else None
    task = asyncio.create_task(
        commands.retry_pending_media(d, "@c", [{"id": 1}], [], out)
    )
    await asyncio.sleep(0.05)
    stop.append(1)
    assert await asyncio.wait_for(task, 5) == (0, 0)
    assert d._outstanding_media == 1  # still queued for the next run
