"""File-integrity hashing: Telegram chunk hashes + a local hash manifest.

Telegram's MTProto API exposes ``upload.getFileHashes``: SHA-256 hashes of a
file in 128 KiB chunks. With ``--verify-hashes`` every downloaded file is
checked against those server hashes immediately after transfer, and its
full-file SHA-256 is recorded in a per-chat manifest
(``attachments/.hashes.json``) so later verifications can run **offline** —
no API calls, just re-hashing local files and comparing.

Manifest entry shape (keyed by the attachment's relative path)::

    {"documents/123_report.pdf": {
        "sha256": "<hex full-file sha256>",
        "size": 123456,
        "telegram_verified": true   # chunk hashes matched at download time
    }}
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Collection, Dict, List, Optional, Set, Tuple

from .atomic import write_json_atomic

log = logging.getLogger(__name__)

#: Telegram serves file hashes in 128 KiB chunks.
TELEGRAM_CHUNK_SIZE = 128 * 1024

MANIFEST_FILENAME = ".hashes.json"


def sha256_file(path: Path) -> str:
    """Full-file SHA-256 as hex."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


async def verify_against_telegram(
    client, binary_obj: Any, path: Path
) -> Optional[bool]:
    """Check a local file against Telegram's server-side chunk hashes.

    Args:
        client: Connected Telethon client.
        binary_obj: The Telethon ``Document``/``Photo`` (or input location)
            the file was downloaded from.
        path: The local file.

    Returns:
        True when every served chunk hash matches, False on any mismatch,
        None when hashes are unavailable for this file (e.g. some photos, or
        an RPC error) — unavailability is not a failure.
    """
    try:
        from telethon import utils
        from telethon.tl.functions.upload import GetFileHashesRequest

        _, input_location = utils.get_input_location(binary_obj)
    except Exception as e:
        log.debug("No input location for hash check on %s: %s", path.name, e)
        return None

    size = path.stat().st_size
    offset = 0
    checked = 0
    try:
        with open(path, "rb") as local:
            while offset < size:
                try:
                    hashes = await client(
                        GetFileHashesRequest(input_location, offset=offset)
                    )
                except Exception as e:
                    log.debug(
                        "Telegram hash fetch unavailable for %s at offset %d: %s",
                        path.name,
                        offset,
                        e,
                    )
                    return None if checked == 0 else None
                if not hashes:
                    break

                def _check_batch(batch) -> Optional[int]:
                    """Hash one server batch; the failing offset or None."""
                    for fh_ in batch:
                        local.seek(fh_.offset)
                        data = local.read(fh_.limit)
                        if hashlib.sha256(data).digest() != fh_.hash:
                            return fh_.offset
                    return None

                # Read + hash off the event loop: this file often lives on a
                # network share, and a synchronous re-read would stall every
                # in-flight download in the process.
                import asyncio

                bad_offset = await asyncio.to_thread(_check_batch, hashes)
                if bad_offset is not None:
                    log.warning(
                        "Hash mismatch in %s at offset %d",
                        path.name,
                        bad_offset,
                    )
                    return False
                checked += len(hashes)
                new_offset = hashes[-1].offset + hashes[-1].limit
                if new_offset <= offset:
                    break  # server stopped advancing; avoid an infinite loop
                offset = new_offset
    except OSError as e:
        log.debug("Cannot read %s for hash check: %s", path, e)
        return None
    return True if checked > 0 else None


class HashManifest:
    """Per-attachments-dir store of file hashes (``attachments/.hashes.json``).

    Written at download time so any later integrity check can run without
    the Telegram API: re-hash the local file and compare with ``sha256``.
    """

    def __init__(self, attachments_dir: Path) -> None:
        self.path = Path(attachments_dir) / MANIFEST_FILENAME
        self._data: Dict[str, Dict[str, Any]] = {}
        self._dirty = False
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._data = data
        except (OSError, ValueError) as e:
            log.warning("Could not read hash manifest %s: %s", self.path, e)

    def get(self, rel_path: str) -> Optional[Dict[str, Any]]:
        entry = self._data.get(str(rel_path).replace("\\", "/"))
        return entry if isinstance(entry, dict) else None

    def record(
        self,
        rel_path: str,
        sha256: str,
        size: int,
        telegram_verified: Optional[bool],
    ) -> None:
        """Store/replace the entry for one file."""
        self._data[str(rel_path).replace("\\", "/")] = {
            "sha256": sha256,
            "size": int(size),
            "telegram_verified": (
                bool(telegram_verified) if telegram_verified is not None else None
            ),
        }
        self._dirty = True

    def save(self) -> None:
        """Persist the manifest (no-op when nothing changed)."""
        if not self._dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(self.path, self._data, indent=1, sort_keys=True)
            self._dirty = False
        except OSError as e:
            log.warning("Could not write hash manifest %s: %s", self.path, e)

    def __len__(self) -> int:
        return len(self._data)


UNAVAILABLE_FILENAME = ".unavailable.json"


class UnavailableManifest:
    """Record of attachments Telegram would not serve (``.unavailable.json``).

    A file lands here when its download fails terminally in a run — most
    importantly expired file references whose refetch yields nothing, which
    is Telegram's signature for deleted or self-destructing media that can
    never be fetched. ``--verify`` reports these separately instead of
    flagging the archive as incomplete forever, and a later successful
    download removes the entry.

    Non-permanent entries double as the retry queue: files that failed, or
    whose download had not finished when the process died. A resumed run only
    walks messages newer than the last saved one, so this is the only thing
    that brings such files back (see :meth:`retryable`).

    Entry shape (keyed by the attachment's relative path)::

        {"videos/5410_clip.mp4": {
            "message_id": 5410,
            "reason": "file reference expired …",
            "permanent": true,
            "attempts": 3,
            "last_attempt": 1764700000
        }}
    """

    #: After this many failures a file is retried once a day, not every run.
    _EAGER_ATTEMPTS = 5
    _BACKOFF_SECONDS = 24 * 3600
    #: After this many it is retried weekly and no longer counts as missing
    #: when deciding whether the chat is complete.
    _GIVE_UP_ATTEMPTS = 10
    _GIVE_UP_BACKOFF_SECONDS = 7 * 24 * 3600

    def __init__(self, attachments_dir: Path) -> None:
        self.path = Path(attachments_dir) / UNAVAILABLE_FILENAME
        self._data: Dict[str, Dict[str, Any]] = {}
        self._dirty = False
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._data = data
        except (OSError, ValueError) as e:
            log.warning("Could not read unavailable manifest %s: %s", self.path, e)

    @staticmethod
    def _key(rel_path: str) -> str:
        return str(rel_path).replace("\\", "/")

    def get(self, rel_path: str) -> Optional[Dict[str, Any]]:
        entry = self._data.get(self._key(rel_path))
        return entry if isinstance(entry, dict) else None

    def record(
        self,
        rel_path: str,
        message_id: Any,
        reason: str,
        permanent: bool,
        now: Optional[float] = None,
    ) -> None:
        """Record (or update) a failed file; repeat failures bump ``attempts``."""
        key = self._key(rel_path)
        entry = self._data.get(key) or {}
        entry.update(
            {
                "message_id": message_id,
                "reason": str(reason)[:300],
                "permanent": bool(permanent) or bool(entry.get("permanent")),
                "attempts": int(entry.get("attempts") or 0) + 1,
                "last_attempt": int(time.time() if now is None else now),
            }
        )
        self._data[key] = entry
        self._dirty = True

    def mark_pending(self, rel_path: str, message_id: Any) -> None:
        """Queue a file whose download is about to start."""
        key = self._key(rel_path)
        if key not in self._data:
            self._data[key] = {
                "message_id": message_id,
                "reason": "download not finished",
                "permanent": False,
                "attempts": 0,
            }
            self._dirty = True

    def retryable(
        self, post_ids: Collection[int], now: Optional[float] = None
    ) -> Tuple[Dict[str, int], int]:
        """Files to retry now, and how many are waiting out their backoff.

        The second number leaves out files that keep failing (:meth:`gave_up`):
        they must not hold the chat back.

        Only entries belonging to ``post_ids`` count: comment attachments share
        this manifest but their ids come from a different chat.
        """
        now = time.time() if now is None else now
        due: Dict[str, int] = {}
        deferred = 0
        for key, entry in self._data.items():
            try:
                mid = int(entry["message_id"])
            except (KeyError, TypeError, ValueError):
                continue
            if entry.get("permanent") or mid not in post_ids:
                continue
            waited = now - (entry.get("last_attempt") or 0)
            if self.gave_up(key):
                if waited >= self._GIVE_UP_BACKOFF_SECONDS:
                    due[key] = mid
            elif (
                int(entry.get("attempts") or 0) >= self._EAGER_ATTEMPTS
                and waited < self._BACKOFF_SECONDS
            ):
                deferred += 1
            else:
                due[key] = mid
        return due, deferred

    def gave_up(self, rel_path: str) -> bool:
        """Whether this file has failed so often that it is retried weekly."""
        entry = self.get(rel_path) or {}
        return int(entry.get("attempts") or 0) >= self._GIVE_UP_ATTEMPTS

    def clear(self, rel_path: str) -> None:
        """Drop the entry after a later successful download."""
        if self._data.pop(self._key(rel_path), None) is not None:
            self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(self.path, self._data, indent=1, sort_keys=True)
            self._dirty = False
        except OSError as e:
            log.warning("Could not write unavailable manifest %s: %s", self.path, e)

    def __len__(self) -> int:
        return len(self._data)


DEDUP_FILENAME = ".dedup.json"


class DedupIndex:
    """Map of Telegram document/photo id → already-downloaded file.

    The same file forwarded or re-posted carries the same underlying
    document id (that is how Telegram dedupes server-side), so a duplicate
    can be recognized *before* any bytes transfer. With ``--dedup``, a
    message whose document id is already here skips the download and its
    ``attachment_path`` points at the existing file.

    Entry shape (``attachments/.dedup.json``)::

        {"7239841509283": {"path": "videos/5410_clip.mp4", "size": 10485760}}
    """

    def __init__(self, attachments_dir: Path) -> None:
        self.path = Path(attachments_dir) / DEDUP_FILENAME
        self._data: Dict[str, Dict[str, Any]] = {}
        self._by_size: Optional[Dict[int, Set[str]]] = None
        self._dirty = False
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._data = data
        except (OSError, ValueError) as e:
            log.warning("Could not read dedup index %s: %s", self.path, e)

    def get(self, doc_id: Any) -> Optional[Dict[str, Any]]:
        entry = self._data.get(str(doc_id))
        return entry if isinstance(entry, dict) else None

    def paths_of_size(self, size: int) -> List[str]:
        """The recorded files of exactly this size."""
        if self._by_size is None:
            self._by_size = {}
            for entry in self._data.values():
                if isinstance(entry, dict) and entry.get("path") and entry.get("size"):
                    self._by_size.setdefault(entry["size"], set()).add(entry["path"])
        return sorted(self._by_size.get(size, ()))

    def record(self, doc_id: Any, rel_path: str, size: Optional[int]) -> None:
        """Remember where this document's content lives on disk."""
        if doc_id is None:
            return
        self._by_size = None
        self._data[str(doc_id)] = {
            "path": str(rel_path).replace("\\", "/"),
            "size": int(size) if size is not None else None,
        }
        self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(self.path, self._data, indent=1, sort_keys=True)
            self._dirty = False
        except OSError as e:
            log.warning("Could not write dedup index %s: %s", self.path, e)

    def __len__(self) -> int:
        return len(self._data)
