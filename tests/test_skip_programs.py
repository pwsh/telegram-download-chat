"""--skip-programs and --media-skip-names: files a chat should not keep."""

import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.chat_config import chat_config_to_cli_args
from telegram_download_chat.core.hashes import UnavailableManifest
from telegram_download_chat.core.media import MediaMixin, MediaStats


def _mixin(filename="pack.zip", skip_programs=True, names=None, dedup=False):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    d._media_stats = MediaStats()
    d._skip_programs = skip_programs
    d._media_skip_names = names
    d._dedup = dedup
    d.client = None
    d.get_filename = lambda media: filename
    d._get_media_category = lambda media: "archives"
    d._serialize_synthetic_media = lambda media, target: False
    d._extract_binary_object = lambda media: (SimpleNamespace(id=7), None)
    d.downloads = 0

    async def download(msg, media, to, mid):
        d.downloads += 1
        with zipfile.ZipFile(to, "w") as zf:
            for name in d.members:
                zf.writestr(name, b"x")
        return to

    d._download_binary_media = download
    d.members = ["helmet.stl", "tools/setup.exe"]
    return d


MSG = {"id": 5, "media": {"k": 1}}


async def test_archive_with_program_is_deleted_and_not_fetched_again(tmp_path):
    d = _mixin()

    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)

    assert (path, status) == (None, "blocked")
    assert not (tmp_path / "archives" / "5_pack.zip").exists()
    assert d._media_stats.blocked_files == 1
    assert d._media_stats.downloaded_files == d._media_stats.failed_files == 0
    assert "setup.exe" in str(d.logger.warning.call_args)

    d._get_unavailable_manifest(tmp_path).save()
    entry = UnavailableManifest(tmp_path).get("archives/5_pack.zip")
    assert entry["permanent"] and "setup.exe" in entry["reason"]

    _, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert status == "blocked"
    assert d.downloads == 1

    # Someone who switches the filter off gets the file after all.
    d._skip_programs = False
    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert status == "downloaded" and path.exists()
    assert d._get_unavailable_manifest(tmp_path).get("archives/5_pack.zip") is None


async def test_filter_is_off_by_default(tmp_path):
    d = _mixin(skip_programs=None)
    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert status == "downloaded" and path.exists()


async def test_archive_without_programs_is_kept(tmp_path):
    d = _mixin()
    d.members = ["helmet.stl"]
    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert status == "downloaded" and path.exists()


async def test_unreadable_archive_is_kept_and_reported(tmp_path):
    d = _mixin()

    async def download(msg, media, to, mid):
        to.write_bytes(b"PK\x03\x04 cut short")
        return to

    d._download_binary_media = download
    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert status == "downloaded" and path.exists()
    assert "Could not check" in str(d.logger.info.call_args_list)


def _encrypted_mixin():
    d = _mixin()

    async def download(msg, media, to, mid):
        d.downloads += 1
        with zipfile.ZipFile(to, "w") as zf:
            zf.writestr("helmet.stl", b"x")
        data = bytearray(to.read_bytes())
        data[data.index(b"PK\x01\x02") + 8] |= 1  # the "encrypted" flag
        to.write_bytes(data)
        return to

    d._download_binary_media = download
    return d


async def test_password_protected_archive_is_deleted_unless_kept(tmp_path):
    d = _encrypted_mixin()

    for _ in range(2):  # the second time it is not fetched again
        path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
        assert (path, status, d.downloads) == (None, "blocked", 1)
    assert not (tmp_path / "archives" / "5_pack.zip").exists()
    assert "password-protected" in str(d.logger.warning.call_args)
    entry = d._get_unavailable_manifest(tmp_path).get("archives/5_pack.zip")
    assert entry["permanent"] and "password-protected" in entry["reason"]

    # Switching "keep" on brings the file back.
    d._keep_encrypted = True
    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert status == "downloaded" and path.exists()


async def test_password_protected_archive_is_kept_without_the_filter(tmp_path):
    d = _encrypted_mixin()
    d._skip_programs = None
    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert status == "downloaded" and path.exists()


async def test_keeping_password_protected_archives_still_blocks_programs(tmp_path):
    d = _mixin()
    d._keep_encrypted = True
    for _ in range(2):
        _, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
        assert (status, d.downloads) == ("blocked", 1)


async def test_files_already_on_disk_are_left_alone(tmp_path):
    old = tmp_path / "archives" / "5_pack.zip"
    old.parent.mkdir()
    with zipfile.ZipFile(old, "w") as zf:
        zf.writestr("setup.exe", b"x")
    d = _mixin()
    path, status, _ = await d._download_message_media_detailed(MSG, tmp_path)
    assert (path, status) == (old, "cached")


async def test_copy_from_another_chat_is_checked_too(tmp_path):
    ours, theirs = (tmp_path / c / "attachments" for c in ("a", "b"))
    source = theirs / "archives" / "9_pack.zip"
    source.parent.mkdir(parents=True)
    with zipfile.ZipFile(source, "w") as zf:
        zf.writestr("setup.exe", b"x")
    size = source.stat().st_size
    d = _mixin(dedup=True)
    d._extract_binary_object = lambda media: (SimpleNamespace(id=7), size)
    index = d._get_dedup_index(theirs)
    index.record(7, "archives/9_pack.zip", size)
    index.save()

    path, status, _ = await d._download_message_media_detailed(MSG, ours)

    assert (path, status, d.downloads) == (None, "blocked", 0)
    assert source.exists()
    assert not (ours / "archives" / "5_pack.zip").exists()


@pytest.mark.parametrize(
    "filename, skip_programs, names, expected",
    [
        ("setup.exe", True, None, "program"),
        ("setup.exe", False, None, None),
        ("TradingView_Premium_Desktop.zip", False, "cracked, premium desktop", "name"),
        ("Nutcracker.zip", True, "cracked, premium desktop", None),
        ("helmet.stl", True, "", None),
    ],
)
def test_unwanted_names_are_not_downloaded(filename, skip_programs, names, expected):
    d = _mixin(filename, skip_programs, names)
    assert d.media_filter()(MSG) == expected


def test_options_reach_the_command_line():
    cfg = {
        "chat": "x",
        "media": True,
        "skip_programs": True,
        "media_skip_names": "cracked, unlocked",
        "keep_encrypted": True,
    }
    args = parse_args(chat_config_to_cli_args(cfg))
    assert args.skip_programs is True
    assert args.keep_encrypted is True
    assert args.media_skip_names == "cracked, unlocked"

    args = parse_args(chat_config_to_cli_args({"chat": "x", "media": True}))
    assert args.skip_programs is False
    assert args.keep_encrypted is False
    assert not args.media_skip_names


def test_settings_apply_without_command_line_options():
    d = _mixin("setup.exe", skip_programs=None)
    d.config["settings"]["skip_programs"] = True
    assert d.media_filter()(MSG) == "program"
