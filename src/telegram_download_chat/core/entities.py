import logging
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union

from telethon.errors import (
    ChatIdInvalidError,
    InputUserDeactivatedError,
    PeerIdInvalidError,
    UserIdInvalidError,
)
from telethon.tl.types import (
    Channel,
    Chat,
    PeerChannel,
    PeerChat,
    PeerUser,
    TypePeer,
    User,
)

from .auth import is_network_error
from .failed_lookups import FILENAME as FAILED_LOOKUPS_FILENAME
from .failed_lookups import FailedLookups

_NO_SUCH_USER = (InputUserDeactivatedError, PeerIdInvalidError, UserIdInvalidError)


class EntitiesMixin:
    #: How long an id Telegram could not resolve is left alone (seconds).
    #: Kept in memory only: a failure must never be stored as someone's name.
    _FAILED_LOOKUP_TTL = 3600

    def _note_failed_lookup(self, kind: str, peer_id: int) -> None:
        if not hasattr(self, "_failed_lookups"):
            self._failed_lookups = {}
        self._failed_lookups[kind, peer_id] = time.monotonic()

    def _saved_failed_lookups(self) -> Optional[FailedLookups]:
        """Failures remembered between runs; None until the account is known."""
        saved = getattr(self, "_saved_lookups", None)
        account = getattr(self, "_self_id", None)
        config_path = getattr(self, "config_path", None)
        if saved is None and account and config_path:
            path = Path(config_path).parent / FAILED_LOOKUPS_FILENAME
            saved = self._saved_lookups = FailedLookups(path, account)
        return saved

    def _save_failed_lookups(self) -> None:
        saved = self._saved_failed_lookups()
        if saved is not None:
            saved.save()
        reasons = getattr(self, "_unnamed_reasons", None)
        if reasons:
            self.logger.info(
                "No name found for %d sender(s): %s",
                sum(reasons.values()),
                ", ".join(f"{n} {reason}" for reason, n in reasons.most_common()),
            )
            reasons.clear()

    def _forget_failed_senders(self, messages: Iterable[Any]) -> None:
        """Let senders of newly fetched messages be looked up again.

        Telegram sends the author along with a message, so an id that was
        unknown before can usually be named now.
        """
        saved = self._saved_failed_lookups()
        if saved is None:
            return
        for msg in messages:
            sender_id = None if isinstance(msg, dict) else getattr(msg, "sender_id", 0)
            if isinstance(sender_id, int):
                saved.forget("user", sender_id)

    def _lookup_failed_recently(self, kind: str, peer_id: int) -> bool:
        """``kind`` keeps "no such user" from hiding a channel with that id."""
        saved = self._saved_failed_lookups()
        if saved is not None and saved.skip(kind, peer_id):
            return True
        failed_at = getattr(self, "_failed_lookups", {}).get((kind, peer_id))
        return (
            failed_at is not None
            and time.monotonic() - failed_at <= self._FAILED_LOOKUP_TTL
        )

    async def fetch_user_name(self, user_id: int) -> str:
        try:
            if not self.client:
                await self.connect()
            user = await self.client.get_entity(PeerUser(user_id))
            name = " ".join(
                filter(
                    None,
                    [
                        getattr(user, "first_name", None),
                        getattr(user, "last_name", None),
                    ],
                )
            ).strip()
            name = name or getattr(user, "username", None)
            if not name:
                # Usually a deleted account: the id is valid but nameless.
                self._note_unnamed_user(user_id, "no name", definite=True)
            return name or str(user_id)
        except Exception as e:
            if not is_network_error(e):
                # Other errors (login, server trouble) say nothing about the id.
                definite = isinstance(e, _NO_SUCH_USER) or (
                    "Could not find the input entity" in str(e)
                )
                self._note_unnamed_user(user_id, type(e).__name__, definite)
            return str(user_id)

    def _note_unnamed_user(self, user_id: int, reason: str, definite: bool) -> None:
        self._note_failed_lookup("user", user_id)
        if not hasattr(self, "_unnamed_reasons"):
            self._unnamed_reasons = Counter()
        self._unnamed_reasons[reason] += 1
        saved = self._saved_failed_lookups()
        if definite and saved is not None:
            saved.note("user", user_id)

    def _note_new_name(self, section: str, peer_id: int, name: str) -> None:
        """Remember a resolved name, and that it still has to be saved."""
        if not self.config.get(section, {}):
            self.config[section] = {}
        self.config[section][peer_id] = name
        if not hasattr(self, "_new_names"):
            self._new_names = {}
        self._new_names.setdefault(section, {})[peer_id] = name

    async def _get_user_display_name(self, user_id: int) -> str:
        if not user_id:
            return "Unknown"
        cached = self.config.get("users_map", {}).get(user_id)
        # A cached value equal to the stringified id is a failed-resolution
        # sentinel, not a real name — ignore it so a later run can recover.
        if cached is not None and str(cached) != str(user_id):
            return cached
        if self._lookup_failed_recently("user", user_id):
            return str(user_id)
        fetched_name = await self.fetch_user_name(user_id)
        # Don't cache failures; they would permanently mask the real name.
        if str(fetched_name) != str(user_id):
            self._note_new_name("users_map", user_id, fetched_name)
            self._fetched_usernames_count += 1
            if self._fetched_usernames_count % 100 == 0:
                self._save_config()
                self.logger.info(
                    f"Fetched {self._fetched_usernames_count} usernames so far"
                )
        return fetched_name

    async def _get_peer_display_name(self, peer_id: int) -> str:
        if not peer_id:
            return "Unknown"

        # Skip failed-resolution sentinels (value == stringified id) in either
        # map so a channel id wrongly cached as a number can still resolve.
        cached_user = self.config.get("users_map", {}).get(peer_id)
        if cached_user is not None and str(cached_user) != str(peer_id):
            return cached_user
        cached_chat = self.config.get("chats_map", {}).get(peer_id)
        if cached_chat is not None and str(cached_chat) != str(peer_id):
            return cached_chat
        if self._lookup_failed_recently("peer", peer_id):
            return str(peer_id)

        entity = None
        try:
            entity = await self.get_entity(peer_id)
        except Exception as e:
            self.logger.debug(f"Failed to get entity {peer_id}: {e}")

        if isinstance(entity, User):
            return await self._get_user_display_name(peer_id)

        if isinstance(entity, (Chat, Channel)):
            name = entity.title or str(peer_id)
            # Don't cache a title that's just the stringified id (no real title).
            if str(name) != str(peer_id):
                self._note_new_name("chats_map", peer_id, name)
                self._fetched_chatnames_count += 1
                if self._fetched_chatnames_count % 100 == 0:
                    self._save_config()
                    self.logger.info(
                        f"Fetched {self._fetched_chatnames_count} chat names so far"
                    )
            return name

        name = await self._get_user_display_name(peer_id)
        if self._lookup_failed_recently("user", peer_id):
            self._note_failed_lookup("peer", peer_id)
            saved = self._saved_failed_lookups()
            if saved is not None and saved.skip("user", peer_id):
                saved.note("peer", peer_id)
        return name

    def _get_sender_id(self, msg: Dict[str, Any]) -> Optional[int]:
        sender = msg.get("from_id") or msg.get("sender_id") or msg.get("peer_id")
        if isinstance(sender, dict):
            sender = (
                sender.get("user_id")
                or sender.get("channel_id")
                or sender.get("chat_id")
                or sender
            )
        try:
            return int(sender)
        except (TypeError, ValueError):
            return None

    def _sender_is_channel(self, msg: Dict[str, Any]) -> bool:
        """True when a message's effective sender is a channel/chat, not a user.

        Broadcast-channel posts are authored by the channel itself: ``from_id``
        is absent and ``peer_id`` is a ``PeerChannel`` (so ``_get_sender_id``
        falls back to the channel id). Messages sent on behalf of a channel/chat
        (e.g. anonymous admins) carry a ``PeerChannel``/``PeerChat`` ``from_id``.
        """
        from_id = msg.get("from_id")
        if isinstance(from_id, dict):
            return bool(from_id.get("channel_id") or from_id.get("chat_id"))
        if from_id:
            return False
        peer = msg.get("peer_id")
        if isinstance(peer, dict):
            return bool(peer.get("channel_id") or peer.get("chat_id"))
        return False

    async def _resolve_sender_display_name(self, msg: Dict[str, Any]) -> str:
        """Resolve the display name for a message's sender.

        A signed channel post carries the author name in ``post_author``; an
        unsigned channel post is authored by the channel, so resolve its title
        (via the peer resolver) rather than letting the user resolver return the
        raw numeric channel id. Everything else is authored by a user.
        """
        post_author = msg.get("post_author")
        if post_author:
            return post_author
        sender_id = self._get_sender_id(msg)
        if not sender_id:
            return "Unknown"
        if self._sender_is_channel(msg):
            return await self._get_peer_display_name(sender_id)
        return await self._get_user_display_name(sender_id)

    def _get_recipient_id(self, msg: Dict[str, Any]) -> Optional[int]:
        peer = msg.get("peer_id") or msg.get("to_id")
        sender_id = self._get_sender_id(msg)

        if isinstance(peer, dict):
            if "user_id" in peer:
                other_id = peer.get("user_id")
                if self._self_id and sender_id != self._self_id:
                    return self._self_id
                return other_id
            peer = peer.get("channel_id") or peer.get("chat_id") or peer
        try:
            return int(peer)
        except (TypeError, ValueError):
            return None

    async def get_entity(self, identifier: str) -> Optional[Union[User, Chat, Channel]]:
        try:
            if not self.client or not self.client.is_connected():
                await self.connect()

            self.logger.debug(f"Resolving entity: {identifier}")

            if (
                isinstance(identifier, (int, str))
                and str(identifier).lstrip("-").isdigit()
            ):
                id_value = int(identifier)
                self.logger.debug(f"Trying to resolve numeric ID: {id_value}")
                peer_types = [
                    (PeerChannel, "channel/supergroup"),
                    (PeerChat, "basic group"),
                    (PeerUser, "user"),
                ]

                for peer_cls, peer_type in peer_types:
                    try:
                        self.logger.debug(f"Trying to resolve as {peer_type}...")
                        entity = await self.client.get_entity(peer_cls(id_value))
                        self.logger.debug(f"Successfully resolved as {peer_type}")
                        return entity
                    except (ValueError, TypeError, KeyError, ChatIdInvalidError) as e:
                        self.logger.debug(f"Failed to resolve as {peer_type}: {str(e)}")
                        continue
                    except Exception as e:
                        self.logger.debug(
                            f"Unexpected error resolving as {peer_type}: {str(e)}"
                        )
                        continue

                self.logger.info(
                    f"Telegram won't resolve ID {id_value} directly (it is not in "
                    "this account's cache); checking your dialogs for it…"
                )

                try:
                    self.logger.debug("Trying to find entity in dialogs...")
                    async for dialog in self.client.iter_dialogs():
                        if hasattr(dialog.entity, "id") and dialog.entity.id == abs(
                            id_value
                        ):
                            self.logger.debug(
                                f"Found entity in dialogs: {dialog.entity}"
                            )
                            return dialog.entity
                except Exception as e:
                    self.logger.debug(f"Error searching in dialogs: {str(e)}")

                try:
                    self.logger.debug("Trying direct entity access...")
                    return await self.client.get_entity(PeerChannel(abs(id_value)))
                except Exception as e:
                    self.logger.debug(f"Direct entity access failed: {str(e)}")

                self.logger.warning(
                    f"Could not identify user/chat {id_value}: this account cannot "
                    "see it (usually a deleted account, a user with strict privacy "
                    "settings, or someone this session never interacted with). "
                    f"Messages are kept; exports will show 'user{id_value}' instead "
                    "of a display name."
                )
                return None

            self.logger.debug("Trying to resolve as string identifier...")
            try:
                entity = await self.client.get_entity(identifier)
                self.logger.debug("Successfully resolved string identifier")
                return entity
            except Exception as e:
                self.logger.debug(f"Failed to resolve string identifier: {str(e)}")
                raise

        except Exception as e:
            self.logger.error(f"Error getting entity {identifier}: {str(e)}")
            try:
                self.logger.debug("Trying with a fresh connection...")
                await self.client.disconnect()
                await self.connect()
                return await self.client.get_entity(identifier)
            except Exception as e2:
                self.logger.error(f"Second attempt failed: {str(e2)}")
                return None

    async def get_entity_name(self, chat_identifier: str) -> str:
        if not chat_identifier:
            return "chat_history"

        try:
            entity = await self.get_entity(chat_identifier)
            if not entity:
                return None

            if hasattr(entity, "title"):
                name = entity.title
            elif hasattr(entity, "username") and entity.username:
                name = entity.username
            elif hasattr(entity, "first_name") or hasattr(entity, "last_name"):
                name = " ".join(
                    filter(
                        None,
                        [
                            getattr(entity, "first_name", ""),
                            getattr(entity, "last_name", ""),
                        ],
                    )
                )
            else:
                name = str(entity.id)

            safe_name = re.sub(r"[^\w\-_.]", "_", name.strip())
            return safe_name or "chat_history"

        except Exception:
            chat = chat_identifier
            if chat.startswith("@"):
                chat = chat[1:]
            elif "//" in chat:
                chat = chat.split("?")[0].rstrip("/").split("/")[-1]
                if chat.startswith("+"):
                    chat = "invite_" + chat[1:]

            safe_name = re.sub(r"[^\w\-_.]", "_", chat)
            return safe_name or "chat_history"

    async def get_entity_full_name(self, identifier: Union[str, int]) -> str:
        if not identifier:
            return "Unknown"
        try:
            entity = await self.get_entity(identifier)
            if not entity:
                return str(identifier)

            if hasattr(entity, "title"):
                return entity.title
            if hasattr(entity, "first_name") or hasattr(entity, "last_name"):
                name = " ".join(
                    filter(
                        None,
                        [
                            getattr(entity, "first_name", ""),
                            getattr(entity, "last_name", ""),
                        ],
                    )
                ).strip()
                return name or str(identifier)
            if hasattr(entity, "username") and entity.username:
                return entity.username

            return str(identifier)
        except Exception:
            return str(identifier)
