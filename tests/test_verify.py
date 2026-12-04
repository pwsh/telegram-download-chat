"""Tests for --verify (export completeness audit), file-date stamping, and
the GeneratorExit unraisable-hook filter."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.fast_download import _make_unraisable_hook
from telegram_download_chat.core.media import MediaMixin, MediaStats
from telegram_download_chat.core.verify import verify_download

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _server_msg(mid, day, media=None):
    return SimpleNamespace(
        id=mid, date=datetime(2026, 1, day, 12, 0, tzinfo=timezone.utc), media=media
    )


def _make_verify_downloader(server_msgs, declared_sizes=None, categories=None):
    """A downloader stub exposing exactly what verify_download touches."""
    declared_sizes = declared_sizes or {}
    categories = categories or {}

    d = MagicMock()
    d.logger = MagicMock()
    d.get_entity = AsyncMock(return_value=object())
    d.get_entity_name = AsyncMock(return_value="chat")
    d.get_filename = lambda media: "x.bin" if media else None
    d._get_media_category = lambda media: categories.get(id(media), "documents")
    d._extract_binary_object = lambda media: (media, declared_sizes.get(id(media)))
    d._resolve_media_skip_types = lambda: set()
    d._resolve_media_max_size_bytes = lambda: None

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


def _local_msg(mid, day, attachment_path=None):
    msg = {"id": mid, "date": f"2026-01-{day:02d}T12:00:00+00:00"}
    if attachment_path:
        msg["attachment_path"] = attachment_path
    return msg


VERIFY_ARGS = [
    "@chat",
    "--verify",
    "--min-date",
    "2026-01-01",
    "--max-date",
    "2026-01-31",
]


# ---------------------------------------------------------------------------
# verify_download
# ---------------------------------------------------------------------------


def test_parse_args_verify_flag():
    assert parse_args(["@c"]).verify is False
    assert parse_args(["@c", "--verify"]).verify is True


@pytest.mark.asyncio
async def test_verify_complete_without_media(tmp_path):
    d = _make_verify_downloader([_server_msg(1, 5), _server_msg(2, 6)])
    _write_local(tmp_path, [_local_msg(1, 5), _local_msg(2, 6)])

    result = await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)
    assert result["complete"] is True
    assert "error" not in result
    assert result["messages_server"] == 2
    assert result["messages_local"] == 2


@pytest.mark.asyncio
async def test_verify_detects_missing_message(tmp_path):
    d = _make_verify_downloader([_server_msg(1, 5), _server_msg(2, 6)])
    _write_local(tmp_path, [_local_msg(1, 5)])

    result = await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)
    assert result["complete"] is False
    assert result["missing_messages"] == 1
    assert result["missing_message_ids"] == [2]
    assert "incomplete" in result["error"]


@pytest.mark.asyncio
async def test_verify_counts_deleted_on_server(tmp_path):
    d = _make_verify_downloader([_server_msg(1, 5)])
    _write_local(tmp_path, [_local_msg(1, 5), _local_msg(99, 6)])

    result = await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)
    # Locally-present but server-deleted messages are informational only.
    assert result["complete"] is True
    assert result["deleted_on_server"] == 1


@pytest.mark.asyncio
async def test_verify_attachments_ok_and_missing(tmp_path):
    media_ok, media_missing = object(), object()
    d = _make_verify_downloader(
        [_server_msg(1, 5, media_ok), _server_msg(2, 6, media_missing)],
        declared_sizes={id(media_ok): 4, id(media_missing): 4},
    )
    chat_dir = _write_local(
        tmp_path,
        [
            _local_msg(1, 5, "documents/1_x.bin"),
            _local_msg(2, 6),  # media never downloaded
        ],
    )
    file = chat_dir / "attachments" / "documents" / "1_x.bin"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"abcd")  # matches declared size 4

    result = await verify_download(d, parse_args(VERIFY_ARGS + ["--media"]), tmp_path)
    assert result["attachments_expected"] == 2
    assert result["attachments_ok"] == 1
    assert result["attachments_missing_ids"] == [2]
    assert result["complete"] is False


@pytest.mark.asyncio
async def test_verify_size_mismatch_marks_incomplete(tmp_path):
    media = object()
    d = _make_verify_downloader(
        [_server_msg(1, 5, media)], declared_sizes={id(media): 100}
    )
    chat_dir = _write_local(tmp_path, [_local_msg(1, 5, "documents/1_x.bin")])
    file = chat_dir / "attachments" / "documents" / "1_x.bin"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"tiny")  # 4 bytes != declared 100

    result = await verify_download(d, parse_args(VERIFY_ARGS + ["--media"]), tmp_path)
    assert result["attachments_size_mismatch_ids"] == [1]
    assert result["complete"] is False


@pytest.mark.asyncio
async def test_verify_respects_skip_types_and_size_limit(tmp_path):
    image, huge = object(), object()
    d = _make_verify_downloader(
        [_server_msg(1, 5, image), _server_msg(2, 6, huge)],
        declared_sizes={id(image): 10, id(huge): 10**9},
        categories={id(image): "images"},
    )
    d._resolve_media_skip_types = lambda: {"images"}
    d._resolve_media_max_size_bytes = lambda: 1024
    _write_local(tmp_path, [_local_msg(1, 5), _local_msg(2, 6)])

    result = await verify_download(d, parse_args(VERIFY_ARGS + ["--media"]), tmp_path)
    # Neither file is expected: one skipped by type, one over the size limit.
    assert result["attachments_expected"] == 0
    assert result["complete"] is True


@pytest.mark.asyncio
async def test_verify_window_bounds_server_walk(tmp_path):
    d = _make_verify_downloader(
        [
            _server_msg(5, 31),  # newest, inside window
            _server_msg(4, 15),
            _server_msg(3, 1),  # oldest inside window
        ]
    )
    _write_local(tmp_path, [_local_msg(5, 31), _local_msg(4, 15), _local_msg(3, 1)])

    args = parse_args(
        ["@chat", "--verify", "--min-date", "2026-01-10", "--max-date", "2026-01-31"]
    )
    result = await verify_download(d, args, tmp_path)
    # Message 3 (Jan 1) is outside the window on both sides of the compare.
    assert result["messages_server"] == 2
    assert result["messages_local"] == 2
    assert result["complete"] is True


@pytest.mark.asyncio
async def test_verify_excludes_comments_and_citations(tmp_path):
    d = _make_verify_downloader([_server_msg(1, 5)])
    _write_local(
        tmp_path,
        [
            _local_msg(1, 5),
            dict(_local_msg(7, 5), comment_of=1),
            dict(_local_msg(8, 5), cited_outside_window=True),
        ],
    )
    result = await verify_download(d, parse_args(VERIFY_ARGS), tmp_path)
    assert result["messages_local"] == 1
    assert result["complete"] is True


# ---------------------------------------------------------------------------
# File-date stamping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_downloaded_file_mtime_matches_post_date(tmp_path):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    d._media_stats = MediaStats()
    d.get_filename = lambda media: "x.bin"
    d._get_media_category = lambda media: "documents"

    def fake_synth(media, target):
        target.write_bytes(b"z")
        return True

    d._serialize_synthetic_media = fake_synth

    posted = "2025-05-19T10:13:25+00:00"
    path, status, _ = await d._download_message_media_detailed(
        {"id": 6, "media": {"k": 1}, "date": posted}, tmp_path / "attachments"
    )
    assert status == "downloaded"
    expected = datetime.fromisoformat(posted).timestamp()
    assert abs(path.stat().st_mtime - expected) < 2


def test_stamp_file_date_tolerates_bad_input(tmp_path):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    file = tmp_path / "f.bin"
    file.write_bytes(b"x")
    d._stamp_file_date(file, {"id": 1, "date": "not-a-date"})
    d._stamp_file_date(file, {"id": 1})
    d._stamp_file_date(
        tmp_path / "missing.bin", {"id": 1, "date": "2026-01-01T00:00:00+00:00"}
    )


# ---------------------------------------------------------------------------
# Unraisable-hook filter
# ---------------------------------------------------------------------------


class _TelethonishCoro:
    def __repr__(self):
        return "<coroutine object Connection._recv_loop at 0x0 (telethon)>"


def _unraisable(exc, obj):
    return SimpleNamespace(
        exc_type=type(exc), exc_value=exc, exc_traceback=None, err_msg=None, object=obj
    )


def test_unraisable_hook_drops_telethon_generatorexit():
    previous = MagicMock()
    hook = _make_unraisable_hook(previous)
    hook(
        _unraisable(RuntimeError("coroutine ignored GeneratorExit"), _TelethonishCoro())
    )
    previous.assert_not_called()


def test_unraisable_hook_passes_everything_else_through():
    previous = MagicMock()
    hook = _make_unraisable_hook(previous)

    # Unrelated exception type
    event = _unraisable(ValueError("boom"), _TelethonishCoro())
    hook(event)
    previous.assert_called_once_with(event)

    # Right exception, unrelated object
    previous.reset_mock()
    event = _unraisable(RuntimeError("coroutine ignored GeneratorExit"), object())
    hook(event)
    previous.assert_called_once_with(event)
