import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from telethon.errors import ChatIdInvalidError
from telethon.tl.types import Channel, Chat, User

from ..paths import get_app_dir
from .auth_utils import TelegramAuth
from .log_files import mask_phone


def is_network_error(e: BaseException) -> bool:
    """Whether an exception indicates a dropped/unreachable network.

    ConnectionError covers Telethon's disconnections; OSError covers raw
    socket failures (WinError 10054/10065, unreachable host, DNS).
    TimeoutError-flavored errors surface when the link silently dies.
    """
    import asyncio

    return isinstance(e, (ConnectionError, asyncio.TimeoutError, TimeoutError)) or (
        isinstance(e, OSError) and not isinstance(e, PermissionError)
    )


class AuthMixin:
    #: Longest single wait between reconnection attempts.
    _RECONNECT_MAX_DELAY = 60.0

    async def ensure_connected(self, context: str = "") -> bool:
        """Wait (indefinitely, with exponential backoff) until reconnected.

        Called by the download paths when a request dies with a network error
        so a dropped connection pauses the run instead of failing it. Returns
        True once the client is connected again; returns False only when a
        user stop was requested while waiting (the caller should abort).
        """
        import asyncio

        delay = 1.0
        attempt = 0
        while True:
            # Honor a user stop while offline — don't block the stop button.
            checker = getattr(self, "_check_stop_signal", None)
            if checker is not None and checker() is not None:
                self.logger.info("Stop requested while waiting for the network")
                return False
            try:
                if self.client and self.client.is_connected():
                    if attempt:
                        self.logger.info(
                            "Reconnected to Telegram%s after %d attempt(s)",
                            f" ({context})" if context else "",
                            attempt,
                        )
                    return True
                if self.client:
                    await self.client.connect()
                    if self.client.is_connected():
                        self.logger.info(
                            "Reconnected to Telegram%s after %d attempt(s)",
                            f" ({context})" if context else "",
                            attempt + 1,
                        )
                        return True
                    # Still down: fall through to the backoff sleep below —
                    # never spin without waiting.
            except Exception as e:
                self.logger.debug("Reconnect attempt failed: %s", e)
            attempt += 1
            self.logger.warning(
                "Network connection lost%s — retrying in %.0fs (attempt %d)",
                f" ({context})" if context else "",
                delay,
                attempt,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._RECONNECT_MAX_DELAY)

    @staticmethod
    def _is_network_error(e: BaseException) -> bool:
        """Whether an exception indicates a dropped/unreachable network."""
        return is_network_error(e)

    async def connect(
        self,
        phone: str = None,
        code: str = None,
        password: str = None,
        *,
        cli: bool = False,
    ):
        """Connect to Telegram using the configured API credentials."""
        from telethon.errors import ApiIdInvalidError, PhoneNumberInvalidError

        if self.client and await self.client.is_user_authorized():
            return

        settings = self.config.get("settings", {})
        api_id = settings.get("api_id")
        api_hash = settings.get("api_hash")
        if phone is None:
            phone = settings.get("phone")

        session_file = str(get_app_dir() / "session.session")
        request_delay = settings.get("request_delay", 1)
        request_retries = settings.get("max_retries", 5)

        if not api_id or not api_hash:
            error_msg = (
                "API ID or API Hash not found in config. Please check your config file."
            )
            self.logger.error(error_msg)
            raise ValueError(error_msg)

        self.logger.debug(f"Connecting to Telegram with API ID: {api_id}")
        self.logger.debug(f"Session file: {session_file}")

        proxy_url = settings.get("proxy_url") or None

        try:
            self.telegram_auth = TelegramAuth(
                api_id=int(api_id),
                api_hash=api_hash,
                session_path=Path(session_file),
                proxy_url=proxy_url,
            )

            await self.telegram_auth.initialize()
            self.client = self.telegram_auth.client
            is_authorized = self.telegram_auth.is_authenticated()
            self.logger.debug(
                f"Connection status: is_authorized={is_authorized}, phone={mask_phone(phone)}"
            )

            if cli and not is_authorized:
                self.logger.info("No session found, starting interactive login")
                await self.client.start()
                self.telegram_auth._is_authenticated = True
                is_authorized = True

            if phone and not code and not is_authorized:
                self.phone_code_hash = await self.telegram_auth.request_code(phone)
                return

            if phone and code and not is_authorized:
                await self.telegram_auth.sign_in(
                    phone,
                    code,
                    password,
                    phone_code_hash=getattr(self, "phone_code_hash", None),
                )
            else:
                self.logger.debug("Using existing session")

            await self._fetch_self_info()
            return True

        except ApiIdInvalidError as e:
            error_msg = "Invalid API ID or API Hash. Please check your credentials."
            self.logger.error(error_msg)
            raise ValueError(error_msg) from e
        except PhoneNumberInvalidError as e:
            error_msg = f"Invalid phone number: {mask_phone(phone)}. Please check your phone number."
            self.logger.error(error_msg)
            raise ValueError(error_msg) from e
        except ValueError as e:
            # A session file written by a newer Telethon (e.g. schema v8 with the
            # tmp_auth_key column) cannot be read by an older installed Telethon,
            # which unpacks `select * from sessions` into the wrong number of
            # targets and raises "too many values to unpack". Turn the cryptic
            # error into an actionable one instead of a generic connect failure.
            if "too many values to unpack" in str(e):
                error_msg = (
                    "Your Telegram session was created by a newer version of "
                    "Telethon than the one installed. Upgrade it with: "
                    "pip install -U 'telethon>=1.43.0'"
                )
                self.logger.error(error_msg)
                if hasattr(self, "client") and self.client:
                    await self.client.disconnect()
                raise RuntimeError(error_msg) from e
            raise
        except Exception as e:
            error_msg = f"Failed to connect to Telegram: {str(e)}"
            self.logger.error(error_msg)
            if hasattr(self, "client") and self.client:
                await self.client.disconnect()
            raise RuntimeError(error_msg) from e

    async def _fetch_self_info(self) -> None:
        self.logger.debug("Retrieving current user via get_me()")
        me = await self.client.get_me()
        self.logger.debug(f"get_me returned: {me}")
        if not me:
            raise RuntimeError("Failed to get current user after authentication")

        self._self_id = getattr(me, "id", None)
        first = getattr(me, "first_name", None)
        last = getattr(me, "last_name", None)
        name_parts = []
        if isinstance(first, str):
            name_parts.append(first)
        if isinstance(last, str):
            name_parts.append(last)
        self._self_name = " ".join(name_parts).strip() or (
            getattr(me, "username", None) or getattr(me, "phone", "")
        )

        self.logger.info(
            f"Successfully connected as {me.username or mask_phone(me.phone)}"
        )

    async def close(self) -> None:
        if self.client and self.client.is_connected():
            await self.client.disconnect()
            self.client = None

    async def list_folders(self):
        from telethon import functions, types

        if not self.client or not self.client.is_connected():
            await self.connect()

        result = await self.client(functions.messages.GetDialogFiltersRequest())

        folders = []
        for f in result.filters:
            if isinstance(f, types.DialogFilter):
                folders.append(f)

        return folders
