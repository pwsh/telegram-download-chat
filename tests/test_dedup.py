"""Tests for content dedup (--dedup): duplicate files (same Telegram
document id) skip the download and reuse the existing copy."""

import asyncio
import os
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.chat_config import chat_config_to_cli_args
from telegram_download_chat.core.hashes import DedupIndex
from telegram_download_chat.core.media import MediaMixin, MediaStats


def _mixin(dedup=True):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    d._media_stats = MediaStats()
    d._dedup = dedup
    d.client = None
    d.get_filename = lambda media: "x.bin"
    d._get_media_category = lambda media: "documents"
    d._serialize_synthetic_media = lambda media, target: False
    return d


class _Doc:
    def __init__(self, doc_id):
        self.id = doc_id


# ---------------------------------------------------------------------------
# DedupIndex
# ---------------------------------------------------------------------------


def test_dedup_index_round_trip(tmp_path):
    idx = DedupIndex(tmp_path)
    idx.record(7239841509283, "videos\\5410_clip.mp4", 1024)
    idx.record(None, "ignored", 1)  # no doc id -> no entry
    idx.save()

    idx2 = DedupIndex(tmp_path)
    entry = idx2.get(7239841509283)
    assert entry == {"path": "videos/5410_clip.mp4", "size": 1024}
    assert idx2.get("missing") is None
    assert len(idx2) == 1


# ---------------------------------------------------------------------------
# Skip-on-duplicate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_duplicate_skips_download_and_reuses_path(tmp_path):
    d = _mixin()
    d._extract_binary_object = lambda media: (_Doc(777), 4)
    d._download_binary_media = AsyncMock()

    ad = tmp_path / "attachments"
    original = ad / "videos" / "5410_clip.mp4"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"data")
    d._get_dedup_index(ad).record(777, "videos/5410_clip.mp4", 4)

    path, status, size = await d._download_message_media_detailed(
        {"id": 6203, "media": {"k": 1}}, ad
    )
    assert status == "dedup"
    assert path == original  # attachment_path will point at the existing file
    assert size == 4
    assert d._media_stats.deduplicated_files == 1
    assert d._media_stats.deduplicated_bytes == 4
    d._download_binary_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_index_entry_downloads_normally(tmp_path):
    """A recorded file that vanished (or changed size) must not be reused."""
    d = _mixin()
    d._extract_binary_object = lambda media: (_Doc(777), 4)

    async def fake(msg, media, to, mid):
        to.write_bytes(b"data")
        return to

    d._download_binary_media = fake
    ad = tmp_path / "attachments"
    d._get_dedup_index(ad).record(777, "videos/gone.mp4", 4)  # file missing

    _, status, _ = await d._download_message_media_detailed(
        {"id": 1, "media": {"k": 1}}, ad
    )
    assert status == "downloaded"


@pytest.mark.asyncio
async def test_download_records_doc_id_for_future_dedup(tmp_path):
    d = _mixin()
    d._extract_binary_object = lambda media: (_Doc(888), 4)

    async def fake(msg, media, to, mid):
        to.write_bytes(b"data")
        return to

    d._download_binary_media = fake
    ad = tmp_path / "attachments"

    _, status, _ = await d._download_message_media_detailed(
        {"id": 10, "media": {"k": 1}}, ad
    )
    assert status == "downloaded"
    entry = d._get_dedup_index(ad).get(888)
    assert entry["path"] == "documents/10_x.bin"

    # A second message with the same document is now deduplicated.
    d._download_binary_media = AsyncMock()
    path, status, _ = await d._download_message_media_detailed(
        {"id": 11, "media": {"k": 1}}, ad
    )
    assert status == "dedup"
    d._download_binary_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_cached_file_seeds_index(tmp_path):
    """Existing downloads register their doc id when the run touches them."""
    d = _mixin()
    d._extract_binary_object = lambda media: (_Doc(999), 4)

    ad = tmp_path / "attachments"
    existing = ad / "documents" / "20_x.bin"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"data")

    _, status, _ = await d._download_message_media_detailed(
        {"id": 20, "media": {"k": 1}}, ad
    )
    assert status == "cached"
    assert d._get_dedup_index(ad).get(999)["path"] == "documents/20_x.bin"


@pytest.mark.asyncio
async def test_dedup_off_by_default(tmp_path):
    d = _mixin(dedup=None)  # falls back to config (off)
    d._extract_binary_object = lambda media: (_Doc(777), 4)

    async def fake(msg, media, to, mid):
        to.write_bytes(b"data")
        return to

    d._download_binary_media = fake
    ad = tmp_path / "attachments"
    # Even with an index entry present, dedup must not trigger when off.
    DedupIndex(ad).record(777, "documents/1_x.bin", 4)

    _, status, _ = await d._download_message_media_detailed(
        {"id": 2, "media": {"k": 1}}, ad
    )
    assert status == "downloaded"


def test_summary_line_reports_dedup():
    s = MediaStats(
        downloaded_files=3, deduplicated_files=2, deduplicated_bytes=2 * 1024 * 1024
    )
    line = s.summary_line()
    assert "Deduplicated 2 file(s)" in line
    assert "2.0 MB saved" in line


# ---------------------------------------------------------------------------
# Flag wiring
# ---------------------------------------------------------------------------


def test_parse_args_dedup():
    assert parse_args(["@c"]).dedup is False
    assert parse_args(["@c", "--dedup"]).dedup is True


def test_chat_config_maps_dedup():
    args = chat_config_to_cli_args({"chat": "@c", "media": True, "dedup": True})
    assert "--dedup" in args
    args = chat_config_to_cli_args({"chat": "@c", "dedup": True})
    assert "--dedup" not in args  # meaningless without media


def test_gui_dedup_checkbox():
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
    assert not tab.dedup_chk.isEnabled()
    tab.media_chk.setChecked(True)
    tab.dedup_chk.setChecked(True)
    assert "--dedup" in tab._build_jobs()[0]["args"]

    settings = {}
    tab.save_settings(settings)
    assert settings["chats"][0]["dedup"] is True


# ---------------------------------------------------------------------------
# Copies the document id alone does not catch
# ---------------------------------------------------------------------------

BIG = 5 * 1024 * 1024


def _content(seed: int, size: int = BIG) -> bytes:
    return random.Random(seed).randbytes(size)


def _message(message_id, doc_id, content):
    """A posted file: its Telegram id, and the bytes Telegram would serve."""
    media = SimpleNamespace(id=doc_id, content=content)
    return SimpleNamespace(id=message_id, media=media)


def _downloader(root, chat="Chat"):
    """A downloader for one chat folder, talking to a fake Telegram."""
    d = _mixin()
    d._extract_binary_object = lambda media: (media, len(media.content))
    d.transfers = []

    async def transfer(message, media, target, message_id):
        d.transfers.append(message.id)
        await asyncio.sleep(0.01)
        target.write_bytes(media.content)
        return target

    async def iter_download(message, *, offset, limit, request_size, file_size):
        yield message.media.content[offset : offset + request_size]

    d._download_binary_media = transfer
    d.client = SimpleNamespace(iter_download=iter_download)
    return d, root / chat / "attachments"


async def _get(d, attachments, message):
    path, status, _ = await d._download_message_media_detailed(message, attachments)
    return path, status


def _save_indexes(d):
    for index in d._dedup_indexes.values():
        index.save()


@pytest.mark.asyncio
async def test_same_file_posted_twice_is_transferred_once_in_parallel(tmp_path):
    d, ad = _downloader(tmp_path)
    data = _content(1)

    results = await asyncio.gather(
        _get(d, ad, _message(1, 7, data)), _get(d, ad, _message(2, 7, data))
    )

    assert d.transfers == [1]
    assert sorted(status for _, status in results) == ["dedup", "downloaded"]
    assert results[0][0] == results[1][0]


@pytest.mark.asyncio
async def test_waiting_copy_downloads_itself_when_the_first_fails(tmp_path):
    d, ad = _downloader(tmp_path)
    d._get_unavailable_manifest = MagicMock()
    d._count_failure = MagicMock()
    works = d._download_binary_media

    async def first_fails(message, *args):
        if message.id == 1:
            await asyncio.sleep(0.01)
            raise OSError("gone")
        return await works(message, *args)

    d._download_binary_media = first_fails
    data = _content(1)

    results = await asyncio.gather(
        _get(d, ad, _message(1, 7, data)), _get(d, ad, _message(2, 7, data))
    )

    assert [status for _, status in results] == ["failed", "downloaded"]


@pytest.mark.asyncio
async def test_reuploaded_file_is_recognized_by_its_content(tmp_path):
    d, ad = _downloader(tmp_path)
    first, _ = await _get(d, ad, _message(1, 7, _content(1)))

    path, status = await _get(d, ad, _message(2, 8, _content(1)))

    assert (path, status) == (first, "dedup")
    assert d.transfers == [1]
    assert d._get_dedup_index(ad).get(8)["path"] == "documents/1_x.bin"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", [0, BIG // 2, BIG - 1])
async def test_same_size_but_different_content_is_downloaded(tmp_path, where):
    """Parts of a split archive are all the same size."""
    d, ad = _downloader(tmp_path)
    other = bytearray(_content(1))
    block = (
        slice(where, where + 1) if where == BIG - 1 else slice(where, where + BIG // 8)
    )
    other[block] = bytes(b ^ 1 for b in other[block])
    await _get(d, ad, _message(1, 7, _content(1)))

    _, status = await _get(d, ad, _message(2, 8, bytes(other)))

    assert status == "downloaded"


@pytest.mark.asyncio
async def test_unreadable_samples_mean_a_normal_download(tmp_path):
    d, ad = _downloader(tmp_path)
    await _get(d, ad, _message(1, 7, _content(1)))

    async def broken(*args, **kwargs):
        raise RuntimeError("Telegram said no")
        yield

    d.client.iter_download = broken

    _, status = await _get(d, ad, _message(2, 8, _content(1)))

    assert status == "downloaded"


@pytest.mark.asyncio
@pytest.mark.parametrize("doc_id", [7, 8], ids=["same file", "re-upload"])
async def test_file_of_another_chat_is_linked_not_downloaded(tmp_path, doc_id):
    other, other_ad = _downloader(tmp_path, "Other")
    source, _ = await _get(other, other_ad, _message(1, 7, _content(1)))
    _save_indexes(other)
    d, ad = _downloader(tmp_path)

    path, status = await _get(d, ad, _message(5, doc_id, _content(1)))

    assert status == "dedup"
    assert d.transfers == []
    assert path == ad / "documents" / "5_x.bin"  # each chat keeps its own file
    assert path.samefile(source)
    source.unlink()
    assert path.read_bytes() == _content(1)


@pytest.mark.asyncio
async def test_file_of_another_chat_is_copied_without_hard_links(tmp_path, monkeypatch):
    other, other_ad = _downloader(tmp_path, "Other")
    source, _ = await _get(other, other_ad, _message(1, 7, _content(1)))
    _save_indexes(other)
    monkeypatch.setattr(os, "link", MagicMock(side_effect=OSError("unsupported")))
    d, ad = _downloader(tmp_path)

    path, status = await _get(d, ad, _message(5, 7, _content(1)))

    assert (status, d.transfers) == ("dedup", [])
    assert not path.samefile(source)
    assert path.read_bytes() == _content(1)
    assert [p.name for p in path.parent.iterdir()] == ["5_x.bin"]


@pytest.mark.asyncio
async def test_damaged_file_of_another_chat_is_not_used(tmp_path):
    other, other_ad = _downloader(tmp_path, "Other")
    source, _ = await _get(other, other_ad, _message(1, 7, _content(1)))
    _save_indexes(other)
    source.write_bytes(b"cut short")
    d, ad = _downloader(tmp_path)

    _, status = await _get(d, ad, _message(5, 7, _content(1)))

    assert status == "downloaded"
