"""Size-capped log files, and helpers for keeping private data out of them."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Optional, Union

MAX_LOG_BYTES = 10 * 1024 * 1024
LOG_BACKUPS = 4


class CappedFileHandler(logging.FileHandler):
    """A log file that rolls over to ``.1``, ``.2``, … when it gets too big.

    Unlike the standard library's rotating handler it copes with the GUI and a
    download process having the same file open: Windows then refuses the
    rename, so it keeps appending and tries again later, without losing lines
    or older logs.
    """

    _RETRY_SECONDS = 60.0

    def __init__(
        self,
        filename: Union[str, Path],
        max_bytes: int = MAX_LOG_BYTES,
        backups: int = LOG_BACKUPS,
    ) -> None:
        self.max_bytes = max_bytes
        self.backups = backups
        self._retry_at = 0.0
        super().__init__(filename, encoding="utf-8")

    def emit(self, record: logging.LogRecord) -> None:
        # logging.Handler.handle() holds this handler's lock here.
        try:
            if (
                self.stream is not None
                and self.stream.tell() >= self.max_bytes
                and time.monotonic() >= self._retry_at
            ):
                self._roll_over()
        except Exception:
            self.handleError(record)
        super().emit(record)

    def _roll_over(self) -> None:
        self.stream.close()
        self.stream = None
        base = self.baseFilename
        try:
            # Move the live file aside first: if that is refused, the older
            # logs have not been touched.
            os.replace(base, f"{base}.tmp")
            for i in range(self.backups - 1, 0, -1):
                if os.path.exists(f"{base}.{i}"):
                    os.replace(f"{base}.{i}", f"{base}.{i + 1}")
            os.replace(f"{base}.tmp", f"{base}.1")
        except OSError:
            self._retry_at = time.monotonic() + self._RETRY_SECONDS
        finally:
            self.stream = self._open()


def mask_phone(phone: Optional[str]) -> str:
    """A phone number reduced to its last two digits, for log messages."""
    return f"***{(phone or '')[-2:]}"
