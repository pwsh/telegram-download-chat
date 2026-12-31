"""Recognize files that are already on disk before downloading them again.

A forwarded file keeps its Telegram document id, so the id finds it at once. A
re-uploaded file gets a new id; it is recognized by comparing samples of its
content with files of exactly the same size.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from pathlib import Path
from typing import Any, Iterable, List

log = logging.getLogger(__name__)

#: Bytes per sample; one Telegram request each.
SAMPLE_SIZE = 128 * 1024
SAMPLE_COUNT = 16
#: Smaller files are simply downloaded: sampling them would save little.
MIN_SAMPLED_SIZE = 4 * 1024 * 1024
#: Give up on sampling after this long and download the file instead.
SAMPLE_TIMEOUT_SECONDS = 120


def sample_offsets(size: int) -> List[int]:
    """Evenly spread sample positions, ends first.

    The ends tell files apart soonest, and the end of a zip or 7z archive
    holds the checksums of everything inside it.
    """
    last = (size - 1) // SAMPLE_SIZE
    spread = {
        round(last * i / (SAMPLE_COUNT - 1)) * SAMPLE_SIZE for i in range(SAMPLE_COUNT)
    }
    offsets = sorted(spread)
    return [offsets[-1], *offsets[:-1]]


def _sample(path: Path, offset: int) -> bytes:
    with open(path, "rb") as fh:
        fh.seek(offset)
        return fh.read(SAMPLE_SIZE)


def _matching(paths: Iterable[Path], offset: int, data: bytes) -> List[Path]:
    matches = []
    for path in paths:
        try:
            if _sample(path, offset) == data:
                matches.append(path)
        except OSError as e:
            log.debug("Cannot compare with %s: %s", path, e)
    return matches


async def find_same_content(
    client: Any, message: Any, size: int, candidates: List[Path]
) -> List[Path]:
    """Those of ``candidates`` whose samples equal the message's file.

    ``candidates`` must have exactly ``size`` bytes. Any doubt (an error, a
    short answer, a timeout) means no match, so the file is downloaded.
    """

    async def compare() -> List[Path]:
        remaining = candidates
        for offset in sample_offsets(size):
            if not remaining:
                break
            data = b""
            async for chunk in client.iter_download(
                message,
                offset=offset,
                limit=1,
                request_size=SAMPLE_SIZE,
                file_size=size,
            ):
                data = bytes(chunk)
                break
            if len(data) != min(SAMPLE_SIZE, size - offset):
                return []
            remaining = await asyncio.to_thread(_matching, remaining, offset, data)
        return remaining

    if size < MIN_SAMPLED_SIZE or not candidates:
        return []
    try:
        return await asyncio.wait_for(compare(), SAMPLE_TIMEOUT_SECONDS)
    except Exception as e:
        log.debug("Could not compare content before downloading: %s", e)
        return []


def link_or_copy(source: Path, target: Path) -> None:
    """Give ``target`` the content of ``source`` without a download.

    A hard link takes no extra space and survives deleting ``source``; where
    links are not supported the file is copied.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
        return
    except OSError as e:
        log.debug("Cannot link %s, copying it: %s", target, e)
    partial = target.with_name(target.name + ".copying")
    try:
        shutil.copyfile(source, partial)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
