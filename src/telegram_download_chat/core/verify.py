"""Completeness verification: local export vs. Telegram, for a date window.

``--verify`` re-walks the chat's message metadata on the server (no media
bytes are transferred) and compares it against the local ``messages.json``
and ``attachments/`` directory:

* every server message in the window must exist locally (deleted-on-server
  messages are reported informationally, not as failures);
* every attachment that the current settings would download (respecting
  ``--media-skip-types`` and ``--media-max-size-mb``) must have an
  ``attachment_path`` in the JSON and the file present on disk, with the
  on-disk size matching Telegram's declared size for documents.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .hashes import (
    HashManifest,
    UnavailableManifest,
    sha256_file,
    verify_against_telegram,
)
from .progress import emit_progress

#: Cap for id lists in the report so a huge gap doesn't flood the output.
_MAX_LISTED = 50

#: Cadence of structured progress events / log lines during the server scan.
_SCAN_EVENT_EVERY = 100
_SCAN_LOG_EVERY = 2000
#: Cadence during the local attachment audit (hash checks make this slow).
_FILES_EVENT_EVERY = 25
_FILES_LOG_EVERY = 500


def _emit_verify_connections(sink: Any, active: int) -> None:
    """Footer telemetry for the audit: it runs over the client's single
    connection (hash checks included), so used/available is 1/1 while active.

    The ``context`` marker lets the GUI show the footer counter without
    overwriting the download-settings labels, which describe a different
    (download-only) connection pool.
    """
    emit_progress(
        {
            "type": "connections",
            "context": "verify",
            "configured_files": 0,
            "files_limit": 1,
            "configured_per_file": 0,
            "per_file": 1,
            "active_files": active,
        },
        sink=sink,
    )


def _parse_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d").date()


def _msg_date(msg: Dict[str, Any]) -> Optional[date]:
    raw = msg.get("date")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _load_local_messages(output_path: Path) -> List[Dict[str, Any]]:
    if not output_path.exists():
        return []
    with open(output_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def _sender_id(msg: Any) -> str:
    """Sender id of a Telethon message as a string ('' when unknown)."""
    from_id = getattr(msg, "from_id", None)
    for attr in ("user_id", "channel_id", "chat_id"):
        val = getattr(from_id, attr, None)
        if val:
            return str(val)
    sid = getattr(msg, "sender_id", None)
    return str(sid) if sid else ""


async def list_media_files(
    downloader: Any,
    args: Any,
    downloads_dir: Path,
) -> Dict[str, Any]:
    """Scan a chat's media metadata and emit one ``file_entry`` per file.

    Powers the GUI's selective-download manager: walks the date window's
    messages (no media bytes), and for each media file emits an event with
    its id, name, category, size, date, author, and whether it is already on
    disk. A final ``file_list_done`` event carries the total.
    """
    logger = downloader.logger
    entity = await downloader.get_entity(args.chat)
    if entity is None:
        return {"chat_id": args.chat, "error": "failed to resolve chat"}
    safe_chat_name = await downloader.get_entity_name(args.chat)

    if args.output:
        output_path = Path(args.output).resolve()
        if not output_path.suffix:
            output_path = output_path.with_suffix(".json")
    else:
        output_path = downloads_dir / safe_chat_name / "messages.json"
    attachments_dir = output_path.parent / "attachments"

    local_paths = {
        str(m.get("id")): m.get("attachment_path")
        for m in _load_local_messages(output_path)
        if isinstance(m, dict) and m.get("attachment_path")
    }

    min_d = _parse_date(args.until)
    max_d = _parse_date(args.from_date)
    sink = getattr(downloader, "_progress_sink", None)
    count = 0
    author_cache: Dict[str, str] = {}

    async def _author_label(message: Any) -> str:
        """'<id> (<name>)' for a message's sender ('' when unknown).

        Each distinct sender id is resolved once per scan; the display name
        comes from the downloader's cached user/chat maps (fetched from
        Telegram only on a cache miss).
        """
        sid = _sender_id(message)
        if not sid:
            return ""
        if sid in author_cache:
            return author_cache[sid]
        label = sid
        try:
            name = await downloader._get_peer_display_name(int(sid))
        except Exception:
            name = None
        if name and str(name) not in ("", sid, "Unknown"):
            label = f"{sid} ({name})"
        author_cache[sid] = label
        return label

    async for msg in downloader.client.iter_messages(entity):
        day = msg.date.date() if getattr(msg, "date", None) else None
        if day is None:
            continue
        if max_d and day > max_d:
            continue
        if min_d and day < min_d:
            break
        media = getattr(msg, "media", None)
        name = downloader.get_filename(media) if media else None
        if not name:
            continue
        category = downloader._get_media_category(media)
        _, declared = downloader._extract_binary_object(media)
        mid = str(msg.id)
        rel = local_paths.get(mid)
        downloaded = bool(rel and (attachments_dir / rel).exists())
        count += 1
        emit_progress(
            {
                "type": "file_entry",
                "id": mid,
                "name": f"{mid}_{name}",
                "category": category,
                "size": declared,
                "date": msg.date.isoformat() if msg.date else "",
                "author": await _author_label(msg),
                "downloaded": downloaded,
            },
            sink=sink,
        )
    emit_progress({"type": "file_list_done", "total": count}, sink=sink)
    logger.info("Listed %d media file(s) in %s", count, safe_chat_name)
    return {"chat_id": args.chat, "file_count": count}


async def verify_download(
    downloader: Any,
    args: Any,
    downloads_dir: Path,
) -> Dict[str, Any]:
    """Audit a chat's local export against the server for the date window.

    Args:
        downloader: Connected ``TelegramChatDownloader``.
        args: ``CLIOptions`` (chat, dates, media flags — same as a download).
        downloads_dir: Root downloads directory.

    Returns:
        A result dict with counts, capped id lists, and ``complete``; an
        ``"error"`` key is present when verification failed or could not run.
    """
    logger = downloader.logger
    chat_identifier = args.chat

    entity = await downloader.get_entity(chat_identifier)
    if entity is None:
        return {"chat_id": chat_identifier, "error": "failed to resolve chat"}

    safe_chat_name = await downloader.get_entity_name(chat_identifier)
    if not safe_chat_name:
        return {"chat_id": chat_identifier, "error": "failed to resolve chat name"}

    if args.output:
        output_path = Path(args.output).resolve()
        if not output_path.suffix:
            output_path = output_path.with_suffix(".json")
    else:
        output_path = downloads_dir / safe_chat_name / "messages.json"
    attachments_dir = output_path.parent / "attachments"

    min_d = _parse_date(args.until)
    max_d = _parse_date(args.from_date)
    sink = getattr(downloader, "_progress_sink", None)
    window_text = (
        f" between {args.until or 'beginning'} and {args.from_date or 'now'}"
        if (min_d or max_d)
        else ""
    )

    # ------------------------------------------------------------------
    # Local side: ids and attachment paths within the window.
    # Comments and outside-window citation backfills live in different id
    # spaces / outside the walk, so they are excluded from the audit.
    # ------------------------------------------------------------------
    local_msgs = [
        m
        for m in _load_local_messages(output_path)
        if isinstance(m, dict)
        and m.get("comment_of") is None
        and not m.get("cited_outside_window")
    ]
    local_in_window: Dict[int, Dict[str, Any]] = {}
    for m in local_msgs:
        mid = m.get("id")
        if not isinstance(mid, int):
            continue
        mdate = _msg_date(m)
        if mdate is None:
            continue
        if max_d and mdate > max_d:
            continue
        if min_d and mdate < min_d:
            continue
        local_in_window[mid] = m

    # ------------------------------------------------------------------
    # Server side: metadata-only walk of the same window (no media bytes).
    # ------------------------------------------------------------------
    skip_types = downloader._resolve_media_skip_types() if args.media else set()
    max_bytes = downloader._resolve_media_max_size_bytes() if args.media else None
    check_hashes = bool(getattr(args, "verify_hashes", False)) and args.media

    logger.info(
        "Verify %s: scanning messages on Telegram%s (metadata only, no media "
        "bytes are transferred)...",
        safe_chat_name,
        window_text,
    )
    _emit_verify_connections(sink, active=1)

    server_ids: List[int] = []
    # id -> (declared size, binary object for hash checks or None,
    #        predicted relative path)
    expected_attachments: Dict[int, tuple] = {}
    scanned = 0
    server_total = 0
    exclusion = downloader.media_filter()
    message_iter = downloader.client.iter_messages(entity)
    async for msg in message_iter:
        scanned += 1
        # Telethon fills in the chat's total message count after the first
        # server batch — it turns the scan into a real progress bar.
        server_total = int(getattr(message_iter, "total", 0) or 0)
        if scanned == 1 or scanned % _SCAN_EVENT_EVERY == 0:
            emit_progress(
                {
                    "type": "verify",
                    "stage": "scan",
                    "scanned": scanned,
                    "total": server_total,
                },
                sink=sink,
            )
        if scanned % _SCAN_LOG_EVERY == 0:
            logger.info(
                "Verify %s: scanned %s server message(s)%s, %s in the window " "so far",
                safe_chat_name,
                f"{scanned:,}",
                f" of ~{server_total:,}" if server_total else "",
                f"{len(server_ids):,}",
            )
        msg_day = msg.date.date() if getattr(msg, "date", None) else None
        if msg_day is None:
            continue
        if max_d and msg_day > max_d:
            continue
        if min_d and msg_day < min_d:
            break  # newest→oldest: everything further is older than the window
        server_ids.append(msg.id)

        if not args.media:
            continue
        media = getattr(msg, "media", None)
        if not media or downloader.get_filename(media) is None:
            continue
        if skip_types and downloader._get_media_category(media) in skip_types:
            continue
        if exclusion(msg) in ("program", "name"):
            continue
        binary_obj, declared = downloader._extract_binary_object(media)
        if max_bytes is not None and declared is not None and declared > max_bytes:
            continue  # would be skipped by the size limit — not expected
        expected_attachments[msg.id] = (
            declared,
            binary_obj if check_hashes else None,
            downloader.get_predicted_attachment_path(
                media, str(msg.id), attachments_dir
            ),
        )

    emit_progress(
        {
            "type": "verify",
            "stage": "scan",
            "scanned": scanned,
            "total": server_total,
        },
        sink=sink,
    )
    logger.info(
        "Verify %s: server scan finished — %s message(s) scanned, %s in the "
        "window, %s attachment(s) expected",
        safe_chat_name,
        f"{scanned:,}",
        f"{len(server_ids):,}",
        f"{len(expected_attachments):,}",
    )

    # ------------------------------------------------------------------
    # Compare.
    # ------------------------------------------------------------------
    server_set = set(server_ids)
    local_set = set(local_in_window)
    missing_ids = sorted(server_set - local_set)
    extra_local = sorted(local_set - server_set)  # deleted on server since

    manifest = HashManifest(attachments_dir) if check_hashes else None
    unavailable_manifest = UnavailableManifest(attachments_dir)

    attachments_missing: List[int] = []
    attachments_unavailable: List[int] = []
    attachments_size_mismatch: List[int] = []
    hash_mismatch: List[int] = []
    hash_verified = 0
    hash_unchecked = 0
    attachments_ok = 0
    total_expected = len(expected_attachments)
    if args.media and total_expected:
        logger.info(
            "Verify %s: checking %s expected attachment(s) against local " "files%s...",
            safe_chat_name,
            f"{total_expected:,}",
            " with hash verification" if check_hashes else "",
        )
    checked = 0
    for mid, (declared, binary_obj, predicted_rel) in sorted(
        expected_attachments.items()
    ):
        checked += 1
        if checked % _FILES_EVENT_EVERY == 0 or checked == total_expected:
            emit_progress(
                {
                    "type": "verify",
                    "stage": "files",
                    "checked": checked,
                    "total": total_expected,
                },
                sink=sink,
            )
        if checked % _FILES_LOG_EVERY == 0:
            logger.info(
                "Verify %s: %s/%s file(s) checked (%d ok, %d missing, "
                "%d size-mismatched, %d hash-mismatched so far)",
                safe_chat_name,
                f"{checked:,}",
                f"{total_expected:,}",
                attachments_ok,
                len(attachments_missing),
                len(attachments_size_mismatch),
                len(hash_mismatch),
            )
        local = local_in_window.get(mid)
        rel_path = local.get("attachment_path") if local else None
        file_path = attachments_dir / rel_path if rel_path else None
        if not rel_path or not file_path.exists():
            # A file Telegram refused to serve (deleted / self-destructing,
            # recorded at download time) is reported separately — it can
            # never be fetched, so it must not fail the audit forever.
            check_rel = rel_path or predicted_rel
            # Failures that may still succeed are in the same manifest (they
            # are queued for retry) and do count as missing.
            recorded = unavailable_manifest.get(check_rel) if check_rel else None
            if recorded and recorded.get("permanent"):
                attachments_unavailable.append(mid)
                continue
            attachments_missing.append(mid)
            continue
        disk_size = file_path.stat().st_size
        if disk_size == 0 or (declared is not None and disk_size != declared):
            # Photos legitimately differ from the declared (largest-variant)
            # size only rarely; a zero-byte or mismatched file is suspect.
            attachments_size_mismatch.append(mid)
            continue

        if manifest is not None:
            # Deep integrity: compare against the manifest recorded at
            # download time (offline); files not yet recorded are checked
            # against Telegram's chunk hashes and then recorded.
            local_digest = sha256_file(file_path)
            entry = manifest.get(rel_path)
            if entry and entry.get("sha256"):
                if local_digest != entry["sha256"]:
                    hash_mismatch.append(mid)
                    continue
                hash_verified += 1
            elif binary_obj is not None:
                verdict = await verify_against_telegram(
                    downloader.client, binary_obj, file_path
                )
                if verdict is False:
                    hash_mismatch.append(mid)
                    continue
                manifest.record(rel_path, local_digest, disk_size, verdict)
                if verdict:
                    hash_verified += 1
                else:
                    hash_unchecked += 1
            else:
                manifest.record(rel_path, local_digest, disk_size, None)
                hash_unchecked += 1

        attachments_ok += 1

    if manifest is not None:
        manifest.save()
    _emit_verify_connections(sink, active=0)

    # A zero-byte, size-mismatched, or hash-mismatched file is effectively
    # not downloaded.
    complete = (
        not missing_ids
        and not attachments_missing
        and not attachments_size_mismatch
        and not hash_mismatch
    )
    result: Dict[str, Any] = {
        "chat_id": chat_identifier,
        "verify": True,
        "window": {
            "min_date": args.until,
            "max_date": args.from_date,
        },
        "messages_server": len(server_set),
        "messages_local": len(local_set),
        "missing_message_ids": missing_ids[:_MAX_LISTED],
        "missing_messages": len(missing_ids),
        "deleted_on_server": len(extra_local),
        "attachments_expected": len(expected_attachments),
        "attachments_ok": attachments_ok,
        "attachments_missing_ids": attachments_missing[:_MAX_LISTED],
        "attachments_missing": len(attachments_missing),
        "attachments_unavailable_ids": attachments_unavailable[:_MAX_LISTED],
        "attachments_unavailable": len(attachments_unavailable),
        "attachments_size_mismatch_ids": attachments_size_mismatch[:_MAX_LISTED],
        "attachments_size_mismatch": len(attachments_size_mismatch),
        "hash_checked": bool(check_hashes),
        "hash_verified": hash_verified,
        "hash_mismatch_ids": hash_mismatch[:_MAX_LISTED],
        "hash_mismatch": len(hash_mismatch),
        "hash_unchecked": hash_unchecked,
        "complete": complete,
    }

    logger.info(
        "Verify %s%s: %d messages on server, %d locally (%d missing, "
        "%d deleted on server)",
        safe_chat_name,
        window_text,
        len(server_set),
        len(local_set),
        len(missing_ids),
        len(extra_local),
    )
    if args.media:
        logger.info(
            "Verify %s attachments: %d expected, %d present and intact, "
            "%d missing, %d size-mismatched",
            safe_chat_name,
            len(expected_attachments),
            attachments_ok,
            len(attachments_missing),
            len(attachments_size_mismatch),
        )
        if attachments_unavailable:
            logger.info(
                "Verify %s: %d attachment(s) are permanently unavailable on "
                "Telegram or blocked for containing a program (see "
                "attachments/.unavailable.json) — not counted as missing. "
                "Ids: %s",
                safe_chat_name,
                len(attachments_unavailable),
                attachments_unavailable[:_MAX_LISTED],
            )
    if check_hashes:
        logger.info(
            "Verify %s hashes: %d verified, %d mismatched, %d recorded "
            "without a server hash (manifest: %s)",
            safe_chat_name,
            hash_verified,
            len(hash_mismatch),
            hash_unchecked,
            attachments_dir / ".hashes.json",
        )
    if complete:
        logger.info("Verify %s: COMPLETE for the requested window", safe_chat_name)
    else:
        detail = []
        if missing_ids:
            detail.append(f"{len(missing_ids)} message(s) missing")
        if attachments_missing:
            detail.append(f"{len(attachments_missing)} attachment(s) missing")
        if attachments_size_mismatch:
            detail.append(
                f"{len(attachments_size_mismatch)} attachment(s) incomplete "
                "(zero-byte or size mismatch)"
            )
        if hash_mismatch:
            detail.append(
                f"{len(hash_mismatch)} attachment(s) failed hash verification "
                "(delete them and re-run the download)"
            )
        logger.warning(
            "Verify %s: INCOMPLETE — %s. Re-run the download (resume fills "
            "message gaps and fetches missing files).",
            safe_chat_name,
            ", ".join(detail),
        )
        result["error"] = "verification incomplete: " + ", ".join(detail)

    return result
