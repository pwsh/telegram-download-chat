"""Telegram authentication utilities."""

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

from telethon.errors import (
    FloodWaitError,
    PhoneCodeEmptyError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberBannedError,
    PhoneNumberInvalidError,
    PhoneNumberUnoccupiedError,
    RPCError,
    SessionPasswordNeededError,
)

from .client import ReasonedTelegramClient as TelegramClient
from .log_files import mask_phone

logger = logging.getLogger(__name__)


class TelegramAuthError(Exception):
    """Base exception for Telegram authentication errors."""

    pass


class TelegramAuth:
    """Handles Telegram authentication and session management."""

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        session_path: Path,
        proxy_url: Optional[str] = None,
    ):
        """Initialize the Telegram authenticator.

        Args:
            api_id: Telegram API ID
            api_hash: Telegram API hash
            session_path: Path to store the session file
            proxy_url: Optional proxy URL (e.g. socks5://user:pass@host:port)
        """
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_path = str(session_path)
        self.proxy_url = proxy_url
        self.client: Optional[TelegramClient] = None
        self._is_authenticated = False
        self.phone_code_hash: Optional[str] = None

    @staticmethod
    def parse_proxy_url(proxy_url: Optional[str]) -> Optional[dict]:
        """Parse a proxy URL into Telethon proxy parameters.

        Supports socks5, socks4, and http proxy schemes.

        Args:
            proxy_url: Proxy URL string (e.g. socks5://user:pass@host:1080)

        Returns:
            Dict with proxy_type, addr, port, and optionally username/password,
            or None if proxy_url is empty/None.
        """
        if not proxy_url:
            return None

        # Numeric constants compatible with both PySocks and python-socks,
        # and accepted directly by Telethon's _parse_proxy.
        SOCKS5, SOCKS4, HTTP = 2, 1, 3

        parsed = urlparse(proxy_url)
        scheme = parsed.scheme.lower()

        scheme_map = {
            "socks5": SOCKS5,
            "socks4": SOCKS4,
            "http": HTTP,
            "https": HTTP,
        }

        proxy_type = scheme_map.get(scheme)
        if proxy_type is None:
            raise ValueError(
                f"Unsupported proxy scheme: {scheme}. "
                f"Supported: socks5, socks4, http, https"
            )

        if not parsed.hostname:
            sanitized = proxy_url.split("@")[-1] if "@" in proxy_url else proxy_url
            raise ValueError(f"Proxy URL missing hostname: {sanitized}")

        port = parsed.port or (1080 if scheme.startswith("socks") else 8080)

        result = {
            "proxy_type": proxy_type,
            "addr": parsed.hostname,
            "port": port,
        }

        if parsed.username:
            result["username"] = unquote(parsed.username)
        if parsed.password:
            result["password"] = unquote(parsed.password)

        return result

    async def initialize(self) -> None:
        """Initialize the Telegram client."""
        if self.client is None:
            kwargs = {
                "device_model": "Telegram Download Chat",
                "app_version": "0.6.0",
                "system_version": "1.0.0",
                "lang_code": "en",
                "system_lang_code": "en",
            }

            proxy = self.parse_proxy_url(self.proxy_url)
            if proxy:
                try:
                    import python_socks  # noqa: F401
                except ImportError:
                    raise ImportError(
                        "Proxy support requires python-socks[asyncio]. "
                        "Install with: pip install 'python-socks[asyncio]'"
                    )
                kwargs["proxy"] = proxy

            self.client = TelegramClient(
                self.session_path,
                self.api_id,
                self.api_hash,
                **kwargs,
            )
            # The Telethon session is a SQLite file. When another instance (the
            # GUI validating the session, an overlapping scheduled refresh, a
            # still-exiting previous run) has it open, SQLite raises "database
            # is locked". Wait for the lock instead of failing instantly, and
            # retry the connect a few times to ride out a brief overlap.
            self._set_session_busy_timeout(5000)
            await self._connect_with_lock_retry()
            self._is_authenticated = await self.client.is_user_authorized()

    def _set_session_busy_timeout(self, ms: int) -> None:
        """Ask SQLite to wait up to ``ms`` for a lock before erroring.

        Best-effort: reaches into the Telethon SQLite session's connection,
        which may not exist yet on every Telethon version. Failure here is
        harmless — the retry loop still covers a locked session.
        """
        try:
            session = getattr(self.client, "session", None)
            conn = getattr(session, "_conn", None)
            if conn is not None:
                conn.execute(f"PRAGMA busy_timeout = {int(ms)}")
        except Exception:
            pass

    #: Backoff schedule (seconds) for network failures on the initial connect
    #: — roughly three minutes of retries before giving up with a clear error.
    _NETWORK_BACKOFF = (1, 2, 4, 8, 16, 32, 60, 60)

    async def _connect_with_lock_retry(
        self, attempts: int = 5, base_delay: float = 0.6
    ) -> None:
        """Connect, retrying transient failures with backoff.

        Two transient cases are ridden out rather than aborting the run: a
        locked session database (another instance briefly holds the SQLite
        file) and a network outage (no connectivity at launch — retried on
        the :data:`_NETWORK_BACKOFF` schedule before failing with an
        actionable message).
        """
        last_error: Optional[Exception] = None
        network_failures = 0
        attempt = 0
        while True:
            try:
                await self.client.connect()
                if attempt or network_failures:
                    logger.info(
                        "Connected after %d retr%s.",
                        attempt + network_failures,
                        "y" if attempt + network_failures == 1 else "ies",
                    )
                return
            except sqlite3.OperationalError as e:
                if "database is locked" not in str(e).lower():
                    raise
                last_error = e
                attempt += 1
                if attempt >= attempts:
                    raise TelegramAuthError(
                        "The Telegram session file is locked by another "
                        "instance. Close any other running copy of this app "
                        "(including a scheduled refresh or a previous download "
                        "that is still exiting) and try again."
                    ) from last_error
                # Refresh the busy timeout on any connection opened by the
                # failed attempt, then wait a little longer each time.
                self._set_session_busy_timeout(5000)
                wait = base_delay * attempt
                logger.warning(
                    "Session database is locked (another instance is using "
                    "it); retrying in %.1fs (%d/%d).",
                    wait,
                    attempt,
                    attempts,
                )
                await asyncio.sleep(wait)
            except (ConnectionError, asyncio.TimeoutError, TimeoutError, OSError) as e:
                last_error = e
                if network_failures >= len(self._NETWORK_BACKOFF):
                    raise TelegramAuthError(
                        "Could not reach Telegram: the network appears to be "
                        "down (retried for several minutes). Check your "
                        "internet connection and try again."
                    ) from last_error
                wait = self._NETWORK_BACKOFF[network_failures]
                network_failures += 1
                logger.warning(
                    "Network error connecting to Telegram (%s) — retrying in "
                    "%ds (%d/%d).",
                    e,
                    wait,
                    network_failures,
                    len(self._NETWORK_BACKOFF),
                )
                await asyncio.sleep(wait)

    async def request_code(self, phone: str) -> Optional[str]:
        """Request a login code from Telegram.

        Args:
            phone: Phone number in international format (e.g., +1234567890)

        Raises:
            TelegramAuthError: If there's an error requesting the code
        """
        try:
            logger.debug(f"Requesting code for phone: {mask_phone(phone)}")

            # Ensure client is properly initialized
            if not self.client:
                logger.debug("Initializing Telegram client...")
                await self.initialize()

            if not self.client.is_connected():
                logger.debug("Client not connected, connecting...")
                await self.client.connect()

            logger.debug("Sending code request...")
            result = await self.client.send_code_request(phone)
            self.phone_code_hash = getattr(result, "phone_code_hash", None)
            logger.debug(f"Code request sent successfully: {result}")
            return self.phone_code_hash

        except (
            PhoneNumberInvalidError,
            PhoneNumberUnoccupiedError,
            PhoneNumberBannedError,
        ) as e:
            error_msg = f"Invalid phone number: {e}"
            logger.error(error_msg)
            raise TelegramAuthError(error_msg) from e

        except FloodWaitError as e:
            error_msg = f"Too many login attempts. Please wait {e.seconds} seconds before trying again."
            logger.error(error_msg)
            raise TelegramAuthError(error_msg) from e

        except RPCError as e:
            error_msg = f"Telegram API error: {e}"
            logger.error(error_msg)
            raise TelegramAuthError(error_msg) from e

        except Exception as e:
            error_msg = f"Unexpected error requesting code: {e}"
            logger.error(error_msg, exc_info=True)
            raise TelegramAuthError(error_msg) from e

    async def sign_in(
        self, phone: str, code: str, password: str = None, phone_code_hash: str = None
    ) -> bool:
        """Sign in with a phone number and code.

        Args:
            phone: Phone number in international format
            code: Verification code received via SMS or other means
            password: 2FA password if enabled
            phone_code_hash: The phone code hash received during code request

        Returns:
            bool: True if sign-in was successful

        Raises:
            TelegramAuthError: If there's an error during sign-in
        """
        if not self.client:
            await self.initialize()

        # Ensure we have a valid code
        if not code:
            raise TelegramAuthError("Verification code is required")

        try:
            # First try to sign in with the provided code and hash
            try:
                sign_in_kwargs = {"phone": phone, "code": code}

                # Add phone_code_hash if available
                if phone_code_hash:
                    sign_in_kwargs["phone_code_hash"] = phone_code_hash
                    logging.debug("Attempting sign in with phone_code_hash")
                else:
                    logging.debug("Attempting sign in without phone_code_hash")

                # Try to sign in with the code
                await self.client.sign_in(**sign_in_kwargs)
                self._is_authenticated = True
                return True

            except SessionPasswordNeededError:
                if not password:
                    raise TelegramAuthError(
                        "2FA is enabled. Please enter your password."
                    )

                # If 2FA is enabled, handle the password
                logging.debug("2FA password required, attempting sign in with password")
                try:
                    await self.client.sign_in(password=password)
                    self._is_authenticated = True
                    return True
                except Exception as e:
                    raise TelegramAuthError(f"Invalid 2FA password: {e}") from e

        except (PhoneCodeInvalidError, PhoneCodeExpiredError, PhoneCodeEmptyError) as e:
            raise TelegramAuthError(f"Invalid or expired code: {e}") from e
        except RPCError as e:
            raise TelegramAuthError(f"Telegram API error: {e}") from e
        except Exception as e:
            logging.error(f"Unexpected error during sign in: {e}", exc_info=True)
            raise TelegramAuthError(f"Failed to sign in: {str(e)}") from e

    async def log_out(self) -> bool:
        """Log out from the current session.

        Returns:
            bool: True if logout was successful
        """
        if not self.client:
            return False

        if not self.client.is_connected():
            # Nothing to do if the client is already disconnected
            return False

        try:
            await self.client.log_out()
            self._is_authenticated = False
            return True
        except Exception as e:
            logger.error(f"Error logging out: {e}")
            return False

    async def logout_and_cleanup(self, session_path: Path) -> None:
        """Log out, close the client and remove the session file."""
        try:
            logger.debug("Starting Telegram client cleanup...")
            client = getattr(self, "client", None)
            if client:
                try:
                    if hasattr(client, "_sender") and client._sender:
                        if hasattr(client._sender, "_send_loop_task"):
                            client._sender._send_loop_task.cancel()
                        if hasattr(client._sender, "_recv_loop_task"):
                            client._sender._recv_loop_task.cancel()
                except Exception as e:  # pragma: no cover - best effort cleanup
                    logger.warning(f"Error stopping client tasks (non-critical): {e}")
                try:
                    logged_out = await self.log_out()
                    if logged_out:
                        logger.info("Successfully logged out from Telegram.")
                    else:
                        logger.debug("Client already disconnected; skipping logout.")
                except Exception as e:  # pragma: no cover - best effort cleanup
                    logger.warning(f"Error during graceful logout (non-critical): {e}")
                try:
                    await self.close()
                    logger.info("Telegram auth instance closed successfully.")
                except Exception as e:  # pragma: no cover - best effort cleanup
                    logger.warning(
                        f"Error closing Telegram auth instance (non-critical): {e}"
                    )
        except Exception as e:
            logger.error(f"Error during Telegram client cleanup: {e}", exc_info=True)
        await asyncio.sleep(1.0)
        if session_path.exists():
            max_attempts = 5
            for attempt in range(max_attempts):
                try:
                    session_path.unlink()
                    logger.info(f"Successfully deleted session file: {session_path}")
                    break
                except (PermissionError, OSError) as e:
                    if attempt == max_attempts - 1:
                        logger.error(
                            f"Failed to delete session file after {max_attempts} attempts: {e}"
                        )
                        break
                    wait_time = 0.5 * (attempt + 1)
                    logger.debug(
                        f"Retrying session file deletion in {wait_time} seconds (attempt {attempt + 1}/{max_attempts})..."
                    )
                    await asyncio.sleep(wait_time)

    def is_authenticated(self) -> bool:
        """Check if the user is authenticated.

        Returns:
            bool: True if authenticated, False otherwise
        """
        return self._is_authenticated

    async def close(self) -> None:
        """Close the Telegram client connection.

        ``disconnect()`` writes session state back to the SQLite file, so when
        another instance holds the lock it can raise "database is locked".
        That is harmless at teardown (the auth key is already persisted), and
        must not surface as a validation/connection error — swallow it and
        drop the client reference regardless.
        """
        if self.client:
            try:
                if self.client.is_connected():
                    await self.client.disconnect()
            except sqlite3.OperationalError as e:
                if "database is locked" not in str(e).lower():
                    raise
                logger.debug("Ignoring locked session during disconnect: %s", e)
            finally:
                self.client = None
                self._is_authenticated = False

    def __del__(self):
        """Ensure the client is properly closed when the object is destroyed."""
        if not getattr(self, "client", None):
            return

        import asyncio

        try:
            loop = self.client.loop
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            loop.create_task(self.close())
        else:
            try:
                asyncio.run(self.close())
            except RuntimeError:
                # Event loop is closed or already running; best-effort cleanup
                pass
