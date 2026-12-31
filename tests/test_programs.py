"""Recognizing programs, also inside archives (--skip-programs)."""

import base64
import struct
import zipfile
import zlib

import pytest

from telegram_download_chat.core.programs import (
    archive_members,
    check_for_program,
    is_program_name,
    name_matches,
)


def _zip(path, *names):
    with zipfile.ZipFile(path, "w") as zf:
        for name in names:
            zf.writestr(name, b"x")
    return path


def _rar5(path, *names, encrypted=False):
    """A minimal stored RAR 5 archive (nothing on PyPI can write one)."""

    def block(body):
        size = bytes([len(body)])
        return struct.pack("<I", zlib.crc32(size + body)) + size + body

    out = b"Rar!\x1a\x07\x01\x00" + block(bytes([1, 0, 0]))
    for name in names:
        raw = name.encode()
        # type, flags (has data), data size, file flags, unpacked size,
        # attributes, compression, host OS, name
        body = bytes([2, 2, 1, 0, 1, 0, 0, 0, len(raw)]) + raw
        if encrypted:  # extra record: type 1, AES-256, no flags, 2^15 rounds
            extra = bytes([36, 1, 0, 0, 15]) + bytes(32)
            body = bytes([2, 3, len(extra)]) + body[2:] + extra
        out += block(body) + b"x"
    path.write_bytes(out + block(bytes([5, 0, 0])))
    return path


@pytest.mark.parametrize(
    "name, expected",
    [
        ("setup.exe", True),
        ("Folder/Sub/Install.MSI", True),
        ("dir\\run.bat", True),
        ("invoice.pdf.scr", True),
        ("setup.exe ", True),
        ("helmet.stl", False),
        ("exe", False),
        ("Downloaded from cults3d.com", False),
        ("exe/helmet.stl", False),
        ("Social Media links/Instagram.lnk", False),
        ("__MACOSX/._setup.exe", False),
    ],
)
def test_is_program_name(name, expected):
    assert is_program_name(name) is expected


@pytest.mark.parametrize("make", [_zip, _rar5])
def test_finds_program_inside_archive(tmp_path, make):
    bad = make(tmp_path / "a.bin", "parts/helmet.stl", "parts/Setup.exe")
    good = make(tmp_path / "b.bin", "parts/helmet.stl", "read me.txt")

    assert check_for_program(bad) == ("parts/Setup.exe", True, False)
    assert check_for_program(good) == (None, True, False)
    assert archive_members(good) == ["parts/helmet.stl", "read me.txt"]


@pytest.mark.parametrize("kind", ["LZMA", "COPY"])
def test_reads_7z_file_list(tmp_path, kind):
    path = tmp_path / "a.7z"
    path.write_bytes(base64.b64decode(SEVEN_ZIP[kind]))

    assert sorted(archive_members(path)) == ["model.stl", "setup.exe"]
    assert check_for_program(path) == ("setup.exe", True, False)


def test_program_with_a_harmless_name_is_recognized(tmp_path):
    exe = tmp_path / "helmet.stl"
    exe.write_bytes(b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0" + bytes(9))
    text = tmp_path / "notes.txt"
    text.write_bytes(b"MZ is how programs start" + bytes(100))

    assert check_for_program(exe) == ("helmet.stl", True, False)
    assert check_for_program(text) == (None, True, False)


@pytest.mark.parametrize(
    "content",
    [
        b"PK\x03\x04 cut short",
        b"Rar!\x1a\x07\x01\x00 broken",
        b"7z\xbc\xaf\x27\x1c" + b"\xff" * 40,
        b"7z\xbc\xaf\x27\x1c\x00\x04",
    ],
)
def test_unreadable_archive_is_unknown_not_clean(tmp_path, content):
    path = tmp_path / "a.zip"
    path.write_bytes(content)

    assert archive_members(path) is None
    assert check_for_program(path) == (None, False, False)


@pytest.mark.parametrize(
    "kind, checked",
    [("7z", True), ("7z, hidden list", False), ("zip", True), ("zip, AES", True)],
)
def test_password_protected_archive_is_recognized(tmp_path, kind, checked):
    path = tmp_path / "a.bin"
    path.write_bytes(base64.b64decode(ENCRYPTED[kind]))

    assert check_for_program(path) == (None, checked, True)


def test_password_protected_rar_is_recognized(tmp_path):
    path = _rar5(tmp_path / "a.rar", "helmet.stl", encrypted=True)
    assert check_for_program(path) == (None, True, True)

    path = _rar5(tmp_path / "b.rar", "setup.exe", encrypted=True)
    assert check_for_program(path) == ("setup.exe", True, True)

    # Hidden file list: an encryption header follows the signature.
    body = bytes([4, 0, 0, 0, 15]) + bytes(16)
    block = bytes([len(body)]) + body
    path.write_bytes(
        b"Rar!\x1a\x07\x01\x00" + struct.pack("<I", zlib.crc32(block)) + block
    )
    assert check_for_program(path) == (None, False, True)


def test_other_files_have_no_members(tmp_path):
    path = tmp_path / "a.stl"
    path.write_bytes(b"solid")
    assert archive_members(path) == []


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("TradingView_Premium_Desktop.zip", "premium desktop"),
        ("TradingView (Pro+) Desktop.zip", "pro+ desktop"),
        ("App.Cracked.rar", "cracked"),
        ("Nutcracker.zip", None),
        ("mikecrack.zip", None),
        ("Kratos Power Premium.zip", None),
        ("Plasti-Bowl Desktop Lane Toy stl.zip", None),
    ],
)
def test_name_matches_whole_words(filename, expected):
    phrases = ["cracked", "premium desktop", "pro+ desktop", ""]
    assert name_matches(filename, phrases) == expected


SEVEN_ZIP = {
    "LZMA": "N3q8ryccAAMQty99hQAAAAAAAAAhAAAAAAAAAIjvOL4ANBo9R2Z3gobf//1KMAAAAIEzB64Pzt0HYQkqrtViZNtPpJt61ji0ejSy+ht+bQxefLYmIA2GxBKQE/aTN8v8U0bZLL5+uJW19c6s/JXy53S9e+S2VHxvo0oxU+J4gsyd6VCNqRm9wCp0o3GjDFm3veljmBLYN3zdO7/p1Ash///6waAAFwYPAQl2AAcLAQABIwMBAQVdAACAAAyAogoBTVa3GQAA",
    "COPY": "N3q8ryccAAPQNuBjBQAAAAAAAACbAAAAAAAAAEz0mJVoaQp4CgEEBgACCQMCAAcLAgABAQABAQAMAwIACAoBenpv7R8I6kYAAAUCESkAbQBvAGQAZQBsAC4AcwB0AGwAAABzAGUAdAB1AHAALgBlAHgAZQAAABQSAQATlo/8VpndAampj/xWmd0BEhIBABOWj/xWmd0BqamP/FaZ3QETEgEAE5aP/FaZ3QGpqY/8VpndARUKAQAggLaBIID/gQAA",
}

# One small file packed with 7-Zip and a password.
ENCRYPTED = {
    "7z": "N3q8ryccAASYRRT6EAAAAAAAAABqAAAAAAAAAHMLa/ONzMaYWq1Ywk4lQicsl14YAQQGAAEJEAAHCwEAAiQG8QcBElMPj8d+VWiiSC5lVI77dws+dSEhAQABAAwGAgAICgEHoerdAAAFARkBABEVAG0AbwBkAGUAbAAuAHMAdABsAAAAFAoBAGdiCqNxmd0BFQYBACAAAAAAAA==",
    "7z, hidden list": "N3q8ryccAASY3PfYgAAAAAAAAAAuAAAAAAAAAEhlBOPunabXkMN/6Tew2ZJUtGbrlzghZn0eR0Y+2878lY37PwZ5f/1PRYq3rEaAhgwwUJ9ITBzKUPONSV1LrQEKcFM9ysxb1YDcP5RIM+Xy8a+LIeo5b3qvVpBqNjJ6sSWFFp4g78WLDijZsv7VFGrq4fKLxbbNbLU9rY1dHiPiixdGThcGEAEJcAAHCwEAASQG8QcBElMP/N8vtGWlHv/MZACgh4ojNAxqCgGIZ6kAAAA=",
    "zip": "UEsDBBQAAQAAAOx+n10HoerdDgAAAAIAAAAJAAAAbW9kZWwuc3RsL6rSgJMr27yv6QGaJIJQSwECPwAUAAEAAADsfp9dB6Hq3Q4AAAACAAAACQAkAAAAAAAAACAAAAAAAAAAbW9kZWwuc3RsCgAgAAAAAAABABgAZ2IKo3GZ3QEAAAAAAAAAAAAAAAAAAAAAUEsFBgAAAAABAAEAWwAAADUAAAAAAA==",
    "zip, AES": "UEsDBDMAAQBjAOx+n10AAAAAHgAAAAIAAAAJAAsAbW9kZWwuc3RsAZkHAAIAQUUDAADXYVxV8TqY8FFGg7K5UgBLgQFDL8m5oO0AL2UaJ6JQSwECPwAzAAEAYwDsfp9dAAAAAB4AAAACAAAACQAvAAAAAAAAACAAAAAAAAAAbW9kZWwuc3RsCgAgAAAAAAABABgAZ2IKo3GZ3QEAAAAAAAAAAAAAAAAAAAAAAZkHAAIAQUUDAABQSwUGAAAAAAEAAQBmAAAAUAAAAAAA",
}
