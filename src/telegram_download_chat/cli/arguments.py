"""Command line argument parsing for telegram-download-chat."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from typing import List, Optional

from telegram_download_chat import __version__


@dataclass
class CLIOptions:
    """Parsed command line options."""

    chat: Optional[str] = None
    chats: List[str] = field(default_factory=list)
    output: Optional[str] = None
    limit: int = 0
    since_id: Optional[int] = None
    config: Optional[str] = None
    debug: bool = False
    show_config: bool = False
    subchat: Optional[str] = None
    subchat_name: Optional[str] = None
    user: Optional[str] = None
    from_date: Optional[str] = None
    last_days: Optional[int] = None
    until: Optional[str] = None
    split: Optional[str] = None
    sort: str = "asc"
    results_json: bool = False
    keywords: Optional[str] = None
    preset: Optional[str] = None
    media: bool = False
    media_max_size_mb: Optional[float] = None
    media_min_size_mb: Optional[float] = None
    media_skip_types: Optional[str] = None
    media_skip_extensions: Optional[str] = None
    media_skip_names: Optional[str] = None
    skip_programs: bool = False
    keep_encrypted: bool = False
    media_ids: Optional[str] = None
    exclude_users: Optional[str] = None
    repair: bool = False
    dedup: bool = False
    progress_stats: bool = False
    overwrite: bool = False
    proxy_url: Optional[str] = None
    export_html: bool = False
    html_media_links: bool = False
    export_pdf: bool = False
    media_placeholders: bool = False
    no_fast_download: bool = False
    comments: bool = False
    comments_limit: Optional[int] = None
    comments_min_reactions: int = 0
    reactions: bool = False
    # Headless batch mode: None = off, "" = use the GUI's saved chats from the
    # app config, otherwise a path to a JSON file with chat configurations.
    batch: Optional[str] = None
    verify: bool = False
    verify_hashes: bool = False
    list_files: bool = False


def parse_args(argv: Optional[list[str]] = None) -> CLIOptions:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Download Telegram chat history to JSON"
    )

    parser.add_argument(
        "chat", nargs="?", help="Chat identifier (username, phone number, or chat ID)"
    )
    parser.add_argument(
        "--batch",
        nargs="?",
        const="",
        default=None,
        metavar="FILE",
        help=(
            "Run headless using the per-chat configurations saved by the GUI: "
            "downloads every enabled chat with its own settings, one after "
            "another. With no FILE, the chats saved in the app config are "
            "used (configure them once on the GUI's Configuration tab). FILE may "
            "point to a JSON file instead: a list of chat configurations or "
            'an object with a "chats" key'
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output file path (default: <chat_name>.json)",
        default=None,
    )
    parser.add_argument(
        "-l",
        "--limit",
        type=int,
        default=0,
        help="Maximum number of messages to download (default: 0 - no limit)",
    )
    parser.add_argument(
        "--since-id",
        type=int,
        help="Start downloading after the specified message ID",
    )
    parser.add_argument(
        "-c",
        "--config",
        default=None,
        help="Path to config file (default: OS-specific location)",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument(
        "--show-config",
        action="store_true",
        help="Show the current configuration file location and exit",
    )
    parser.add_argument(
        "--subchat",
        type=str,
        help="Filter messages for txt by subchat id or URL (only for JSON to TXT conversion)",
    )
    parser.add_argument(
        "--subchat-name",
        type=str,
        help="Name for the subchat directory (default: subchat_<subchat_id>)",
    )
    parser.add_argument(
        "--user",
        type=str,
        help="Filter messages by sender ID (e.g., 12345 or user12345)",
    )
    parser.add_argument(
        "--max-date",
        "--from",
        dest="from_date",
        type=str,
        help="Only download messages on or before this date (format: YYYY-MM-DD). Also used as base date for --last-days.",
    )
    parser.add_argument(
        "--last-days",
        dest="last_days",
        type=int,
        help="Number of days back from --max-date (or today) to download",
    )
    parser.add_argument(
        "--min-date",
        "--until",
        dest="until",
        type=str,
        help="Only download messages on or after this date (format: YYYY-MM-DD)",
    )
    parser.add_argument(
        "--split",
        choices=["month", "year", "topics"],
        help=(
            "Split output: by month, by year, or by forum topic "
            "(one <chat>/<topic_slug>/ subdirectory per topic)"
        ),
    )
    parser.add_argument(
        "--sort",
        choices=["asc", "desc"],
        default="asc",
        help="Sort messages by date (default: asc)",
    )
    parser.add_argument(
        "-v", "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "--results-json",
        action="store_true",
        help="Output results summary as JSON to stdout",
    )
    parser.add_argument(
        "--keywords",
        type=str,
        help="Comma-separated keywords to search in messages",
    )
    parser.add_argument(
        "--preset",
        type=str,
        help="Name of preset from config to use",
    )
    parser.add_argument(
        "--media",
        action="store_true",
        help="Download all media attachments (images, videos, audio, documents, etc.)",
    )
    parser.add_argument(
        "--media-max-size-mb",
        dest="media_max_size_mb",
        type=float,
        default=None,
        help=(
            "Skip media files larger than this size in MB (requires --media; "
            "omit or 0 for no limit). Uses Telegram's declared file size, so "
            "oversized files are skipped before any bytes are transferred"
        ),
    )
    parser.add_argument(
        "--list-files",
        dest="list_files",
        action="store_true",
        help=(
            "List the chat's media files (id, name, type, size, date, "
            "author, and whether already downloaded) as structured events "
            "for the GUI's selective-download manager; downloads nothing"
        ),
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help=(
            "Verify instead of download: re-walk the chat's message metadata "
            "on the server (no media bytes) for the same date window and "
            "report messages/attachments missing from the local export. "
            "With --media, attachments are checked against the current "
            "size/type filters. Works with --batch to audit every enabled "
            "chat. Exit code is non-zero when anything is missing"
        ),
    )
    parser.add_argument(
        "--verify-hashes",
        action="store_true",
        help=(
            "Cryptographic file integrity: during downloads, check each "
            "file against Telegram's SHA-256 chunk hashes right after "
            "transfer (a corrupt file is deleted and re-fetched next run) "
            "and record its full-file SHA-256 in attachments/.hashes.json "
            "for offline re-verification. With --verify, also deep-check "
            "existing files against that manifest (and against Telegram for "
            "files not yet recorded)"
        ),
    )
    parser.add_argument(
        "--media-min-size-mb",
        dest="media_min_size_mb",
        type=float,
        default=None,
        help=(
            "Skip media files smaller than this size in MB (requires --media; "
            "useful for excluding thumbnails and tiny files)"
        ),
    )
    parser.add_argument(
        "--media-ids",
        dest="media_ids",
        type=str,
        default=None,
        help=(
            "Targeted download: fetch only these messages by id (no history "
            "walk) and download their media. Comma-separated list, or @path "
            "to a file with one id per line (requires --media; used by the "
            "GUI's selective download queue). Already-present files are "
            "validated and re-downloaded only when invalid"
        ),
    )
    parser.add_argument(
        "--exclude-users",
        dest="exclude_users",
        type=str,
        default=None,
        help=(
            "Comma-separated sender ids to exclude, e.g. '12345,user6789' — "
            "their messages (and media) are dropped before saving"
        ),
    )
    parser.add_argument(
        "--progress-stats",
        dest="progress_stats",
        action="store_true",
        help=(
            "Include downloaded/total size, current speed, and ETA in the "
            "media download progress log lines"
        ),
    )
    parser.add_argument(
        "--dedup",
        action="store_true",
        help=(
            "Skip downloading duplicate content: a file that was re-posted or "
            "re-uploaded, or that a chat saved in a neighbouring folder "
            "already has, reuses the copy on disk and is marked successful "
            "(requires --media; index kept in attachments/.dedup.json)"
        ),
    )
    parser.add_argument(
        "--repair",
        action="store_true",
        help=(
            "Check-and-repair mode: resume the download (fills missing "
            "messages), and re-validate every already-downloaded file "
            "against its expected size and recorded hash — corrupt or "
            "incomplete files are deleted and re-downloaded"
        ),
    )
    parser.add_argument(
        "--media-skip-types",
        dest="media_skip_types",
        type=str,
        default=None,
        help=(
            "Comma-separated media categories to exclude from download "
            "(requires --media), e.g. 'images' or 'images,videos'. Valid: "
            "images, videos, audio, stickers, documents, archives, contacts, "
            "locations, polls, other"
        ),
    )
    parser.add_argument(
        "--media-skip-extensions",
        dest="media_skip_extensions",
        type=str,
        default=None,
        help=(
            "Comma-separated filename extensions to always skip (requires "
            "--media), e.g. 'webp,tgs,mp4'. The leading dot and case are "
            "ignored, so 'webp', '.webp', and 'WEBP' are equivalent."
        ),
    )
    parser.add_argument(
        "--media-skip-names",
        dest="media_skip_names",
        type=str,
        default=None,
        help=(
            "Comma-separated words or phrases; files with one of them in their "
            "name are not downloaded (requires --media), e.g. "
            "'cracked,premium desktop'. Whole words only; case and punctuation "
            "are ignored"
        ),
    )
    parser.add_argument(
        "--skip-programs",
        dest="skip_programs",
        action="store_true",
        help=(
            "Do not keep programs (requires --media): files such as .exe, .msi "
            "or .bat are not downloaded, and a zip, rar or 7z archive with one "
            "inside is deleted right after its download. So are "
            "password-protected archives, see --keep-encrypted. Damaged and "
            "split archives cannot be checked and are kept"
        ),
    )
    parser.add_argument(
        "--keep-encrypted",
        dest="keep_encrypted",
        action="store_true",
        help=(
            "With --skip-programs: keep password-protected archives, unless "
            "their file list shows a program"
        ),
    )
    parser.add_argument(
        "--no-fast-download",
        action="store_true",
        help=(
            "Disable parallel multi-connection media downloads "
            "(use single-stream Telethon downloader)"
        ),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing output files instead of resuming",
    )
    parser.add_argument(
        "--proxy-url",
        type=str,
        default=None,
        help="Proxy URL for Telegram connection (e.g. socks5://host:1080, http://host:8080)",
    )
    parser.add_argument(
        "--html",
        dest="export_html",
        action="store_true",
        help="Export chat as a Telegram-style HTML file",
    )
    parser.add_argument(
        "--html-media-links",
        dest="html_media_links",
        action="store_true",
        help="Show clickable file path captions under each media element in HTML export",
    )
    parser.add_argument(
        "--pdf",
        dest="export_pdf",
        action="store_true",
        help="Export chat as a PDF document",
    )
    parser.add_argument(
        "--media-placeholders",
        action="store_true",
        help="Insert media type indicators (e.g. [photo], [file=name.pdf]) in TXT output",
    )
    parser.add_argument(
        "--comments",
        action="store_true",
        help=(
            "Download post comments from a channel's linked discussion group "
            "(channel-only; no-op on other entities and channels without comments)"
        ),
    )
    parser.add_argument(
        "--comments-limit",
        dest="comments_limit",
        type=int,
        default=None,
        help=(
            "Max comments to fetch per post (requires --comments; "
            "omit for unlimited)"
        ),
    )
    parser.add_argument(
        "--comments-min-reactions",
        dest="comments_min_reactions",
        type=int,
        default=0,
        help=(
            "Drop channel comments whose total reaction count is below N before "
            "they are saved (requires --comments; 0 = keep all). Applied after "
            "--comments-limit, so the limit caps how many are fetched and this "
            "trims the low-reaction ones"
        ),
    )
    parser.add_argument(
        "--reactions",
        action="store_true",
        help=(
            "Append each message's reactions as an inline text suffix "
            "(e.g. [👍5 ❤️2]) in the TXT output"
        ),
    )

    args = parser.parse_args(argv)

    chat_list: List[str] = []
    if args.chat:
        chat_list = [c.strip() for c in args.chat.split(",") if c.strip()]
        args.chat = chat_list[0]

    args_dict = vars(args)
    args_dict["chats"] = chat_list
    return CLIOptions(**args_dict)


__all__ = ["CLIOptions", "parse_args"]
