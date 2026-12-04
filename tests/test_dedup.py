"""Tests for content dedup (--dedup): duplicate files (same Telegram
document id) skip the download and reuse the existing copy."""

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
