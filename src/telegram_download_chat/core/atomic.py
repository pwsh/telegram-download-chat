"""Crash-safe file writes."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def write_json_atomic(path: Path, data: Any, **dump_kwargs: Any) -> None:
    """Write JSON so that ``path`` always holds a complete document.

    A process killed mid-write would otherwise leave truncated JSON, which the
    next run cannot read and so treats as "no previous download".
    """
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, **dump_kwargs)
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
