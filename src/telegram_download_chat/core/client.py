"""Telethon client that says why it gave up on a request."""

from __future__ import annotations

from telethon import TelegramClient, errors

#: What Telethon retries by itself, sleeping in between.
_RETRIED = (
    errors.ServerError,
    errors.RpcCallFailError,
    errors.RpcMcgetFailError,
    errors.InterdcCallErrorError,
    errors.InterdcCallRichErrorError,
    errors.TimedOutError,
)
_WAITS = (
    errors.FloodWaitError,
    errors.FloodPremiumWaitError,
    errors.SlowModeWaitError,
    errors.FloodTestPhoneWaitError,
)


class ReasonedTelegramClient(TelegramClient):
    """Adds the cause to "Request was unsuccessful N time(s)".

    Telethon can raise the last error itself, but callers here treat a wait
    error as "sleep and try again", which would repeat the whole retry cycle.
    So this stays a ``ValueError``, with the cause in its text.
    """

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("raise_last_call_error", True)
        super().__init__(*args, **kwargs)

    async def _call(self, *args, **kwargs):
        try:
            return await super()._call(*args, **kwargs)
        except _RETRIED as e:
            raise self._gave_up(e) from e
        except _WAITS as e:
            if e.seconds > self.flood_sleep_threshold:
                raise  # too long to sleep through: the caller decides
            raise self._gave_up(e) from e

    @staticmethod
    def _gave_up(e: Exception) -> ValueError:
        return ValueError(
            f"Request was unsuccessful after retries: {type(e).__name__}: {e}"
        )
