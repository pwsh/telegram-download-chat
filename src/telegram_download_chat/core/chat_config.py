"""Shared per-chat download configuration model.

The GUI stores one configuration dict per chat (identifier, enabled flag,
download folder, and every download preference) under ``form_settings.chats``
in the app config. This module owns that shape so the GUI's Start button and
the CLI's headless ``--batch`` mode build byte-identical CLI invocations from
the same data.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

#: Per-type media checkbox -> the media categories it controls. When a type is
#: unchecked, all of its categories are added to ``--media-skip-types``. "other"
#: also covers the minor synthetic categories (contacts, locations).
MEDIA_TYPE_CATEGORIES: Dict[str, tuple] = {
    "media_images": ("images",),
    "media_videos": ("videos",),
    "media_audio": ("audio",),
    "media_archives": ("archives",),
    "media_stickers": ("stickers",),
    "media_polls": ("polls",),
    "media_documents": ("documents",),
    "media_other": ("other", "contacts", "locations"),
}


def media_skip_types_from_config(cfg: Dict[str, Any]) -> List[str]:
    """Sorted list of media categories to skip, from the per-type flags.

    A type is downloaded unless its flag is explicitly ``False``. Honors the
    legacy ``skip_images`` flag so older saved configs keep working.
    """
    skip = set()
    for flag, categories in MEDIA_TYPE_CATEGORIES.items():
        if not cfg.get(flag, True):
            skip.update(categories)
    if cfg.get("skip_images"):  # backward compatibility
        skip.add("images")
    return sorted(skip)


#: One entry per configured chat; every chat carries its own copy of these.
DEFAULT_CHAT_CONFIG: Dict[str, Any] = {
    "chat": "",
    "enabled": True,
    "output_dir": "",  # empty = default <downloads>/<chat name>/
    "limit": 0,
    "from_date": "",
    "last_days": 0,
    "until": "",
    "subchat": "",
    "user": "",
    "sort": "asc",
    "split": "",
    "debug": False,
    "overwrite": False,
    "repair": False,
    "exclude_users": "",
    "media": False,
    "media_max_size_mb": 0,
    "media_min_size_mb": 0,
    # Per-type media selection (only meaningful when ``media`` is on): each
    # type is downloaded unless its flag is explicitly False. Replaces the old
    # single "skip_images" toggle.
    "media_images": True,
    "media_videos": True,
    "media_audio": True,
    "media_archives": True,
    "media_stickers": True,
    "media_polls": True,
    "media_documents": True,
    "media_other": True,
    # Filename extensions to always skip, comma-separated (e.g. "webp, .tgs").
    "media_skip_extensions": "",
    # Words or phrases in a filename that exclude it, comma-separated.
    "media_skip_names": "",
    # Refuse programs, also inside archives.
    "skip_programs": False,
    # With skip_programs: keep password-protected archives.
    "keep_encrypted": False,
    "verify_hashes": False,
    "dedup": False,
    "html": False,
    "pdf": False,
    "comments": False,
    "comments_limit": None,
    # Bookkeeping, not a setting: True when a run for this chat was stopped
    # or had failures, leaving media gaps that only a repair (or a clean
    # overwrite) can fill. While set, the only-new-messages min date must not
    # advance — it would falsely certify the gapped range as complete.
    "incomplete": False,
}


def normalize_chat_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """A full config dict: ``cfg`` merged over the defaults."""
    merged = dict(DEFAULT_CHAT_CONFIG)
    merged.update(cfg or {})
    return merged


def enabled_chat_configs(configs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The configs that would actually run: enabled with a chat identifier."""
    runnable = []
    for cfg in configs:
        if not isinstance(cfg, dict):
            continue
        cfg = normalize_chat_config(cfg)
        if cfg.get("enabled", True) and (cfg.get("chat") or "").strip():
            runnable.append(cfg)
    return runnable


def chat_config_to_cli_args(cfg: Dict[str, Any]) -> List[str]:
    """Build the CLI argument list for one chat config.

    This is the single source of truth for the config→CLI mapping: the GUI
    uses it to run (and preview) downloads, and ``--batch`` uses it to run
    the same configurations headlessly.
    """
    cfg = normalize_chat_config(cfg)
    cmd_args = [cfg["chat"]]

    # A custom folder maps to --output <folder>/messages.json: the CLI
    # treats --output as the JSON file path and puts TXT/HTML/attachments
    # next to it. Empty = default <downloads>/<chat name>/.
    output_dir = (cfg.get("output_dir") or "").strip()
    if output_dir:
        cmd_args.extend(["--output", os.path.join(output_dir, "messages.json")])

    limit = int(cfg.get("limit") or 0)
    if limit > 0:
        cmd_args.extend(["--limit", str(limit)])

    # Repair audits and fixes the *whole* chat, so the date window is
    # deliberately not passed. The min date doubles as the "only new
    # messages" resume cursor (auto-advanced after complete runs); honoring
    # it here would make repair walk only the newest sliver of history and
    # happily report "COMPLETE" after checking nothing.
    repair = bool(cfg.get("repair"))
    if not repair:
        if cfg.get("from_date"):
            cmd_args.extend(["--max-date", cfg["from_date"]])

        last_days = int(cfg.get("last_days") or 0)
        if last_days > 0:
            cmd_args.extend(["--last-days", str(last_days)])

        if cfg.get("until"):
            cmd_args.extend(["--min-date", cfg["until"]])

    if cfg.get("subchat"):
        cmd_args.extend(["--subchat", cfg["subchat"]])

    if cfg.get("user"):
        cmd_args.extend(["--user", cfg["user"]])

    if cfg.get("sort"):
        cmd_args.extend(["--sort", cfg["sort"]])

    if cfg.get("split"):
        cmd_args.extend(["--split", cfg["split"]])

    if cfg.get("debug"):
        cmd_args.append("--debug")

    if cfg.get("overwrite"):
        cmd_args.append("--overwrite")

    if cfg.get("repair"):
        cmd_args.append("--repair")

    if (cfg.get("exclude_users") or "").strip():
        cmd_args.extend(["--exclude-users", cfg["exclude_users"].strip()])

    if cfg.get("media"):
        cmd_args.append("--media")
        max_size = int(cfg.get("media_max_size_mb") or 0)
        if max_size > 0:
            cmd_args.extend(["--media-max-size-mb", str(max_size)])
        min_size = int(cfg.get("media_min_size_mb") or 0)
        if min_size > 0:
            cmd_args.extend(["--media-min-size-mb", str(min_size)])
        skip_types = media_skip_types_from_config(cfg)
        if skip_types:
            cmd_args.extend(["--media-skip-types", ",".join(skip_types)])
        skip_ext = (cfg.get("media_skip_extensions") or "").strip()
        if skip_ext:
            cmd_args.extend(["--media-skip-extensions", skip_ext])
        skip_names = (cfg.get("media_skip_names") or "").strip()
        if skip_names:
            cmd_args.extend(["--media-skip-names", skip_names])
        if cfg.get("skip_programs"):
            cmd_args.append("--skip-programs")
            if cfg.get("keep_encrypted"):
                cmd_args.append("--keep-encrypted")
        if cfg.get("verify_hashes"):
            cmd_args.append("--verify-hashes")
        if cfg.get("dedup"):
            cmd_args.append("--dedup")

    if cfg.get("html"):
        cmd_args.append("--html")

    if cfg.get("pdf"):
        cmd_args.append("--pdf")

    if cfg.get("comments"):
        cmd_args.append("--comments")
        climit = cfg.get("comments_limit")
        if climit is not None:
            cmd_args.extend(["--comments-limit", str(climit)])

    return cmd_args


def _configs_from_payload(payload: Any) -> Optional[List[Dict[str, Any]]]:
    """Extract a chats list from the accepted JSON/config shapes."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        if isinstance(payload.get("chats"), list):
            return payload["chats"]
        form_settings = payload.get("form_settings")
        if isinstance(form_settings, dict) and isinstance(
            form_settings.get("chats"), list
        ):
            return form_settings["chats"]
    return None


def load_chat_configs(
    file_path: Optional[str], app_config: Optional[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Load per-chat configs for a headless run.

    Args:
        file_path: Optional JSON file. Accepted shapes: a bare list of chat
            configs, ``{"chats": [...]}`` , or a full config dump with
            ``form_settings.chats`` (i.e. the GUI's config.yml exported as
            JSON).
        app_config: The already-loaded app config dict; used when no file is
            given (the GUI persists its chats there).

    Returns:
        The raw chat config list (not filtered by enabled).

    Raises:
        ValueError: When the file is unreadable/invalid, or when no chats
            have been configured yet.
    """
    if file_path:
        path = Path(file_path)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except OSError as e:
            raise ValueError(f"Cannot read batch file {path}: {e}") from e
        except json.JSONDecodeError as e:
            raise ValueError(f"Batch file {path} is not valid JSON: {e}") from e
        configs = _configs_from_payload(payload)
        if configs is None:
            raise ValueError(
                f"Batch file {path} must contain a list of chat configurations "
                '(or an object with a "chats" key)'
            )
        return configs

    configs = _configs_from_payload(
        {"form_settings": (app_config or {}).get("form_settings") or {}}
    )
    if not configs:
        raise ValueError(
            "No chats are configured. Open the GUI once, add your chats on the "
            "Download tab (they are saved automatically), then re-run with "
            "--batch. Alternatively pass a JSON file: --batch chats.json"
        )
    return configs
