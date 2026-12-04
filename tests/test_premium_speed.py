"""Premium download-speed defaults: 8 parallel connections per file for
Premium accounts (matching Telegram Desktop's in-flight request depth) and
512 KB GetFile parts instead of Telethon's 128 KB default."""

from unittest.mock import MagicMock

from telegram_download_chat.core.fast_download import ParallelTransferrer
from telegram_download_chat.core.media import MediaMixin


def _mixin(premium: bool, settings: dict | None = None):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": settings or {}}
    d._premium_checked = True
    d._is_premium = premium
    return d


def test_premium_defaults_to_8_connections():
    enabled, connections, _ = _mixin(True)._resolve_fast_download_settings()
    assert enabled and connections == 8


def test_non_premium_defaults_to_2_connections():
    enabled, connections, _ = _mixin(False)._resolve_fast_download_settings()
    assert enabled and connections == 2


def test_explicit_connection_setting_wins_over_premium():
    d = _mixin(True, {"media_parallel_connections": 3})
    assert d._resolve_fast_download_settings()[1] == 3


def test_premium_detection_invalidates_cached_settings():
    import asyncio
    from unittest.mock import AsyncMock

    d = _mixin(False)
    d._premium_checked = False
    assert d._resolve_fast_download_settings()[1] == 2  # cached pre-detection
    me = MagicMock()
    me.premium = True
    d.client = MagicMock()
    d.client.get_me = AsyncMock(return_value=me)
    asyncio.run(d._detect_premium_once())
    # The cache was invalidated, so the count now reflects Premium.
    assert d._resolve_fast_download_settings()[1] == 8


def test_parallel_part_size_defaults_to_512kb():
    # download() computes the part size before any network activity; drive it
    # one step and inspect the logged/derived values via the generator setup.
    import asyncio
    import math

    client = MagicMock()
    client.session.dc_id = 2
    client.session.auth_key = object()

    captured = {}

    async def run():
        t = ParallelTransferrer(client)  # needs a running event loop

        async def fake_init(connection_count, file, part_count, part_size):
            captured["connections"] = connection_count
            captured["part_size"] = part_size
            captured["part_count"] = part_count
            raise RuntimeError("stop before network")

        t._init_download = fake_init
        gen = t.download(MagicMock(), file_size=50 * 1024 * 1024, connection_count=8)
        try:
            await gen.__anext__()
        except RuntimeError:
            pass

    asyncio.run(run())
    assert captured["part_size"] == 512 * 1024  # was 128 KB via Telethon default
    assert captured["part_count"] == math.ceil(50 * 1024 * 1024 / (512 * 1024))
    assert captured["connections"] == 8


def test_sender_pool_reuses_and_discards():
    import asyncio

    from telegram_download_chat.core.fast_download import SenderPool

    async def run():
        client = MagicMock()
        client.session.dc_id = 2
        pool = SenderPool(client)
        created = []

        async def fake_create(dc_id):
            s = MagicMock()
            created.append(s)
            return s

        pool._create = fake_create

        # First acquire creates; release + acquire reuses the same sender.
        s1 = await pool.acquire(2)
        await pool.release(2, [s1])
        s2 = await pool.acquire(2)
        assert s2 is s1
        assert len(created) == 1

        # A discarded sender is not returned again.
        async def fake_disc(senders):
            fake_disc.called = list(senders)

        pool._disconnect_all = fake_disc
        await pool.discard([s2])
        s3 = await pool.acquire(2)
        assert s3 is not s2
        assert len(created) == 2

    asyncio.run(run())


def test_transferrer_returns_senders_to_pool_on_success():
    import asyncio

    from telegram_download_chat.core.fast_download import (
        ParallelTransferrer,
        SenderPool,
    )

    async def run():
        client = MagicMock()
        client.session.dc_id = 2
        client.session.auth_key = object()
        pool = SenderPool(client)
        released = {}

        async def fake_release(dc_id, senders):
            released[dc_id] = senders

        pool.release = fake_release
        t = ParallelTransferrer(client, pool=pool)
        raw = MagicMock()
        ds = MagicMock()
        ds.sender = raw
        t.senders = [ds]
        await t._cleanup()
        assert released[2] == [raw]

        # Failure path: discarded, not released.
        discarded = {}

        async def fake_discard(senders):
            discarded["s"] = senders

        pool.discard = fake_discard
        t2 = ParallelTransferrer(client, pool=pool)
        t2.senders = [ds]
        t2._failed = True
        await t2._cleanup()
        assert discarded["s"] == [raw]

    asyncio.run(run())


def test_describe_telegram_error_includes_rpc_code():
    from telegram_download_chat.core.fast_download import describe_telegram_error

    class FakeRpc(Exception):
        code = 400
        message = "AUTH_BYTES_INVALID"

        def __str__(self):
            return "The provided authorization is invalid"

    text = describe_telegram_error(FakeRpc())
    assert "FakeRpc" in text
    assert "400" in text and "AUTH_BYTES_INVALID" in text
    assert "provided authorization" in text

    # Plain exceptions still get the class name.
    assert describe_telegram_error(ValueError("x")).startswith("ValueError")


def test_sender_pool_serializes_cross_dc_auth():
    """Concurrent first-time creates for the same foreign DC must do the
    export/import auth dance exactly once — the losers reuse the cached key
    (the race answered with 400 AUTH_BYTES_INVALID before)."""
    import asyncio

    from telegram_download_chat.core.fast_download import SenderPool

    async def run():
        client = MagicMock()
        client.session.dc_id = 2  # home DC differs from the target DC 4
        client.session.auth_key = object()
        pool = SenderPool(client)
        auth_dances = {"n": 0}

        async def fake_create(dc_id):
            # Simulate the locked section of _create: only the first caller
            # does the export/import; later callers see the cached key.
            async with pool._get_auth_lock(dc_id):
                if pool._auth.get(dc_id) is None:
                    auth_dances["n"] += 1
                    await asyncio.sleep(0)  # let the other task try to race
                    pool._auth[dc_id] = object()
            return MagicMock()

        pool._create = fake_create
        await asyncio.gather(pool.acquire(4), pool.acquire(4), pool.acquire(4))
        assert auth_dances["n"] == 1  # one auth dance, not three

    asyncio.run(run())


def test_streaming_download_reassembles_in_order():
    """Senders pump continuously (no lock-step rounds); chunks arriving out
    of order are reassembled into file order by the reorder buffer."""
    import asyncio

    from telegram_download_chat.core.fast_download import ParallelTransferrer

    async def run():
        client = MagicMock()
        client.session.dc_id = 2
        client.session.auth_key = object()
        t = ParallelTransferrer(client)

        class FakeSender:
            """Yields its strided parts with a per-sender delay so a slow
            sender's parts arrive after its siblings' later parts."""

            def __init__(self, index, parts, delay):
                self.parts = list(parts)
                self.delay = delay

            async def next(self):
                if not self.parts:
                    return None
                await asyncio.sleep(self.delay)
                return self.parts.pop(0)

            async def disconnect(self):
                return None

        # 2 senders, 4 parts: sender0 -> parts 0, 2 (slow); sender1 -> 1, 3.
        async def fake_init(connections, file, part_count, part_size):
            t.senders = [
                FakeSender(0, [b"part0", b"part2"], delay=0.05),
                FakeSender(1, [b"part1", b"part3"], delay=0.0),
            ]

        t._init_download = fake_init
        chunks = []
        async for chunk in t.download(
            MagicMock(), file_size=4 * 1024, part_size_kb=1, connection_count=2
        ):
            chunks.append(chunk)
        assert chunks == [b"part0", b"part1", b"part2", b"part3"]

    asyncio.run(run())
