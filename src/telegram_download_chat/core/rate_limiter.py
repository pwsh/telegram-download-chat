"""Async token-bucket rate limiter for download bandwidth control.

One limiter instance is shared across all concurrent download tasks of a run,
so the configured rate bounds the *total* transfer speed, not per-file speed.
The bucket may go negative (debt): a task that just received a large chunk
sleeps off the debt before the next chunk is requested, which keeps the
long-run average at the configured rate without splitting chunks.
"""

from __future__ import annotations

import asyncio
import time


class RateLimiter:
    """Token-bucket limiter; ``acquire(n)`` delays to keep n-bytes/sec ≤ rate."""

    def __init__(self, rate_bytes_per_sec: float, burst_bytes: float = None) -> None:
        """
        Args:
            rate_bytes_per_sec: Sustained rate; <= 0 disables limiting.
            burst_bytes: Bucket capacity (default: one second of rate, at
                least 256 KB so single MTProto chunks never stall forever).
        """
        self.rate = float(rate_bytes_per_sec)
        self.capacity = float(
            burst_bytes if burst_bytes is not None else max(self.rate, 256 * 1024)
        )
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, nbytes: int) -> None:
        """Account ``nbytes`` of transfer, sleeping to honor the rate."""
        if self.rate <= 0 or nbytes <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            self._tokens = min(
                self.capacity, self._tokens + (now - self._updated) * self.rate
            )
            self._updated = now
            self._tokens -= nbytes
            wait = -self._tokens / self.rate if self._tokens < 0 else 0.0
        if wait > 0:
            await asyncio.sleep(wait)

    def throttle_callback(self):
        """An async Telethon ``progress_callback`` that enforces this limit.

        Telethon (and our parallel downloader) invoke the callback with the
        cumulative byte count after each chunk and await it when it returns a
        coroutine, so awaiting the limiter inside the callback paces the
        download loop itself.
        """
        last = 0

        async def _callback(current: int, total: int) -> None:
            nonlocal last
            delta = current - last
            last = current
            await self.acquire(delta)

        return _callback
