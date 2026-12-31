"""Recognize programs, also inside archives, without unpacking anything.

Used by ``--skip-programs``: chats that share models or pictures have no use
for programs, and malware is often spread as one inside an archive.
"""

from __future__ import annotations

import logging
import lzma
import re
import struct
import zipfile
from pathlib import Path
from typing import Iterable, List, NamedTuple, Optional, Tuple

log = logging.getLogger(__name__)

#: How a deleted file's entry in ``.unavailable.json`` starts.
BLOCKED_REASON = "contains a program:"
ENCRYPTED_REASON = "password-protected archive"

#: Files that run something when opened. ``.com`` is left out on purpose: names
#: like "Downloaded from example.com" are common inside archives. So is ``.lnk``:
#: many model archives include shortcuts to the author's web pages.
PROGRAM_EXTENSIONS = frozenset(
    "exe msi msix appx scr pif bat cmd ps1 vbs vbe js jse wsf wsh hta cpl dll "
    "sys reg jar apk xapk app dmg pkg deb rpm appimage".split()
)

_SEVEN_ZIP_MAGIC = b"7z\xbc\xaf\x27\x1c"
_SEVEN_ZIP_AES = b"\x06\xf1\x07\x01"
#: A file list larger than this is not worth the memory.
_MAX_LIST_BYTES = 64 * 1024 * 1024


class FileCheck(NamedTuple):
    program: Optional[str]  #: the file's own name or that of a file inside
    checked: bool  #: False when an archive's file list cannot be read
    encrypted: bool  #: a password is needed to open (part of) the archive


#: File names in an archive (None: unreadable) and whether it needs a password.
_Listing = Tuple[Optional[List[str]], bool]


def is_program_name(name: str) -> bool:
    """Whether a file name (or a path inside an archive) names a program."""
    base = re.split(r"[\\/]", name)[-1].rstrip(" .")
    # "._x" entries are macOS metadata, not the file itself.
    stem, dot, ext = base.rpartition(".")
    return bool(stem and dot) and base[:2] != "._" and ext.lower() in PROGRAM_EXTENSIONS


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[^\W_]+", text.lower())) + " "


def name_matches(filename: str, phrases: Iterable[str]) -> Optional[str]:
    """The first phrase found in ``filename`` as whole words, or None."""
    name = _words(filename)
    for phrase in phrases:
        words = _words(phrase)
        if words.strip() and words in name:
            return phrase
    return None


def archive_members(path: Path) -> Optional[List[str]]:
    """Names of the files in an archive; [] for other files.

    None means the list cannot be read: encrypted, damaged, or one part of a
    split archive. The type is taken from the content, not from the name.
    """
    return _list_archive(path)[0]


def _list_archive(path: Path) -> _Listing:
    try:
        with open(path, "rb") as fh:
            magic = fh.read(8)
        if magic[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
            with zipfile.ZipFile(path) as zf:
                files = [i for i in zf.infolist() if not i.is_dir()]
            return [i.filename for i in files], any(i.flag_bits & 1 for i in files)
        if magic[:6] == b"Rar!\x1a\x07":
            return _rar_members(path)
        if magic[:6] == _SEVEN_ZIP_MAGIC:
            return _seven_zip_members(path)
    except Exception as e:  # damaged archives fail in many ways
        log.debug("Cannot list %s: %s", path, e)
        return None, False
    return [], False


def check_for_program(path: Path) -> FileCheck:
    """Look for a program: the file itself or, in an archive, one inside."""
    path = Path(path)
    if is_program_name(path.name) or _is_windows_program(path):
        return FileCheck(path.name, True, False)
    members, encrypted = _list_archive(path)
    program = next(filter(is_program_name, members or ()), None)
    return FileCheck(program, members is not None, encrypted)


def _is_windows_program(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
            if head[:2] != b"MZ" or len(head) < 64:
                return False
            fh.seek(struct.unpack_from("<I", head, 60)[0])
            return fh.read(4) == b"PE\0\0"
    except OSError:
        return False


def _rar_members(path: Path) -> _Listing:
    import rarfile

    # part_only: other parts are separate messages, stored under other names.
    with rarfile.RarFile(path, part_only=True) as rf:
        members = [i.filename for i in rf.infolist() if not i.is_dir()]
        return members or None, rf.needs_password()


class _Reader:
    """Reads the 7z header structures (see 7zFormat.txt in the LZMA SDK)."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def take(self, count: int) -> bytes:
        chunk = self.data[self.pos : self.pos + count]
        if len(chunk) != count:
            raise ValueError("7z header is cut short")
        self.pos += count
        return chunk

    def byte(self) -> int:
        return self.take(1)[0]

    def number(self) -> int:
        first = self.byte()
        value = 0
        for i in range(8):
            mask = 0x80 >> i
            if not first & mask:
                return value | (first & (mask - 1)) << (8 * i)
            value |= self.byte() << (8 * i)
        return value

    def count(self) -> int:
        value = self.number()
        if value > len(self.data) * 8:
            raise ValueError("implausible 7z header")
        return value

    def bits(self, count: int) -> List[bool]:
        raw = self.take((count + 7) // 8)
        return [bool(raw[i // 8] & (0x80 >> i % 8)) for i in range(count)]

    def digests(self, count: int) -> List[bool]:
        defined = [True] * count if self.byte() else self.bits(count)
        self.take(4 * sum(defined))
        return defined

    def expect(self, kind: int) -> None:
        if self.byte() != kind:
            raise ValueError("unexpected 7z header")

    def folder(self) -> dict:
        coders, total_in, total_out = [], 0, 0
        for _ in range(self.count()):
            flags = self.byte()
            method = self.take(flags & 0x0F)
            n_in, n_out = (self.count(), self.count()) if flags & 0x10 else (1, 1)
            props = self.take(self.count()) if flags & 0x20 else b""
            coders.append((method, props))
            total_in += n_in
            total_out += n_out
        for _ in range(2 * (total_out - 1)):
            self.number()
        packed = total_in - (total_out - 1)
        if packed > 1:
            for _ in range(packed):
                self.number()
        return {"coders": coders, "outputs": total_out, "sizes": [], "crc": False}

    def streams(self) -> dict:
        """StreamsInfo: where the packed data is and how it was packed."""
        info: dict = {"position": 0, "packed": [], "folders": []}
        folders = info["folders"]
        while True:
            kind = self.byte()
            if kind == 0x00:
                return info
            if kind == 0x06:  # packed streams
                info["position"] = self.number()
                count = self.count()
                while (kind := self.byte()) != 0x00:
                    if kind == 0x09:
                        info["packed"] = [self.number() for _ in range(count)]
                    elif kind == 0x0A:
                        self.digests(count)
                    else:
                        raise ValueError("unexpected 7z header")
            elif kind == 0x07:  # folders (groups of files packed together)
                self.expect(0x0B)
                count = self.count()
                self.expect(0x00)
                folders += [self.folder() for _ in range(count)]
                self.expect(0x0C)
                for folder in folders:
                    folder["sizes"] = [self.number() for _ in range(folder["outputs"])]
                while (kind := self.byte()) != 0x00:
                    if kind != 0x0A:
                        raise ValueError("unexpected 7z header")
                    for folder, crc in zip(folders, self.digests(count)):
                        folder["crc"] = crc
            elif kind == 0x08:  # files per folder
                counts = [1] * len(folders)
                kind = self.byte()
                if kind == 0x0D:
                    counts = [self.count() for _ in folders]
                    kind = self.byte()
                if kind == 0x09:
                    for _ in range(sum(max(0, n - 1) for n in counts)):
                        self.number()
                    kind = self.byte()
                if kind == 0x0A:
                    self.digests(
                        sum(
                            n
                            for n, folder in zip(counts, folders)
                            if n != 1 or not folder["crc"]
                        )
                    )
                    kind = self.byte()
                if kind != 0x00:
                    raise ValueError("unexpected 7z header")
            else:
                raise ValueError("unexpected 7z header")


def _is_encrypted(info: dict) -> bool:
    return any(
        method == _SEVEN_ZIP_AES
        for folder in info["folders"]
        for method, _ in folder["coders"]
    )


def _unpack_header(data: bytes, folder: dict) -> bytes:
    if len(folder["coders"]) != 1:
        raise ValueError("7z file list is packed in several steps")
    method, props = folder["coders"][0]
    size = folder["sizes"][0]
    if size > _MAX_LIST_BYTES:
        raise ValueError("7z file list is too large")
    if method == b"\x00":
        return data
    if method == b"\x03\x01\x01":
        rest, lc = divmod(props[0], 9)
        pb, lp = divmod(rest, 5)
        spec = {"id": lzma.FILTER_LZMA1, "lc": lc, "lp": lp, "pb": pb}
        # The list is small: a dictionary of its own size is enough.
        spec["dict_size"] = max(4096, size)
    elif method == b"\x21":
        spec = {"id": lzma.FILTER_LZMA2, "dict_size": max(4096, size)}
    else:
        raise ValueError(f"7z file list packed with method {method.hex()}")
    unpacker = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[spec])
    return unpacker.decompress(data, max_length=size)


def _seven_zip_members(path: Path) -> _Listing:
    encrypted = False
    with open(path, "rb") as fh:
        start = fh.read(32)
        offset, size = struct.unpack_from("<QQ", start, 12)

        def read(position: int, count: int) -> bytes:
            if count > _MAX_LIST_BYTES:
                raise ValueError("7z file list is too large")
            fh.seek(32 + position)
            data = fh.read(count)
            if len(data) != count:
                raise ValueError("7z archive is incomplete")
            return data

        header = _Reader(read(offset, size))
        kind = header.byte()
        while kind == 0x17:  # the list itself is packed
            info = header.streams()
            if _is_encrypted(info):
                return None, True
            packed = read(info["position"], info["packed"][0])
            header = _Reader(_unpack_header(packed, info["folders"][0]))
            kind = header.byte()
    if kind != 0x01:
        raise ValueError("unexpected 7z header")
    kind = header.byte()
    if kind == 0x02:  # archive properties
        while header.byte() != 0x00:
            header.take(header.count())
        kind = header.byte()
    for section in (0x03, 0x04):
        if kind == section:
            encrypted = _is_encrypted(header.streams()) or encrypted
            kind = header.byte()
    if kind != 0x05:
        return [], encrypted
    header.count()  # number of files
    while (kind := header.byte()) != 0x00:
        data = header.take(header.count())
        if kind == 0x11 and data[:1] == b"\x00":
            names = data[1:].decode("utf-16-le", "replace").split("\0")[:-1]
            return names, encrypted
    return None, encrypted
