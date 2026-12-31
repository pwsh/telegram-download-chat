# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Telegram Download Chat is a Python CLI utility that downloads and analyzes Telegram chat history. It provides both command-line and GUI interfaces for downloading messages from chats, groups, channels, or archived exports and saving them in JSON/TXT formats.

### Key Components

- **Core Engine** (`core/` package): Contains `TelegramChatDownloader` (`downloader.py`, composed from mixins) plus helper modules (`auth`, `auth_utils`, `config`, `download`, `entities`, `media`, `fast_download`, `messages`, `context`, `render`, `progress`, `comments`, `citations`, `reactions`, `topics`, `presets`, `update_checker`, `app_updater`) built on Telethon. (A legacy top-level `core.py` shim was archived — the `core/` package always shadowed it at import time, so it was unreachable.)
- **CLI Interface** (`cli/` package): `__init__.py` (`main`/`async_main`, GUI dispatch, signal handling), `arguments.py` (`CLIOptions`, `parse_args`), `commands.py` (download/convert/folder commands plus keyword, subchat, and date-split helpers)
- **GUI Interface** (`gui/` package): PySide6-based — `main.py`, `worker.py` (CLI subprocess + progress parsing), `tabs/` (download/convert/settings), `widgets/`, `windows/`, `auth/`, `utils/`
- **Web Interface** (`web/` package): Streamlit UI, launched via `telegram-download-chat-web`
- **MCP Server** (`mcp/` package): Model Context Protocol server exposing Telegram chat tools for AI assistants
- **Configuration** (`paths.py`): Handles config file management and application directories

### Architecture

The application follows a modular design:
1. **Configuration Layer**: YAML-based config with API credentials and user settings
2. **Telegram Client Layer**: Telethon wrapper for authenticated API communication
3. **Processing Layer**: Message filtering, date splitting, format conversion
4. **Interface Layer**: CLI and GUI frontends sharing the same core functionality

## Development Commands

Use `.venv` virtual environment.

### Setup Development Environment
```bash
# Install in development mode with all dependencies
pip install -e ".[dev,gui]"

# Or install from requirements
pip install -r requirements.txt
```

### Testing
```bash
# Run tests
pytest

# Run tests with async support
pytest -v

# Run specific test
pytest tests/test_telegram_download_chat.py::TestClass::test_method

# Opt-in end-to-end export tests against a live Telegram group (skipped by default).
# Requires an authenticated session and membership in the test group.
TG_E2E=1 pytest -m e2e   # override the group via TG_E2E_GROUP
```

After export/render changes, save live e2e results to the repo's `./data` directory
(gitignored; the dir is kept via `data/.gitkeep`) rather than a path outside the repo.

- Tests are feature-scoped `tests/test_<feature>.py`; there is no `conftest.py` — shared JSON fixtures live in `tests/fixtures/`.
- `asyncio_mode = "auto"` (pyproject), so async tests need no `@pytest.mark.asyncio` decorator.

### Code Quality
```bash
# Format code
black src/ tests/

# Sort imports
isort src/ tests/

# Type checking
mypy src/

# Pre-commit hooks (git-cliff CHANGELOG.md regeneration, black, isort)
pre-commit run --all-files
```

Black (88 cols) and isort (black profile) are configured in `pyproject.toml`. There is no flake8 config file despite the dev dependency.

### Building
```bash
# Build package
python -m build

# Install from source
pip install .

# Build every Windows distribution in one run (base + portable zips,
# setup.exe, app-<v>.zip update payload, one-file .exe + portable .exe).
# Subsets: -Portable / -Installer / -OneFile.
./build_windows.ps1   # Windows
./build_macos.sh      # macOS (dormant: CI job is commented out)
```

### Release
```bash
# Bump version, run tests, build, and publish
python deploy.py patch   # or: minor | major
```
- `deploy.py` runs, in order: `python -m bumpversion <part>` (only when the part is given) → `pytest -v` (aborts on failure) → clean `dist/`/`build/`/`src/*.egg-info` + `python -m build` → `twine check dist/*` → `twine upload dist/*`.
- If a step fails and you re-run, skip the already-completed steps.
- To fold release fixups into the version-bump commit, amend it (`git commit --amend`).
- Version plumbing: bumpversion (`.bumpversion.cfg`) patches `pyproject.toml` + `src/telegram_download_chat/__init__.py`, commits, and tags `v{new_version}`. `pyproject.toml` also carries a `[tool.bumpversion] current_version` block that must be kept in sync with `.bumpversion.cfg` (they have drifted before). The runtime version itself comes from setuptools_scm (git tags → generated `_version.py`).
- CI: `.github/workflows/test.yml` runs `pytest --cov` (Ubuntu, py3.12) on pushes/PRs. Pushing a `v*` tag triggers `.github/workflows/build.yml`, which builds the Windows exe, the Inno Setup installer + `app-<version>.zip` update asset, publishes to PyPI, and creates the GitHub release.

### Agent plugin generation
`skills/telegram-download-chat/SKILL.md` is the single source of truth for the AI-agent plugins. `python scripts/gen_agent_plugins.py` regenerates the derived artifacts (`.cursor/rules/telegram-download-chat.mdc`, `.codex/prompts/telegram-download-chat.md`, Claude plugin under `.claude-plugin/`). Never edit the generated files directly — `tests/test_agent_plugins.py` fails if they drift from the skill. After editing the skill, rerun the generator.

### Running
```bash
# CLI mode
python -m telegram_download_chat username

# GUI mode  
python -m telegram_download_chat gui
# or
telegram-download-chat gui
```

Note: `launcher.py` is the PyInstaller entry point; use `python -m telegram_download_chat` for direct runs. (The old repo-root `main.py` was archived — it was unreferenced and imported the nonexistent `telegram_download_chat.gui_app`.)

## Configuration

- Config file auto-created at OS-specific locations (see `paths.py`)
- Requires Telegram API credentials from https://my.telegram.org
- Example config in `config.example.yml`
- Supports optional proxy via `proxy_url` in config or `--proxy-url` CLI flag (socks5/socks4/http)
- GUI provides config editing interface

## Key Features to Understand

### Message Processing
- Downloads via Telethon's `iter_messages()` with pagination
- Supports resume from interruption using temporary files
- Can filter by date ranges, specific users, or message threads
- Outputs JSON (full metadata), TXT (human-readable), and optionally HTML/PDF formats
- Output is organized per-chat: `<chat_name>/messages.json`, `<chat_name>/messages.txt`, optionally `messages.html`/`messages.pdf`, and `<chat_name>/attachments/`

### Authentication
- Uses Telethon sessions for persistent login
- GUI handles phone/code/password flow
- CLI opens browser for authentication

### Filtering & Splitting
- `--subchat`: Extract message threads/replies
- `--split`: Split output by month/year, or `--split topics` to split a forum into one `<chat>/<topic_slug>/` subdirectory per topic (`core/topics.py`)
- `--user`: Filter by specific sender
- `--max-date`: Messages on or before this date
- `--min-date`: Messages on or after this date
- `--media-placeholders`: Insert media type indicators (e.g. `[photo]`, `[file=name.pdf]`) in TXT output
- `--media-min-size-mb N` / `--exclude-users ids` / `--repair` / `--media-ids list|@file` / `--list-files`: min-size skip (mirrors `--media-max-size-mb`, `_resolve_media_min_size_bytes`); drop messages from given sender ids before saving (`filter_out_excluded_users` in `cli/commands.py`); repair mode re-validates cached files (size + recorded hash via `_cached_file_is_valid`) and re-downloads bad ones (`_resolve_repair_mode`); targeted by-id download — `--media-ids` dispatches to `commands.download_media_by_ids`, which fetches only the selected messages via batched `get_messages(ids=…)` (no history walk), downloads their media with repair-mode validation for present files, and patches `attachment_path` into the existing messages.json (`_update_attachment_paths`); `_resolve_media_only_ids` accepts `@path`; metadata-only file list emitting `file_entry`/`file_list_done` events (`list_media_files` in `core/verify.py`) that powers the GUI selective-download manager.
- Live concurrency: `download_all_media` uses a fixed worker pool (`_MAX_CONCURRENCY` workers) each gated by `_live_concurrency_limit()`, which re-reads `settings.media_concurrency` from the config file every `_CONCURRENCY_REFRESH_SECONDS` — so a mid-run GUI change raises/lowers active downloads. Throttle backoff now lowers a `_throttle_ceiling` instead of retiring semaphore slots.
- GUI restructure: a persistent `StatusHeader` (stage/chat/progress) sits above a `QTabWidget` of Configuration (renamed Download; hosts a collapsible "Global settings" group with base folder = `settings.save_path`, concurrency, speed limit), Convert, Files, Preview, Log, Settings. Log/Files/Preview are dedicated tabs (no splitter); the View menu shows/hides each tab (persisted as `window.tab_<key>`). `FileListWidget` gained the selective-download manager (`begin_file_list`/`add_file_entry`/`end_file_list`, checkbox rows, filter bar, `download_requested`/`list_files_requested` signals); `MainWindow._retrieve_file_list` runs `--list-files`, `_download_selected_files` runs `--media-ids` (targeted by-id fetch — no `--overwrite`, no history re-download). The download form's mode combo is now resume/overwrite/repair; min/max size on their own row; exclude-users field; the command preview shows only the selected chat.
- `--media-skip-types T`: comma-separated media categories to exclude from download (requires `--media`; valid names = `MEDIA_CATEGORIES` in `core/media.py`; config fallback `settings.media_skip_types`). Excluded files are filtered out of `media_messages` upfront (`_resolve_media_skip_types`) so they never download and never count toward progress totals. The GUI exposes per-type checkboxes (images/videos/audio/documents/archives/stickers/polls/other) per chat: `DEFAULT_CHAT_CONFIG` carries a `media_<type>` bool each, and `media_skip_types_from_config` (in `core/chat_config.py`) maps the unchecked ones to `--media-skip-types` ("other" also covers contacts/locations; the legacy `skip_images` flag is still honored). `--media-skip-extensions E` (per-chat `media_skip_extensions`, `_resolve_media_skip_extensions`) additionally skips files by filename extension (dot/case-insensitive), filtered in the same `_is_downloadable` pass.
- Oldest-first media + only-new-messages window: `download_all_media` sorts `media_messages` oldest→newest and tracks a completeness watermark (highest contiguous prefix of fully-resolved files), emitting a day-granular `watermark` progress event as each older day finishes. The GUI (`_on_watermark`) advances the running chat's `until` (min date) to the day before, safely and incrementally, for resume-mode chats only; `_maybe_advance_only_new_window` does the same from the CLI's end-of-run `date_range` event (newest message date). `DownloadTab.advance_only_new_window` reopens a stale `from_date` (max date) to tomorrow when it would precede the new min.
- Per-file live progress: `_make_file_progress_callback` wraps the rate-limiter callback and emits throttled (≥0.5s apart) `media_file` events (`file`, `received`, `total`) during each transfer; the worker forwards them via `media_file_progress = Signal(dict)` and the Files panel renders in-flight bytes/percent/speed per row (`update_media_file_progress`), overwritten by the final `media` event.
- `cryptg` is a hard dependency: without it Telethon decrypts MTProto in pure Python (~0.8 MB/s single-threaded — measured 839× slower than cryptg's AES-NI path), which users experience as a ~300 KB/s ceiling that looks like rate limiting. `_warn_if_slow_crypto()` logs a clear warning at media-run start when neither cryptg nor libssl is available. (The FastTelethon gist's `pyaesni` suggestion is superseded by cryptg — maintained, prebuilt wheels.)
- Adaptive throttle backoff: Telegram exposes no queryable bandwidth quota, only signals (FloodWait, dropped sockets). `_reduce_threads_on_throttle` first halves per-file connections (generation-guarded); once at 1, `_request_concurrency_shrink` retires file-concurrency semaphore slots (15s cooldown between shrinks) down to individual sequential downloads. Reductions are counted in `MediaStats.throttle_reductions` and surfaced with final `connections × files` in the summary line/event and the GUI stats bar.
- Telethon/asyncio log noise: `install_telethon_log_filters()` (`core/fast_download.py`) installs process-wide, one-time filters that rewrite/suppress routine throttling messages ("Server closed the connection", "wrong session ID" security errors, reconnect AttributeError spam, "Attempt N at new auth_key failed", asyncio "Task was destroyed" for telethon tasks). Cleanup-timeout senders get their network loops cancelled and are parked in `_ORPHANED_SENDERS` so pending tasks aren't GC'd mid-run.
- `--media-max-size-mb N`: skip media files whose Telegram-declared size exceeds N MB (requires `--media`; 0/omit = unlimited; config fallback `settings.media_max_size_mb`). Enforced in `_download_message_media_detailed` before any bytes are transferred; skips are counted as `skipped_files`/`skipped_bytes` in `MediaStats` and surfaced in the `media_summary` event and summary line. Already-cached files are reported cached even when over the limit. The GUI exposes this as a "Max file size" spin next to the media checkbox.
- `--media`: Download all media types with organized category directories (images/, videos/, documents/, audio/, stickers/, contacts/, locations/, polls/, etc.) and concurrent downloads (5 simultaneous). Supports photos, videos, documents, audio, stickers, contacts (VCF), geo locations (JSON), polls, dice, and games. Files above ~5 MB use parallel multi-connection MTProto chunking (FastTelethon-style, see `core/fast_download.py`); connection count auto-tunes per Premium status (Premium=4, free=2) and is overridable via `media_parallel_connections` in config. Threshold is overridable via `media_parallel_threshold_mb`. Earlier defaults (8/4 connections, 1 MB threshold) triggered Telegram's per-account throttling and stalled the run. During long throttled runs, Telegram file references can expire before a file is reached; these are automatically refetched (by message id) and the download is retried once via the standard single-stream downloader.
- `--no-fast-download`: Disable the parallel chunked downloader and fall back to single-stream Telethon for all files.

### Channel Comments
- `--comments` (broadcast-channel only): resolves the channel's linked discussion supergroup (`GetFullChannelRequest` → `linked_chat_id`) and fetches its comments in a **single date-bounded pass** rather than one request per post. `fetch_discussion_messages` pages the linked discussion group once via `client.iter_messages(entity)`, bounded by the in-window posts' earliest date (`_earliest_post_date`) — a comment is always newer than its post, so the pass stops once it goes older. `map_discussion_to_comments` then maps each discussion message to its parent channel post by thread root: forwarded root messages carry `fwd_from.channel_post` (the original channel post id), building `root_to_post`, and each comment resolves its post via `reply_to_top_id or reply_to_msg_id`. This replaces the old per-post `iter_messages(channel_entity, reply_to=post_id)` scan, turning ~one request per post into a few dozen for the whole channel. Each comment is normalized so the existing render logic nests it under its post: `reply_to.reply_to_msg_id` and the top-level `reply_to_msg_id` are set to the channel post id, `comment_of=<post_id>` is added, and the native discussion id is preserved as `discussion_msg_id`. Comments mapping to out-of-window posts (root never seen) are skipped with a debug log. Comments are appended into the same `messages.json` (then deduped). Because comments live in a separate id space, comment records (those carrying `comment_of`) are excluded from the post-based resume cursor and `_dedup_messages` keys them by `(comment_of, id)` to avoid collisions with channel post ids. On a resume collision, a freshly-fetched comment carrying `attachment_path` replaces a same-key stale comment that lacks one (`_has_attachment`, mirroring the citation-replace precedent; never demotes a comment that already has a path) — so resume runs finally surface comment media that an earlier export saved without its link.
- `--comments-limit N`: caps comments fetched per post (requires `--comments`; omit/`0`/negative = unlimited). The GUI exposes this as a "Comments per post" dropdown (No limit / 10 / 50 / 100 / 500 / 1000) beside the "Download channel post comments" checkbox.
- `--comments-min-reactions N`: drops comments whose total reaction count (`total_reaction_count`, sum of all reaction counts) is below N, applied inside `map_discussion_to_comments` *after* the per-post `--comments-limit` cap and *before* comment media is downloaded (so dropped comments never trigger a media fetch; their raw media messages are excluded by id). `0`/unset keeps all. Filtered comments never reach `messages.json`/`.txt`/`.html`.
- A `type: "comments"` structured progress event (posts done/total, comments so far) is emitted once for the single discussion pass (`posts_done == posts_total == len(post_ids)`) via `core/progress.py` and surfaced by `gui/worker.py` parallel to the `media` event. Comment fetching is implicitly bounded by the in-window posts' date floor.
- Comment media: under `--media`, comments carrying media are downloaded into the chat's `attachments/` dir (reusing `download_all_media`) and each normalized comment dict is stamped with `attachment_path` so the saved JSON keeps it and HTML renders it inline. Comment dicts hold serialized (non-Telethon) media, so the post-media pass skips them and there is no double-download.
- Comment resume: there is no per-post checkpoint sidecar — the old `<chat>/messages.comments-progress.json` and its helpers were retired with the single-pass rewrite. A resume simply re-fetches the discussion group once (cheap now that it is a single date-bounded pass) and relies on the standard output-merge plus `(comment_of, id)` dedup to stay duplicate-free; the Part A attachment-aware replace rule (above) additionally lets a re-fetched comment recover a missing `attachment_path`.

### Citations (outside-window replies)
- `core/citations.py`: after a download, `fetch_outside_window_citations` (in `cli/commands.py`) collects reply-target ids that are referenced but not present in `messages` (`collect_missing_cited_ids`) and fetches them by id via `get_messages(ids=...)` so JSON/TXT/HTML show the quoted citation. Runs unconditionally (covers both date-window and finite-`--limit` cases) and is best-effort — failures are logged and skipped. Comment records (`comment_of is not None`) are excluded from both the present-set and the missing-set, and fetched posts can't collide with the comment id-space because dedup keys comments by `(comment_of, id)`.

### Reactions
- `core/reactions.py`: `normalize_reactions` converts Telethon `MessageReactions` into a stable list `[{emoji|custom_emoji_id, count, chosen?, recent?}]`, applied in `messages.py` (`save_messages`) and `render.py`. Idempotent on already-normalized input (resume/convert paths). `render.py` renders them as reaction pills (emoji + count, `chosen` highlighted; custom emoji show a star placeholder with the document id in the tooltip).
- `total_reaction_count` (sum of all counts) and `format_reactions_text` (`"👍5 ❤️2 ⭐3"`, custom emoji → `⭐`) are shared helpers in `core/reactions.py`. `--reactions` appends `format_reactions_text` as an inline `[…]` suffix to each message's TXT line (`save_messages_as_txt`, off by default); `total_reaction_count` backs both `--comments-min-reactions` and the HTML comment filter.
- HTML comment filter: `render.py` stamps each `.bbl` with `data-reactions` (the message's `reactions_total`) and, when the page has comments, renders a "top N%" filter bar. `_comment_reaction_percentiles(totals)` precomputes each percentile's reaction threshold + matching count server-side (buttons: All / Top 50% / 20% / 10% / 5%); a small vanilla-JS handler hides comment `.bbl` below the chosen threshold live, hides emptied `.grp`, and updates each collapsible `<details>` summary count. Filtering is view-only (nothing is removed from the export).

### Export Formats
- `--html`: Render a Telegram Web-style HTML page (uses Jinja2 templates). Channel comments render in a collapsible per-post `<details>` block (collapsed shows the comment count); the redundant parent-post citation inside each comment is suppressed. When comments are present, a sticky "top N%" reaction filter bar lets the reader hide low-reaction comments live (see Reactions).
- `--pdf`: Render a PDF document (uses ReportLab). Comments render inline (interleaved by timestamp) since the PDF path cannot collapse them.
- Both flags work alongside existing JSON/TXT output and can be combined with `--media` for inline images

### Structured GUI Progress
- The core emits machine-readable progress events (`core/progress.py`) as single JSON stdout lines prefixed with `@@TDCPROGRESS@@` (`PROGRESS_PREFIX`), gated by the `TDC_STRUCTURED_PROGRESS` env var (`PROGRESS_ENV_VAR`).
- The GUI worker sets that env var on the CLI subprocess and parses the lines (`parse_progress_line`) into Qt signals instead of scraping log text; normal CLI runs stay clean. Event types: `messages`, `media`, `media_summary`. In-process callers/tests can pass a `sink` callable to `emit_progress`.
- Each per-file `media` event carries `current`/`total`, `file` (relative path — the *predicted* path when the file was skipped/failed so the GUI can still name the row), `status` (`downloaded`/`cached`/`skipped`/`failed`), `bytes` (on-disk or declared size), and cumulative `downloaded_bytes` for live speed/ETA math. The worker forwards the full dict via the `media_event = Signal(dict)` signal (the legacy `media_progress(int,int,str)` signal remains for compatibility).
- GUI stylesheet helpers live in `gui/utils/styles.py` (e.g. `style_checkboxes`) so unchecked checkboxes match the input background.

### Main window layout (tabbed)
- `MainWindow` = crypto banner + persistent `StatusHeader` (`gui/widgets/status_header.py`: stage line, detail label, progress bar; `set_stage`/`show_busy`/`update_progress`/`set_idle`/`set_complete`) + a `QTabWidget` of Configuration / Convert / Files / Preview / Log / Settings. The Download tab keeps a private `StatusHeader` for standalone use; `MainWindow` replaces it with the shared one. The View menu shows/hides each tab (`_set_tab_visible`, order preserved via `_page_order`; persisted as `window.tab_<key>`). `apply_app_theme(app)` (`gui/utils/styles.py`) installs the app-wide Fusion + Telegram-blue QSS theme; the dark/light variant is picked from the startup palette (`app_theme_stylesheet(dark)`).
- Configuration/Convert/Settings pages are wrapped in `QScrollArea` (`_wrap_in_scroll_area`) so the window can be resized small; Files/Preview/Log are top-level panels.
- The Configuration tab's form (global settings, chats, per-chat settings, command preview) lives in a collapsible "Configuration ▼" section (`set_config_expanded`/`toggle_config`; compact "N of M chats enabled" summary when collapsed; auto-collapses when a run starts; persists via `form_settings.config_expanded`). A separate arrow-toggle collapses the "Global settings (all chats)" form (`_toggle_global_settings`), which writes `settings.save_path` (base download folder), `settings.media_concurrency`, and `settings.media_speed_limit_mbps` directly to the config.
- `LogViewer` auto-scrolls only while the user is at the bottom (`_is_at_bottom` slack check in `append`); scrolling up to read pauses following. `PreviewWidget` (`gui/widgets/preview_widget.py`) is the shared preview pane, injected into `FileListWidget` via `attach_preview`.
- `FileListWidget` is a 6-column `QTreeWidget` (File/Size/Status/Type/Date/Author). During a run: one live row per attachment from `media`/`media_file` events (in-flight bytes/percent/speed) plus the stats bar (files done/total, bytes, speed, ETA) and `media_summary` totals; output files append as "Saved" rows. Selective manager: `begin_file_list`/`add_file_entry`/`end_file_list` populate checkable rows from `--list-files` events; the filter bar narrows by status/type/size/name/author; `download_requested(list-of-ids)` → `MainWindow._download_selected_files` runs `--media --media-ids <ids> --overwrite`; `list_files_requested` → `_retrieve_file_list` runs `--list-files`.
- The Configuration tab shows a live `CommandPreview` (`gui/widgets/command_preview.py`) for the **selected chat only**, copyable and directly editable — an edited command overrides the form on Start (each non-empty line becomes a job, parsed by `parse_commands`) until Reset.

### Stop modes (graceful vs hard)
- The stop file now carries a mode: content `finish` = graceful (stop new activity — message fetching and queued media — but let in-flight transfers complete), anything else = hard (cancel in-flight too). `DownloadMixin.stop(graceful=)` writes it; `_check_stop_signal()` polls/latches it and is used by both the fetch loop and the media watchdog (`_cancel_watchdog` skips cancellation in graceful mode). This also fixed a gap where the stop file wasn't polled at all during the media phase.
- A hard cancel deletes the partially-written file (`asyncio.CancelledError` handler in `_download_message_media_detailed`) — critical because resume treats an existing file as complete, so a surviving partial would never be re-downloaded.
- GUI: `WorkerThread.stop(graceful=)` writes the mode (graceful keeps the output pump running until the subprocess exits on its own). Stop button and window close both prompt: finish current files / stop-or-exit now (deletes partials) / cancel; "finish then exit" sets `_close_after_finish` and the window closes from `_on_worker_finished`. The duplicate legacy `closeEvent` was removed.

### Verification (--verify)
- `core/verify.py` `verify_download`: metadata-only server re-walk of the date window compared against the local `messages.json` (comments/citation backfills excluded) and `attachments/` dir. Expected attachments honor the active `--media-skip-types` / `--media-max-size-mb`; a missing file, zero-byte file, or declared-size mismatch marks the run incomplete (`"error"` key → exit 1). Deleted-on-server messages are informational. Wired as `--verify` (single chat and inside `--batch`; `verify_chat` in `cli/__init__.py`).
- Downloaded attachments get their mtime set to the message's post date (`_stamp_file_date` in `core/media.py`, best-effort).
- `--dedup` (`DedupIndex` in `core/hashes.py`, `attachments/.dedup.json`; per-chat `dedup` key / GUI "Skip duplicates" checkbox): the same file re-posted carries the same document id, so a duplicate is recognized via `_extract_binary_object().id` before any transfer — `_download_message_media_detailed` returns status `"dedup"`, reuses the recorded path, and counts `MediaStats.deduplicated_files/_bytes`. Downloads and cached files seed the index. `core/duplicates.py` + `MediaMixin._reuse_duplicate` extend this: a per-document lock makes a second post wait for a running download of the same file; neighbouring chat folders' indexes are searched too, and a hit there is hard-linked (or copied) into this chat; a re-upload (new id) is recognized by comparing 16 content samples of 128 KiB with files of exactly the same size (4 MiB and up). Any doubt means a normal download.
- `--skip-programs` / `--media-skip-names` (`core/programs.py`; per-chat keys `skip_programs`, `media_skip_names`; off by default): `media_filter` excludes program filenames and unwanted phrases before download; `_block_program` lists a new zip/rar/7z without unpacking and deletes it when a program is inside (status `"blocked"`), recorded as `permanent` in `.unavailable.json` with a reason starting with `BLOCKED_REASON`, so it is not fetched again while the filter is on. Password-protected archives are deleted the same way (reason `ENCRYPTED_REASON`) unless `--keep-encrypted` (`keep_encrypted`, GUI "Keep password-protected"). Damaged or split archives and files already on disk are kept; archives inside archives are not opened.
- `--progress-stats` (`downloader._progress_stats`): the periodic media progress log gains a size/speed/ETA suffix (`_format_progress_stats`, using `_planned_bytes` emitted in the `media_plan` event). The GUI footer (`MainWindow.download_stats_label`, a permanent status-bar widget) shows remaining size / speed / ETA from the `media_plan` + per-file `media` events.
- GUI global settings (base folder = `settings.save_path`, `media_concurrency`, `media_speed_limit_mbps`, scheduler `auto_refresh_*`) live only in the Configuration tab's collapsible "Global settings" group and save on change (`_save_global_settings` → `global_settings_changed` → `MainWindow._setup_scheduler`); the Settings tab's Downloads group and its Save button were removed.
- Unavailable media: terminal download failures are recorded in `attachments/.unavailable.json` (`UnavailableManifest` in `core/hashes.py`; `_record_unavailable` in `core/media.py`). A `FileReferenceExpiredError` that survives the refetch-retry is marked `permanent` (deleted / self-destructing media; media event status `"unavailable"`, shown as "Unavailable on Telegram" in the Files panel); other failures record as transient with an attempt counter. A later successful download clears the entry. `--verify` checks missing attachments against this manifest (via the predicted rel path) and reports them as `attachments_unavailable` — informational, not incomplete.
- Retry queue: the non-permanent entries in `.unavailable.json` are the retry queue. `save_messages` calls `register_pending_media` **before** writing `messages.json` (which moves the `since_id` resume point), and `retry_pending_media` (`cli/commands.py`) refetches queued files by id on the next run. `downloader._outstanding_media` keeps `run_complete` false while any remain. After `_GIVE_UP_ATTEMPTS` failures a file is retried weekly and counted in `MediaStats.given_up_files`, which does not block `run_complete`.
- Failed name lookups: `FailedLookups` (`core/failed_lookups.py`, `failed_lookups.json` beside the config, per account) is needed because every chat runs in its own process. Record only definite failures; senders of newly fetched messages are looked up again.
- Config writes: `_save_config` (`core/config.py`) merges only `_new_names` into the current file, since the GUI edits the same file during a run. Never write `self.config` back whole.
- `ReasonedTelegramClient` (`core/client.py`) turns Telethon's exhausted retries into a `ValueError` naming the cause. Keep it a `ValueError`: a `FloodWaitError` would make callers repeat the whole retry cycle.
- Unchanged runs: `process_chat_download` skips citations and exports when nothing is new and `.messages.state` matches `_export_fingerprint`. Add any new option that changes export output to that fingerprint.
- Stall protection: `_with_stall_limit` (`core/media.py`) per file; `WorkerThread._watch_silence` (`gui/worker.py`) per process. The GUI one relies on the CLI printing something at least every 2 hours.
- `--verify-hashes` (`core/hashes.py`; per-chat GUI checkbox `verify_hashes` on the media row; config fallback `settings.verify_hashes`): `verify_against_telegram` checks a local file against `upload.getFileHashes` (SHA-256 per 128 KiB chunk; returns None when unavailable — some photos/RPC errors — which is not a failure). Inline: `_post_download_hash_check` runs right after each transfer — a mismatch deletes the corrupt file and counts `MediaStats.hash_failures` (+`hash_verified` on success); every file's full SHA-256 is recorded in `attachments/.hashes.json` (`HashManifest`, saved at end of `download_all_media`) so later checks run offline. Deep verify: `--verify --verify-hashes` compares local files against the manifest first, falls back to Telegram for unrecorded files (then records them), and any mismatch marks the verification incomplete.
- The GUI exposes verification as a "Verify" button beside Start Download (`start_verify` → `_start_run(verify=True)` appends `--verify` to every job); `MainWindow._job_stages` shows a single "Verifying against Telegram" stage for such jobs. Verify never downloads — a normal (resume) run afterwards fetches whatever was reported missing.
- `install_telethon_log_filters()` is now called at CLI startup (`async_main`), not first parallel download, so throttling noise during message fetching is filtered too; it also wraps `sys.unraisablehook` (`_make_unraisable_hook`) to drop Telethon "coroutine ignored GeneratorExit" teardown tracebacks, which bypass logging.

### Headless batch mode (--batch)
- `--batch [FILE]` runs the GUI-configured chats without a display: `run_batch` (`cli/__init__.py`) loads `form_settings.chats` from the app config (or a JSON file: bare list / `{"chats": [...]}` / full `form_settings` dump), filters via `enabled_chat_configs`, and downloads each chat sequentially with its own `CLIOptions` built by `parse_args(chat_config_to_cli_args(cfg))`. Per-chat downloader knobs (`_media_max_size_mb`, `_media_skip_types`, `_no_fast_download`, cached `_fast_dl_settings`) are re-applied per chat.
- The config shape (`DEFAULT_CHAT_CONFIG`) and config→args mapping live in `core/chat_config.py` — the single source of truth shared by the GUI (`_build_cmd_args_for` delegates to it) and batch mode, so GUI runs and `--batch` runs are identical. `apply_date_window` (extracted from `async_main`) resolves `--last-days` per chat.
- `__main__.py` propagates `main()`'s exit code via `sys.exit` (it used to swallow it), so schedulers detect failed `python -m telegram_download_chat` runs; exit is 0 only when every chat succeeded.

### Per-chat configurations + job queue
- Chats are a list of per-chat config dicts (`DEFAULT_CHAT_CONFIG` in `gui/tabs/download_tab.py`): identifier, `enabled` flag, `output_dir` (empty = default `<downloads>/<chat>/`; set → `--output <dir>/messages.json`), plus every download preference (limit/dates/media/max-size/html/pdf/comments/mode). The selector combo + Add/Remove buttons manage the list; the settings form reads/writes the selected chat (`_chat_to_form`/`_form_to_chat`, guarded by `_loading_form`).
- `start_download` emits `download_started(list-of-jobs)` (`{"args", "output", "chat"}`), one job per enabled chat (`_build_jobs`). `MainWindow` runs them sequentially via a job queue (`_start_next_job`/`_on_worker_finished` chaining); Stop clears the queue. Log/files-panel reset happens once per run, results accumulate across jobs.
- Settings persist as `form_settings.chats` (list) + `form_settings.current_chat`; `_migrate_legacy_settings` converts the pre-list layout (single `chat` string + shared flags) on first load.

### Download performance & scheduling
- `settings.media_concurrency` (1–10, default 5) replaces the hardcoded per-run file fan-out in `download_all_media` (`_resolve_media_concurrency`).
- `settings.media_speed_limit_mbps` (0 = unlimited) creates a shared token-bucket `RateLimiter` (`core/rate_limiter.py`) per run (`_resolve_rate_limiter`); both download paths pace themselves via an awaited progress callback (`limiter.throttle_callback()` — Telethon and `fast_download.download_file` both await async progress callbacks), so the cap bounds total bandwidth across concurrent files.
- The GUI exposes these plus a scheduler in Settings → Downloads (`_setup_downloads_group` in `gui/tabs/settings_tab.py`; saving emits `download_settings_changed`). `MainWindow._setup_scheduler` arms a `QTimer` from `settings.auto_refresh_enabled`/`auto_refresh_interval_minutes`; `_on_scheduled_refresh` re-runs all enabled chats (skipped while a run is active) — with the default resume mode this is an incremental "check for new content".
- TDLib (github.com/tdlib/td) was evaluated as an alternative backend and rejected: it's a native C++ library needing per-platform binaries and its own session format, which would break the pip install, the embeddable Windows build, and existing sessions. Its useful ideas (parallel chunked downloads, bounded concurrency, bandwidth control, local caching) are implemented natively here on Telethon.

### Update Checker (Windows GUI)
- `core/update_checker.py` queries GitHub `releases/latest`, parses the `vX.Y.Z` tag, and compares versions. The installer download URL (`telegram-download-chat.exe`) is resolved on Windows only; other platforms open the releases page.
- Surfaced via the Settings tab "Software Update" group; stale concurrent checks are discarded via a monotonic request-id guard.

### PyInstaller Integration
- Custom hooks in `_pyinstaller/` for bundling
- Platform-specific build scripts
- GUI auto-launches when no CLI args provided

### Windows build (single script, all distributions)
- **`build_windows.ps1` is the only build entry point** — one execution produces every package. Stages: (1) embeddable base tree, (2) portable zip, (3) one-file PyInstaller builds, (4) `setup.exe` via ISCC. The one-file stage runs before the installer, and a default run warns-and-skips the installer when Inno Setup is absent (an explicit `-Installer` still fails), so the optional external tool can never cost you the other artifacts. `dist\` is cleaned once up front so no stage wipes another's output; switches `-Portable` / `-Installer` / `-OneFile` build a subset (default: all). The superseded `build_windows_embed.ps1` / `build_windows_installer.ps1` were merged into it and archived.
- The build produces a two-part portable distribution so per-release updates are ~150 KB instead of re-shipping the runtime:
  - **Base** (`runtime/`): the official Windows *embeddable* CPython + all third-party packages (`pip install --target runtime/site-packages`) + launchers (`telegram-download-chat.cmd` CLI, `telegram-download-chat-gui.vbs` GUI). A `pythonXY._pth` points the interpreter at `..\site-packages` and `..\..\app`. Installed once; re-shipped only on a Python/dependency bump (the Python minor version is pinned, so deps' `.pyd` are ABI-locked to it).
  - **App** (`app/`): only our `telegram_download_chat` source, replaced wholesale on each release.
- `scripts/package_embed.py` is the build-time half (unit-tested in `tests/test_package_embed.py`): `build_app_zip` makes `app-<version>.zip` (source + generated `_version.py` + `version.txt`, no bytecode). CLI: `package_embed.py build-app …`. There is **no** manifest/per-file-diff (the old `package_portable.py` onedir scheme was removed) — the app part is small enough to replace wholesale.
- `core/app_updater.py` is the **runtime** half shipped *inside* the app (unit-tested in `tests/test_app_updater.py`): `find_app_install_dir` (detects the `<install>/app/telegram_download_chat` + sibling `runtime/` layout), `download_app_zip`, `apply_app_update` (atomic `app/` swap: optional sha256 verify → extract to temp → validate payload → rename-swap with rollback), and `perform_app_update` (download + apply, refuses when not an embeddable install). Manual CLI: `python -m telegram_download_chat.core.app_updater apply <zip> <install-dir>`.
- GUI integration (`gui/tabs/settings_tab.py`): when an update is available **and** `find_app_install_dir()` is non-None, the "Download" button becomes **"Update now"** and runs `perform_app_update(update_checker.get_app_update_url(latest))` on a worker thread, then offers a restart (relaunch via `QProcess.startDetached(sys.executable, ["-m","telegram_download_chat","gui"])`). Otherwise it falls back to opening the release/installer URL in the browser. `update_checker.get_app_update_url(version)` builds the `app-<version>.zip` asset URL.
- `setup.exe` (`installer.iss`, sanity-tested in `tests/test_installer_inno.py`): Inno Setup wrapper around the portable tree, compiled by `build_windows.ps1` stage 4 (`/dMyAppVersion=<resolved version>`) into `dist\telegram-download-chat-v<version>-setup.exe`. Install is **per-user** (`PrivilegesRequired=lowest`, `DefaultDirName={localappdata}\Programs\...`) and shortcuts run `runtime\python\pythonw.exe -m telegram_download_chat gui` with `WorkingDir={app}` — both deliberate so the in-app updater can swap `app\` without elevation and without `app\` being the process cwd. The release workflow (`.github/workflows/build.yml`) installs Inno Setup via choco, runs `build_windows.ps1` once, and publishes the setup.exe, `app-<version>.zip` (the in-app update asset), the portable zip, the one-file `telegram-download-chat.exe`, and the single-file portable `telegram-download-chat-portable-<version>.exe` (a PyInstaller build carrying `hooks/rthook_portable.py`, which defaults `TDC_DATA_DIR` to `data\` beside the .exe). The shipped icon `assets/icon.ico` is a multi-size ICO (16–256 px); a 256-only ICO renders broken at small shortcut/taskbar sizes (guarded by `tests/test_icon.py`).

### MCP Server
- Exposes `telegram_get_messages` and `telegram_connection_status` tools
- Uses task queue for serialized API calls
- Supports stdio (Claude Desktop) and HTTP transports
- Run with: `python -m telegram_download_chat.mcp`