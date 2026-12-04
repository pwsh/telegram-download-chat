"""Tests for --verify-hashes: inline post-download checks, the local hash
manifest, and the deep-verify integration."""

import hashlib
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.chat_config import chat_config_to_cli_args
from telegram_download_chat.core.hashes import (
    HashManifest,
    sha256_file,
    verify_against_telegram,
)
from telegram_download_chat.core.media import MediaMixin, MediaStats

# ---------------------------------------------------------------------------
# Hash primitives + manifest
# ---------------------------------------------------------------------------


def test_sha256_file(tmp_path):
    f = tmp_path / "x.bin"
    f.write_bytes(b"hello world")
    assert sha256_file(f) == hashlib.sha256(b"hello world").hexdigest()


def test_manifest_round_trip(tmp_path):
    m = HashManifest(tmp_path)
    m.record("documents\\1_a.bin", "abc123", 42, True)
    m.record("images/2_b.jpg", "def456", 7, None)
    m.save()

    m2 = HashManifest(tmp_path)
    assert len(m2) == 2
    # Paths are normalized to forward slashes.
    entry = m2.get("documents/1_a.bin")
    assert entry == {"sha256": "abc123", "size": 42, "telegram_verified": True}
    assert m2.get("images/2_b.jpg")["telegram_verified"] is None
    assert m2.get("missing") is None


def test_manifest_save_noop_when_clean(tmp_path):
    m = HashManifest(tmp_path)
    m.save()
    assert not (tmp_path / ".hashes.json").exists()


def test_manifest_tolerates_corrupt_file(tmp_path):
    (tmp_path / ".hashes.json").write_text("{broken", encoding="utf-8")
    m = HashManifest(tmp_path)
    assert len(m) == 0


# ---------------------------------------------------------------------------
# verify_against_telegram
# ---------------------------------------------------------------------------


def _chunk_hashes(data, chunk=128 * 1024):
    out = []
    for offset in range(0, len(data), chunk):
        block = data[offset : offset + chunk]
        out.append(
            SimpleNamespace(
                offset=offset, limit=len(block), hash=hashlib.sha256(block).digest()
            )
        )
    return out


@pytest.mark.asyncio
async def test_verify_against_telegram_match(tmp_path, monkeypatch):
    import telethon.utils

    monkeypatch.setattr(
        telethon.utils, "get_input_location", lambda obj: (2, MagicMock())
    )
    data = b"z" * (300 * 1024)  # 3 chunks
    f = tmp_path / "f.bin"
    f.write_bytes(data)

    client = AsyncMock(return_value=_chunk_hashes(data))
    assert await verify_against_telegram(client, object(), f) is True


@pytest.mark.asyncio
async def test_verify_against_telegram_mismatch(tmp_path, monkeypatch):
    import telethon.utils

    monkeypatch.setattr(
        telethon.utils, "get_input_location", lambda obj: (2, MagicMock())
    )
    data = b"z" * (200 * 1024)
    f = tmp_path / "f.bin"
    f.write_bytes(data[:-1] + b"X")  # corrupt the tail

    client = AsyncMock(return_value=_chunk_hashes(data))
    assert await verify_against_telegram(client, object(), f) is False


@pytest.mark.asyncio
async def test_verify_against_telegram_unavailable(tmp_path, monkeypatch):
    import telethon.utils

    monkeypatch.setattr(
        telethon.utils, "get_input_location", lambda obj: (2, MagicMock())
    )
    f = tmp_path / "f.bin"
    f.write_bytes(b"data")

    client = AsyncMock(side_effect=RuntimeError("LOCATION_INVALID"))
    assert await verify_against_telegram(client, object(), f) is None

    # No resolvable input location is also "unavailable", not a failure.
    monkeypatch.setattr(
        telethon.utils,
        "get_input_location",
        lambda obj: (_ for _ in ()).throw(TypeError("nope")),
    )
    assert await verify_against_telegram(client, object(), f) is None


# ---------------------------------------------------------------------------
# Inline post-download verification
# ---------------------------------------------------------------------------


def _make_media_mixin():
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.client = MagicMock()
    d.config = {"settings": {}}
    d._media_stats = MediaStats()
    d._verify_hashes = True
    d.get_filename = lambda media: "x.bin"
    d._get_media_category = lambda media: "documents"
    d._serialize_synthetic_media = lambda media, target: False
    d._extract_binary_object = lambda media: (object(), 5)
    return d


@pytest.mark.asyncio
async def test_inline_hash_ok_records_manifest(tmp_path, monkeypatch):
    import telegram_download_chat.core.media as media_mod

    monkeypatch.setattr(
        media_mod, "verify_against_telegram", AsyncMock(return_value=True)
    )
    d = _make_media_mixin()

    async def fake_binary(message, media, download_to, message_id):
        download_to.write_bytes(b"bytes")
        return download_to

    d._download_binary_media = fake_binary

    ad = tmp_path / "attachments"
    path, status, _ = await d._download_message_media_detailed(
        {"id": 1, "media": {"k": 1}}, ad
    )
    assert status == "downloaded"
    assert d._media_stats.hash_verified == 1

    manifest = d._get_hash_manifest(ad)
    entry = manifest.get("documents/1_x.bin")
    assert entry["sha256"] == hashlib.sha256(b"bytes").hexdigest()
    assert entry["telegram_verified"] is True


@pytest.mark.asyncio
async def test_inline_hash_mismatch_deletes_and_fails(tmp_path, monkeypatch):
    import telegram_download_chat.core.media as media_mod

    monkeypatch.setattr(
        media_mod, "verify_against_telegram", AsyncMock(return_value=False)
    )
    d = _make_media_mixin()

    async def fake_binary(message, media, download_to, message_id):
        download_to.write_bytes(b"corrupt")
        return download_to

    d._download_binary_media = fake_binary

    ad = tmp_path / "attachments"
    path, status, _ = await d._download_message_media_detailed(
        {"id": 2, "media": {"k": 1}}, ad
    )
    assert status == "failed"
    assert path is None
    assert not (ad / "documents" / "2_x.bin").exists()
    assert d._media_stats.hash_failures == 1
    assert d._media_stats.failed_files == 1
    assert d._media_stats.downloaded_files == 0


@pytest.mark.asyncio
async def test_inline_hash_disabled_by_default(tmp_path, monkeypatch):
    import telegram_download_chat.core.media as media_mod

    spy = AsyncMock(return_value=True)
    monkeypatch.setattr(media_mod, "verify_against_telegram", spy)
    d = _make_media_mixin()
    d._verify_hashes = None  # falls back to config (off)

    async def fake_binary(message, media, download_to, message_id):
        download_to.write_bytes(b"bytes")
        return download_to

    d._download_binary_media = fake_binary

    _, status, _ = await d._download_message_media_detailed(
        {"id": 3, "media": {"k": 1}}, tmp_path / "attachments"
    )
    assert status == "downloaded"
    spy.assert_not_awaited()


def test_resolve_verify_hashes():
    d = MediaMixin.__new__(MediaMixin)
    d.config = {"settings": {}}
    assert d._resolve_verify_hashes() is False
    d.config = {"settings": {"verify_hashes": True}}
    assert d._resolve_verify_hashes() is True
    d._verify_hashes = False
    assert d._resolve_verify_hashes() is False


# ---------------------------------------------------------------------------
# CLI / chat-config wiring
# ---------------------------------------------------------------------------


def test_parse_args_verify_hashes():
    assert parse_args(["@c"]).verify_hashes is False
    assert parse_args(["@c", "--verify-hashes"]).verify_hashes is True


def test_chat_config_maps_verify_hashes():
    args = chat_config_to_cli_args({"chat": "@c", "media": True, "verify_hashes": True})
    assert "--verify-hashes" in args
    # Without media the flag is not emitted (nothing to hash).
    args = chat_config_to_cli_args({"chat": "@c", "verify_hashes": True})
    assert "--verify-hashes" not in args


# ---------------------------------------------------------------------------
# Deep verify (--verify --verify-hashes)
# ---------------------------------------------------------------------------


def _server_msg(mid, day, media=None):
    return SimpleNamespace(
        id=mid, date=datetime(2026, 1, day, 12, 0, tzinfo=timezone.utc), media=media
    )


def _make_verify_downloader(server_msgs, declared_sizes=None):
    declared_sizes = declared_sizes or {}
    d = MagicMock()
    d.logger = MagicMock()
    d.get_entity = AsyncMock(return_value=object())
    d.get_entity_name = AsyncMock(return_value="chat")
    d.get_filename = lambda media: "x.bin" if media else None
    d._get_media_category = lambda media: "documents"
    d._extract_binary_object = lambda media: (media, declared_sizes.get(id(media)))
    d._resolve_media_skip_types = lambda: set()
    d._resolve_media_max_size_bytes = lambda: None

    async def fake_iter(entity):
        for m in server_msgs:
            yield m

    d.client.iter_messages = fake_iter
    return d


def _write_chat(tmp_path, content: bytes):
    chat_dir = tmp_path / "chat"
    file = chat_dir / "attachments" / "documents" / "1_x.bin"
    file.parent.mkdir(parents=True)
    file.write_bytes(content)
    (chat_dir / "messages.json").write_text(
        json.dumps(
            [
                {
                    "id": 1,
                    "date": "2026-01-05T12:00:00+00:00",
                    "attachment_path": "documents/1_x.bin",
                }
            ]
        ),
        encoding="utf-8",
    )
    return chat_dir


DEEP_ARGS = [
    "@chat",
    "--verify",
    "--media",
    "--verify-hashes",
    "--min-date",
    "2026-01-01",
    "--max-date",
    "2026-01-31",
]


@pytest.mark.asyncio
async def test_deep_verify_manifest_match(tmp_path):
    media = object()
    d = _make_verify_downloader([_server_msg(1, 5, media)], {id(media): 4})
    chat_dir = _write_chat(tmp_path, b"good")

    manifest = HashManifest(chat_dir / "attachments")
    manifest.record("documents/1_x.bin", hashlib.sha256(b"good").hexdigest(), 4, True)
    manifest.save()

    from telegram_download_chat.core.verify import verify_download

    result = await verify_download(d, parse_args(DEEP_ARGS), tmp_path)
    assert result["hash_checked"] is True
    assert result["hash_verified"] == 1
    assert result["hash_mismatch"] == 0
    assert result["complete"] is True


@pytest.mark.asyncio
async def test_deep_verify_manifest_mismatch_is_incomplete(tmp_path):
    media = object()
    d = _make_verify_downloader([_server_msg(1, 5, media)], {id(media): 4})
    chat_dir = _write_chat(tmp_path, b"evil")  # same size as recorded, new content

    manifest = HashManifest(chat_dir / "attachments")
    manifest.record("documents/1_x.bin", hashlib.sha256(b"good").hexdigest(), 4, True)
    manifest.save()

    from telegram_download_chat.core.verify import verify_download

    result = await verify_download(d, parse_args(DEEP_ARGS), tmp_path)
    assert result["hash_mismatch_ids"] == [1]
    assert result["complete"] is False
    assert "hash verification" in result["error"]


@pytest.mark.asyncio
async def test_deep_verify_unrecorded_file_checked_via_api(tmp_path, monkeypatch):
    import telegram_download_chat.core.verify as verify_mod

    monkeypatch.setattr(
        verify_mod, "verify_against_telegram", AsyncMock(return_value=True)
    )
    media = object()
    d = _make_verify_downloader([_server_msg(1, 5, media)], {id(media): 4})
    chat_dir = _write_chat(tmp_path, b"good")  # no manifest yet

    from telegram_download_chat.core.verify import verify_download

    result = await verify_download(d, parse_args(DEEP_ARGS), tmp_path)
    assert result["hash_verified"] == 1
    assert result["complete"] is True
    # The file is now recorded for future offline verification.
    manifest = HashManifest(chat_dir / "attachments")
    entry = manifest.get("documents/1_x.bin")
    assert entry["sha256"] == hashlib.sha256(b"good").hexdigest()
    assert entry["telegram_verified"] is True


# ---------------------------------------------------------------------------
# GUI checkbox
# ---------------------------------------------------------------------------


def test_gui_verify_hashes_checkbox():
    pytest.importorskip("PySide6")
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from unittest.mock import patch

    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from telegram_download_chat.gui.tabs.download_tab import DownloadTab

    with patch.object(DownloadTab, "_load_settings", lambda self: None):
        tab = DownloadTab()
    tab.chat_id_edit.setText("@chat")
    assert not tab.verify_hashes_chk.isEnabled()
    tab.media_chk.setChecked(True)
    assert tab.verify_hashes_chk.isEnabled()
    tab.verify_hashes_chk.setChecked(True)
    args = tab._build_jobs()[0]["args"]
    assert "--verify-hashes" in args

    settings = {}
    tab.save_settings(settings)
    assert settings["chats"][0]["verify_hashes"] is True
