"""The selective file-list scan should show the sender's name next to the id.

``list_media_files`` emits one ``file_entry`` per media file; its ``author``
field must read ``"<id> (<name>)"`` when the sender resolves to a display name,
and fall back to the bare id when it does not.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram_download_chat.core.verify import list_media_files


def _msg(mid: int, user_id: int):
    return SimpleNamespace(
        id=mid,
        date=datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc),
        media=object(),
        from_id=SimpleNamespace(user_id=user_id),
        sender_id=user_id,
    )


class _Iter:
    def __init__(self, messages):
        self._messages = messages

    def __call__(self, entity):
        async def gen():
            for m in self._messages:
                yield m

        return gen()


def _downloader(messages, names):
    client = SimpleNamespace(iter_messages=_Iter(messages))
    d = SimpleNamespace()
    d.logger = SimpleNamespace(info=lambda *a, **k: None)
    d.client = client
    d.get_entity = AsyncMock(return_value=object())
    d.get_entity_name = AsyncMock(return_value="chat")
    d.get_filename = lambda media: "photo.jpg"
    d._get_media_category = lambda media: "images"
    d._extract_binary_object = lambda media: (None, 1024)
    d._progress_sink = None
    d._get_peer_display_name = AsyncMock(
        side_effect=lambda uid: names.get(uid, str(uid))
    )
    return d


@pytest.mark.asyncio
async def test_author_shows_name_next_to_id(tmp_path):
    events = []
    d = _downloader([_msg(1, 12), _msg(2, 99)], {12: "Kako", 99: "Neo"})
    d._progress_sink = events.append
    args = SimpleNamespace(chat="@c", output="", until=None, from_date=None, media=True)

    await list_media_files(d, args, tmp_path)

    entries = {e["id"]: e for e in events if e.get("type") == "file_entry"}
    assert entries["1"]["author"] == "12 (Kako)"
    assert entries["2"]["author"] == "99 (Neo)"


@pytest.mark.asyncio
async def test_author_falls_back_to_id_when_name_unknown(tmp_path):
    events = []
    # Name resolves to the stringified id (a failed lookup) -> just the id.
    d = _downloader([_msg(1, 55)], {})
    d._progress_sink = events.append
    args = SimpleNamespace(chat="@c", output="", until=None, from_date=None, media=True)

    await list_media_files(d, args, tmp_path)

    entry = next(e for e in events if e.get("type") == "file_entry")
    assert entry["author"] == "55"


@pytest.mark.asyncio
async def test_author_resolved_once_per_sender(tmp_path):
    events = []
    # Two messages from the same sender -> a single resolution call.
    d = _downloader([_msg(1, 7), _msg(2, 7)], {7: "Solo"})
    d._progress_sink = events.append
    args = SimpleNamespace(chat="@c", output="", until=None, from_date=None, media=True)

    await list_media_files(d, args, tmp_path)

    assert d._get_peer_display_name.await_count == 1
