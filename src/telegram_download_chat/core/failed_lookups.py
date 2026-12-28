"""A saved record of user/chat ids Telegram could not identify."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Dict, Optional

from .atomic import write_json_atomic

log = logging.getLogger(__name__)

FILENAME = "failed_lookups.json"


class FailedLookups:
    """Ids to leave alone for a while (``failed_lookups.json`` by the config).

    Every chat is downloaded by its own process, so without a file each run
    asks Telegram about the same unknown senders again; big groups have
    thousands. What an id resolves to depends on the account, so a record made
    by another account is ignored.
    """

    RETRY_AFTER = 7 * 24 * 3600
    #: Ids recorded together also expire together; spread the retries out.
    MAX_RETRIES_PER_RUN = 200

    def __init__(self, path: Path, account: int) -> None:
        self.path = Path(path)
        self.account = account
        self._data: Dict[str, Dict[str, int]] = {}
        self._dirty = False
        self._retries = 0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["account"] == account:
                self._data = {k: dict(data[k]) for k in ("user", "peer")}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("Could not read %s: %s", self.path, e)

    def skip(self, kind: str, peer_id: int) -> bool:
        """Whether to leave this id alone in the current run."""
        failed_at: Optional[int] = self._data.get(kind, {}).get(str(peer_id))
        if failed_at is None:
            return False
        if time.time() - failed_at < self.RETRY_AFTER:
            return True
        if self._retries >= self.MAX_RETRIES_PER_RUN:
            return True
        self._retries += 1
        self.forget(kind, peer_id)
        return False

    def note(self, kind: str, peer_id: int) -> None:
        self._data.setdefault(kind, {})[str(peer_id)] = int(time.time())
        self._dirty = True

    def forget(self, kind: str, peer_id: int) -> None:
        if self._data.get(kind, {}).pop(str(peer_id), None) is not None:
            self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            write_json_atomic(
                self.path,
                {"account": self.account, "user": {}, "peer": {}, **self._data},
            )
            self._dirty = False
        except OSError as e:
            log.warning("Could not write %s: %s", self.path, e)
