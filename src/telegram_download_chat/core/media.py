"""Media download functionality for Telegram messages."""

import asyncio
import json
import os
import re
import time
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from telethon.errors import (
    AuthBytesInvalidError,
    FileReferenceExpiredError,
    FloodWaitError,
)
from telethon.tl.types import (
    Document,
    DocumentAttributeFilename,
    DocumentAttributeSticker,
    GeoPoint,
    MessageMediaContact,
    MessageMediaDice,
    MessageMediaDocument,
    MessageMediaGame,
    MessageMediaGeo,
    MessageMediaGeoLive,
    MessageMediaPhoto,
    MessageMediaPoll,
    MessageMediaVenue,
    MessageMediaWebPage,
    Photo,
    WebPage,
)
from telethon.utils import get_peer_id

from .auth import is_network_error
from .duplicates import find_same_content, link_or_copy
from .fast_download import FastDownloadStalled, SenderPool, describe_telegram_error
from .fast_download import download_file as fast_download_file
from .hashes import (
    DEDUP_FILENAME,
    DedupIndex,
    HashManifest,
    UnavailableManifest,
    sha256_file,
    verify_against_telegram,
)
from .programs import (
    BLOCKED_REASON,
    ENCRYPTED_REASON,
    check_for_program,
    is_program_name,
    name_matches,
)
from .progress import emit_progress
from .rate_limiter import RateLimiter

# ---------------------------------------------------------------------------
# Category constants — these become the subdirectory names under attachments/
# ---------------------------------------------------------------------------
_CAT_IMAGES = "images"
_CAT_VIDEOS = "videos"
_CAT_AUDIO = "audio"
_CAT_STICKERS = "stickers"
_CAT_DOCUMENTS = "documents"
_CAT_ARCHIVES = "archives"
_CAT_CONTACTS = "contacts"
_CAT_LOCATIONS = "locations"
_CAT_POLLS = "polls"
_CAT_OTHER = "other"

#: All category subdirectory names (valid values for the skip-types filter).
MEDIA_CATEGORIES = (
    _CAT_IMAGES,
    _CAT_VIDEOS,
    _CAT_AUDIO,
    _CAT_STICKERS,
    _CAT_DOCUMENTS,
    _CAT_ARCHIVES,
    _CAT_CONTACTS,
    _CAT_LOCATIONS,
    _CAT_POLLS,
    _CAT_OTHER,
)

_ARCHIVE_MIMES = {
    "application/zip",
    "application/x-zip-compressed",
    "application/x-rar-compressed",
    "application/x-rar",
    "application/x-7z-compressed",
    "application/x-bzip2",
    "application/gzip",
    "application/x-tar",
}

_DOCUMENT_MIMES = {
    "application/pdf",
    "application/msword",
    "application/vnd.ms-excel",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/epub+zip",
    "application/x-mobipocket-ebook",
    "application/json",
    "application/xml",
}

_MIME_TO_EXT = {
    # Images
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/tiff": ".tiff",
    "image/bmp": ".bmp",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "image/avif": ".avif",
    "image/jxl": ".jxl",
    "image/x-icon": ".ico",
    # Video
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "video/x-msvideo": ".avi",
    "video/x-flv": ".flv",
    "video/x-ms-wmv": ".wmv",
    "video/3gpp": ".3gp",
    "video/3gpp2": ".3g2",
    "video/ogg": ".ogv",
    "video/mpeg": ".mpg",
    # Audio
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/x-aac": ".aac",
    "audio/x-wav": ".wav",
    "audio/wav": ".wav",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/opus": ".opus",
    "audio/webm": ".weba",
    "audio/amr": ".amr",
    # Documents / text
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "text/html": ".html",
    "text/css": ".css",
    "text/javascript": ".js",
    "application/javascript": ".js",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "text/markdown": ".md",
    "application/x-yaml": ".yaml",
    "text/yaml": ".yaml",
    "application/rtf": ".rtf",
    # Microsoft Office
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    # OpenDocument
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp",
    # E-books
    "application/epub+zip": ".epub",
    "application/x-mobipocket-ebook": ".mobi",
    # Archives
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/x-rar": ".rar",
    "application/x-7z-compressed": ".7z",
    "application/x-bzip2": ".bz2",
    "application/gzip": ".gz",
    "application/x-tar": ".tar",
    # Executables / packages
    "application/vnd.android.package-archive": ".apk",
    "application/x-apple-diskimage": ".dmg",
    "application/x-ms-dos-executable": ".exe",
    "application/x-sh": ".sh",
    # Telegram-specific
    "application/x-tgsticker": ".tgs",
    # Database
    "application/x-sqlite3": ".db",
}


_BYTES_PER_MB = 1024 * 1024


def accelerated_crypto_available() -> bool:
    """Module-level convenience for the GUI: fast AES present? (see mixin)."""
    return MediaMixin._accelerated_crypto_available()


@dataclass
class MediaStats:
    """Counters accumulated over a single ``--media`` download run.

    Surfaced after a run so the CLI and GUI can show a summary: how many files
    were downloaded vs. reused from a previous run (cached), how fast, and how
    many needed a retry (expired file-reference refetch or fast-download
    fallback) or failed outright.
    """

    downloaded_files: int = 0
    downloaded_bytes: int = 0
    cached_files: int = 0
    cached_bytes: int = 0
    failed_files: int = 0
    # Files skipped because they exceed the configured max media size.
    skipped_files: int = 0
    skipped_bytes: int = 0
    # Files that needed a retry, broken down by cause.
    expired_reference_retries: int = 0
    fast_download_fallbacks: int = 0
    # Times parallelism was reduced in response to Telegram throttling, and
    # the parallelism the run finished at (connections × concurrent files).
    throttle_reductions: int = 0
    final_connections: int = 0
    final_concurrency: int = 0
    # --verify-hashes: files whose content failed Telegram's chunk hashes
    # (deleted and counted as failed) / files verified OK.
    hash_failures: int = 0
    hash_verified: int = 0
    # --dedup: downloads skipped because identical content (same Telegram
    # document id) was already on disk; counted as successful.
    deduplicated_files: int = 0
    deduplicated_bytes: int = 0
    # Deleted or not fetched again because a program is inside (--skip-programs).
    blocked_files: int = 0
    # Permanently unavailable on Telegram (deleted / self-destructing).
    # Deliberately NOT part of failed_files: they can never succeed, so they
    # must not block the only-new-messages min-date advance forever.
    unavailable_files: int = 0
    # Failed again after many earlier attempts. Retried weekly; like
    # unavailable files they must not block the min-date advance forever.
    given_up_files: int = 0
    # Files never attempted because the run was stopped early (graceful stop
    # leaves the rest of the queue untouched). They are not failures, but a
    # run that skipped them must not claim completeness.
    unprocessed_files: int = 0
    # Wall-clock seconds spanning the actual downloads (first start to last
    # finish); excludes cached-file checks and text-only messages.
    elapsed_seconds: float = 0.0

    @property
    def run_complete(self) -> bool:
        """True when every expected file was attempted and none failed.

        The machine-readable form of ``repair_summary``'s "Result: COMPLETE"
        line, valid for any media run: no failed downloads, no hash
        mismatches, and nothing left unattempted by an early stop.
        Permanently-unavailable files, and those that keep failing, do not
        count against completeness.
        """
        return (self.failed_files + self.hash_failures + self.unprocessed_files) == 0

    @property
    def total_files(self) -> int:
        """All media files present after the run (downloaded + cached)."""
        return self.downloaded_files + self.cached_files

    @property
    def total_bytes(self) -> int:
        """Total bytes across downloaded and cached files."""
        return self.downloaded_bytes + self.cached_bytes

    @property
    def speed_mbps(self) -> float:
        """Average download speed in MB/s.

        Counts only actually-downloaded bytes over the actual-download elapsed
        window; cached files contribute to neither the numerator nor the basis.
        """
        if self.elapsed_seconds <= 0 or self.downloaded_bytes <= 0:
            return 0.0
        return (self.downloaded_bytes / _BYTES_PER_MB) / self.elapsed_seconds

    def to_event(self) -> Dict[str, Any]:
        """A JSON-serializable summary event for structured progress."""
        return {
            "type": "media_summary",
            "total_files": self.total_files,
            "downloaded_files": self.downloaded_files,
            "downloaded_bytes": self.downloaded_bytes,
            "cached_files": self.cached_files,
            "cached_bytes": self.cached_bytes,
            "total_bytes": self.total_bytes,
            "failed_files": self.failed_files,
            "skipped_files": self.skipped_files,
            "skipped_bytes": self.skipped_bytes,
            "throttle_reductions": self.throttle_reductions,
            "final_connections": self.final_connections,
            "final_concurrency": self.final_concurrency,
            "hash_failures": self.hash_failures,
            "hash_verified": self.hash_verified,
            "deduplicated_files": self.deduplicated_files,
            "deduplicated_bytes": self.deduplicated_bytes,
            "blocked_files": self.blocked_files,
            "unavailable_files": self.unavailable_files,
            "given_up_files": self.given_up_files,
            "unprocessed_files": self.unprocessed_files,
            "run_complete": self.run_complete,
            "expired_reference_retries": self.expired_reference_retries,
            "fast_download_fallbacks": self.fast_download_fallbacks,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "speed_mbps": round(self.speed_mbps, 3),
        }

    def summary_line(self) -> str:
        """A concise human-readable one-to-three line summary."""
        total_mb = self.total_bytes / _BYTES_PER_MB
        lines = [
            f"Media summary: {self.total_files} files, {total_mb:.1f} MB "
            f"({self.downloaded_files} downloaded, {self.cached_files} cached)"
        ]
        if self.downloaded_bytes > 0 and self.elapsed_seconds > 0:
            lines.append(f"Average speed: {self.speed_mbps:.2f} MB/s")
        if self.skipped_files:
            skipped_mb = self.skipped_bytes / _BYTES_PER_MB
            lines.append(
                f"Skipped {self.skipped_files} files over the size limit "
                f"({skipped_mb:.1f} MB)"
            )
        if self.throttle_reductions:
            lines.append(
                f"Telegram throttled this run: parallelism reduced "
                f"{self.throttle_reductions}× (finished at "
                f"{self.final_connections} connection(s) × "
                f"{self.final_concurrency} file(s))"
            )
        if self.hash_verified or self.hash_failures:
            lines.append(
                f"Hash verification: {self.hash_verified} file(s) OK, "
                f"{self.hash_failures} failed (deleted; re-run to fetch again)"
            )
        if self.deduplicated_files:
            dedup_mb = self.deduplicated_bytes / _BYTES_PER_MB
            lines.append(
                f"Deduplicated {self.deduplicated_files} file(s) "
                f"({dedup_mb:.1f} MB saved — identical content already on disk)"
            )
        if self.blocked_files:
            lines.append(
                f"Blocked {self.blocked_files} file(s): programs or "
                "password-protected archives"
            )
        if self.unavailable_files:
            lines.append(
                f"{self.unavailable_files} file(s) permanently unavailable on "
                "Telegram (deleted/self-destructing; excluded from failure "
                "counts)"
            )
        if self.given_up_files:
            lines.append(
                f"{self.given_up_files} file(s) keep failing; retried once a week"
            )
        if (
            self.expired_reference_retries
            or self.fast_download_fallbacks
            or self.failed_files
        ):
            lines.append(
                "Retries: "
                f"{self.expired_reference_retries} expired-reference, "
                f"{self.fast_download_fallbacks} fast-download fallback; "
                f"{self.failed_files} failed"
            )
        return "\n".join(lines)

    def repair_summary(self, skipped_by_type: int = 0) -> str:
        """A verify-style completeness report for a repair run.

        Repair re-walks the whole history in one pass, so the run's own stats
        already say what was missing and what was fixed: ``downloaded_files``
        are the files that were absent or invalid and got re-fetched,
        ``cached_files`` were already present and valid, and
        ``failed_files``/``hash_failures`` are the ones that still could not be
        obtained. This folds the separate "verify" step into the repair run.

        Args:
            skipped_by_type: Files excluded by ``--media-skip-types`` (e.g.
                images); reported for context, not counted as missing.
        """
        still_missing = self.failed_files + self.hash_failures
        complete = self.run_complete and not self.given_up_files
        lines = [
            f"Repair audit: {self.downloaded_files} missing or invalid file(s) "
            f"re-downloaded, {self.cached_files} already present and valid"
        ]
        if self.deduplicated_files:
            lines[0] += (
                f", {self.deduplicated_files} reused (identical content already "
                "on disk)"
            )
        if still_missing:
            lines.append(
                f"{still_missing} file(s) could NOT be obtained "
                f"({self.failed_files} download failures, {self.hash_failures} "
                "failed hash verification) — likely deleted or unavailable on "
                "Telegram"
            )
        if self.unavailable_files:
            lines.append(
                f"{self.unavailable_files} file(s) permanently unavailable on "
                "Telegram (deleted or self-destructing; recorded in "
                ".unavailable.json — not fixable, not counted as missing)"
            )
        if self.given_up_files:
            lines.append(
                f"{self.given_up_files} file(s) keep failing; retried once a week"
            )
        if skipped_by_type:
            lines.append(
                f"{skipped_by_type} file(s) intentionally skipped by type "
                "(not counted as missing)"
            )
        if self.unprocessed_files:
            lines.append(
                f"{self.unprocessed_files} file(s) never attempted (run "
                "stopped early)"
            )
        lines.append(
            "Result: COMPLETE — every expected media file is now present"
            if complete
            else "Result: INCOMPLETE — some files could not be fetched (re-run "
            "later; they may be temporarily unavailable)"
        )
        return "\n".join(lines)


_IS_WINDOWS = os.name == "nt"

#: Stalled transfers that ignored cancellation. Referenced so asyncio does not
#: garbage-collect (and loudly report) them while the run carries on.
_ABANDONED_TRANSFERS: set = set()


def _safe_filename(name: str) -> str:
    """Strip path components (traversal) and characters Windows rejects."""
    name = Path(name).name
    if _IS_WINDOWS:
        name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    return name


class MediaMixin:
    """Mixin class for downloading media from Telegram messages."""

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def get_filename(self, media: Any) -> Optional[str]:
        """Return a filename for the given media object, or None if not downloadable."""
        if isinstance(media, MessageMediaPhoto):
            photo = media.photo
            if isinstance(photo, Photo):
                return f"{photo.id}.jpg"

        elif isinstance(media, MessageMediaDocument):
            doc = media.document
            if isinstance(doc, Document):
                for attr in doc.attributes:
                    if isinstance(attr, DocumentAttributeFilename):
                        return _safe_filename(attr.file_name) or f"{doc.id}.bin"
                return f"{doc.id}{self._get_extension_from_mime(doc.mime_type)}"

        elif isinstance(media, MessageMediaWebPage):
            webpage = media.webpage
            if isinstance(webpage, WebPage):
                if webpage.document and isinstance(webpage.document, Document):
                    doc = webpage.document
                    for attr in doc.attributes:
                        if isinstance(attr, DocumentAttributeFilename):
                            return _safe_filename(attr.file_name) or f"{doc.id}.bin"
                    return f"{doc.id}{self._get_extension_from_mime(doc.mime_type)}"
                elif webpage.photo and isinstance(webpage.photo, Photo):
                    return f"{webpage.photo.id}.jpg"
            return None

        elif isinstance(media, MessageMediaContact):
            identifier = media.user_id or media.phone_number or "unknown"
            return f"contact_{identifier}.vcf"

        elif isinstance(media, MessageMediaGeo):
            geo = media.geo
            if isinstance(geo, GeoPoint):
                return f"location_{geo.lat:.6f}_{geo.long:.6f}.json"
            return None

        elif isinstance(media, MessageMediaGeoLive):
            geo = media.geo
            if isinstance(geo, GeoPoint):
                return f"live_location_{geo.lat:.6f}_{geo.long:.6f}.json"
            return None

        elif isinstance(media, MessageMediaVenue):
            vid = getattr(media, "venue_id", None) or "unknown"
            return f"venue_{vid}.json"

        elif isinstance(media, MessageMediaPoll):
            poll_id = getattr(media.poll, "id", "unknown")
            return f"poll_{poll_id}.json"

        elif isinstance(media, MessageMediaDice):
            char = media.emoticon[0] if media.emoticon else "unknown"
            return (
                f"dice_{ord(char):x}_{media.value}.json"
                if char != "unknown"
                else f"dice_unknown_{media.value}.json"
            )

        elif isinstance(media, MessageMediaGame):
            game_id = getattr(media.game, "id", "unknown")
            return f"game_{game_id}.json"

        return None

    def get_predicted_attachment_path(
        self,
        media: Any,
        message_id: str,
        attachments_dir: Path,
    ) -> Optional[str]:
        """Return the relative path (from attachments_dir) where media will be saved.

        Structure: <category>/<message_id>_<filename>
        """
        filename = self.get_filename(media)
        if not filename:
            return None
        category = self._get_media_category(media)
        return f"{category}/{message_id}_{filename}"

    # ------------------------------------------------------------------
    # Download methods
    # ------------------------------------------------------------------

    async def download_message_media(
        self,
        message: Any,
        attachments_dir: Path,
    ) -> Optional[Path]:
        """Download media from a single message into a category subdirectory.

        Directory structure: attachments_dir/<category>/<message_id>_<filename>

        Returns the path to the saved file, or None on failure/skip.
        """
        path, _status, _size = await self._download_message_media_detailed(
            message, attachments_dir
        )
        return path

    async def _download_message_media_detailed(
        self,
        message: Any,
        attachments_dir: Path,
    ) -> Tuple[Optional[Path], str, Optional[int]]:
        """Download one message's media and report how it was handled.

        Returns ``(path, status, size_bytes)`` where status is one of
        ``"downloaded"``, ``"cached"`` (already on disk from a previous run),
        ``"skipped"`` (over the configured size limit), ``"blocked"``
        (program or password-protected archive, see ``--skip-programs``),
        ``"failed"``, or
        ``"none"`` (nothing downloadable). ``size_bytes`` is the on-disk size
        when the file exists, otherwise Telegram's declared size (if known).
        """
        media = getattr(message, "media", None) or (
            message.get("media") if isinstance(message, dict) else None
        )
        if not media:
            return None, "none", None
        if not self._resolve_dedup():
            return await self._fetch_message_media(message, media, attachments_dir)
        # The same file posted twice may come up twice at once: the second
        # waits for the first, then finds the finished copy.
        locks = getattr(self, "_dedup_locks", None)
        if locks is None:
            locks = self._dedup_locks = {}
        binary_obj, _ = self._extract_binary_object(media)
        doc_id = getattr(binary_obj, "id", None)
        async with (
            locks.setdefault(doc_id, asyncio.Lock()) if doc_id else nullcontext()
        ):
            return await self._fetch_message_media(message, media, attachments_dir)

    async def _fetch_message_media(
        self, message: Any, media: Any, attachments_dir: Path
    ) -> Tuple[Optional[Path], str, Optional[int]]:
        """The work behind :meth:`_download_message_media_detailed`."""

        filename = self.get_filename(media)
        if not filename:
            return None, "none", None

        message_id = str(
            getattr(message, "id", None)
            or (message.get("id") if isinstance(message, dict) else None)
            or ""
        )
        if not message_id:
            return None, "none", None

        category = self._get_media_category(media)
        download_to = attachments_dir / category / f"{message_id}_{filename}"

        # Already downloaded from a previous run: reuse it — unless it is
        # empty (a failed download's leftover; never trust it in any mode) or
        # repair mode finds it invalid (size or recorded-hash mismatch), in
        # which case the bad copy is deleted and the file re-downloaded below.
        if download_to.exists():
            if not self._file_size_or_none(download_to):
                self.logger.warning(
                    "%s/%s is empty (0 bytes, a failed download's leftover) "
                    "— deleting and re-downloading",
                    download_to.parent.name,
                    download_to.name,
                )
                try:
                    download_to.unlink()
                except OSError:
                    pass
            elif (
                self._resolve_repair_mode()
                or getattr(self, "_revalidate_cached", False)
            ) and not self._cached_file_is_valid(media, download_to):
                self.logger.warning(
                    "%s/%s is incomplete or corrupt — re-downloading",
                    download_to.parent.name,
                    download_to.name,
                )
                try:
                    download_to.unlink()
                except OSError:
                    pass
            else:
                self.logger.debug(f"Skipping already-downloaded: {download_to}")
                self._record_cached(download_to)
                cached_size = self._file_size_or_none(download_to)
                if self._resolve_dedup():
                    cached_obj, _ = self._extract_binary_object(media)
                    cached_doc_id = getattr(cached_obj, "id", None)
                    if cached_doc_id is not None:
                        index = self._get_dedup_index(attachments_dir)
                        if index.get(cached_doc_id) is None:
                            index.record(
                                cached_doc_id,
                                f"{download_to.parent.name}/{download_to.name}",
                                cached_size,
                            )
                return download_to, "cached", cached_size

        # Enforce the max-media-size limit using Telegram's declared size, so
        # oversized files are skipped before any bytes are transferred.
        # Synthetic media (contacts, polls, locations, …) has no declared size
        # and is never skipped.
        max_bytes = self._resolve_media_max_size_bytes()
        min_bytes = self._resolve_media_min_size_bytes()
        if max_bytes is not None or min_bytes is not None:
            _, declared_size = self._extract_binary_object(media)
            if declared_size is not None:
                if max_bytes is not None and declared_size > max_bytes:
                    self.logger.info(
                        "Skipping media for message %s: %.1f MB exceeds the "
                        "%.1f MB size limit",
                        message_id,
                        declared_size / _BYTES_PER_MB,
                        max_bytes / _BYTES_PER_MB,
                    )
                    self._record_skipped(declared_size)
                    return None, "skipped", declared_size
                if min_bytes is not None and declared_size < min_bytes:
                    self.logger.info(
                        "Skipping media for message %s: %.2f MB is below the "
                        "%.2f MB minimum size",
                        message_id,
                        declared_size / _BYTES_PER_MB,
                        min_bytes / _BYTES_PER_MB,
                    )
                    self._record_skipped(declared_size)
                    return None, "skipped", declared_size

        if self._resolve_skip_programs():
            rel_path = f"{download_to.parent.name}/{download_to.name}"
            known = self._get_unavailable_manifest(attachments_dir).get(rel_path) or {}
            unwanted = [BLOCKED_REASON]
            if not self._resolve_keep_encrypted():
                unwanted.append(ENCRYPTED_REASON)
            if str(known.get("reason")).startswith(tuple(unwanted)):
                self._record_blocked()
                return None, "blocked", None

        # Reuse a copy that is already on disk (attachment_path points at it)
        # and count the message as successful.
        dedup_doc_id = None
        if self._resolve_dedup():
            dedup_obj, dedup_size = self._extract_binary_object(media)
            dedup_doc_id = getattr(dedup_obj, "id", None)
            if dedup_doc_id is not None:
                existing = await self._reuse_duplicate(
                    message, dedup_doc_id, dedup_size, attachments_dir, download_to
                )
                if existing is not None:
                    if existing == download_to and await self._block_program(
                        download_to, attachments_dir, message_id
                    ):
                        return None, "blocked", None
                    existing_size = self._file_size_or_none(existing)
                    stats = getattr(self, "_media_stats", None)
                    if stats is not None:
                        stats.deduplicated_files += 1
                        stats.deduplicated_bytes += existing_size or 0
                    return existing, "dedup", existing_size

        download_to.parent.mkdir(parents=True, exist_ok=True)

        # Time only actual transfers: the cached early-return above never reaches
        # here, so cached-file checks and text-only messages stay out of the
        # MB/s elapsed-time basis (see MediaStats.speed_mbps).
        dl_start = time.monotonic()
        try:
            # Synthetic types: write directly without a network call
            if self._serialize_synthetic_media(media, download_to):
                self._record_downloaded(download_to)
                self._note_download_window(dl_start, time.monotonic())
                self._stamp_file_date(download_to, message)
                if self._resolve_verify_hashes():
                    # No server hashes for synthetic files; record the local
                    # SHA-256 in the manifest for offline re-verification.
                    await self._post_download_hash_check(
                        media, download_to, attachments_dir
                    )
                return download_to, "downloaded", self._file_size_or_none(download_to)

            downloaded_path = await self._download_binary_media(
                message, media, download_to, message_id
            )
            if downloaded_path:
                self.logger.debug(
                    f"Downloaded media for message {message_id}: {downloaded_path}"
                )
                path = Path(downloaded_path)
                if self._resolve_verify_hashes():
                    # Verify against Telegram's chunk hashes right after the
                    # transfer; a mismatch deletes the corrupt file.
                    if not await self._post_download_hash_check(
                        media, path, attachments_dir
                    ):
                        self._record_failed()
                        return None, "failed", None
                if await self._block_program(path, attachments_dir, message_id):
                    return None, "blocked", None
                self._record_downloaded(path)
                self._note_download_window(dl_start, time.monotonic())
                self._stamp_file_date(path, message)
                # A file that failed in an earlier run is available after all.
                self._get_unavailable_manifest(attachments_dir).clear(
                    f"{download_to.parent.name}/{download_to.name}"
                )
                final_size = self._file_size_or_none(path)
                if dedup_doc_id is not None:
                    self._get_dedup_index(attachments_dir).record(
                        dedup_doc_id,
                        f"{path.parent.name}/{path.name}",
                        final_size,
                    )
                return path, "downloaded", final_size
            self.logger.warning(f"Failed to download media for message {message_id}")
            self._record_unavailable(
                attachments_dir,
                download_to,
                message_id,
                "download returned no file",
                permanent=False,
            )
            self._count_failure(attachments_dir, download_to)
            return None, "failed", None
        except asyncio.CancelledError:
            # Hard stop mid-transfer: remove the partially-written file so no
            # corrupt attachment is left behind — resume treats an existing
            # file as complete, so a partial would otherwise never be redone.
            try:
                if download_to.exists():
                    download_to.unlink()
                    self.logger.info(
                        "Deleted partial download %s (stopped mid-transfer)",
                        download_to.name,
                    )
            except OSError:
                pass
            raise
        except Exception as e:
            # Remove whatever the failed attempt wrote (often a 0-byte file
            # created before the transfer errored). Resume treats an existing
            # file as complete, so a leftover would wrongly count as
            # downloaded on every future run.
            try:
                if download_to.exists():
                    download_to.unlink()
                    self.logger.info(
                        "Deleted incomplete download %s (failed mid-transfer)",
                        download_to.name,
                    )
            except OSError:
                pass
            # An expired file reference whose refetch could not restore the
            # media is Telegram's signature for deleted or self-destructing
            # content — record it as permanently unavailable so --verify can
            # report it instead of flagging the archive incomplete forever.
            # It is counted separately from failures: it can never succeed,
            # so it must not block the only-new-messages min-date advance.
            permanent = isinstance(e, FileReferenceExpiredError)
            stats = getattr(self, "_media_stats", None)
            if permanent:
                if stats is not None:
                    stats.unavailable_files += 1
            self._record_unavailable(
                attachments_dir, download_to, message_id, str(e), permanent=permanent
            )
            if not permanent:
                self._count_failure(attachments_dir, download_to)
            if permanent:
                self.logger.warning(
                    "Media for message %s is no longer available on Telegram "
                    "(deleted or self-destructing); recorded in "
                    ".unavailable.json so verification can account for it",
                    message_id,
                )
                return None, "unavailable", None
            self.logger.warning(
                f"Failed to download media for message {message_id}: {e}"
            )
            return None, "failed", None

    async def _block_program(
        self, path: Path, attachments_dir: Path, message_id: Any
    ) -> bool:
        """Delete a file that just arrived if it is or contains a program, or
        is an archive that needs a password (unless ``--keep-encrypted``).

        Recorded as permanently unavailable, so it is neither fetched again
        nor counted as missing while ``--skip-programs`` is on.
        """
        if not self._resolve_skip_programs():
            return False
        found = await asyncio.to_thread(check_for_program, path)
        if found.program is not None:
            reason = f"{BLOCKED_REASON} {found.program}"
        elif found.encrypted and not self._resolve_keep_encrypted():
            reason = ENCRYPTED_REASON
        else:
            if not found.checked:
                self.logger.info(
                    "Could not check %s for programs (password-protected, damaged "
                    "or part of a split archive); keeping it",
                    path.name,
                )
            return False
        path.unlink()
        self.logger.warning("Deleted %s: %s", path.name, reason)
        self._record_unavailable(
            attachments_dir,
            path,
            message_id,
            reason,
            permanent=True,
        )
        self._record_blocked()
        return True

    def _record_blocked(self) -> None:
        stats = getattr(self, "_media_stats", None)
        if stats is not None:
            stats.blocked_files += 1

    def _count_failure(self, attachments_dir: Path, download_to: Path) -> None:
        """Count a recorded failure, apart from files that always fail."""
        manifest = self._get_unavailable_manifest(attachments_dir)
        stats = getattr(self, "_media_stats", None)
        if stats is not None and manifest.gave_up(
            f"{download_to.parent.name}/{download_to.name}"
        ):
            stats.given_up_files += 1
        else:
            self._record_failed()

    def _record_unavailable(
        self,
        attachments_dir: Path,
        download_to: Path,
        message_id: Any,
        reason: str,
        permanent: bool,
    ) -> None:
        """Best-effort record of a terminally-failed file for later audits."""
        try:
            rel_path = f"{download_to.parent.name}/{download_to.name}"
            self._get_unavailable_manifest(attachments_dir).record(
                rel_path, message_id, reason, permanent
            )
        except Exception as e:  # bookkeeping must never break a download
            self.logger.debug("Could not record unavailable file: %s", e)

    def media_filter(self) -> Callable[[Any], Optional[str]]:
        """A function telling why a message's media is excluded (None = wanted).

        Reasons: ``"none"`` (nothing downloadable), ``"ids"`` (not selected),
        ``"type"``, ``"extension"``, ``"program"`` or ``"name"`` (excluded by
        the user's settings).
        """
        only_ids = self._resolve_media_only_ids()
        skip_types = self._resolve_media_skip_types()
        skip_exts = self._resolve_media_skip_extensions()
        skip_programs = self._resolve_skip_programs()
        skip_names = self._resolve_media_skip_names()

        def exclusion(msg: Any) -> Optional[str]:
            is_dict = isinstance(msg, dict)
            if only_ids is not None:
                mid = getattr(msg, "id", None) or (msg.get("id") if is_dict else None)
                if str(mid or "") not in only_ids:
                    return "ids"
            media = getattr(msg, "media", None) or (
                msg.get("media") if is_dict else None
            )
            filename = self.get_filename(media) if media else None
            if filename is None:
                return "none"
            if skip_types and self._get_media_category(media) in skip_types:
                return "type"
            if skip_exts and self._filename_extension(filename) in skip_exts:
                return "extension"
            if skip_programs and is_program_name(filename):
                return "program"
            if name_matches(filename, skip_names):
                return "name"
            return None

        return exclusion

    def register_pending_media(
        self, messages: List[Any], attachments_dir: Path
    ) -> None:
        """Queue every file about to be downloaded, on disk.

        Must run before ``messages.json`` is written: that moves the resume
        point past these messages, so if the process dies before their files
        arrive, only this queue brings them back.
        """
        manifest = self._get_unavailable_manifest(attachments_dir)
        exclusion = self.media_filter()
        for msg in messages:
            # Dicts are reloaded records; they carry no downloadable media.
            if isinstance(msg, dict) or exclusion(msg):
                continue
            rel = self.get_predicted_attachment_path(
                msg.media, str(msg.id), attachments_dir
            )
            if rel:
                manifest.mark_pending(rel, msg.id)
        manifest.save()

    def _stamp_file_date(self, path: Path, message: Any) -> None:
        """Set the file's modified/accessed time to the message's post time.

        Downloaded attachments then sort naturally by when they were posted
        rather than when the download ran. Best-effort: any failure (odd
        dates, filesystem restrictions) is ignored.
        """
        raw = getattr(message, "date", None) or (
            message.get("date") if isinstance(message, dict) else None
        )
        if raw is None:
            return
        if isinstance(raw, str):
            try:
                raw = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                return
        try:
            timestamp = raw.timestamp()
            os.utime(path, (timestamp, timestamp))
        except (OSError, OverflowError, ValueError, AttributeError):
            pass

    @staticmethod
    def _file_size_or_none(path: Path) -> Optional[int]:
        """On-disk size in bytes, or None when unreadable."""
        try:
            return Path(path).stat().st_size
        except OSError:
            return None

    #: Hard upper bound on the download worker pool (and the setting's max).
    _MAX_CONCURRENCY = 10
    #: How often the live limit re-reads the config file during a run.
    _CONCURRENCY_REFRESH_SECONDS = 3.0

    def _resolve_media_concurrency(self) -> int:
        """How many files to download concurrently (``settings.media_concurrency``).

        Clamped to 1–10; default 5. Combined with the per-file connection
        count this is the total fan-out Telegram sees, so large values invite
        server-side throttling.
        """
        config = getattr(self, "config", None) or {}
        settings = config.get("settings", {}) or {}
        raw = settings.get("media_concurrency", 5)
        try:
            value = 5 if raw in (None, "") else int(raw)
        except (TypeError, ValueError):
            value = 5
        return max(1, min(self._MAX_CONCURRENCY, value))

    def _read_concurrency_setting(self) -> int:
        """Re-read ``settings.media_concurrency`` from the config file.

        Reading from disk (not the in-memory config) is what makes a
        mid-run change in the GUI's settings apply to the *running*
        download: lowered → queued files wait for a free slot; raised →
        idle workers start immediately.
        """
        if not hasattr(self, "config_path"):
            # Bare mixin (tests): no config file association.
            return self._resolve_media_concurrency()
        path = self.config_path
        if not path:
            try:
                from ..paths import get_default_config_path

                path = get_default_config_path()
            except Exception:
                path = None
        if path:
            try:
                import yaml

                data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
                raw = (data.get("settings") or {}).get("media_concurrency")
                if raw not in (None, ""):
                    return max(1, min(self._MAX_CONCURRENCY, int(raw)))
            except Exception:
                pass
        return self._resolve_media_concurrency()

    def _live_concurrency_limit(self) -> int:
        """The concurrency limit right now: config (refreshed) ∧ throttle ceiling."""
        now = time.monotonic()
        cache = getattr(self, "_concurrency_cache", None)
        if cache is None or now >= cache[0]:
            cache = (
                now + self._CONCURRENCY_REFRESH_SECONDS,
                self._read_concurrency_setting(),
            )
            self._concurrency_cache = cache
        limit = cache[1]
        ceiling = getattr(self, "_throttle_ceiling", None)
        if ceiling is not None:
            limit = min(limit, ceiling)
        return max(1, min(self._MAX_CONCURRENCY, limit))

    def _resolve_rate_limiter(self) -> Optional[RateLimiter]:
        """A shared RateLimiter from ``settings.media_speed_limit_mbps``, or None.

        The limit bounds the total download bandwidth of the run (all
        concurrent files together). 0/unset = unlimited.
        """
        config = getattr(self, "config", None) or {}
        settings = config.get("settings", {}) or {}
        try:
            mbps = float(settings.get("media_speed_limit_mbps", 0) or 0)
        except (TypeError, ValueError):
            mbps = 0.0
        if mbps <= 0:
            return None
        return RateLimiter(mbps * _BYTES_PER_MB)

    def _resolve_media_skip_types(self) -> set:
        """Media categories to exclude from download, as a set of names.

        The CLI flag (``--media-skip-types images,videos``, stored as
        ``_media_skip_types``) takes precedence; otherwise the config setting
        ``settings.media_skip_types`` (comma string or list) applies. Unknown
        names are ignored with a warning.
        """
        raw = getattr(self, "_media_skip_types", None)
        if raw is None:
            config = getattr(self, "config", None) or {}
            settings = config.get("settings", {}) or {}
            raw = settings.get("media_skip_types")
        if not raw:
            return set()
        if isinstance(raw, str):
            names = [part.strip().lower() for part in raw.split(",")]
        else:
            names = [str(part).strip().lower() for part in raw]
        names = [n for n in names if n]
        unknown = [n for n in names if n not in MEDIA_CATEGORIES]
        if unknown:
            self.logger.warning(
                "Ignoring unknown media types in skip list: %s (valid: %s)",
                ", ".join(unknown),
                ", ".join(MEDIA_CATEGORIES),
            )
        return {n for n in names if n in MEDIA_CATEGORIES}

    def _resolve_media_skip_extensions(self) -> set:
        """Filename extensions to skip, normalized (lowercase, no leading dot).

        The CLI flag (``--media-skip-extensions``, stored as
        ``_media_skip_extensions``) takes precedence; otherwise the config
        setting ``settings.media_skip_extensions`` applies.
        """
        raw = getattr(self, "_media_skip_extensions", None)
        if raw is None:
            config = getattr(self, "config", None) or {}
            settings = config.get("settings", {}) or {}
            raw = settings.get("media_skip_extensions")
        if not raw:
            return set()
        if isinstance(raw, str):
            parts = raw.split(",")
        else:
            parts = list(raw)
        return {p.strip().lstrip(".").lower() for p in parts if str(p).strip()}

    def _resolve_skip_programs(self) -> bool:
        """Whether to refuse programs (CLI attr > config, default off)."""
        value = getattr(self, "_skip_programs", None)
        if value is None:
            config = getattr(self, "config", None) or {}
            value = (config.get("settings", {}) or {}).get("skip_programs", False)
        return bool(value)

    def _resolve_keep_encrypted(self) -> bool:
        """Whether password-protected archives stay (CLI attr > config)."""
        value = getattr(self, "_keep_encrypted", None)
        if value is None:
            config = getattr(self, "config", None) or {}
            value = (config.get("settings", {}) or {}).get("keep_encrypted", False)
        return bool(value)

    def _resolve_media_skip_names(self) -> List[str]:
        """Phrases that exclude a file by its name (CLI attr > config)."""
        raw = getattr(self, "_media_skip_names", None)
        if raw is None:
            config = getattr(self, "config", None) or {}
            raw = (config.get("settings", {}) or {}).get("media_skip_names")
        parts = raw.split(",") if isinstance(raw, str) else (raw or [])
        return [str(p).strip() for p in parts if str(p).strip()]

    @staticmethod
    def _filename_extension(filename: str) -> str:
        """Lowercase extension of ``filename`` without the dot ('' if none)."""
        _, _, ext = (filename or "").rpartition(".")
        return ext.lower() if ext and "." in (filename or "") else ""

    def _resolve_verify_hashes(self) -> bool:
        """Whether to hash-verify files (CLI attr > config, default off)."""
        value = getattr(self, "_verify_hashes", None)
        if value is None:
            config = getattr(self, "config", None) or {}
            value = (config.get("settings", {}) or {}).get("verify_hashes", False)
        return bool(value)

    def _get_hash_manifest(self, attachments_dir: Path) -> HashManifest:
        """The (cached) hash manifest for an attachments directory."""
        manifests = getattr(self, "_hash_manifests", None)
        if manifests is None:
            manifests = self._hash_manifests = {}
        key = str(attachments_dir)
        if key not in manifests:
            manifests[key] = HashManifest(attachments_dir)
        return manifests[key]

    def _get_unavailable_manifest(self, attachments_dir: Path) -> UnavailableManifest:
        """The (cached) unavailable-files manifest for an attachments dir."""
        manifests = getattr(self, "_unavailable_manifests", None)
        if manifests is None:
            manifests = self._unavailable_manifests = {}
        key = str(attachments_dir)
        if key not in manifests:
            manifests[key] = UnavailableManifest(attachments_dir)
        return manifests[key]

    async def _post_download_hash_check(
        self, media: Any, path: Path, attachments_dir: Path
    ) -> bool:
        """Verify and record a freshly-downloaded file's hashes.

        Checks the file against Telegram's server-side chunk hashes (when
        available for the media type) and records the full-file SHA-256 in
        the attachments-dir manifest so later verifications can run offline.

        Returns:
            False when the content failed Telegram's hashes — the corrupt
            file is deleted so the next run re-downloads it. True otherwise
            (including when server hashes are unavailable).
        """
        binary_obj, _ = self._extract_binary_object(media)
        verified: Optional[bool] = None
        if binary_obj is not None:
            verified = await verify_against_telegram(self.client, binary_obj, path)

        stats = getattr(self, "_media_stats", None)
        if verified is False:
            if stats is not None:
                stats.hash_failures += 1
            try:
                path.unlink()
            except OSError:
                pass
            self.logger.warning(
                "Hash verification FAILED for %s — the corrupt file was "
                "deleted and will be re-downloaded on the next run",
                path.name,
            )
            return False

        try:
            # Hash in a worker thread: re-reading a multi-MB file (often from
            # a network share) synchronously would freeze the event loop and
            # with it every other in-flight download.
            digest = await asyncio.to_thread(sha256_file, path)
            size = path.stat().st_size
        except OSError:
            return True
        rel_path = f"{path.parent.name}/{path.name}"
        self._get_hash_manifest(attachments_dir).record(
            rel_path, digest, size, verified
        )
        if verified and stats is not None:
            stats.hash_verified += 1
        return True

    def _resolve_size_limit_bytes(self, attr: str, setting: str) -> Optional[int]:
        """A size limit in bytes from a downloader attr or config setting."""
        value = getattr(self, attr, None)
        if value is None:
            config = getattr(self, "config", None) or {}
            settings = config.get("settings", {}) or {}
            value = settings.get(setting)
        try:
            mb = float(value) if value is not None else 0.0
        except (TypeError, ValueError):
            return None
        if mb <= 0:
            return None
        return int(mb * _BYTES_PER_MB)

    def _resolve_media_max_size_bytes(self) -> Optional[int]:
        """Max media file size in bytes, or None when unlimited.

        The CLI flag (``--media-max-size-mb``, stored on the downloader as
        ``_media_max_size_mb``) takes precedence; otherwise the config setting
        ``settings.media_max_size_mb`` applies. ``0``/unset means unlimited.
        """
        return self._resolve_size_limit_bytes("_media_max_size_mb", "media_max_size_mb")

    def _resolve_media_min_size_bytes(self) -> Optional[int]:
        """Min media file size in bytes, or None when no minimum.

        Files smaller than this (per Telegram's declared size) are skipped —
        useful for excluding thumbnails and other tiny files.
        """
        return self._resolve_size_limit_bytes("_media_min_size_mb", "media_min_size_mb")

    def _resolve_repair_mode(self) -> bool:
        """Whether --repair is active: re-validate cached files, refetch bad ones."""
        return bool(getattr(self, "_repair_mode", False))

    def _resolve_dedup(self) -> bool:
        """Whether --dedup is active (CLI attr > config setting, default off)."""
        value = getattr(self, "_dedup", None)
        if value is None:
            config = getattr(self, "config", None) or {}
            value = (config.get("settings", {}) or {}).get("dedup_files", False)
        return bool(value)

    def _get_dedup_index(self, attachments_dir: Path) -> DedupIndex:
        """The (cached) dedup index for an attachments directory."""
        indexes = getattr(self, "_dedup_indexes", None)
        if indexes is None:
            indexes = self._dedup_indexes = {}
        key = str(attachments_dir)
        if key not in indexes:
            indexes[key] = DedupIndex(attachments_dir)
        return indexes[key]

    async def _other_chats_attachments(self, attachments_dir: Path) -> List[Path]:
        """Attachment folders of the chats saved next to this one."""
        cache = getattr(self, "_other_attachments", None)
        if cache is None:
            cache = self._other_attachments = {}
        if attachments_dir not in cache:

            def load() -> List[Path]:
                pattern = f"*/{attachments_dir.name}/{DEDUP_FILENAME}"
                root = attachments_dir.parent.parent
                found = [p.parent for p in sorted(root.glob(pattern))]
                found = [p for p in found if p != attachments_dir]
                for folder in found:
                    self._get_dedup_index(folder)
                return found

            cache[attachments_dir] = await asyncio.to_thread(load)
        return cache[attachments_dir]

    async def _reuse_duplicate(
        self,
        message: Any,
        doc_id: Any,
        size: Optional[int],
        attachments_dir: Path,
        download_to: Path,
    ) -> Optional[Path]:
        """An existing copy of this file for this chat, or None.

        Looks for the same Telegram file, then for a re-upload with the same
        content; in this chat first, then in the chats saved next to it. A
        copy found in another chat is linked into this one, so each chat
        folder stays complete by itself.
        """
        index = self._get_dedup_index(attachments_dir)

        def recorded(folder: Path) -> Optional[Path]:
            entry = self._get_dedup_index(folder).get(doc_id)
            if not entry or not entry.get("path"):
                return None
            path = folder / entry["path"]
            actual = self._file_size_or_none(path)
            if actual is None or entry.get("size") not in (None, actual):
                return None
            # A copy cut short in another chat was recorded with its own size.
            if folder != attachments_dir and actual != size:
                return None
            return path

        existing = recorded(attachments_dir)
        how = "same file already downloaded"
        if existing is None:
            folders = [
                attachments_dir,
                *await self._other_chats_attachments(attachments_dir),
            ]
            for folder in folders[1:]:
                existing = recorded(folder)
                if existing is not None:
                    break
            else:
                candidates = [
                    folder / rel
                    for folder in folders
                    for rel in self._get_dedup_index(folder).paths_of_size(size or 0)
                    if self._file_size_or_none(folder / rel) == size
                ]
                same = await find_same_content(
                    self.client, message, size or 0, candidates
                )
                if not same:
                    return None
                existing = same[0]
                how = "re-upload with the same content"

        if attachments_dir not in existing.parents:
            source = existing
            try:
                await asyncio.to_thread(link_or_copy, source, download_to)
            except OSError as e:
                self.logger.warning(
                    "Could not reuse %s for message %s (%s); downloading it",
                    source,
                    getattr(message, "id", "?"),
                    e,
                )
                return None
            existing = download_to
            how += f" in {source.parents[2].name}"
        rel_path = f"{existing.parent.name}/{existing.name}"
        index.record(doc_id, rel_path, self._file_size_or_none(existing))
        self.logger.info(
            "Duplicate content for message %s — reusing %s (%s)",
            getattr(message, "id", None)
            or (message.get("id") if isinstance(message, dict) else None),
            rel_path,
            how,
        )
        return existing

    def _resolve_media_only_ids(self) -> Optional[set]:
        """Restrict media downloads to these message ids (``--media-ids``).

        Accepts a comma-separated id list or ``@path`` pointing at a file
        with one id per line (used by the GUI's selective download queue,
        which can carry thousands of ids). None = no restriction.
        """
        raw = getattr(self, "_media_ids", None)
        if not raw:
            return None
        raw = str(raw).strip()
        if raw.startswith("@"):
            try:
                content = Path(raw[1:]).read_text(encoding="utf-8")
            except OSError as e:
                self.logger.warning("Cannot read --media-ids file %s: %s", raw[1:], e)
                return set()
            tokens = content.replace(",", "\n").splitlines()
        else:
            tokens = raw.split(",")
        return {t.strip() for t in tokens if t.strip()}

    def _cached_file_is_valid(self, media: Any, path: Path) -> bool:
        """Repair-mode validation of an already-downloaded file.

        Checks the on-disk size against Telegram's declared size and, when a
        hash manifest entry exists, the full-file SHA-256 against it.
        """
        try:
            disk_size = path.stat().st_size
        except OSError:
            return False
        if disk_size == 0:
            return False
        _, declared = self._extract_binary_object(media)
        if declared is not None and disk_size != declared:
            return False
        try:
            manifest = self._get_hash_manifest(path.parents[1])
            entry = manifest.get(f"{path.parent.name}/{path.name}")
            if entry and entry.get("sha256"):
                if sha256_file(path) != entry["sha256"]:
                    return False
        except Exception:  # manifest problems must not break repair
            pass
        return True

    # ------------------------------------------------------------------
    # Stat recording helpers (no-ops when no run is active)
    # ------------------------------------------------------------------

    def _record_cached(self, path: Path) -> None:
        stats = getattr(self, "_media_stats", None)
        if stats is None:
            return
        stats.cached_files += 1
        try:
            stats.cached_bytes += Path(path).stat().st_size
        except OSError:
            pass

    def _record_downloaded(self, path: Any) -> None:
        stats = getattr(self, "_media_stats", None)
        if stats is None:
            return
        stats.downloaded_files += 1
        try:
            stats.downloaded_bytes += Path(path).stat().st_size
        except OSError:
            pass

    def _record_failed(self) -> None:
        stats = getattr(self, "_media_stats", None)
        if stats is not None:
            stats.failed_files += 1

    def _record_skipped(self, size: Optional[int]) -> None:
        stats = getattr(self, "_media_stats", None)
        if stats is None:
            return
        stats.skipped_files += 1
        if isinstance(size, int):
            stats.skipped_bytes += size

    def _note_download_window(self, start: float, end: float) -> None:
        """Widen the actual-download wall-clock window to span [start, end].

        Tracked as (min start, max end) across all real downloads so the MB/s
        basis is the time during which downloading happened, not the whole
        media phase (which also covers cached-file checks and text-only
        messages). Concurrent cached checks overlap this window, so they don't
        inflate it. Runs on the asyncio event loop thread, so no lock needed.
        """
        window = getattr(self, "_download_window", None)
        if window is None:
            self._download_window = [start, end]
        else:
            window[0] = min(window[0], start)
            window[1] = max(window[1], end)

    #: Consecutive network failures *while connected* before a file is
    #: declared failed (guards against non-network OSErrors looping forever).
    _NETWORK_RETRY_LIMIT_WHILE_CONNECTED = 3

    async def _download_binary_media(
        self,
        message: Any,
        media: Any,
        download_to: Path,
        message_id: str,
    ) -> Optional[Path]:
        """Download one file, riding out network outages with backoff.

        A dropped connection pauses the transfer (waiting for the network to
        recover, indefinitely with backoff) instead of failing the file. Only
        repeated network-flavored errors while the client *is* connected — a
        real problem, not an outage — give up and mark the file failed.
        """
        self._active_transfers = getattr(self, "_active_transfers", 0) + 1
        self._emit_connections_event()
        try:
            return await self._download_binary_media_with_retry(
                message, media, download_to, message_id
            )
        finally:
            self._active_transfers -= 1
            self._emit_connections_event()

    #: A transfer that receives nothing for this long is given up (seconds).
    _STALL_TIMEOUT = 600.0
    _STALL_CHECK_INTERVAL = 15.0
    #: How long a given-up transfer may take to wind down before being left.
    _STALL_CLEANUP_TIMEOUT = 30.0

    _AUTH_RETRIES = 3
    _AUTH_RETRY_DELAY = 3.0

    async def _with_stall_limit(self, transfer: Any, download_to: Path) -> Any:
        """Await ``transfer``, raising TimeoutError once it stops progressing.

        Silence is counted in check intervals rather than by the clock, so a
        computer waking from sleep does not look like a stalled download.
        """
        key = str(download_to)
        ticks = self.__dict__.setdefault("_transfer_ticks", {})
        ticks[key] = last = 0
        idle = 0.0
        task = asyncio.ensure_future(transfer)
        try:
            while idle < self._STALL_TIMEOUT:
                await asyncio.wait({task}, timeout=self._STALL_CHECK_INTERVAL)
                if task.done():
                    return task.result()
                if ticks[key] != last:
                    last, idle = ticks[key], 0.0
                else:
                    idle += self._STALL_CHECK_INTERVAL
            raise TimeoutError(f"no data received for {self._STALL_TIMEOUT:.0f}s")
        finally:
            ticks.pop(key, None)
            if not task.done():
                task.cancel()
                _ABANDONED_TRANSFERS.add(task)
                task.add_done_callback(_ABANDONED_TRANSFERS.discard)
                # Mark any late error as seen.
                task.add_done_callback(lambda t: t.cancelled() or t.exception())
                await asyncio.wait({task}, timeout=self._STALL_CLEANUP_TIMEOUT)

    async def _download_binary_media_with_retry(
        self,
        message: Any,
        media: Any,
        download_to: Path,
        message_id: str,
    ) -> Optional[Path]:
        """The network-outage retry loop around a single file's download."""
        failures_while_connected = 0
        flood_waits = 0
        auth_failures = 0
        while True:
            try:
                result = await self._with_stall_limit(
                    self._download_binary_media_once(
                        message, media, download_to, message_id
                    ),
                    download_to,
                )
                # A completed transfer means Telegram is serving us again —
                # reset the global-pause escalation ladder.
                self._cooldown_step = 0
                return result
            except FloodWaitError as e:
                # Telegram named an explicit wait. Honor it (capped) instead
                # of failing the file, and pause the other workers too so
                # they don't pile onto a throttled account.
                flood_waits += 1
                if flood_waits > 5:
                    raise  # something is very wrong; surface it
                wait = min(int(e.seconds) + 1, 3600)
                self._set_global_cooldown(
                    wait, f"Telegram sent FLOOD_WAIT {e.seconds}s"
                )
                self.logger.warning(
                    "FloodWait on message %s's file: waiting %ds before "
                    "retrying (attempt %d/5)",
                    message_id,
                    wait,
                    flood_waits,
                )
                if not await self._sleep_with_stop(wait):
                    raise  # user stop while waiting
            except AuthBytesInvalidError:
                # Two connections authorizing with the same datacenter at once
                # invalidate each other; trying again settles it.
                auth_failures += 1
                if auth_failures > self._AUTH_RETRIES:
                    raise
                self.logger.warning(
                    "Telegram rejected the authorization for message %s's file; "
                    "retrying (%d/%d)",
                    message_id,
                    auth_failures,
                    self._AUTH_RETRIES,
                )
                if not await self._sleep_with_stop(
                    self._AUTH_RETRY_DELAY * auth_failures
                ):
                    raise  # user stop while waiting
            except Exception as e:
                if not is_network_error(e):
                    raise
                # A "network" OSError may be the DESTINATION dying (the
                # download folder on a network share), not Telegram. Probe it
                # first: if the folder is unreachable, wait for it to come
                # back instead of burning the failure budget — the Telegram
                # session is typically still healthy.
                dest_dir = download_to.parent
                if not await asyncio.to_thread(self._destination_available, dest_dir):
                    self.logger.warning(
                        "Download of message %s's file hit a storage error "
                        "(%s) and the download folder is unreachable — "
                        "waiting for it to come back",
                        message_id,
                        e,
                    )
                    if not await self._wait_for_destination(dest_dir):
                        raise  # user stop while waiting
                    failures_while_connected = 0
                    # Clean up whatever partial the share left behind.
                    try:
                        if download_to.exists():
                            download_to.unlink()
                    except OSError:
                        pass
                    continue  # storage is back: retry the file
                # Remove whatever partial the dead transfer left behind.
                try:
                    if download_to.exists():
                        download_to.unlink()
                except OSError:
                    pass
                connected = bool(self.client and self.client.is_connected())
                if connected:
                    failures_while_connected += 1
                    if (
                        failures_while_connected
                        >= self._NETWORK_RETRY_LIMIT_WHILE_CONNECTED
                    ):
                        raise
                else:
                    failures_while_connected = 0
                self.logger.warning(
                    "Network error downloading message %s's file (%s) — "
                    "waiting for the connection and retrying",
                    message_id,
                    e,
                )
                if not await self.ensure_connected(f"message {message_id} media"):
                    raise  # user stop while offline

    async def _download_binary_media_once(
        self,
        message: Any,
        media: Any,
        download_to: Path,
        message_id: str,
    ) -> Optional[Path]:
        """Download binary media, preferring the parallel multi-connection path.

        Falls back to the standard single-stream Telethon downloader for small
        files, when fast download is disabled, or when the fast path raises.
        """
        enabled, connections, threshold_bytes = self._resolve_fast_download_settings()
        binary_obj, file_size = self._extract_binary_object(media)

        # Shared bandwidth limiter (None = unlimited). Both download paths
        # pace themselves via an awaited progress callback, which also emits
        # throttled per-file progress events (bytes received / total) so the
        # GUI can show live per-file percentage and speed.
        limiter = getattr(self, "_rate_limiter", None)
        throttle = self._make_file_progress_callback(
            download_to,
            file_size,
            limiter.throttle_callback() if limiter else None,
        )

        if (
            enabled
            and binary_obj is not None
            and file_size is not None
            and file_size >= threshold_bytes
        ):
            used = getattr(self, "_current_connections", None) or connections
            try:
                self.logger.debug(
                    "Fast download for message %s: size=%d connections=%d",
                    message_id,
                    file_size,
                    used,
                )

                async def transfer() -> None:
                    with download_to.open("wb") as fh:
                        await fast_download_file(
                            self.client,
                            binary_obj,
                            fh,
                            file_size=file_size,
                            connection_count=used,
                            progress_callback=throttle,
                            pool=getattr(self, "_sender_pool", None),
                        )

                # All messages of a run are fetched up front, so once one
                # link has expired the rest have too. Renew them before the
                # transfer: a failed attempt also costs its connections, and
                # Telegram limits how fast new ones may be opened.
                if getattr(self, "_references_expired", False):
                    fresh = await self._refetch_message(message, message_id)
                    if fresh is not None:
                        message = fresh
                        binary_obj, _ = self._extract_binary_object(fresh.media)
                try:
                    await transfer()
                except FileReferenceExpiredError:
                    self._references_expired = True
                    fresh = await self._refetch_message(message, message_id)
                    if fresh is None:
                        raise
                    stats = getattr(self, "_media_stats", None)
                    if stats is not None:
                        stats.expired_reference_retries += 1
                    message = fresh
                    binary_obj, _ = self._extract_binary_object(fresh.media)
                    await transfer()
                return download_to
            except Exception as e:
                if isinstance(e, (FloodWaitError, FastDownloadStalled)):
                    await self._reduce_threads_on_throttle(used)
                stats = getattr(self, "_media_stats", None)
                if stats is not None:
                    stats.fast_download_fallbacks += 1
                # Attach the actual server response (class + RPC code) and a
                # cause-specific hint instead of a one-size-fits-all
                # "rate limiting" paraphrase.
                rpc_name = str(getattr(e, "message", "") or "")
                if isinstance(e, FloodWaitError):
                    hint = (
                        f"Telegram asked to wait {e.seconds}s (explicit rate "
                        "limit); parallelism was reduced"
                    )
                elif isinstance(e, FastDownloadStalled):
                    hint = (
                        "the transfer stalled — Telegram silently freezes "
                        "sockets when throttling; parallelism was reduced"
                    )
                elif "AUTH_BYTES" in rpc_name or "AUTH_KEY" in rpc_name:
                    hint = (
                        "cross-datacenter authorization glitch (not rate "
                        "limiting) — the retry re-authorizes"
                    )
                else:
                    hint = "usually transient"
                self.logger.warning(
                    "Parallel download of message %s's file failed: %s — %s; "
                    "retrying with a single connection",
                    message_id,
                    describe_telegram_error(e),
                    hint,
                )
                # Clean up any partial file before retrying via Telethon.
                try:
                    if download_to.exists():
                        download_to.unlink()
                except OSError:
                    pass

        # Standard path: pass full message so Telethon resolves WebPage internally.
        # Telethon awaits an async progress_callback after each chunk, which is
        # where the shared rate limiter paces the transfer.
        self.logger.debug("Standard download for message %s", message_id)
        try:
            downloaded_path = await self.client.download_media(
                message, file=download_to, progress_callback=throttle
            )
        except FileReferenceExpiredError:
            # The reference embedded in the message expired (common during long,
            # heavily-throttled runs). Refetch the message for a fresh reference
            # and retry once via the standard downloader.
            fresh = await self._refetch_message(message, message_id)
            if fresh is None:
                raise
            stats = getattr(self, "_media_stats", None)
            if stats is not None:
                stats.expired_reference_retries += 1
            downloaded_path = await self.client.download_media(
                fresh, file=download_to, progress_callback=throttle
            )
        return Path(downloaded_path) if downloaded_path else None

    #: Minimum seconds between per-file progress events (per file).
    _FILE_PROGRESS_INTERVAL = 0.5

    def _make_file_progress_callback(self, download_to, declared_size, throttle):
        """Async Telethon progress callback: throttling + live per-file events.

        Emits a ``media_file`` structured event (relative path, received and
        total bytes) at most every ``_FILE_PROGRESS_INTERVAL`` seconds so the
        GUI can render in-flight percentage/speed without event spam. Wraps
        the optional bandwidth-limiter callback so both effects share the one
        callback slot Telethon offers.
        """
        rel_path = f"{download_to.parent.name}/{download_to.name}"
        sink = getattr(self, "_progress_sink", None)
        state = {"last_emit": 0.0}

        async def _callback(current: int, total: int) -> None:
            ticks = getattr(self, "_transfer_ticks", {})
            if str(download_to) in ticks:
                ticks[str(download_to)] += 1
            if throttle is not None:
                await throttle(current, total)
            now = time.monotonic()
            size = total or declared_size
            done = bool(size) and current >= size
            if not done and now - state["last_emit"] < self._FILE_PROGRESS_INTERVAL:
                return
            state["last_emit"] = now
            emit_progress(
                {
                    "type": "media_file",
                    "file": rel_path,
                    "received": int(current),
                    "total": int(size) if size else None,
                },
                sink=sink,
            )

        return _callback

    def _format_progress_stats(self) -> str:
        """A '(120.3/512.0 MB, 2.1 MB/s, ETA 3:04)' suffix for progress logs."""
        stats = getattr(self, "_media_stats", None)
        window = getattr(self, "_download_window", None)
        if stats is None:
            return ""
        done = stats.downloaded_bytes
        total = getattr(self, "_planned_bytes", 0) or 0
        elapsed = 0.0
        if window:
            elapsed = max(0.0, time.monotonic() - window[0])
        parts = []
        if total:
            parts.append(f"{done / _BYTES_PER_MB:.1f}/{total / _BYTES_PER_MB:.1f} MB")
        elif done:
            parts.append(f"{done / _BYTES_PER_MB:.1f} MB")
        speed = (done / elapsed) if elapsed > 0.5 and done else 0
        if speed:
            parts.append(f"{speed / _BYTES_PER_MB:.2f} MB/s")
        if speed and total > done:
            eta = (total - done) / speed
            m, sec = divmod(int(eta), 60)
            h, m = divmod(m, 60)
            parts.append(f"ETA {h}:{m:02d}:{sec:02d}" if h else f"ETA {m}:{sec:02d}")
        return f" ({', '.join(parts)})" if parts else ""

    async def _refetch_message(self, message: Any, message_id: Any) -> Optional[Any]:
        """Refetch a message by id to obtain a fresh file reference.

        Telegram file references embedded in ``Message`` objects are short-lived;
        on a throttled run they may expire before the download starts. Resolve the
        target entity (the stored ``_current_entity`` from the active download, or
        the message's ``peer_id`` when it belongs to another chat, as comments do,
        or no entity is stored), then refetch the message to get a
        non-stale reference.

        Returns the refetched ``Message`` only if it still carries media whose
        identity matches the original (so an edited/replaced message does not
        silently attach the wrong file under the old name), otherwise ``None``
        (and on any failure).
        """
        entity = getattr(self, "_current_entity", None)
        peer = getattr(message, "peer_id", None)
        if entity is None:
            entity = peer
        elif peer is not None:
            try:
                if get_peer_id(peer) != get_peer_id(entity):
                    entity = peer
            except TypeError:
                pass  # not comparable: keep the active chat
        if entity is None:
            return None

        self.logger.debug("Renewing the file link of message %s", message_id)
        try:
            fresh = await self.client.get_messages(entity, ids=int(message_id))
        except Exception as e:
            self.logger.warning(
                "Failed to refetch message %s for fresh file reference: %s",
                message_id,
                e,
            )
            return None

        if fresh is None or not getattr(fresh, "media", None):
            return None

        # Guard against the message being edited/replaced between the original
        # fetch and the refetch: only the file reference may legitimately change,
        # not the underlying document/photo. If the identity differs, refuse to
        # download it under the original file's name/category.
        original_id = self._media_identity(getattr(message, "media", None))
        fresh_id = self._media_identity(fresh.media)
        if original_id is not None and fresh_id != original_id:
            self.logger.warning(
                "Refetched message %s has different media (was %s, now %s); "
                "skipping to avoid attaching the wrong file.",
                message_id,
                original_id,
                fresh_id,
            )
            return None
        return fresh

    def _media_identity(self, media: Any) -> Optional[int]:
        """Return the stable id of a media's underlying document/photo, or None.

        File references rotate, but the document/photo ``id`` is stable, so it is
        what distinguishes the original media from a replacement after an edit.
        """
        binary_obj, _ = self._extract_binary_object(media)
        return getattr(binary_obj, "id", None)

    def _resolve_fast_download_settings(self) -> Tuple[bool, int, int]:
        """Return (enabled, connection_count, threshold_bytes), cached per run."""
        cached = getattr(self, "_fast_dl_settings", None)
        if cached is not None:
            return cached

        settings = (self.config or {}).get("settings", {}) or {}
        cli_disabled = bool(getattr(self, "_no_fast_download", False))
        config_enabled = bool(settings.get("fast_download", True))
        enabled = (not cli_disabled) and config_enabled

        configured = settings.get("media_parallel_connections")
        # 0 (the GUI's "Auto") and None both mean: pick by account type.
        if configured:
            try:
                connections = max(1, min(16, int(configured)))
            except (TypeError, ValueError):
                connections = 2
        else:
            # Premium accounts get a much higher per-account bandwidth ceiling
            # (this is server-side; there is no session/init flag to request
            # it — the account status alone unlocks it). Telegram Desktop
            # saturates it by keeping ~8 file requests in flight per file, so
            # match that for premium. Non-premium stays conservative: the
            # per-account cap is low enough that more connections just trigger
            # server-side throttling. media_concurrency files at once × these
            # counts is the actual fan-out Telegram sees.
            connections = 8 if getattr(self, "_is_premium", False) else 2

        threshold_mb = settings.get("media_parallel_threshold_mb", 5)
        try:
            threshold_bytes = max(0, int(float(threshold_mb) * 1024 * 1024))
        except (TypeError, ValueError):
            threshold_bytes = 1024 * 1024

        result = (enabled, connections, threshold_bytes)
        self._fast_dl_settings = result
        return result

    @staticmethod
    def _accelerated_crypto_available() -> bool:
        """Whether Telethon has fast AES (cryptg or libssl) available.

        Without it, MTProto payloads are decrypted block-by-block in pure
        Python, which caps download throughput at a few hundred KB/s no
        matter how many connections are open.
        """
        try:
            import cryptg  # noqa: F401

            return True
        except ImportError:
            pass
        try:
            from telethon.crypto import libssl

            return bool(libssl.encrypt_ige and libssl.decrypt_ige)
        except Exception:
            return False

    def _warn_if_slow_crypto(self) -> None:
        """Log a clear warning when downloads will be CPU-limited."""
        if self._accelerated_crypto_available():
            return
        self.logger.warning(
            "Downloads are CPU-limited: the 'cryptg' accelerated-crypto "
            "module is not installed, so Telegram traffic is decrypted in "
            "pure Python (typically capping speed around 100–300 KB/s). "
            "Install it with: pip install cryptg"
        )

    # Seconds between successive file-concurrency reductions, so one burst of
    # throttle signals doesn't collapse parallelism all the way to 1 at once.
    _SHRINK_COOLDOWN_SECONDS = 15.0

    # Global-pause escalation when Telegram keeps throttling at minimum
    # parallelism: first pause, doubling per repeat, and the ceiling.
    _GLOBAL_COOLDOWN_BASE = 30.0
    _GLOBAL_COOLDOWN_MAX = 300.0

    def _in_cooldown(self) -> bool:
        """Whether a global throttle pause is currently active."""
        return time.monotonic() < getattr(self, "_cooldown_until", 0.0)

    def _set_global_cooldown(self, seconds: float, reason: str) -> None:
        """Pause starting new downloads for ``seconds`` (extends, never cuts).

        Hammering Telegram while it is hard-throttling prolongs the
        punishment; a visible pause lets the limit reset. Files already
        transferring are not interrupted.
        """
        until = time.monotonic() + seconds
        if until <= getattr(self, "_cooldown_until", 0.0):
            return
        self._cooldown_until = until
        self.logger.warning(
            "Pausing new downloads for %.0fs — %s. In-flight files finish; "
            "the run resumes automatically.",
            seconds,
            reason,
        )

    def _escalate_cooldown(self) -> None:
        """Engage/extend the global pause with exponential escalation."""
        step = getattr(self, "_cooldown_step", 0)
        seconds = min(self._GLOBAL_COOLDOWN_MAX, self._GLOBAL_COOLDOWN_BASE * (2**step))
        self._cooldown_step = step + 1
        self._set_global_cooldown(
            seconds,
            "Telegram is still rate limiting at minimum parallelism "
            "(1 file × 1 connection)",
        )

    async def _sleep_with_stop(self, seconds: float) -> bool:
        """Sleep up to ``seconds``; False if a user stop arrived meanwhile."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            checker = getattr(self, "_check_stop_signal", None)
            if checker is not None and checker() is not None:
                return False
            await asyncio.sleep(min(1.0, end - time.monotonic()))
        return True

    @staticmethod
    def _destination_available(directory: Path) -> bool:
        """Probe whether the download destination is writable right now.

        Distinguishes a dead download folder (network share offline) from a
        Telegram problem: both surface as OSError from a transfer.
        """
        try:
            directory.mkdir(parents=True, exist_ok=True)
            probe = directory / ".tdc-write-probe"
            with open(probe, "wb") as fh:
                fh.write(b"x")
            probe.unlink()
            return True
        except OSError:
            return False

    async def _wait_for_destination(self, directory: Path) -> bool:
        """Block (with backoff) until the download folder is writable again.

        Returns False only when a user stop arrives while waiting.
        """
        delay = 5.0
        attempt = 0
        while True:
            checker = getattr(self, "_check_stop_signal", None)
            if checker is not None and checker() is not None:
                return False
            if await asyncio.to_thread(self._destination_available, directory):
                if attempt:
                    self.logger.info(
                        "Download folder is reachable again: %s", directory
                    )
                return True
            attempt += 1
            self.logger.warning(
                "Download folder is unreachable (%s) — network share offline? "
                "Waiting %.0fs before checking again (attempt %d)",
                directory,
                delay,
                attempt,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    def _emit_connections_event(self) -> None:
        """Emit live connection telemetry for the GUI (deduplicated).

        Carries the configured limits, the current (possibly throttle-reduced)
        limits, and what is actively in use, so the GUI can show effective
        parallelism next to the settings and in the footer.
        """
        try:
            files_limit = self._live_concurrency_limit()
        except Exception:
            return
        cached = getattr(self, "_fast_dl_settings", None)
        event = {
            "type": "connections",
            "configured_files": self._read_concurrency_setting(),
            "files_limit": files_limit,
            "configured_per_file": cached[1] if cached else 0,
            "per_file": getattr(self, "_current_connections", 0) or 0,
            "active_files": getattr(self, "_active_transfers", 0),
        }
        if event != getattr(self, "_last_connections_event", None):
            self._last_connections_event = event
            emit_progress(event, sink=getattr(self, "_progress_sink", None))

    async def _reduce_threads_on_throttle(self, used: int) -> None:
        """Step parallelism down after a rate-limit signal from Telegram.

        First the per-file connection count is halved (generation-guarded: a
        burst of concurrent files can fail near simultaneously, but only the
        first one running at the current count steps it down). Once
        connections are already at 1 and Telegram keeps throttling, the
        file-level concurrency is reduced next — ultimately down to one file
        at a time over one connection (individual downloads).
        """
        lock = getattr(self, "_threads_lock", None)
        if lock is None:
            return
        async with lock:
            stats = getattr(self, "_media_stats", None)
            if used == self._current_connections and self._current_connections > 1:
                self._current_connections = max(1, self._current_connections // 2)
                if stats is not None:
                    stats.throttle_reductions += 1
                self.logger.warning(
                    "Telegram is rate limiting this account; reducing to %d "
                    "connection(s) per file",
                    self._current_connections,
                )
                self._emit_connections_event()
                return
            if self._current_connections <= 1:
                self._request_concurrency_shrink()
                self._emit_connections_event()
                if self._live_concurrency_limit() <= 1:
                    # Nothing left to reduce and Telegram is still refusing —
                    # keep hammering and the punishment only lasts longer.
                    self._escalate_cooldown()

    def _request_concurrency_shrink(self) -> None:
        """Lower the throttle ceiling by one slot (cooldown-guarded).

        The ceiling caps the live limit regardless of the configured value;
        idle workers stop taking new files as soon as it drops.
        """
        current = self._live_concurrency_limit()
        if current <= 1:
            return
        now = time.monotonic()
        if now - getattr(self, "_last_shrink", 0.0) < self._SHRINK_COOLDOWN_SECONDS:
            return
        self._last_shrink = now
        self._throttle_ceiling = current - 1
        stats = getattr(self, "_media_stats", None)
        if stats is not None:
            stats.throttle_reductions += 1
        self.logger.warning(
            "Telegram keeps throttling; reducing to %d simultaneous download(s)%s",
            current - 1,
            " (individual downloads)" if current - 1 == 1 else "",
        )

    def _extract_binary_object(
        self, media: Any
    ) -> Tuple[Optional[Union[Document, Photo]], Optional[int]]:
        """Return (Document|Photo, file_size) for fast-downloadable media, or (None, None)."""
        if isinstance(media, MessageMediaDocument) and isinstance(
            media.document, Document
        ):
            return media.document, getattr(media.document, "size", None)

        if isinstance(media, MessageMediaPhoto) and isinstance(media.photo, Photo):
            return media.photo, self._largest_photo_size(media.photo)

        if isinstance(media, MessageMediaWebPage):
            webpage = media.webpage
            if isinstance(webpage, WebPage):
                if webpage.document and isinstance(webpage.document, Document):
                    return webpage.document, getattr(webpage.document, "size", None)
                if webpage.photo and isinstance(webpage.photo, Photo):
                    return webpage.photo, self._largest_photo_size(webpage.photo)

        return None, None

    def _sweep_zero_byte_files(self, attachments_dir: Path) -> int:
        """Delete 0-byte files under the attachments category directories.

        These are the leftovers of downloads that failed after the file was
        opened (older versions did not clean them up); an existing file is
        treated as already-downloaded on resume, so an empty one would be
        counted as complete forever. Manifests at the attachments root
        (.hashes.json, .dedup.json, …) are never touched.
        """
        removed = 0
        try:
            if not attachments_dir.exists():
                return 0
            for child in attachments_dir.iterdir():
                if not child.is_dir():
                    continue  # only category subdirs hold media files
                for f in child.iterdir():
                    try:
                        if f.is_file() and f.stat().st_size == 0:
                            f.unlink()
                            removed += 1
                    except OSError:
                        continue
        except OSError:
            return removed
        if removed:
            self.logger.info(
                "Removed %d empty (0-byte) file(s) left by previously failed "
                "downloads — they will be re-downloaded",
                removed,
            )
        return removed

    async def _detect_premium_once(self) -> None:
        """Cache `self._is_premium` from the authenticated user, once per run.

        Premium accounts get a higher per-account download bandwidth ceiling,
        so we open more parallel chunk connections for them by default.
        """
        if getattr(self, "_premium_checked", False):
            return
        self._premium_checked = True
        try:
            me = await self.client.get_me()
            self._is_premium = bool(getattr(me, "premium", False))
        except Exception as e:
            self.logger.debug("Premium detection failed: %s", e)
            self._is_premium = False
        # Invalidate cached settings so the connection count picks up Premium status.
        self._fast_dl_settings = None

    @staticmethod
    def _largest_photo_size(photo: Photo) -> Optional[int]:
        """Largest known byte size across a Photo's available sizes."""
        sizes = [
            getattr(s, "size", None) for s in (getattr(photo, "sizes", None) or [])
        ]
        sizes = [s for s in sizes if isinstance(s, int)]
        return max(sizes) if sizes else None

    async def download_all_media(
        self,
        messages: List[Any],
        attachments_dir: Path,
    ) -> Dict[str, str]:
        """Download media from all messages concurrently (up to 5 at a time).

        Returns dict mapping str(message_id) -> relative path (from attachments_dir)
        for each successfully downloaded file.
        """
        await self._detect_premium_once()

        # Clear out 0-byte leftovers first so they are re-downloaded rather
        # than trusted as cached.
        self._sweep_zero_byte_files(attachments_dir)

        # Fresh per-run counters for the post-download summary.
        self._media_stats = MediaStats()
        # [min start, max end] across actual downloads; populated by
        # _note_download_window. Stays None when nothing is downloaded.
        self._download_window = None

        enabled, connections, _ = self._resolve_fast_download_settings()
        self._current_connections = connections
        self._threads_lock = asyncio.Lock()
        if enabled and connections > 1:
            self.logger.info(
                "Downloading media attachments (%d parallel connections per "
                "file%s)...",
                connections,
                (
                    " — Premium account detected"
                    if getattr(self, "_is_premium", False)
                    else ""
                ),
            )
        else:
            self.logger.info("Downloading media attachments...")

        # Only messages with a *downloadable* attachment are real download
        # attempts. Text-only messages, and non-downloadable previews such as
        # MessageMediaWebPage(WebPageEmpty), would otherwise spawn no-op tasks
        # and inflate the structured progress total (the GUI presents this as
        # media-file progress), so a chat with 1 attachment in 1000 messages
        # reported "1000/1000". Mirror download_message_media's predicate:
        # a message counts only when get_filename() yields a name, which is
        # exactly when the downloader would actually save a file.
        def _msg_media(msg: Any) -> Any:
            return getattr(msg, "media", None) or (
                msg.get("media") if isinstance(msg, dict) else None
            )

        def _msg_id(msg: Any) -> str:
            return str(
                getattr(msg, "id", None)
                or (msg.get("id") if isinstance(msg, dict) else None)
                or ""
            )

        def _msg_day(msg: Any):
            raw = (
                getattr(msg, "date", None)
                if not isinstance(msg, dict)
                else msg.get("date")
            )
            if raw is None:
                return None
            if isinstance(raw, str):
                try:
                    return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
                except ValueError:
                    return None
            try:
                return raw.date()
            except AttributeError:
                return None

        skip_types = self._resolve_media_skip_types()
        skip_exts = self._resolve_media_skip_extensions()
        exclusions = list(map(self.media_filter(), messages))
        # Excluded categories (e.g. images) never download and never count
        # toward the progress total.
        media_messages = [m for m, why in zip(messages, exclusions) if why is None]
        skipped_by_type = exclusions.count("type")
        skipped_by_ext = exclusions.count("extension")
        if skipped_by_type:
            self.logger.info(
                "Excluding %d media file(s) of skipped type(s): %s",
                skipped_by_type,
                ", ".join(sorted(skip_types)),
            )
        if skipped_by_ext:
            self.logger.info(
                "Excluding %d media file(s) with skipped extension(s): %s",
                skipped_by_ext,
                ", ".join(sorted(skip_exts)),
            )

        for why, label in (
            ("program", "program(s)"),
            ("name", "file(s) with an unwanted name"),
        ):
            if why in exclusions:
                self.logger.info(
                    "Excluding %d %s: %s",
                    exclusions.count(why),
                    label,
                    ", ".join(
                        f"{_msg_id(m)}_{self.get_filename(_msg_media(m))}"
                        for m, reason in zip(messages, exclusions)
                        if reason == why
                    )[:500],
                )

        # Total declared bytes across the files that will actually download,
        # so consumers can show remaining size / speed / ETA.
        planned_bytes = 0
        for msg in media_messages:
            _, declared = self._extract_binary_object(_msg_media(msg))
            if isinstance(declared, int):
                planned_bytes += declared
        self._planned_bytes = planned_bytes
        emit_progress(
            {
                "type": "media_plan",
                "total_files": len(media_messages),
                "total_bytes": planned_bytes,
            },
            sink=getattr(self, "_progress_sink", None),
        )

        # Per-run download controls: an optional shared bandwidth cap; the
        # file concurrency itself is resolved live inside the worker pool.
        self._rate_limiter = self._resolve_rate_limiter()
        if self._rate_limiter is not None:
            self.logger.info(
                "Download speed limited to %.1f MB/s",
                self._rate_limiter.rate / _BYTES_PER_MB,
            )
        # Without accelerated AES the crypto is the bottleneck, not Telegram.
        self._warn_if_slow_crypto()

        # Live concurrency: a fixed pool of workers, each gated by
        # _live_concurrency_limit() before taking the next file. Because the
        # limit re-reads the config file, changing "Concurrent downloads" in
        # the GUI mid-run applies immediately: lowering it makes queued files
        # wait for an open slot, raising it puts idle workers back to work.
        self._throttle_ceiling = None
        self._concurrency_cache = None
        self._last_shrink = 0.0
        self._cooldown_until = 0.0
        self._cooldown_step = 0
        self.logger.info(
            "Media download concurrency: %d file(s) at a time (live-adjustable)",
            self._live_concurrency_limit(),
        )
        self._active_transfers = 0
        self._emit_connections_event()
        # Process oldest-first so a "completeness watermark" can advance safely
        # from the oldest date upward: at any moment everything below the
        # watermark is fully downloaded, so the GUI can move the "only new
        # messages" min date forward incrementally during a long run without
        # ever skipping content that has not been fetched yet.
        indexed = sorted(
            range(len(media_messages)),
            key=lambda i: (
                _msg_day(media_messages[i]) is None,
                _msg_day(media_messages[i]) or date.min,
            ),
        )
        media_messages = [media_messages[i] for i in indexed]
        msg_days = [_msg_day(m) for m in media_messages]

        results: Dict[str, str] = {}
        total = len(media_messages)
        completed = 0
        log_interval = max(1, min(50, total // 10))
        pending = list(range(total))
        pending.reverse()  # pop() from the end yields ascending (oldest-first)

        # Watermark: highest prefix index [0..idx] all successfully resolved.
        done_flags = [False] * total
        watermark_state = {"idx": -1, "last_day": None}

        def _advance_watermark(i: int, succeeded: bool) -> None:
            # Retried files are old: their dates say nothing about how far
            # this chat has been downloaded.
            if not succeeded or getattr(self, "_revalidate_cached", False):
                return
            done_flags[i] = True
            j = watermark_state["idx"] + 1
            while j < total and done_flags[j]:
                j += 1
            new_idx = j - 1
            if new_idx <= watermark_state["idx"]:
                return
            watermark_state["idx"] = new_idx
            day = msg_days[new_idx]
            # Emit only when the completed frontier crosses into a new day
            # (the min date is day-granular), keeping this low-frequency.
            if day is not None and day != watermark_state["last_day"]:
                watermark_state["last_day"] = day
                emit_progress(
                    {"type": "watermark", "date": day.strftime("%Y-%m-%d")},
                    sink=getattr(self, "_progress_sink", None),
                )

        async def process_one(i: int) -> None:
            nonlocal completed
            msg = media_messages[i]
            try:
                path, status, size = await self._download_message_media_detailed(
                    msg, attachments_dir
                )
                # A file counts toward the watermark unless it outright failed;
                # a permanently-unavailable item is "done" (nothing more to do).
                _advance_watermark(i, status != "failed")
                if status in ("cached", "dedup", "skipped"):
                    # Nothing left to fetch (a real download clears itself).
                    rel = self.get_predicted_attachment_path(
                        _msg_media(msg), str(_msg_id(msg)), attachments_dir
                    )
                    if rel:
                        self._get_unavailable_manifest(attachments_dir).clear(rel)
                msg_id = _msg_id(msg)
                if path and msg_id:
                    try:
                        results[msg_id] = str(
                            path.relative_to(attachments_dir)
                        ).replace("\\", "/")
                    except ValueError:
                        results[msg_id] = str(path)
                completed += 1
                # Structured per-file progress event: current/total, the
                # file's relative path, how it was handled, its size, and
                # cumulative downloaded bytes so the GUI can show live
                # speed/ETA. For skipped/failed files nothing is on disk,
                # so fall back to the predicted path — the GUI still needs
                # a name for the status row.
                file_rel = results.get(msg_id)
                if file_rel is None and msg_id:
                    media_obj = _msg_media(msg)
                    if media_obj is not None:
                        file_rel = self.get_predicted_attachment_path(
                            media_obj, msg_id, attachments_dir
                        )
                stats = getattr(self, "_media_stats", None)
                emit_progress(
                    {
                        "type": "media",
                        "current": completed,
                        "total": total,
                        "file": file_rel,
                        "status": status,
                        "bytes": size,
                        "downloaded_bytes": (stats.downloaded_bytes if stats else None),
                    },
                    sink=getattr(self, "_progress_sink", None),
                )
                if completed % log_interval == 0 or completed == total:
                    pct = int(completed / total * 100)
                    line = f"Media download progress: {completed}/{total} ({pct}%)"
                    if getattr(self, "_progress_stats", False):
                        line += self._format_progress_stats()
                    self.logger.info(line)
            except asyncio.CancelledError:
                # Stop was requested mid-flight; exit cleanly so gather can
                # finish and the CLI can shut down.
                raise

        async def worker(index: int) -> None:
            while pending:
                if self._stop_requested:
                    return
                # A global throttle pause (FloodWait / persistent hard
                # throttling) holds new files until it expires.
                if self._in_cooldown():
                    await asyncio.sleep(1.0)
                    continue
                # Workers whose index exceeds the live limit idle until the
                # limit rises (or work runs out).
                if index >= self._live_concurrency_limit():
                    await asyncio.sleep(0.5)
                    continue
                try:
                    idx = pending.pop()
                except IndexError:
                    return
                try:
                    await process_one(idx)
                except asyncio.CancelledError:
                    return

        tasks = [asyncio.create_task(worker(i)) for i in range(self._MAX_CONCURRENCY)]

        async def _cancel_watchdog() -> None:
            # Polls the stop flag/file. A hard stop ("now") cancels every
            # still-pending task — this is what makes Ctrl+C actually
            # terminate during a --media run, even if some task is stuck
            # inside Telethon's parallel-download path. A graceful stop
            # ("finish") starts nothing new (queued tasks exit via the
            # _stop_requested checks in download_one) but lets files that are
            # already transferring run to completion.
            graceful_logged = False
            while True:
                mode = (
                    self._check_stop_signal()
                    if hasattr(self, "_check_stop_signal")
                    else ("now" if self._stop_requested else None)
                )
                if mode == "now":
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    return
                if mode == "finish" and not graceful_logged:
                    graceful_logged = True
                    self.logger.info(
                        "Graceful stop: finishing files already downloading; "
                        "no new downloads will start."
                    )
                if all(t.done() for t in tasks):
                    return
                await asyncio.sleep(0.5)

        # One shared connection pool for the whole run: parallel senders are
        # reused across files instead of reconnecting per file (connection
        # churn is Telegram's primary throttle trigger).
        client = getattr(self, "client", None)
        self._sender_pool = SenderPool(client) if client is not None else None
        watchdog = asyncio.create_task(_cancel_watchdog())
        try:
            gather_results = await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            watchdog.cancel()
            try:
                await watchdog
            except (asyncio.CancelledError, Exception):
                pass
            if self._sender_pool is not None:
                try:
                    await self._sender_pool.close()
                except Exception as e:
                    self.logger.debug("Sender pool close failed: %s", e)
            self._sender_pool = None

        for r in gather_results:
            if isinstance(r, asyncio.CancelledError):
                continue
            if isinstance(r, Exception):
                self.logger.warning(f"Media download task failed: {r}")
        self.logger.info(f"Downloaded {len(results)} media files to {attachments_dir}")

        # Finalize timing and surface the run summary (size/speed/cached/retries)
        # for both the CLI log and the GUI's structured-progress consumer.
        # Elapsed is the actual-download wall-clock window, so cached-file checks
        # and text-only messages stay out of the MB/s basis (0 when nothing was
        # downloaded — speed_mbps already guards on downloaded_bytes too).
        window = self._download_window
        self._media_stats.elapsed_seconds = window[1] - window[0] if window else 0.0
        # Anything still queued was never attempted (graceful/hard stop) —
        # without this a stopped repair could falsely report COMPLETE.
        # Files from earlier runs that are still queued for retry count too.
        self._media_stats.unprocessed_files = len(pending) + getattr(
            self, "_outstanding_media", 0
        )
        self._media_stats.final_connections = (
            getattr(self, "_current_connections", 0) or 0
        )
        self._media_stats.final_concurrency = self._live_concurrency_limit()
        stats = self._media_stats
        if stats.total_files or stats.failed_files or stats.given_up_files:
            self.logger.info(self._media_stats.summary_line())
        # Repair folds the "verify" audit into the same single history walk:
        # report what was missing/invalid, what got re-downloaded, and whether
        # the chat is now complete — so no separate verify run is needed.
        if self._resolve_repair_mode():
            self.logger.info(
                self._media_stats.repair_summary(skipped_by_type + skipped_by_ext)
            )
        emit_progress(
            self._media_stats.to_event(),
            sink=getattr(self, "_progress_sink", None),
        )

        # Persist recorded hashes so integrity can be re-checked offline.
        manifests = getattr(self, "_hash_manifests", None)
        if manifests:
            for manifest in manifests.values():
                manifest.save()
            self._hash_manifests = {}

        # Persist the record of files Telegram would not serve.
        unavailable = getattr(self, "_unavailable_manifests", None)
        if unavailable:
            for manifest in unavailable.values():
                manifest.save()
            self._unavailable_manifests = {}

        # Persist the content-dedup index.
        dedup_indexes = getattr(self, "_dedup_indexes", None)
        if dedup_indexes:
            for index in dedup_indexes.values():
                index.save()
            self._dedup_indexes = {}

        return results

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _get_media_category(self, media: Any) -> str:
        """Return the category subdirectory name for a media object."""
        if isinstance(media, MessageMediaPhoto):
            return _CAT_IMAGES

        elif isinstance(media, MessageMediaDocument):
            doc = media.document
            if isinstance(doc, Document):
                for attr in doc.attributes:
                    if isinstance(attr, DocumentAttributeSticker):
                        return _CAT_STICKERS
                return self._category_from_mime(doc.mime_type)

        elif isinstance(media, MessageMediaWebPage):
            webpage = media.webpage
            if isinstance(webpage, WebPage):
                if webpage.document and isinstance(webpage.document, Document):
                    for attr in webpage.document.attributes:
                        if isinstance(attr, DocumentAttributeSticker):
                            return _CAT_STICKERS
                    return self._category_from_mime(webpage.document.mime_type)
                elif webpage.photo:
                    return _CAT_IMAGES
            return _CAT_OTHER

        elif isinstance(media, MessageMediaContact):
            return _CAT_CONTACTS

        elif isinstance(
            media, (MessageMediaGeo, MessageMediaGeoLive, MessageMediaVenue)
        ):
            return _CAT_LOCATIONS

        elif isinstance(media, MessageMediaPoll):
            return _CAT_POLLS

        return _CAT_OTHER

    def _category_from_mime(self, mime_type: Optional[str]) -> str:
        """Map a MIME type string to a category name."""
        if not mime_type:
            return _CAT_OTHER
        if mime_type == "application/x-tgsticker":
            return _CAT_STICKERS
        if mime_type.startswith("image/"):
            return _CAT_IMAGES
        if mime_type.startswith("video/"):
            return _CAT_VIDEOS
        if mime_type.startswith("audio/"):
            return _CAT_AUDIO
        if mime_type.startswith("text/"):
            return _CAT_DOCUMENTS
        if mime_type in _ARCHIVE_MIMES:
            return _CAT_ARCHIVES
        if mime_type in _DOCUMENT_MIMES:
            return _CAT_DOCUMENTS
        return _CAT_OTHER

    def _get_extension_from_mime(self, mime_type: Optional[str]) -> str:
        """Derive a file extension from a MIME type string."""
        if not mime_type:
            return ".bin"
        return _MIME_TO_EXT.get(mime_type, ".bin")

    def _serialize_synthetic_media(self, media: Any, target_path: Path) -> bool:
        """Write vCard/JSON for non-binary media types directly to disk.

        Returns True if handled here (no Telethon download call needed).
        """
        target_path.parent.mkdir(parents=True, exist_ok=True)

        if isinstance(media, MessageMediaContact):
            if media.vcard:
                content = media.vcard
            else:
                content = (
                    "BEGIN:VCARD\nVERSION:3.0\n"
                    f"FN:{media.first_name} {media.last_name}\n"
                    f"TEL:{media.phone_number}\n"
                    "END:VCARD\n"
                )
            target_path.write_text(content, encoding="utf-8")
            return True

        elif isinstance(media, (MessageMediaGeo, MessageMediaGeoLive)):
            geo = media.geo
            if not isinstance(geo, GeoPoint):
                return False
            data: dict = {"lat": geo.lat, "long": geo.long}
            if isinstance(media, MessageMediaGeoLive):
                data["heading"] = getattr(media, "heading", None)
                data["period"] = media.period
            target_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
            return True

        elif isinstance(media, MessageMediaVenue):
            geo = media.geo
            data = {
                "title": media.title,
                "address": media.address,
                "provider": media.provider,
                "venue_id": media.venue_id,
                "venue_type": media.venue_type,
                "lat": geo.lat if isinstance(geo, GeoPoint) else None,
                "long": geo.long if isinstance(geo, GeoPoint) else None,
            }
            target_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
            return True

        elif isinstance(media, MessageMediaPoll):
            poll = media.poll
            results = media.results
            answers = []
            for ans in poll.answers or []:
                text_val = ans.text
                if hasattr(text_val, "text"):
                    text_val = text_val.text
                answers.append({"text": text_val, "option": ans.option.hex()})
            result_map = {}
            if results and results.results:
                for r in results.results:
                    result_map[r.option.hex()] = r.voters
            for ans in answers:
                ans["voters"] = result_map.get(ans["option"], None)
            question = poll.question
            if hasattr(question, "text"):
                question = question.text
            data = {
                "question": question,
                "answers": answers,
                "total_voters": getattr(results, "total_voters", None),
                "closed": poll.closed,
                "quiz": poll.quiz,
            }
            target_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
            return True

        elif isinstance(media, MessageMediaDice):
            data = {"emoticon": media.emoticon, "value": media.value}
            target_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
            return True

        elif isinstance(media, MessageMediaGame):
            game = media.game
            data = {
                "id": game.id,
                "short_name": game.short_name,
                "title": game.title,
                "description": game.description,
            }
            target_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
            return True

        return False
