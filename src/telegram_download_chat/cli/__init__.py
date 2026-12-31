"""Command line interface for telegram-download-chat."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import signal
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from telegram_download_chat.core import DownloaderContext, TelegramChatDownloader

try:  # GUI is optional
    from telegram_download_chat.gui.main import main as gui_main
except ImportError:  # pragma: no cover - GUI optional
    gui_main = None
from telegram_download_chat.paths import (
    get_default_config_path,
    get_downloads_dir,
    get_relative_to_downloads_dir,
)

from . import commands
from .arguments import CLIOptions, parse_args
from .commands import (
    analyze_keywords,
    filter_messages_by_subchat,
    split_messages_by_date,
)

_downloader_ctx: DownloaderContext | None = None


def setup_signal_handlers() -> None:
    """Register signal handlers for graceful shutdown."""
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)


def _signal_handler(sig, frame):
    """Handle termination signals and stop active downloads."""
    global _downloader_ctx
    if _downloader_ctx:
        try:
            loop = asyncio.get_running_loop()
            loop.call_soon_threadsafe(_downloader_ctx.stop)
        except RuntimeError:
            _downloader_ctx.stop()
    else:
        sys.exit(0)


def show_config(downloader: TelegramChatDownloader, config: str | None) -> int:
    """Display configuration file path and contents."""
    config_path = Path(config) if config else get_default_config_path()
    downloader.logger.info(f"Configuration file: {config_path}")
    if config_path.exists():
        downloader.logger.info("\nCurrent configuration:")
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                downloader.logger.info(f.read())
        except Exception as e:  # pragma: no cover - just logging
            downloader.logger.error(f"\nError reading config file: {e}")
    else:
        downloader.logger.info(
            "\nConfiguration file does not exist yet. It will be created on first run."
        )
    return 0


async def convert_json_to_txt(
    ctx: DownloaderContext,
    downloader: TelegramChatDownloader,
    args: CLIOptions,
    downloads_dir: Path,
) -> Dict[str, Any]:
    """Convert JSON file to TXT using :mod:`commands`."""
    async with ctx:
        return await commands.convert(downloader, args, downloads_dir)


async def download_folder(
    ctx: DownloaderContext,
    downloader: TelegramChatDownloader,
    args: CLIOptions,
    downloads_dir: Path,
) -> List[Dict[str, Any]]:
    """Download all chats from a folder."""
    async with ctx:
        return await commands.folder(downloader, args, downloads_dir)


async def download_chat(
    ctx: DownloaderContext,
    downloader: TelegramChatDownloader,
    args: CLIOptions,
    downloads_dir: Path,
) -> Dict[str, Any]:
    """Download a single chat."""
    async with ctx:
        return await commands.download(downloader, args, downloads_dir)


async def verify_chat(
    ctx: DownloaderContext,
    downloader: TelegramChatDownloader,
    args: CLIOptions,
    downloads_dir: Path,
) -> Dict[str, Any]:
    """Verify a chat's local export against the server (--verify)."""
    from telegram_download_chat.core.verify import verify_download

    async with ctx:
        return await verify_download(downloader, args, downloads_dir)


async def download_selected_media(
    ctx: DownloaderContext,
    downloader: TelegramChatDownloader,
    args: CLIOptions,
    downloads_dir: Path,
) -> Dict[str, Any]:
    """Targeted media download for --media-ids (no history walk)."""
    async with ctx:
        return await commands.download_media_by_ids(downloader, args, downloads_dir)


async def list_chat_files(
    ctx: DownloaderContext,
    downloader: TelegramChatDownloader,
    args: CLIOptions,
    downloads_dir: Path,
) -> Dict[str, Any]:
    """Emit the chat's media file list for the GUI (--list-files)."""
    from telegram_download_chat.core.verify import list_media_files

    async with ctx:
        return await list_media_files(downloader, args, downloads_dir)


def apply_date_window(args: CLIOptions, logger) -> bool:
    """Validate --max-date and derive --min-date from --last-days, in place.

    Returns False (after logging) when a date is malformed.
    """
    if args.from_date is not None:
        try:
            datetime.strptime(args.from_date, "%Y-%m-%d")
        except ValueError:
            logger.error("Invalid date format for --max-date")
            return False

    # --last-days takes priority over --min-date; compute until when last_days set
    if args.last_days is not None:
        base_str = args.from_date or datetime.utcnow().strftime("%Y-%m-%d")
        try:
            base_date = datetime.strptime(base_str, "%Y-%m-%d")
        except ValueError:
            logger.error("Invalid date format for --max-date")
            return False
        # N days = base_date + (N-1) preceding days (inclusive)
        args.until = (base_date - timedelta(days=max(0, args.last_days - 1))).strftime(
            "%Y-%m-%d"
        )
    return True


async def run_batch(
    ctx: DownloaderContext,
    downloader: TelegramChatDownloader,
    args: CLIOptions,
    downloads_dir: Path,
) -> int:
    """Headless run of the GUI-configured chats (--batch).

    Loads the per-chat configurations the GUI saves (or a JSON file), then
    downloads every enabled chat sequentially, each with its own settings —
    the same work the GUI's Start button performs, without a display.
    """
    from telegram_download_chat.core.chat_config import (
        chat_config_to_cli_args,
        enabled_chat_configs,
        load_chat_configs,
    )

    try:
        configs = load_chat_configs(args.batch or None, downloader.config)
    except ValueError as e:
        downloader.logger.error(str(e))
        return 1

    runnable = enabled_chat_configs(configs)
    if not runnable:
        downloader.logger.error(
            "Batch mode: none of the %d configured chat(s) is enabled with a "
            "chat identifier — nothing to do.",
            len(configs),
        )
        return 1

    downloader.logger.info("Batch mode: downloading %d chat(s)", len(runnable))
    results: List[Dict[str, Any]] = []
    for index, cfg in enumerate(runnable, 1):
        sub_args = parse_args(chat_config_to_cli_args(cfg))
        # Inherit run-level options that are not part of a chat config.
        sub_args = replace(
            sub_args,
            config=args.config,
            proxy_url=args.proxy_url,
            debug=sub_args.debug or args.debug,
            no_fast_download=sub_args.no_fast_download or args.no_fast_download,
            verify=args.verify,
        )
        if not apply_date_window(sub_args, downloader.logger):
            results.append({"chat_id": cfg["chat"], "error": "invalid date format"})
            continue

        # Per-chat downloader knobs normally set once from the top-level args.
        downloader._no_fast_download = bool(sub_args.no_fast_download)
        downloader._media_max_size_mb = sub_args.media_max_size_mb
        downloader._media_min_size_mb = sub_args.media_min_size_mb
        downloader._media_skip_types = sub_args.media_skip_types
        downloader._media_skip_extensions = sub_args.media_skip_extensions
        downloader._media_skip_names = (
            sub_args.media_skip_names or args.media_skip_names
        )
        downloader._skip_programs = sub_args.skip_programs or args.skip_programs or None
        downloader._keep_encrypted = (
            sub_args.keep_encrypted or args.keep_encrypted or None
        )
        downloader._media_ids = sub_args.media_ids
        downloader._repair_mode = bool(sub_args.repair or args.repair)
        downloader._dedup = bool(sub_args.dedup or args.dedup)
        downloader._progress_stats = bool(
            sub_args.progress_stats or args.progress_stats
        )
        downloader._verify_hashes = sub_args.verify_hashes or args.verify_hashes
        downloader._fast_dl_settings = None  # re-resolve per chat
        if sub_args.debug:
            downloader.logger.setLevel(logging.DEBUG)

        downloader.logger.info(
            "[%d/%d] %s %s",
            index,
            len(runnable),
            "Verifying" if sub_args.verify else "Downloading",
            cfg["chat"],
        )
        runner = verify_chat if sub_args.verify else download_chat
        result = await runner(ctx, downloader, sub_args, downloads_dir)
        results.append(result)

    flat_results = [i for r in results for i in (r if isinstance(r, list) else [r])]
    if args.results_json:
        print(json.dumps({"results": flat_results}, ensure_ascii=False, indent=2))

    return (
        0 if all(isinstance(r, dict) and "error" not in r for r in flat_results) else 1
    )


async def async_main() -> int:
    """Entry point for asynchronous CLI operations."""
    global _downloader_ctx
    args = parse_args()
    # Install the Telethon/asyncio log-noise filters before any network
    # activity, so throttling messages during message fetching are covered
    # too (not only once a parallel download starts).
    from telegram_download_chat.core.fast_download import install_telethon_log_filters

    install_telethon_log_filters()
    downloader = TelegramChatDownloader(config_path=args.config)
    if args.preset:
        presets = downloader.config.get("presets", [])
        preset_config = None
        if isinstance(presets, dict):
            preset_config = presets.get(args.preset)
        else:
            for p in presets:
                if p.get("name") == args.preset:
                    preset_config = p.get("args")
                    break
        if not preset_config:
            downloader.logger.error(f"Preset '{args.preset}' not found")
            return 1
        from telegram_download_chat.core.presets import apply_preset

        apply_preset(preset_config, args)
    if args.proxy_url:
        downloader.config.setdefault("settings", {})["proxy_url"] = args.proxy_url
    downloader._no_fast_download = bool(args.no_fast_download)
    downloader._media_max_size_mb = args.media_max_size_mb
    downloader._media_min_size_mb = args.media_min_size_mb
    downloader._media_skip_types = args.media_skip_types
    downloader._media_skip_extensions = args.media_skip_extensions
    downloader._media_skip_names = args.media_skip_names
    downloader._skip_programs = args.skip_programs or None  # None: use the config
    downloader._keep_encrypted = args.keep_encrypted or None
    downloader._media_ids = args.media_ids
    downloader._repair_mode = bool(args.repair)
    downloader._dedup = bool(args.dedup)
    downloader._progress_stats = bool(args.progress_stats)
    downloader._verify_hashes = args.verify_hashes

    ctx = DownloaderContext(downloader, cli=True)
    _downloader_ctx = ctx

    try:
        if args.show_config:
            return show_config(downloader, args.config)

        if args.debug:
            downloader.logger.setLevel(logging.DEBUG)
            downloader.logger.debug("Debug logging enabled")

        if not apply_date_window(args, downloader.logger):
            return 1

        # In batch mode chats come from the saved configurations instead of
        # the positional argument.
        chats = args.chats or ([args.chat] if args.chat else [])
        if args.batch is None and not chats:
            downloader.logger.error("Chat identifier is required")
            return 1

        stop_file = Path(tempfile.gettempdir()) / "telegram_download_stop.tmp"
        if inspect.iscoroutinefunction(downloader.set_stop_file):
            await downloader.set_stop_file(str(stop_file))
        else:
            downloader.set_stop_file(str(stop_file))

        downloads_dir = Path(
            downloader.config.get("settings", {}).get("save_path", get_downloads_dir())
        )
        downloads_dir.mkdir(parents=True, exist_ok=True)

        # Headless batch mode: run the GUI-configured chats and exit.
        if args.batch is not None:
            return await run_batch(ctx, downloader, args, downloads_dir)

        results = []
        for chat_id in chats:
            chat_args = replace(args, chat=chat_id, chats=[chat_id])

            if (
                chat_args.subchat
                and not chat_args.output
                and not chat_id.endswith(".json")
            ):
                downloader.logger.error(
                    "--subchat requires an existing JSON file as input"
                )
                return 1

            if chat_id.endswith(".json"):
                result = await convert_json_to_txt(
                    ctx, downloader, chat_args, downloads_dir
                )
            elif chat_id.startswith("folder:"):
                result = await download_folder(
                    ctx, downloader, chat_args, downloads_dir
                )
            elif args.list_files:
                result = await list_chat_files(
                    ctx, downloader, chat_args, downloads_dir
                )
            elif args.media_ids:
                # Selected files only: fetch just those messages by id
                # instead of re-walking the chat history.
                result = await download_selected_media(
                    ctx, downloader, chat_args, downloads_dir
                )
            elif args.verify:
                result = await verify_chat(ctx, downloader, chat_args, downloads_dir)
            else:
                result = await download_chat(ctx, downloader, chat_args, downloads_dir)

            results.append(result)

        flat_results = [i for r in results for i in (r if isinstance(r, list) else [r])]

        if args.results_json:
            print(json.dumps({"results": flat_results}, ensure_ascii=False, indent=2))

        return (
            0
            if all(isinstance(r, dict) and "error" not in r for r in flat_results)
            else 1
        )

    except Exception as e:  # pragma: no cover - just logging
        downloader.logger.exception(f"An error occurred: {e}")
        return 1
    finally:
        _downloader_ctx = None


def _reconfigure_utf8(stream) -> None:
    """Reconfigure a single text stream to UTF-8 in place, if it supports it."""
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        reconfigure(encoding="utf-8", errors="replace")
    except (ValueError, OSError):  # pragma: no cover - detached/odd streams
        pass


def configure_console_utf8() -> None:
    """Force UTF-8 on the process's stdout/stderr.

    On Windows the default stdio encoding follows the locale codepage (e.g.
    cp1251), so log lines containing Cyrillic chat names are written as
    single-byte mojibake that the GUI — which reads the subprocess pipe as
    UTF-8 — renders as replacement characters. Reconfiguring in place keeps the
    existing stream objects valid (so the logging handler already bound to
    ``sys.stderr`` picks up the new encoding) while guaranteeing UTF-8 output.
    """
    _reconfigure_utf8(sys.stdout)
    _reconfigure_utf8(sys.stderr)


def main() -> int:
    """Synchronous entry point for the CLI."""
    configure_console_utf8()
    setup_signal_handlers()
    if (len(sys.argv) >= 2 and sys.argv[1] == "gui") or len(sys.argv) == 1:
        if gui_main is not None:
            try:
                gui_main()
                return 0
            except Exception as e:  # pragma: no cover - GUI optional
                print(f"Error starting GUI: {e}", file=sys.stderr)
                print(e, file=sys.stderr)
                return 1
        else:
            print(
                "GUI dependencies not installed. Please install with: pip install 'telegram-download-chat[gui]'",
                file=sys.stderr,
            )
            return 1

    try:
        return asyncio.run(async_main())
    except KeyboardInterrupt:
        print("Operation cancelled by user", file=sys.stderr)
        return 1
    except Exception as e:  # pragma: no cover - just logging
        print(f"Unhandled exception: {e}", file=sys.stderr)
        return 1


__all__ = [
    "async_main",
    "main",
    "parse_args",
    "apply_date_window",
    "run_batch",
    "CLIOptions",
    "commands",
    "filter_messages_by_subchat",
    "analyze_keywords",
    "show_config",
    "convert_json_to_txt",
    "download_folder",
    "download_chat",
    "get_relative_to_downloads_dir",  # used in tests via commands
]
