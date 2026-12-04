"""Parallel multi-connection media downloader.

Adapted from painor's FastTelethon gist
(https://gist.github.com/painor/7e74de80ae0c819d3e9abcf9989a8dd6),
which is itself derived from mautrix-telegram's parallel_file_transfer.py
(Copyright 2021 Tulir Asokan, MIT License).

Only the download path is kept, with added FloodWait retry handling so a
brief throttle on one connection does not abort the whole file. The public
entry point is :func:`download_file`.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import sys
from typing import AsyncGenerator, BinaryIO, List, Optional, Union

from telethon import TelegramClient, utils
from telethon.crypto import AuthKey
from telethon.errors import FloodWaitError
from telethon.network import MTProtoSender
from telethon.tl.alltlobjects import LAYER
from telethon.tl.functions import InvokeWithLayerRequest
from telethon.tl.functions.auth import (
    ExportAuthorizationRequest,
    ImportAuthorizationRequest,
)
from telethon.tl.functions.upload import GetFileRequest
from telethon.tl.types import (
    Document,
    InputDocumentFileLocation,
    InputFileLocation,
    InputPeerPhotoFileLocation,
    InputPhotoFileLocation,
)

log = logging.getLogger(__name__)


def describe_telegram_error(e: BaseException) -> str:
    """Technical one-liner for an error from Telegram.

    Includes the exception class, the RPC error code and canonical name when
    present (e.g. ``AuthBytesInvalidError [400 AUTH_BYTES_INVALID]``), and the
    human-readable text — so logs identify the actual server response instead
    of a paraphrase.
    """
    name = type(e).__name__
    code = getattr(e, "code", None)
    rpc_name = getattr(e, "message", None)
    if code or rpc_name:
        detail = " ".join(str(p) for p in (code, rpc_name) if p)
        return f"{name} [{detail}]: {e}"
    return f"{name}: {e}"


TypeLocation = Union[
    Document,
    InputDocumentFileLocation,
    InputPeerPhotoFileLocation,
    InputFileLocation,
    InputPhotoFileLocation,
]

# Hard ceiling on a single FloodWait. If Telegram asks us to wait longer than
# this on one chunk we bail out and let the caller fall back to the standard
# downloader rather than blocking the whole run.
_MAX_FLOOD_WAIT_SECONDS = 30

# If a single chunk request hasn't returned in this long, treat the parallel
# path as stalled (Telegram likely closed the auxiliary socket and Telethon's
# reconnect loop is spinning on the AttributeError race in 1.34). The caller
# falls back to the single-stream downloader.
_CHUNK_TIMEOUT_SECONDS = 60

# Opening one auxiliary connection (connect + cross-DC authorization) has no
# timeout of its own in Telethon.
_CONNECT_TIMEOUT_SECONDS = 90

# Hard ceiling on how long we wait for auxiliary senders to disconnect during
# cleanup. Stuck reconnect loops can keep `sender.disconnect()` pending forever;
# we'd rather orphan the tasks than freeze the process.
_CLEANUP_TIMEOUT_SECONDS = 10


class FastDownloadStalled(Exception):
    """Raised when a parallel-chunk request stalls past `_CHUNK_TIMEOUT_SECONDS`."""


class _ReconnectAttrErrorFilter(logging.Filter):
    """Drop Telethon's noisy reconnect-AttributeError tracebacks.

    Telethon 1.34 has a race where MTProtoSender._reconnect calls
    `await self._connection.connect(...)` after `_connection` was nulled by a
    concurrent disconnect, raising AttributeError. The reconnect loop catches
    and retries forever, flooding the log. We can't fix Telethon from here, but
    we can stop the spam — and log a single concise warning the first time it
    happens so a real failure is still visible.
    """

    def __init__(self) -> None:
        super().__init__()
        self.warned = False

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if not msg.startswith("Unexpected exception reconnecting on attempt"):
            return True
        exc_info = record.exc_info
        if not exc_info or not isinstance(exc_info[1], AttributeError):
            return True
        if "'NoneType' object has no attribute 'connect'" not in str(exc_info[1]):
            return True
        if not self.warned:
            self.warned = True
            log.warning(
                "Telegram closed an auxiliary parallel-download connection; "
                "Telethon's reconnect loop is racing — falling back to "
                "single-stream downloader if the file stalls."
            )
        return False


class _ServerClosedRewriteFilter(logging.Filter):
    """Rewrite Telethon's alarming "Server closed the connection: …" warnings.

    During parallel media downloads Telegram routinely drops auxiliary sockets
    as a throttling signal (e.g. "0 bytes read on a total of 8 expected bytes",
    "Connection reset by peer"). Telethon logs each at WARNING from
    `telethon.network.connection.connection`, which reads like a hard failure.
    We replace the wording in place with a clearer message — and rate-limit it
    to one line per window (heavy throttling produced hundreds of identical
    lines), reporting how many were suppressed.
    """

    #: Minimum seconds between emitted rate-limit lines.
    _WINDOW_SECONDS = 15.0

    def __init__(self) -> None:
        super().__init__()
        self._last_emit = 0.0
        self._suppressed = 0

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.getMessage().startswith("Server closed the connection:"):
            return True
        import time

        now = time.monotonic()
        if now - self._last_emit < self._WINDOW_SECONDS:
            self._suppressed += 1
            return False
        suffix = (
            f" ({self._suppressed} similar in the last "
            f"{int(self._WINDOW_SECONDS)}s)"
            if self._suppressed
            else ""
        )
        self._last_emit = now
        self._suppressed = 0
        record.msg = f"Rate limited by Telegram, retrying…{suffix}"
        record.args = ()
        return True


class _SecurityErrorFilter(logging.Filter):
    """Drop Telethon's "Security error … wrong session ID" spam.

    When Telegram throttles the cross-DC parallel senders, replies arrive
    tagged with a session ID that no longer matches, and Telethon logs
    "Security error while unpacking a received message: …" at WARNING from
    `telethon.network.mtprotosender` for every dropped packet — hundreds of
    lines during a heavily-throttled run. The packets are retried internally,
    so the noise is harmless. We suppress it, emitting one concise warning the
    first time so a genuine problem stays visible.
    """

    def __init__(self) -> None:
        super().__init__()
        self.warned = False

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        # Telethon prefixes several distinct security errors identically
        # (invalid auth key / msg_key / msg_id, too many ignored messages…).
        # Only the "wrong session ID" variant is the harmless throttling spam;
        # let every other security error through so real problems stay visible.
        if not (
            message.startswith("Security error while unpacking a received message")
            and "wrong session ID" in message
        ):
            return True
        if not self.warned:
            self.warned = True
            log.warning(
                "Telegram is throttling the parallel-download senders "
                "(wrong session ID on replies); suppressing further "
                "security-error noise."
            )
        return False


class _AuthKeyRetryRewriteFilter(logging.Filter):
    """Rewrite Telethon's "Attempt N at new auth_key failed: …" warnings.

    When the parallel downloader opens auxiliary connections, the auth-key
    handshake can fail transiently (especially while Telegram is throttling
    the account). Telethon retries automatically, but the raw message reads
    like a login problem. Rewrite it in place with a clearer explanation.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if msg.startswith("Attempt") and "at new auth_key failed" in msg:
            record.msg = (
                "Telegram refused an extra download connection (%s) — this is "
                "temporary throttling, retrying automatically…"
            )
            record.args = (record.args[-1],) if record.args else ()
        return True


class _OrphanedTaskNoiseFilter(logging.Filter):
    """Quiet asyncio's "Task was destroyed but it is pending!" for Telethon tasks.

    When Telegram stalls an auxiliary download socket, cleanup abandons it
    after a timeout rather than freezing the run. asyncio then reports the
    abandoned network tasks as destroyed-while-pending at ERROR level, which
    looks like a crash but is expected. Suppress those specific records,
    logging one concise explanation the first time.
    """

    def __init__(self) -> None:
        super().__init__()
        self.warned = False

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "Task was destroyed but it is pending" not in msg:
            return True
        if "telethon" not in msg:
            return True
        if not self.warned:
            self.warned = True
            log.info(
                "Discarded stalled Telegram connection task(s) during cleanup "
                "(harmless; Telegram closed the socket while throttling)."
            )
        return False


#: Senders abandoned after a cleanup timeout. Holding references keeps their
#: pending network tasks from being garbage-collected mid-run, which would
#: spray "Task was destroyed but it is pending!" / "coroutine ignored
#: GeneratorExit" noise into the log.
_ORPHANED_SENDERS: List["DownloadSender"] = []


def _make_unraisable_hook(previous):
    """Wrap ``sys.unraisablehook`` to drop Telethon GeneratorExit noise.

    When throttled connection coroutines are garbage-collected mid-teardown,
    Python prints "Exception ignored while closing generator … RuntimeError:
    coroutine ignored GeneratorExit" tracebacks via the unraisable hook (not
    the logging system, so log filters can't catch them). They are a known
    harmless consequence of abandoning stalled sockets; everything else is
    passed through to the previous hook untouched.
    """

    def hook(unraisable):
        exc = unraisable.exc_value
        obj_repr = repr(unraisable.object)
        # Coroutine reprs show only the qualname (e.g. "<coroutine object
        # Connection._recv_loop at 0x…>"), so match Telethon's network-loop
        # names too, not just module paths.
        telethon_owned = any(
            marker in obj_repr
            for marker in (
                "telethon",
                "fast_download",
                "Connection._recv_loop",
                "Connection._send_loop",
                "MTProtoSender",
            )
        )
        if (
            isinstance(exc, RuntimeError)
            and "coroutine ignored GeneratorExit" in str(exc)
            and telethon_owned
        ):
            log.debug("Suppressed GeneratorExit teardown noise from %s", obj_repr)
            return
        previous(unraisable)

    return hook


_LOG_FILTERS_INSTALLED = False


def install_telethon_log_filters() -> None:
    """Install the Telethon/asyncio log-noise filters process-wide, once.

    These rewrite or suppress messages that read like hard failures but are
    routine Telegram throttling signals during parallel downloads. Installed
    for the whole process (not per download) so noise emitted between
    transfers is covered too.
    """
    global _LOG_FILTERS_INSTALLED
    if _LOG_FILTERS_INSTALLED:
        return
    _LOG_FILTERS_INSTALLED = True
    for logger_name, filter_factory in (
        ("telethon.network.mtprotosender", _ReconnectAttrErrorFilter),
        ("telethon.network.mtprotosender", _SecurityErrorFilter),
        ("telethon.network.mtprotosender", _AuthKeyRetryRewriteFilter),
        ("telethon.network.connection.connection", _ServerClosedRewriteFilter),
        ("asyncio", _OrphanedTaskNoiseFilter),
    ):
        logging.getLogger(logger_name).addFilter(filter_factory())
    # GeneratorExit teardown tracebacks bypass logging entirely.
    sys.unraisablehook = _make_unraisable_hook(sys.unraisablehook)


class DownloadSender:
    """One MTProtoSender pulling a strided slice of a single file."""

    def __init__(
        self,
        client: TelegramClient,
        sender: MTProtoSender,
        file: TypeLocation,
        offset: int,
        limit: int,
        stride: int,
        count: int,
        max_retries: int = 3,
    ) -> None:
        self.client = client
        self.sender = sender
        self.request = GetFileRequest(file, offset=offset, limit=limit)
        self.stride = stride
        self.remaining = count
        self.max_retries = max_retries

    async def next(self) -> Optional[bytes]:
        if not self.remaining:
            return None
        attempt = 0
        while True:
            try:
                result = await asyncio.wait_for(
                    self.client._call(self.sender, self.request),
                    timeout=_CHUNK_TIMEOUT_SECONDS,
                )
                break
            except asyncio.TimeoutError as e:
                raise FastDownloadStalled(
                    f"Parallel chunk request exceeded {_CHUNK_TIMEOUT_SECONDS}s"
                ) from e
            except FloodWaitError as e:
                attempt += 1
                if e.seconds > _MAX_FLOOD_WAIT_SECONDS or attempt > self.max_retries:
                    raise
                log.debug(
                    "FloodWait %ss on parallel chunk (attempt %d/%d), sleeping",
                    e.seconds,
                    attempt,
                    self.max_retries,
                )
                await asyncio.sleep(e.seconds)
        self.remaining -= 1
        self.request.offset += self.stride
        return result.bytes

    def disconnect(self):
        return self.sender.disconnect()


class SenderPool:
    """Reusable per-DC MTProtoSenders shared across a whole media run.

    Telegram rate-limits *connection establishment* far more aggressively
    than steady-state transfer — creating and tearing down N senders for
    every single file (hundreds of files → thousands of handshakes) is what
    triggers stalled sockets and refused auxiliary connections. Telegram
    Desktop avoids this by keeping persistent sessions per DC; this pool does
    the same: senders are created on demand, returned after each file, and
    reused for the next file on that DC. Broken senders are discarded rather
    than returned.
    """

    def __init__(self, client: TelegramClient) -> None:
        self.client = client
        self._free: dict = {}  # dc_id -> [MTProtoSender]
        self._auth: dict = {}  # dc_id -> AuthKey (exported cross-DC auth)
        self._lock: Optional[asyncio.Lock] = None
        self._auth_locks: dict = {}  # dc_id -> asyncio.Lock (cross-DC auth)

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _get_auth_lock(self, dc_id: int) -> asyncio.Lock:
        lock = self._auth_locks.get(dc_id)
        if lock is None:
            lock = self._auth_locks[dc_id] = asyncio.Lock()
        return lock

    async def acquire(self, dc_id: int) -> MTProtoSender:
        """A connected sender for ``dc_id`` — pooled if available, else new."""
        async with self._get_lock():
            free = self._free.get(dc_id) or []
            if free:
                return free.pop()
        try:
            return await asyncio.wait_for(
                self._create(dc_id), timeout=_CONNECT_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError as e:
            raise FastDownloadStalled(
                f"Opening a connection exceeded {_CONNECT_TIMEOUT_SECONDS}s"
            ) from e

    async def _create(self, dc_id: int) -> MTProtoSender:
        home = self.client.session.dc_id == dc_id
        auth_key = self.client.session.auth_key if home else self._auth.get(dc_id)
        dc = await self.client._get_dc(dc_id)
        sender = MTProtoSender(auth_key, loggers=self.client._log)
        await sender.connect(
            self.client._connection(
                dc.ip_address,
                dc.port,
                dc.id,
                loggers=self.client._log,
                proxy=self.client._proxy,
            )
        )
        if auth_key is None:
            # Cross-DC authorization must be strictly serialized per DC:
            # ExportAuthorization + the shared client._init_request.query
            # mutation race when several files start concurrently, and
            # Telegram answers the losers with 400 AUTH_BYTES_INVALID ("The
            # provided authorization is invalid") — previously mislabelled as
            # rate limiting. The first creator imports and caches the DC auth
            # key; everyone else reuses it.
            async with self._get_auth_lock(dc_id):
                cached = self._auth.get(dc_id)
                if cached is not None:
                    # Another task finished the auth dance while we waited —
                    # reconnect this sender with the now-known key.
                    await sender.disconnect()
                    sender = MTProtoSender(cached, loggers=self.client._log)
                    await sender.connect(
                        self.client._connection(
                            dc.ip_address,
                            dc.port,
                            dc.id,
                            loggers=self.client._log,
                            proxy=self.client._proxy,
                        )
                    )
                else:
                    log.debug("Exporting auth to DC %d for parallel download", dc_id)
                    # Telethon's own downloader (small files) exports under
                    # this lock; sharing it keeps the two from invalidating
                    # each other's authorization.
                    lock = getattr(self.client, "_borrow_sender_lock", None)
                    if not isinstance(lock, asyncio.Lock):
                        lock = asyncio.Lock()
                    try:
                        async with lock:
                            auth = await self.client(ExportAuthorizationRequest(dc_id))
                            self.client._init_request.query = (
                                ImportAuthorizationRequest(id=auth.id, bytes=auth.bytes)
                            )
                            req = InvokeWithLayerRequest(
                                LAYER, self.client._init_request
                            )
                            await sender.send(req)
                    except BaseException:
                        await self._disconnect_all([sender])
                        raise
                    self._auth[dc_id] = sender.auth_key
        return sender

    async def release(self, dc_id: int, senders: List[MTProtoSender]) -> None:
        """Return healthy senders to the pool for reuse."""
        async with self._get_lock():
            self._free.setdefault(dc_id, []).extend(senders)

    @staticmethod
    async def _disconnect_all(senders: List[MTProtoSender]) -> None:
        if not senders:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    *[s.disconnect() for s in senders], return_exceptions=True
                ),
                timeout=_CLEANUP_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            # Telegram stalls sockets while throttling; cancel the loops so
            # the tasks don't dump "Task was destroyed" noise later.
            for s in senders:
                for handle_name in ("_send_loop_handle", "_recv_loop_handle"):
                    task = getattr(s, handle_name, None)
                    if task is not None and not task.done():
                        task.cancel()

    async def discard(self, senders: List[MTProtoSender]) -> None:
        """Disconnect senders that hit an error (do not reuse them)."""
        await self._disconnect_all(senders)

    async def close(self) -> None:
        """Disconnect every pooled sender (end of the media run)."""
        async with self._get_lock():
            senders = [s for lst in self._free.values() for s in lst]
            self._free = {}
        await self._disconnect_all(senders)


class ParallelTransferrer:
    """Spawns N MTProtoSenders against one DC and yields chunks in order."""

    def __init__(
        self,
        client: TelegramClient,
        dc_id: Optional[int] = None,
        pool: Optional[SenderPool] = None,
    ) -> None:
        self.client = client
        self.loop = asyncio.get_event_loop()
        self.dc_id: int = dc_id or client.session.dc_id
        # Reuse the existing auth key only when the file lives in the user's home DC.
        self.auth_key: Optional[AuthKey] = (
            None if dc_id and client.session.dc_id != dc_id else client.session.auth_key
        )
        self.senders: Optional[List[DownloadSender]] = None
        self.pool = pool
        self._failed = False

    def _install_log_filter(self) -> None:
        # Process-wide, one-time install (see install_telethon_log_filters).
        install_telethon_log_filters()

    async def _cleanup(self) -> None:
        if not self.senders:
            return
        # Clean completion with a pool: return the raw senders for the next
        # file instead of tearing the connections down (connection churn is
        # what triggers Telegram's throttling). On failure they are discarded
        # below — a stalled socket must not be reused.
        pool = getattr(self, "pool", None)
        if pool is not None:
            raw = [ds.sender for ds in self.senders]
            self.senders = None
            if getattr(self, "_failed", False):
                await pool.discard(raw)
            else:
                await pool.release(self.dc_id, raw)
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    *[sender.disconnect() for sender in self.senders],
                    return_exceptions=True,
                ),
                timeout=_CLEANUP_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            log.warning(
                "Telegram did not close %d download connection(s) within %ds "
                "(it stalls sockets while throttling); abandoning them so the "
                "download can continue.",
                len(self.senders),
                _CLEANUP_TIMEOUT_SECONDS,
            )

            # Cancel the abandoned senders' network loops and keep references
            # so their pending tasks aren't GC'd mid-run (which would emit
            # "Task was destroyed but it is pending!" noise).
            def _loop_tasks(download_sender):
                mtsender = getattr(download_sender, "sender", None)
                for handle_name in ("_send_loop_handle", "_recv_loop_handle"):
                    task = getattr(mtsender, handle_name, None)
                    if task is not None:
                        yield task

            for sender in self.senders:
                for task in _loop_tasks(sender):
                    if not task.done():
                        task.cancel()
            # Prune graveyard entries whose tasks have since finished.
            _ORPHANED_SENDERS[:] = [
                s
                for s in _ORPHANED_SENDERS
                if any(not t.done() for t in _loop_tasks(s))
            ]
            _ORPHANED_SENDERS.extend(self.senders)
        self.senders = None

    @staticmethod
    def _get_connection_count(
        file_size: int,
        max_count: int = 8,
        full_size: int = 100 * 1024 * 1024,
    ) -> int:
        if file_size > full_size:
            return max_count
        return max(1, math.ceil((file_size / full_size) * max_count))

    async def _create_sender(self) -> MTProtoSender:
        if self.pool is not None:
            return await self.pool.acquire(self.dc_id)
        dc = await self.client._get_dc(self.dc_id)
        sender = MTProtoSender(self.auth_key, loggers=self.client._log)
        await sender.connect(
            self.client._connection(
                dc.ip_address,
                dc.port,
                dc.id,
                loggers=self.client._log,
                proxy=self.client._proxy,
            )
        )
        if not self.auth_key:
            log.debug("Exporting auth to DC %d for parallel download", self.dc_id)
            auth = await self.client(ExportAuthorizationRequest(self.dc_id))
            self.client._init_request.query = ImportAuthorizationRequest(
                id=auth.id, bytes=auth.bytes
            )
            req = InvokeWithLayerRequest(LAYER, self.client._init_request)
            await sender.send(req)
            self.auth_key = sender.auth_key
        return sender

    async def _create_download_sender(
        self,
        file: TypeLocation,
        index: int,
        part_size: int,
        stride: int,
        part_count: int,
    ) -> DownloadSender:
        return DownloadSender(
            self.client,
            await self._create_sender(),
            file,
            index * part_size,
            part_size,
            stride,
            part_count,
        )

    async def _init_download(
        self,
        connections: int,
        file: TypeLocation,
        part_count: int,
        part_size: int,
    ) -> None:
        minimum, remainder = divmod(part_count, connections)

        def get_part_count() -> int:
            nonlocal remainder
            if remainder > 0:
                remainder -= 1
                return minimum + 1
            return minimum

        # The first sender exports+imports the cross-DC auth, so create it
        # serially before fanning out the rest.
        first = await self._create_download_sender(
            file, 0, part_size, connections * part_size, get_part_count()
        )
        rest = await asyncio.gather(
            *[
                self._create_download_sender(
                    file, i, part_size, connections * part_size, get_part_count()
                )
                for i in range(1, connections)
            ]
        )
        self.senders = [first, *rest]

    async def download(
        self,
        file: TypeLocation,
        file_size: int,
        part_size_kb: Optional[float] = None,
        connection_count: Optional[int] = None,
    ) -> AsyncGenerator[bytes, None]:
        connection_count = connection_count or self._get_connection_count(file_size)
        if part_size_kb is None:
            # Prefer 512 KB parts over Telethon's default (128 KB for files
            # ≤100 MB): each GetFile round-trip moves 4× the data, which is
            # what lets premium accounts approach their bandwidth ceiling.
            # 512 KB satisfies the API constraints (divisible by 4 KB and
            # divides 1 MB evenly), and offsets stay aligned because every
            # sender's offset/stride is a multiple of the part size.
            part_size_kb = max(512, utils.get_appropriated_part_size(file_size))
        part_size = int(part_size_kb) * 1024
        part_count = math.ceil(file_size / part_size)
        # Don't open more connections than there are parts.
        connection_count = max(1, min(connection_count, part_count))
        log.debug(
            "Parallel download: dc=%d connections=%d part_size=%d part_count=%d",
            self.dc_id,
            connection_count,
            part_size,
            part_count,
        )
        self._install_log_filter()
        tasks: List[asyncio.Task] = []
        try:
            await self._init_download(connection_count, file, part_count, part_size)

            # Continuous streaming: every sender pumps its strided parts
            # back-to-back into a bounded queue, and a reorder buffer yields
            # them in file order. This replaces the old lock-step rounds,
            # where all N connections waited for the slowest chunk before any
            # could issue its next request — the barrier (plus the idle gap
            # between rounds) is what capped real-world throughput well below
            # the per-connection ceiling. Now each connection is always busy.
            queue: asyncio.Queue = asyncio.Queue(maxsize=max(2, connection_count) * 2)

            async def pump(index: int, sender: DownloadSender) -> None:
                part_idx = index
                try:
                    while True:
                        data = await sender.next()
                        if not data:
                            break
                        await queue.put((part_idx, data))
                        part_idx += connection_count
                    await queue.put(("done", index))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    # Deliver the failure through the queue so the consumer
                    # re-raises it; the pump task itself ends cleanly (no
                    # "exception never retrieved" warnings).
                    await queue.put(("error", e))

            tasks = [
                self.loop.create_task(pump(i, s)) for i, s in enumerate(self.senders)
            ]

            buffer: dict = {}
            next_part = 0
            done_senders = 0
            while next_part < part_count:
                tag, payload = await queue.get()
                if tag == "error":
                    raise payload
                if tag == "done":
                    done_senders += 1
                    if done_senders == len(tasks) and next_part not in buffer:
                        break  # every sender finished; nothing more is coming
                    continue
                buffer[tag] = payload
                while next_part in buffer:
                    yield buffer.pop(next_part)
                    next_part += 1
        except BaseException:
            # Mark the run failed so _cleanup discards these senders instead
            # of returning a possibly-stalled socket to the pool.
            self._failed = True
            raise
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await self._cleanup()


async def download_file(
    client: TelegramClient,
    location: TypeLocation,
    out: BinaryIO,
    *,
    file_size: Optional[int] = None,
    connection_count: Optional[int] = None,
    progress_callback=None,
    pool: Optional[SenderPool] = None,
) -> BinaryIO:
    """Download `location` to the writable binary stream `out`.

    `location` may be a Telethon `Document`/`Photo` (in which case dc_id and
    size are extracted) or an already-resolved `Input*FileLocation` paired
    with `file_size`. Passing a `SenderPool` reuses connections across files
    (strongly recommended for multi-file runs — connection churn is what
    Telegram throttles hardest).
    """
    size = file_size if file_size is not None else getattr(location, "size", None)
    dc_id, input_location = utils.get_input_location(location)
    if size is None:
        raise ValueError("Cannot parallel-download without a known file size")

    downloader = ParallelTransferrer(client, dc_id, pool=pool)
    async for chunk in downloader.download(
        input_location, size, connection_count=connection_count
    ):
        # Write off the event loop: a synchronous write blocks every socket
        # reader in the process — ruinous when the destination is a network
        # share (SMB latency spikes were serializing ALL concurrent
        # downloads to the speed of the disk).
        await asyncio.to_thread(out.write, chunk)
        if progress_callback:
            r = progress_callback(out.tell(), size)
            if inspect.isawaitable(r):
                await r
    return out
