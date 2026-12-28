"""Crash-safe file writes."""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, TextIO


@contextmanager
def open_atomic(path: Path, tmp_suffix: str = ".tmp") -> Iterator[TextIO]:
    """A text file that replaces ``path`` only once it is completely written."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}{tmp_suffix}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            yield f
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # Windows: an antivirus or sync client briefly holds the file.
                if attempt == 4:
                    raise
                time.sleep(0.2 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


def write_json_atomic(path: Path, data: Any, **dump_kwargs: Any) -> None:
    """Write JSON so that ``path`` always holds a complete document.

    A process killed mid-write would otherwise leave truncated JSON, which the
    next run cannot read and so treats as "no previous download".
    """
    with open_atomic(path) as f:
        json.dump(data, f, ensure_ascii=False, **dump_kwargs)
