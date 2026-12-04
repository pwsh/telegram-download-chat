"""0-byte files (failed downloads' leftovers) must never be trusted as
downloaded, must be swept at media-run start, and must not be left behind by
a failed download."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.core.media import MediaMixin, MediaStats


def _mixin(**attrs):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    d._media_stats = MediaStats()
    d.get_filename = lambda media: "x.bin"
    d._get_media_category = lambda media: "documents"
    d._serialize_synthetic_media = lambda media, target: False
    for k, v in attrs.items():
        setattr(d, k, v)
    return d


def test_sweep_removes_zero_byte_files_only(tmp_path):
    d = _mixin()
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "empty.bin").touch()  # 0 bytes -> removed
    (docs / "good.bin").write_bytes(b"data")  # kept
    (tmp_path / ".hashes.json").touch()  # root manifest: never touched

    removed = d._sweep_zero_byte_files(tmp_path)

    assert removed == 1
    assert not (docs / "empty.bin").exists()
    assert (docs / "good.bin").exists()
    assert (tmp_path / ".hashes.json").exists()


def test_sweep_handles_missing_dir(tmp_path):
    d = _mixin()
    assert d._sweep_zero_byte_files(tmp_path / "nope") == 0


@pytest.mark.asyncio
async def test_zero_byte_file_is_not_treated_as_cached(tmp_path):
    """An existing-but-empty file must be deleted and re-downloaded — not
    counted as 'cached' (the bug that marked failed files as downloaded)."""
    d = _mixin()
    docs = tmp_path / "documents"
    docs.mkdir(parents=True)
    target = docs / "5_x.bin"
    target.touch()  # 0 bytes

    async def fake_download(message, media, dl_to, message_id):
        dl_to.write_bytes(b"real content")
        return dl_to

    d._extract_binary_object = MagicMock(return_value=(object(), 12))
    d._download_binary_media = AsyncMock(side_effect=fake_download)
    d._post_download_hash_check = AsyncMock(return_value=True)
    d._stamp_file_date = lambda *a: None
    d._note_download_window = lambda *a: None
    d._get_unavailable_manifest = MagicMock()
    d._resolve_verify_hashes = lambda: False

    msg = {"id": 5, "media": {"_": "doc"}}
    path, status, size = await d._download_message_media_detailed(msg, tmp_path)

    assert status == "downloaded"  # not "cached"
    assert path == target
    assert target.stat().st_size > 0


@pytest.mark.asyncio
async def test_failed_download_removes_leftover_file(tmp_path):
    """A download that errors mid-transfer must not leave its partial file
    behind (resume would treat it as complete forever)."""
    d = _mixin()

    async def failing_download(message, media, dl_to, message_id):
        dl_to.touch()  # the failed attempt created the file...
        raise RuntimeError("boom")  # ...then died

    d._extract_binary_object = MagicMock(return_value=(object(), 12))
    d._download_binary_media = AsyncMock(side_effect=failing_download)
    d._get_unavailable_manifest = MagicMock()

    msg = {"id": 7, "media": {"_": "doc"}}
    path, status, size = await d._download_message_media_detailed(msg, tmp_path)

    assert status == "failed"
    assert not (tmp_path / "documents" / "7_x.bin").exists()
