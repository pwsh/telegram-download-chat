"""Main window for the Telegram Download Chat GUI."""

import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QStatusBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from telegram_download_chat.gui.tabs.convert_tab import ConvertTab

# Import our custom widgets and tabs
from telegram_download_chat.gui.tabs.download_tab import DownloadTab
from telegram_download_chat.gui.tabs.settings_tab import SettingsTab
from telegram_download_chat.gui.utils.config import ConfigManager
from telegram_download_chat.gui.widgets.file_list import FileListWidget
from telegram_download_chat.gui.widgets.log_viewer import LogViewer
from telegram_download_chat.gui.worker import WorkerThread
from telegram_download_chat.paths import get_downloads_dir


class MainWindow(QMainWindow):
    """Main window for the Telegram Download Chat application."""

    # Signal emitted when the window is about to close
    about_to_close = Signal()

    def __init__(self, parent=None):
        """Initialize the main window.

        Args:
            parent: Parent widget
        """
        super().__init__(parent)
        self.config = ConfigManager()
        self.worker_thread = None
        self._files_before_download = set()  # Track files before download starts
        self._job_queue: List[Dict[str, Any]] = []  # Pending per-chat download jobs
        self._job_total = 0
        self._job_num = 0
        self._run_files: List[str] = []  # Files collected across the whole run
        # Stage plan of the running job: [(key, label), ...] + active index.
        self._stages: List[tuple] = []
        self._stage_index = -1
        # Set when the user chose "finish downloads, then exit": the window
        # closes automatically once the worker finishes.
        self._close_after_finish = False

        # Scheduled refresh: periodically re-runs all enabled chats (resume
        # mode makes this an incremental "check for new content").
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._on_scheduled_refresh)
        # Ticks once a second to render the time until the next scheduled
        # refresh in the status bar; runs only while the refresh is armed.
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._update_refresh_countdown)
        self._setup_ui()
        self._connect_signals()
        self._load_settings()
        self._setup_scheduler()

        # Set window title (include the application version)
        from telegram_download_chat import __version__

        self.setWindowTitle(f"Telegram Download Chat v{__version__}")

        # Set window icon if available
        try:
            from telegram_download_chat.gui.main import get_icon_path

            icon_path = get_icon_path()
            if icon_path:
                self.setWindowIcon(QIcon(icon_path))

                # Set application ID for Windows taskbar (if not already set by main.py)
                if sys.platform == "win32" and not hasattr(self, "_app_id_set"):
                    try:
                        import ctypes

                        myappid = "telegram.download.chat.gui.1.0"
                        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                            myappid
                        )
                        self._app_id_set = True
                    except Exception as e:
                        logging.warning(f"Could not set AppUserModelID: {e}")

            else:
                logging.warning(
                    "Window icon not found in any of the expected locations"
                )
        except Exception as e:
            logging.warning(f"Failed to set window icon: {e}", exc_info=True)

    def _setup_ui(self):
        """Set up the user interface."""
        # Create central widget and main layout
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        # Main layout
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(5, 5, 5, 5)
        main_layout.setSpacing(5)

        # Create menu bar
        self._create_menu_bar()

        # Warning banner shown when the cryptg speed module is missing
        # (downloads would be CPU-limited to a few hundred KB/s).
        self._setup_crypto_banner(main_layout)

        # Persistent status header (stage + chat + progress) above the tabs,
        # so run state stays visible on any tab.
        from telegram_download_chat.gui.widgets.status_header import StatusHeader

        self.status_header = StatusHeader()
        main_layout.addWidget(self.status_header)

        # Tab widget holds every panel: Configuration, Convert, Files,
        # Preview, Log, Settings.
        self.tab_widget = QTabWidget()
        self.log_viewer = LogViewer()
        self.file_list = FileListWidget()
        from telegram_download_chat.gui.widgets.preview_widget import PreviewWidget

        self.preview_widget = PreviewWidget()
        # The files panel writes previews into the shared Preview tab.
        self.file_list.attach_preview(self.preview_widget)

        self._create_tabs()

        # Persistent Start/Verify/Stop action bar (moved out of the
        # Configuration tab) — sits under the status header so the controls
        # are available no matter which tab is showing.
        main_layout.addWidget(self.download_tab.action_bar)

        main_layout.addWidget(self.tab_widget)

        # Create status bar with a permanent download-stats footer (remaining
        # size, current speed, ETA) on the right — visible on any tab and
        # separate from the transient status message on the left.
        from PySide6.QtWidgets import QLabel

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready")
        self.download_stats_label = QLabel("")
        self.download_stats_label.setStyleSheet("color: #2AABEE; padding: 0 6px;")
        self.status_bar.addPermanentWidget(self.download_stats_label)
        # Live connection usage: "conn <in use>/<available>" (available =
        # current file limit × connections per file, after any throttling).
        self.connections_label = QLabel("")
        self.connections_label.setStyleSheet("color: #888888; padding: 0 6px;")
        self.connections_label.setToolTip(
            "Telegram connections: actively in use / currently allowed "
            "(concurrent downloads × parallel connections per file, after "
            "any rate-limit reductions)"
        )
        self.status_bar.addPermanentWidget(self.connections_label)
        # Countdown to the next scheduled refresh (empty when not armed).
        self.refresh_label = QLabel("")
        self.refresh_label.setStyleSheet("color: #888888; padding: 0 6px;")
        self.refresh_label.setToolTip(
            "Time until the next scheduled refresh of all enabled chats"
        )
        self.status_bar.addPermanentWidget(self.refresh_label)
        # Live download accounting for the footer.
        self._dl_total_bytes = 0
        self._dl_start = None

        # Set initial size
        self.resize(960, 820)

    def _setup_crypto_banner(self, parent_layout):
        """Add the missing-cryptg warning banner (hidden when cryptg is OK).

        Without cryptg, Telegram traffic is decrypted in pure Python and
        media downloads cap at a few hundred KB/s — worth a visible warning,
        not just a log line.
        """
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton

        from telegram_download_chat.core.media import accelerated_crypto_available

        self.crypto_banner = QWidget()
        self.crypto_banner.setStyleSheet(
            "QWidget { background-color: #7a4c00; border-radius: 6px; }"
            "QLabel { color: #ffe0b2; background: transparent; }"
            "QPushButton { background-color: #995f00; color: #fff3e0;"
            " border: none; border-radius: 4px; padding: 4px 10px; }"
            "QPushButton:hover { background-color: #b37000; }"
        )
        banner_layout = QHBoxLayout(self.crypto_banner)
        banner_layout.setContentsMargins(10, 6, 6, 6)

        label = QLabel(
            "⚠ Downloads will be slow (~300 KB/s): the 'cryptg' speed module "
            "is not installed."
        )
        label.setWordWrap(True)
        banner_layout.addWidget(label, 1)

        fix_btn = QPushButton("How to fix")
        fix_btn.clicked.connect(self._show_crypto_fix_help)
        banner_layout.addWidget(fix_btn)

        dismiss_btn = QPushButton("×")
        dismiss_btn.setFixedWidth(28)
        dismiss_btn.setToolTip("Hide this warning for this session")
        dismiss_btn.clicked.connect(lambda: self.crypto_banner.setVisible(False))
        banner_layout.addWidget(dismiss_btn)

        try:
            missing = not accelerated_crypto_available()
        except Exception:
            missing = False
        self.crypto_banner.setVisible(missing)
        parent_layout.addWidget(self.crypto_banner)

    def _show_crypto_fix_help(self):
        """Explain why cryptg matters and exactly how to install it."""
        command = f'"{sys.executable}" -m pip install cryptg'
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Install cryptg for fast downloads")
        box.setText(
            "<b>Why:</b> All Telegram traffic is encrypted. Without the "
            "<code>cryptg</code> module, every downloaded byte is decrypted "
            "in pure Python, which caps media downloads at roughly "
            "100–300 KB/s no matter how fast your connection is. With "
            "cryptg, decryption uses hardware acceleration and is hundreds "
            "of times faster.<br><br>"
            "<b>How to install:</b> run this command, then restart the "
            "application:"
        )
        box.setInformativeText(command)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        copy_btn = box.addButton("Copy command", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Close)
        box.exec()
        if box.clickedButton() is copy_btn:
            QApplication.clipboard().setText(command)
            self.status_bar.showMessage("Install command copied to clipboard", 5000)

    def _create_menu_bar(self):
        """Create the menu bar."""
        menubar = self.menuBar()

        # File menu
        file_menu = menubar.addMenu("&File")

        # Exit action
        exit_action = QAction("E&xit", self)
        exit_action.setShortcut(QKeySequence.Quit)
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        # View menu — show/hide each panel's tab.
        view_menu = menubar.addMenu("&View")
        self.toggle_config_action = self._add_tab_toggle(
            view_menu, "Show &Configuration", "config"
        )
        self.toggle_convert_action = self._add_tab_toggle(
            view_menu, "Show Con&vert", "convert"
        )
        self.toggle_files_action = self._add_tab_toggle(
            view_menu, "Show &Files", "files"
        )
        self.toggle_preview_action = self._add_tab_toggle(
            view_menu, "Show &Preview", "preview"
        )
        self.toggle_log_action = self._add_tab_toggle(view_menu, "Show &Log", "log")

        # Help menu
        help_menu = menubar.addMenu("&Help")

        # About action
        about_action = QAction("&About", self)
        about_action.triggered.connect(self._show_about_dialog)
        help_menu.addAction(about_action)

        # About Qt action
        about_qt_action = QAction("About &Qt", self)
        about_qt_action.triggered.connect(QApplication.aboutQt)
        help_menu.addAction(about_qt_action)

    @staticmethod
    def _wrap_in_scroll_area(widget: QWidget) -> QScrollArea:
        """Wrap a tab page in a scroll area.

        QTabWidget's minimum height is driven by its *tallest* page, which
        kept the whole top splitter pane from being resized small. Scroll
        areas have a tiny minimum, so the user can drag the pane down to
        just the controls and the page content scrolls instead.
        """
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setWidget(widget)
        return area

    def _add_tab_toggle(self, menu, label: str, key: str):
        """Add a checkable View-menu action that shows/hides a tab."""
        action = QAction(label, self, checkable=True)
        action.setChecked(True)
        action.triggered.connect(
            lambda checked, k=key: self._set_tab_visible(k, checked)
        )
        menu.addAction(action)
        return action

    def _create_tabs(self):
        """Create the main tabs. Configuration is the renamed Download tab."""
        self.download_tab = DownloadTab()
        self._pages = {}
        self._page_titles = {}
        self._page_order = ["config", "convert", "files", "preview", "log", "settings"]

        # The download form drives the shared header, not its own.
        self.download_tab.status_header = self.status_header
        self._pages["config"] = self._wrap_in_scroll_area(self.download_tab)
        self._page_titles["config"] = "Configuration"

        self.convert_tab = ConvertTab()
        self._pages["convert"] = self._wrap_in_scroll_area(self.convert_tab)
        self._page_titles["convert"] = "Convert"

        # Files / Preview / Log are top-level panels (no scroll wrapper).
        self._pages["files"] = self.file_list
        self._page_titles["files"] = "Files"
        self._pages["preview"] = self.preview_widget
        self._page_titles["preview"] = "Preview"
        self._pages["log"] = self.log_viewer
        self._page_titles["log"] = "Log"

        self.settings_tab = SettingsTab()
        self._pages["settings"] = self._wrap_in_scroll_area(self.settings_tab)
        self._page_titles["settings"] = "Settings"

        for key in self._page_order:
            self.tab_widget.addTab(self._pages[key], self._page_titles[key])
        # Back-compat alias used by _show_settings-style helpers.
        self._settings_page = self._pages["settings"]

    def _set_tab_visible(self, key: str, visible: bool):
        """Show or hide a tab by inserting/removing it in its canonical slot."""
        page = self._pages.get(key)
        if page is None:
            return
        idx = self.tab_widget.indexOf(page)
        if visible and idx == -1:
            # Insert at the position implied by _page_order among visible tabs.
            before = self._page_order[: self._page_order.index(key)]
            insert_at = 0
            for k in before:
                if self.tab_widget.indexOf(self._pages[k]) != -1:
                    insert_at += 1
            self.tab_widget.insertTab(insert_at, page, self._page_titles[key])
        elif not visible and idx != -1:
            self.tab_widget.removeTab(idx)

    def _connect_signals(self):
        """Connect signals to slots."""
        # Connect download tab signals
        self.download_tab.download_started.connect(self._start_download)
        self.download_tab.download_stopped.connect(self._stop_download)
        self.download_tab.config_toggled.connect(self._on_config_toggled)

        # Connect convert tab signals
        self.convert_tab.conversion_started.connect(self._start_conversion)
        self.convert_tab.conversion_stopped.connect(self._stop_conversion)

        # Connect settings tab signals
        self.settings_tab.api_credentials_saved.connect(self._on_api_credentials_saved)
        self.settings_tab.auth_state_changed.connect(self._on_auth_state_changed)
        self.download_tab.global_settings_changed.connect(self._setup_scheduler)

        # Connect log viewer signals
        self.log_viewer.log_copied.connect(
            lambda: self.status_bar.showMessage("Log copied to clipboard", 3000)
        )

        # Connect file list signals
        self.file_list.open_requested.connect(self._open_downloads_folder)
        self.file_list.copy_requested.connect(self._copy_file_to_clipboard)
        self.file_list.file_selected.connect(self._show_file_preview)
        self.file_list.list_files_requested.connect(self._retrieve_file_list)
        self.file_list.download_requested.connect(self._download_selected_files)

        # Set up keyboard shortcuts
        self.setup_shortcuts()

    def _load_settings(self):
        """Load settings from config."""
        self.config.load()

        try:
            # Load window geometry
            geometry_hex = self.config.get("window.geometry")
            if geometry_hex and isinstance(geometry_hex, str):
                try:
                    # Convert hex string back to QByteArray
                    from PySide6.QtCore import QByteArray

                    geometry = QByteArray.fromHex(geometry_hex.encode("utf-8"))
                    if not geometry.isEmpty():
                        self.restoreGeometry(geometry)
                except Exception as e:
                    logging.warning(f"Error restoring window geometry: {e}")

            # Load window state
            state_hex = self.config.get("window.state")
            if state_hex and isinstance(state_hex, str):
                try:
                    # Convert hex string back to QByteArray
                    from PySide6.QtCore import QByteArray

                    state = QByteArray.fromHex(state_hex.encode("utf-8"))
                    if not state.isEmpty():
                        self.restoreState(state)
                except Exception as e:
                    logging.warning(f"Error restoring window state: {e}")

            # Load tab visibility from the View-menu actions.
            for key, action in self._tab_toggle_actions().items():
                visible = bool(self.config.get(f"window.tab_{key}", True))
                action.setChecked(visible)
                self._set_tab_visible(key, visible)

        except Exception as e:
            logging.error(f"Error loading window settings: {e}")
            # Continue with default settings

    def _save_settings(self):
        """Save window settings to config.

        Reloads the on-disk config first so keys written by other components
        (the Configuration tab's global settings — base folder, concurrency,
        speed limit, scheduler — which use their own ConfigManager) are
        preserved rather than clobbered by this instance's stale copy. This
        reloads the *dict* only, not the widgets, so it does not disturb the
        window's tab-visibility state (saved from the menu actions below).
        """
        try:
            self.config.load()
        except Exception as e:
            logging.warning(f"Could not reload config before save: {e}")
        try:
            geometry = self.saveGeometry()
            state = self.saveState()

            # Convert QByteArray to hex string for YAML serialization
            if not geometry.isEmpty():
                geometry_hex = bytes(geometry).hex()
                self.config.set("window.geometry", geometry_hex)

            if not state.isEmpty():
                state_hex = bytes(state).hex()
                self.config.set("window.state", state_hex)

            # Save each tab's visibility from its View-menu action.
            for key, action in self._tab_toggle_actions().items():
                self.config.set(f"window.tab_{key}", action.isChecked())

        except Exception as e:
            logging.error(f"Error saving window settings: {e}")

        # Save config
        self.config.save()

    def _on_config_toggled(self, expanded: bool):
        """Collapsing the config form now just frees space within its own
        (scrollable) Configuration tab — no cross-panel rebalancing needed."""
        return

    def _setup_scheduler(self):
        """(Re)arm the auto-refresh timer from the saved download settings."""
        try:
            self.config.load()
            enabled = bool(self.config.get("settings.auto_refresh_enabled", False))
            minutes = int(
                self.config.get("settings.auto_refresh_interval_minutes", 60) or 60
            )
        except Exception as e:
            logging.warning(f"Failed to read scheduler settings: {e}")
            return
        self._refresh_timer.stop()
        if enabled and minutes > 0:
            self._refresh_timer.start(minutes * 60 * 1000)
            self.status_bar.showMessage(
                f"Scheduled refresh armed: every {minutes} minutes", 5000
            )
            logging.info("Auto-refresh scheduled every %d minutes", minutes)
            self._countdown_timer.start()
            self._update_refresh_countdown()
        else:
            self._countdown_timer.stop()
            if hasattr(self, "refresh_label"):
                self.refresh_label.setText("")

    def _pause_scheduled_refresh(self):
        """Stop the refresh timer and countdown while a run is in progress."""
        self._refresh_timer.stop()
        self._countdown_timer.stop()
        label = getattr(self, "refresh_label", None)
        if label is not None:
            enabled = False
            try:
                enabled = bool(self.config.get("settings.auto_refresh_enabled", False))
            except Exception:
                pass
            label.setText("⟳ refresh after this run" if enabled else "")

    def _update_refresh_countdown(self):
        """Render 'next refresh in H:MM:SS' in the status bar."""
        label = getattr(self, "refresh_label", None)
        if label is None:
            return
        if not self._refresh_timer.isActive():
            label.setText("")
            return
        secs = max(0, int(self._refresh_timer.remainingTime())) // 1000
        hours, rem = divmod(secs, 3600)
        minutes, seconds = divmod(rem, 60)
        clock = (
            f"{hours}:{minutes:02d}:{seconds:02d}"
            if hours
            else f"{minutes}:{seconds:02d}"
        )
        label.setText(f"⟳ next refresh in {clock}")

    def _on_scheduled_refresh(self):
        """Run all enabled chats when the refresh interval elapses.

        Skipped silently while a download is already running. With the
        default "Only new messages" mode this fetches only new content.
        """
        if (self.worker_thread and self.worker_thread.isRunning()) or self._job_queue:
            logging.info("Scheduled refresh skipped: a download is running")
            return
        jobs = self.download_tab._build_jobs()
        if not jobs:
            logging.info("Scheduled refresh skipped: no enabled chats configured")
            return
        self.log_viewer.append(
            f"\nScheduled refresh: checking {len(jobs)} chat(s) for new content…"
        )
        self.download_tab._set_download_in_progress(True)
        self._start_download(jobs)

    def _start_download(self, jobs: List[Dict[str, Any]]):
        """Start a download run: one job (CLI invocation) per enabled chat.

        Args:
            jobs: Job dicts from the download tab:
                {"args": [...], "output": "<dir or ''>", "chat": "<id>"}
        """
        # Update UI immediately to show we're starting
        self.download_tab.start_btn.setEnabled(False)
        self.download_tab.stop_btn.setEnabled(True)
        self.status_bar.showMessage("Starting download...")

        # Hold the scheduled refresh while this run is active: a refresh that
        # fired now would be skipped anyway, and counting down during a
        # multi-hour download is misleading. The interval is re-armed from
        # scratch when the run finishes, so the next refresh is a full
        # interval after completion.
        self._pause_scheduled_refresh()

        self._job_queue = list(jobs)
        self._job_total = len(self._job_queue)
        self._job_num = 0
        self._run_files = []

        # Reset the log and files panel once per run (not per job).
        self.log_viewer.clear()
        self.file_list.begin_media_run()

        # Snapshot existing files before the run so we know what's new.
        scan_dirs = {str(get_downloads_dir())}
        scan_dirs.update(job["output"] for job in self._job_queue if job.get("output"))
        self._files_before_download = set()
        for scan_dir in scan_dirs:
            p = Path(scan_dir)
            if p.exists():
                for ext in ("*.json", "*.txt"):
                    self._files_before_download.update(
                        str(f.absolute()) for f in p.rglob(ext) if f.is_file()
                    )

        self._start_next_job()

    @staticmethod
    def _job_stages(args: List[str]) -> List[tuple]:
        """The visible stage plan for a job, derived from its CLI args."""
        if "--verify" in args:
            # Verification: a server metadata scan, then (when media is in
            # scope) an audit of every expected file on disk.
            stages = [("messages", "Verifying: scanning messages on Telegram")]
            if "--media" in args:
                stages.append(("media", "Verifying: checking local files"))
            return stages
        if "--media-ids" in args:
            # Selected-files download: brief by-id fetch, then media.
            return [
                ("messages", "Fetching selected messages"),
                ("media", "Downloading selected files"),
            ]
        stages = [("messages", "Fetching messages")]
        if "--comments" in args:
            stages.append(("comments", "Fetching comments"))
        if "--media" in args:
            stages.append(("media", "Downloading media"))
        if "--html" in args or "--pdf" in args:
            stages.append(("export", "Exporting HTML/PDF"))
        return stages

    @staticmethod
    def _status_verb(args: List[str]) -> str:
        """The status-bar verb for a job ('Verifying' for audits)."""
        return "Verifying" if "--verify" in args else "Downloading"

    def _set_stage(self, key: str, detail: str = ""):
        """Activate the stage ``key`` and render the stage line.

        Args:
            key: Stage key from the job's stage plan.
            detail: Optional live counter appended to the stage label.
        """
        for i, (stage_key, label) in enumerate(self._stages):
            if stage_key == key:
                self._stage_index = i
                parts = []
                name = getattr(self, "_current_chat_name", "") or ""
                if name:
                    parts.append(name)
                if self._job_total > 1:
                    parts.append(f"Chat {self._job_num}/{self._job_total}")
                prefix = " — ".join(parts)
                if prefix:
                    prefix += " — "
                text = f"{prefix}Stage {i + 1}/{len(self._stages)}: {label}"
                if detail:
                    text += f" — {detail}"
                self.status_header.set_stage(text)
                return

    def _on_chat_info(self, event: Dict[str, Any]):
        """Label the status header and Files panel with the resolved chat name."""
        name = str(event.get("name") or "").strip()
        if not name:
            return
        self._current_chat_name = name
        # Re-render the current stage line now that we have a friendly name.
        if 0 <= self._stage_index < len(self._stages):
            self._set_stage(self._stages[self._stage_index][0])
        self.file_list.set_channel_name(name)

    def _start_next_job(self):
        """Dequeue and start the next per-chat download job."""
        if not self._job_queue:
            return
        job = self._job_queue.pop(0)
        self._job_num += 1
        chat = job.get("chat") or ""
        # Show the configured identifier until the worker reports the resolved
        # channel/group name via a chat_info event.
        self._current_chat_name = chat
        # Per-job "only new messages" tracking: the job we're running, the
        # newest message date reported, and whether any media failed (so we
        # only advance the min date after a fully-complete run).
        self._current_job = job
        self._job_newest_date = None
        self._job_failed = False
        self._job_media_summary = None

        # Stage plan for this job's progress display.
        self._stages = self._job_stages(job.get("args") or [])
        self._stage_index = -1
        self._set_stage("messages")
        self.status_header.show_busy()

        if self._job_total > 1:
            verb = self._status_verb(job.get("args") or [])
            self.status_bar.showMessage(
                f"{verb} chat {self._job_num}/{self._job_total}: {chat}"
            )
            self.log_viewer.append(
                f"\n=== Chat {self._job_num}/{self._job_total}: {chat} ==="
            )

        # Use a single shot timer to start the worker asynchronously
        # This allows the UI to update before we start the potentially blocking operations
        QTimer.singleShot(
            100,
            lambda: self._start_worker_thread(job["args"], job.get("output") or ""),
        )

    def _start_worker_thread(self, cmd_args: List[str], output_dir: str):
        """Start the worker thread with the given command and output directory.

        This method is called asynchronously after the UI has been updated.

        Args:
            cmd_args: Command line arguments for the download
            output_dir: Output directory for downloaded files
        """
        try:
            # Stop any existing download
            if self.worker_thread and self.worker_thread.isRunning():
                self.worker_thread.stop()
                self.worker_thread.wait()

            # Create and start worker thread. The main progress bar is driven
            # only by the typed per-stage signals below — the generic
            # `progress` signal uses an adaptive fake maximum for message
            # fetching, which used to show a misleading 100% before media
            # downloads even began.
            self.worker_thread = WorkerThread(cmd_args, output_dir)
            self.worker_thread.log.connect(self._on_worker_log)
            self.worker_thread.status_update.connect(self.status_bar.showMessage)
            self.worker_thread.media_progress.connect(self._on_media_progress)
            self.worker_thread.media_event.connect(self.file_list.update_media_progress)
            self.worker_thread.media_file_progress.connect(
                self.file_list.update_media_file_progress
            )
            self.worker_thread.media_summary.connect(self.file_list.set_media_summary)
            self.worker_thread.media_summary.connect(self._on_media_summary_stage)
            self.worker_thread.media_summary.connect(self._track_media_failures)
            self.worker_thread.chat_info.connect(self._on_chat_info)
            self.worker_thread.date_range.connect(self._on_date_range)
            self.worker_thread.watermark.connect(self._on_watermark)
            self.worker_thread.connections_event.connect(self._on_connections_event)
            self.worker_thread.verify_progress.connect(self._on_verify_progress)
            self.worker_thread.media_plan.connect(self._on_media_plan)
            self.worker_thread.media_event.connect(self._on_media_footer)
            self.worker_thread.media_file_progress.connect(self._on_media_file_footer)
            self.worker_thread.message_progress.connect(self._on_message_progress)
            self.worker_thread.comments_progress.connect(self._on_comments_progress)
            self.worker_thread.file_entry.connect(self.file_list.add_file_entry)
            self.worker_thread.file_list_done.connect(self._on_file_list_done)
            self.worker_thread.finished.connect(self._on_worker_finished)

            # Update UI
            self.status_bar.showMessage(f"{self._status_verb(cmd_args)}...")

            # Start the worker
            self.worker_thread.start()

        except Exception as e:
            logging.error(f"Error starting download: {e}", exc_info=True)
            self.status_bar.showMessage(f"Error: {str(e)}", 5000)
            self.download_tab.start_btn.setEnabled(True)
            self.download_tab.stop_btn.setEnabled(False)

    def _tab_toggle_actions(self):
        """Map of tab-key -> its View-menu toggle action."""
        return {
            "config": self.toggle_config_action,
            "convert": self.toggle_convert_action,
            "files": self.toggle_files_action,
            "preview": self.toggle_preview_action,
            "log": self.toggle_log_action,
        }

    def _retrieve_file_list(self):
        """Scan the selected chat's files into the selective-download manager."""
        if self.worker_thread and self.worker_thread.isRunning():
            self.status_bar.showMessage("A download is already running", 4000)
            return
        jobs = self.download_tab._build_jobs()
        if not jobs:
            self.status_bar.showMessage("Add an enabled chat first", 4000)
            return
        job = jobs[0]  # the file manager operates on one chat at a time
        args = [a for a in job["args"] if a not in ("--overwrite", "--repair")]
        if "--media" not in args:
            args.append("--media")
        args.append("--list-files")
        self.file_list.begin_file_list()
        self.tab_widget.setCurrentWidget(self._pages["files"])
        self._job_queue = []
        self._job_total = 1
        self._job_num = 0
        self._run_files = []
        self.status_header.show_busy("Retrieving file list")
        QTimer.singleShot(
            50, lambda: self._start_worker_thread(args, job.get("output") or "")
        )

    def _on_file_list_done(self, total: int):
        """Finish a file-list scan."""
        self.file_list.end_file_list(total)
        self.status_bar.showMessage(f"Listed {total} media files", 5000)

    def _download_selected_files(self, message_ids: list):
        """Queue a download restricted to the checked file ids (--media-ids)."""
        if self.worker_thread and self.worker_thread.isRunning():
            self.status_bar.showMessage("A download is already running", 4000)
            return
        jobs = self.download_tab._build_jobs()
        if not jobs or not message_ids:
            return
        job = jobs[0]
        args = [a for a in job["args"] if a not in ("--overwrite", "--repair")]
        if "--media" not in args:
            args.append("--media")
        # Targeted mode: the CLI fetches only these messages by id (no
        # history walk); already-present files are validated and only
        # re-downloaded when invalid.
        args += ["--media-ids", ",".join(message_ids)]
        self.log_viewer.append(
            f"\nQueuing {len(message_ids)} selected file(s) for download…"
        )
        self.download_tab._set_download_in_progress(True)
        self._start_download(
            [{"args": args, "output": job.get("output") or "", "chat": job["chat"]}]
        )

    def _stop_download(self):
        """Stop the run, asking whether to finish files already downloading."""
        if not (self.worker_thread and self.worker_thread.isRunning()):
            self._job_queue = []
            return

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Stop Download")
        box.setText(
            "Files may still be downloading.\n\n"
            "Finish the files currently in progress before stopping? No new "
            "downloads will start either way; stopping now deletes any "
            "partially-downloaded files."
        )
        finish_btn = box.addButton("Finish current files", QMessageBox.AcceptRole)
        now_btn = box.addButton("Stop now", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(finish_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is not finish_btn and clicked is not now_btn:
            return  # cancelled — keep downloading

        self._job_queue = []  # no further chats in either mode
        graceful = clicked is finish_btn
        if graceful:
            self.log_viewer.append(
                "\nStopping: finishing files in progress, no new downloads..."
            )
            self.status_bar.showMessage("Finishing files in progress…")
        else:
            self.log_viewer.append("\nStopping download and saving messages...")
            self.status_bar.showMessage("Stopping download and saving messages...")
        self.worker_thread.stop(graceful=graceful)

    def _start_conversion(self, files: list, output_dir: str, options: dict):
        """Start a file conversion process.

        Args:
            files: List of files to convert
            output_dir: Output directory for converted files
            options: Conversion options including subchat, user filter, and split options
        """
        try:
            # Prepare base command
            cmd_args = []

            # Add input file (we'll process one file at a time to handle subchats properly)
            input_file = files[0]  # For now, process first file only
            cmd_args.append(input_file)

            # Add output directory
            cmd_args.extend(["--output", output_dir])

            # Add subchat filter if specified
            if options.get("subchat"):
                cmd_args.extend(["--subchat", options["subchat"]])

                # Add subchat name if specified
                if options.get("subchat_name"):
                    cmd_args.extend(["--subchat-name", options["subchat_name"]])

            # Add user filter if specified
            if options.get("user"):
                cmd_args.extend(["--user", options["user"]])

            # Add split option if specified
            if options.get("split"):
                cmd_args.extend(["--split", options["split"]])

            # Start the conversion in a worker thread
            self.worker_thread = WorkerThread(cmd_args, output_dir)
            self.worker_thread.log.connect(self._on_worker_log)
            self.worker_thread.progress.connect(self._on_worker_progress)
            self.worker_thread.finished.connect(self._on_conversion_finished)
            self.worker_thread.start()

            # Update UI
            self.status_bar.showMessage("Starting conversion...")

        except Exception as e:
            self.status_bar.showMessage(f"Error starting conversion: {str(e)}")
            logging.error(f"Error starting conversion: {e}", exc_info=True)

    def _stop_conversion(self):
        """Stop the current conversion process."""
        if self.worker_thread and self.worker_thread.isRunning():
            self.worker_thread.stop()
            self.status_bar.showMessage("Stopping conversion...")

    def _on_conversion_finished(self, files: list, was_stopped: bool):
        """Handle conversion completion.

        Args:
            files: List of converted files
            was_stopped: Whether the conversion was stopped by the user
        """
        try:
            if was_stopped:
                self.status_bar.showMessage("Conversion stopped by user")
                QMessageBox.information(
                    self,
                    "Conversion Stopped",
                    "The conversion was stopped by the user. Partial results have been saved.",
                )
            else:
                self.status_bar.showMessage(
                    f"Conversion completed. {len(files)} files converted."
                )

            # Update file list with converted files
            if files:
                for file in files:
                    self.file_list.add_file(file)

            # Reset Convert tab UI state
            self.convert_tab._set_conversion_in_progress(False)

        except Exception as e:
            logging.error(f"Error in conversion finished handler: {e}", exc_info=True)
            self.status_bar.showMessage(f"Error: {str(e)}")

    def _on_worker_log(self, message: str):
        """Handle log messages from the worker thread.

        Args:
            message: Log message
        """
        self.log_viewer.append(message)

    def _on_worker_progress(self, current: int, maximum: int):
        """Handle progress updates from the worker thread.

        Args:
            current: Current progress value
            maximum: Maximum progress value
        """
        # Update progress in status bar
        if maximum > 0:
            percent = (current / maximum) * 100
            self.status_bar.showMessage(f"Downloading... {percent:.1f}%")

        # Forward progress to download tab if it exists
        if hasattr(self, "download_tab") and hasattr(
            self.download_tab, "update_progress"
        ):
            self.status_header.update_progress(current, maximum)

    def _on_media_progress(self, current: int, total: int, file: str):
        """Handle a structured media-download progress event.

        Args:
            current: Number of media files processed so far.
            total: Total media files to process.
            file: Relative path of the file just downloaded (may be empty).
        """
        if total > 0:
            self._set_stage("media")
            self.status_header.update_progress(current, total, "Media files")

    def _on_comments_progress(self, posts_done: int, posts_total: int, comments: int):
        """Handle a structured comments-fetch progress event.

        Args:
            posts_done: Posts whose comments have been mapped so far.
            posts_total: Total posts in the window.
            comments: Comments collected so far.
        """
        self._set_stage("comments", f"{comments} comments")
        if posts_total > 0:
            self.status_header.update_progress(posts_done, posts_total, "Posts")

    def _on_media_plan(self, event: dict):
        """Record the planned total bytes for the footer's remaining/ETA."""
        import time

        try:
            self._dl_total_bytes = int(event.get("total_bytes") or 0)
        except (TypeError, ValueError):
            self._dl_total_bytes = 0
        self._dl_start = time.monotonic()
        # Footer accounting: completed bytes (from per-file completion events),
        # in-flight bytes per active transfer, and a rolling window of
        # (time, bytes) samples for the current-speed calculation.
        self._footer_done = 0
        self._footer_inflight = {}
        self._footer_samples = []
        self.download_stats_label.setText("")

    def _on_media_footer(self, event: dict):
        """A file finished (or was cached/skipped): fold it into the footer."""
        try:
            self._footer_done = int(event.get("downloaded_bytes") or 0)
        except (TypeError, ValueError):
            return
        # Its bytes are now inside downloaded_bytes — drop the in-flight entry.
        file = event.get("file")
        if file is not None:
            getattr(self, "_footer_inflight", {}).pop(str(file), None)
        self._update_footer()

    def _on_media_file_footer(self, event: dict):
        """In-flight per-file progress: keep the footer moving mid-transfer."""
        file = event.get("file")
        try:
            received = int(event.get("received") or 0)
        except (TypeError, ValueError):
            return
        if file is None:
            return
        if not hasattr(self, "_footer_inflight"):
            self._footer_inflight = {}
        self._footer_inflight[str(file)] = received
        self._update_footer()

    def _update_footer(self):
        """Render remaining size, current speed, and ETA.

        Speed is computed over a short rolling window (like the per-file
        rows), not as a run-long average — so the footer tracks the *sum of
        the visible per-file speeds* instead of lagging behind them; it also
        counts in-flight bytes so it moves during large transfers, not only
        when files complete.
        """
        import time

        from telegram_download_chat.gui.widgets.file_list import (
            format_eta,
            format_size,
        )

        now = time.monotonic()
        done = getattr(self, "_footer_done", 0)
        current = done + sum(getattr(self, "_footer_inflight", {}).values())
        samples = getattr(self, "_footer_samples", None)
        if samples is None:
            samples = self._footer_samples = []
        samples.append((now, current))
        # Keep ~6 seconds of history (always at least two samples).
        while len(samples) > 2 and now - samples[0][0] > 6.0:
            samples.pop(0)

        total = self._dl_total_bytes
        parts = []
        if total:
            remaining = max(0, total - current)
            parts.append(f"↓ {format_size(remaining)} left")
        window = now - samples[0][0]
        gained = current - samples[0][1]
        speed = (gained / window) if window > 0.5 and gained > 0 else 0
        if speed:
            parts.append(f"{format_size(int(speed))}/s")
            if total and total > current:
                parts.append(f"ETA {format_eta((total - current) / speed)}")
        self.download_stats_label.setText("   ".join(parts))

    def _on_media_summary_stage(self, event: dict):
        """After the media stage finishes, advance to the export stage if any."""
        if any(key == "export" for key, _ in self._stages):
            self._set_stage("export")
            self.status_header.show_busy()

    def _on_message_progress(self, fetched: int, last_date: str):
        """Handle a structured message-fetch progress event.

        Args:
            fetched: Total messages fetched so far.
            last_date: ISO date of the last (oldest) message in the batch.
        """
        # Message fetching has no known total, so the bar stays in busy mode
        # and the live count goes into the stage line instead of a fake %.
        self._set_stage("messages", f"{fetched:,} messages")
        self.status_header.show_busy()
        if last_date:
            text = f"Fetched {fetched} messages (up to {last_date})"
        else:
            text = f"Fetched {fetched} messages"
        self.status_bar.showMessage(text)
        # Mirror message-fetch progress in the files panel stats bar so the
        # main display carries the live counters, not only the status bar.
        self.file_list.set_stats_text(text)

    def _on_date_range(self, event: Dict[str, Any]):
        """Record the run's newest message date for the min-date advance."""
        newest = str(event.get("newest") or "").strip()
        if newest:
            self._job_newest_date = newest

    def _on_verify_progress(self, event: Dict[str, Any]):
        """Drive the stage line and progress bar from verify audit events."""
        stage = str(event.get("stage") or "")
        try:
            if stage == "scan":
                scanned = int(event.get("scanned") or 0)
                total = int(event.get("total") or 0)
                self._set_stage("messages", f"{scanned:,} messages scanned")
                if total:
                    self.status_header.update_progress(
                        scanned, total, "Messages scanned"
                    )
                else:
                    self.status_header.show_busy()
            elif stage == "files":
                checked = int(event.get("checked") or 0)
                total = int(event.get("total") or 0)
                self._set_stage("media", f"{checked:,}/{total:,} files checked")
                if total:
                    self.status_header.update_progress(checked, total, "Files checked")
        except (TypeError, ValueError):
            pass

    def _on_connections_event(self, event: Dict[str, Any]):
        """Render live connection telemetry: settings labels + footer."""
        # Verify-context events describe the audit's single client connection,
        # not the download pool — footer only, keep the settings labels clear.
        if event.get("context") != "verify":
            try:
                self.download_tab.set_connection_status(event)
            except Exception as e:
                logging.debug("Could not render connection status: %s", e)
        files_limit = int(event.get("files_limit") or 0)
        per_file = int(event.get("per_file") or 0)
        active = int(event.get("active_files") or 0)
        if files_limit and per_file:
            self.connections_label.setText(
                f"conn {active * per_file}/{files_limit * per_file}"
            )

    def _on_watermark(self, date_str: str):
        """Incrementally advance the 'only new messages' min date mid-run.

        The core emits a watermark date each time the oldest-first media
        download confirms another full day is complete. Everything up to that
        date (messages + media) is on disk, so moving the min date there can
        never skip un-fetched content — it just lets a days-long run persist
        progress so an interruption resumes from near where it stopped.
        """
        job = getattr(self, "_current_job", None)
        if not job:
            return
        args = job.get("args") or []
        if any(
            flag in args
            for flag in (
                "--overwrite",
                "--repair",
                "--verify",
                "--list-files",
                "--media-ids",
            )
        ):
            return
        try:
            self.download_tab.advance_only_new_window(job.get("chat") or "", date_str)
        except Exception as e:
            logging.warning(f"Could not advance min date from watermark: {e}")

    def _track_media_failures(self, event: dict):
        """Note any media failures so an incomplete run does not advance dates."""
        self._job_media_summary = event
        try:
            failed = int(event.get("failed_files") or 0) + int(
                event.get("hash_failures") or 0
            )
        except (TypeError, ValueError):
            failed = 0
        if failed:
            self._job_failed = True

    def _log_advance_note(self, text: str):
        """Surface a min-date/completeness note where the user can see it.

        The advance bookkeeping runs in the GUI process, so plain logging
        lands only in the log *file* — append to the Log tab (timestamped by
        the viewer) and flash the status bar as well.
        """
        try:
            self.log_viewer.append(text)
        except Exception:
            pass
        try:
            self.status_bar.showMessage(text, 8000)
        except Exception:
            pass
        logging.info(text)

    def _update_chat_completeness(self, was_stopped: bool):
        """Record whether this job left the chat with media gaps.

        A stopped or partially-failed run leaves files that "only new
        messages" will never retry — flag the chat so its min date stops
        advancing. Any run whose media phase attempted everything with zero
        failures certifies the chat and clears the flag: a repair/overwrite,
        but also a plain resume run (self-healing — it retries the files earlier
        runs missed, and reports `run_complete` only once none are left). A stop only counts against the chat when
        the media phase was actually cut short (`run_complete` from the media
        summary). Audits and targeted fetches (--verify, --list-files,
        --media-ids) change nothing.
        """
        job = getattr(self, "_current_job", None)
        if not job:
            return
        args = job.get("args") or []
        if any(f in args for f in ("--verify", "--list-files", "--media-ids")):
            return
        chat = job.get("chat") or ""
        failed = getattr(self, "_job_failed", False)
        summary = getattr(self, "_job_media_summary", None)
        # The media phase attempted every file and none failed — the summary's
        # machine-readable "Result: COMPLETE". A stop after that point (e.g.
        # during export) does not make the chat incomplete.
        media_finished = bool(summary and summary.get("run_complete"))
        repairish = "--repair" in args or "--overwrite" in args
        try:
            if failed:
                verdict = True
            elif was_stopped:
                verdict = not media_finished
            elif repairish or media_finished:
                # A clean repair/overwrite certifies the chat even without a
                # media summary; a plain resume certifies when its media phase
                # finished everything, files missed by earlier runs included.
                verdict = False
            else:
                return  # media-less resume: proves nothing about files
            changed = self.download_tab.mark_chat_completeness(chat, incomplete=verdict)
            if changed and verdict:
                self._log_advance_note(
                    f"Chat {chat} marked incomplete — min-date advance paused "
                    "(a clean completed run or 'Retrieve missing' re-enables it)"
                )
            elif changed:
                self._log_advance_note(
                    f"Chat {chat} marked complete — min-date advance re-enabled"
                )
        except Exception as e:  # bookkeeping must never break completion
            logging.warning(f"Could not update chat completeness: {e}")

    def _maybe_advance_only_new_window(self, was_stopped: bool):
        """After a fully-complete 'only new messages' run, advance its min date.

        Guarded hard: only for the default resume mode (no --overwrite /
        --repair / --verify / --list-files / --media-ids), only when the run
        was not stopped and had no media failures, and only with a known newest
        date. This ensures the min date never moves past content that has not
        been fully downloaded. Every skip that concerns an only-new chat is
        reported in the Log tab so a non-moving min date is never a mystery.
        """
        job = getattr(self, "_current_job", None)
        if not job:
            return
        args = job.get("args") or []
        if any(
            flag in args
            for flag in (
                "--overwrite",
                "--repair",
                "--verify",
                "--list-files",
                "--media-ids",
            )
        ):
            return  # repairs and audits never advance — not worth a note
        chat = job.get("chat") or ""
        if not self.download_tab.chat_is_only_new(chat):
            return
        if was_stopped:
            self._log_advance_note(
                f"Min date not advanced for {chat}: the run was stopped"
            )
            return
        if getattr(self, "_job_failed", False):
            summary = getattr(self, "_job_media_summary", None) or {}
            try:
                n = int(summary.get("failed_files") or 0) + int(
                    summary.get("hash_failures") or 0
                )
            except (TypeError, ValueError):
                n = 0
            detail = f"{n} file(s) failed this run" if n else "the run had failures"
            self._log_advance_note(f"Min date not advanced for {chat}: {detail}")
            return
        newest = getattr(self, "_job_newest_date", None)
        if not newest:
            return  # empty chat / nothing fetched — nothing to advance to
        try:
            outcome, new_min = self.download_tab.advance_only_new_window(chat, newest)
        except Exception as e:  # never let bookkeeping break completion
            logging.warning(f"Could not advance only-new-messages window: {e}")
            return
        if outcome == "advanced":
            self._log_advance_note(
                f"Only new messages: min date for {chat} advanced to {new_min}"
            )
        elif outcome == "blocked_incomplete":
            self._log_advance_note(
                f"Min date NOT advanced for {chat}: the chat is marked "
                "incomplete (a clean completed run or 'Retrieve missing' "
                "clears this)"
            )
        elif outcome == "noop":
            self._log_advance_note(
                f"Min date for {chat} already up to date ({new_min})"
            )

    def _on_worker_finished(self, files: List[str], was_stopped: bool):
        """Handle completion of one download job; chain the next queued chat.

        Args:
            files: List of downloaded files
            was_stopped: Whether the download was stopped by the user
        """
        # Collect this job's files (dedup while keeping order).
        for file in files:
            if file not in self._run_files:
                self._run_files.append(file)

        # A run ended by the watchdog did not finish its files.
        if getattr(self.worker_thread, "timed_out", False) is True:
            self._job_failed = True

        # Record completeness first (a stopped/failed job flags the chat; a
        # clean repair certifies it), then let a fully-complete "only new
        # messages" run tighten its own window.
        self._update_chat_completeness(was_stopped)
        self._maybe_advance_only_new_window(was_stopped)

        # Clear worker reference
        self.worker_thread = None

        # More chats queued and not stopped: run the next one.
        if not was_stopped and self._job_queue:
            self._start_next_job()
            return

        # Run finished: update UI and reset progress
        self.download_tab._set_download_in_progress(False)
        self.download_tab.start_btn.setEnabled(True)
        self.download_tab.stop_btn.setEnabled(False)
        # Re-arm the scheduled refresh from here, so its countdown measures a
        # full interval from the end of this run rather than elapsing during it.
        self._setup_scheduler()
        # Clear the footer download stats and connection telemetry.
        self.download_stats_label.setText("")
        self.connections_label.setText("")
        try:
            self.download_tab.clear_connection_status()
        except Exception:
            pass
        self._dl_total_bytes = 0
        self._dl_start = None

        # Append the run's output files below the media status rows (the rows
        # stay visible so the user can still see what was skipped/failed).
        if self._run_files:
            for file in self._run_files:
                self.file_list.add_file(file)

            # Only auto-select first file if there are genuinely new files
            new_files = [
                f for f in self._run_files if f not in self._files_before_download
            ]
            if new_files:
                self.file_list.select_first()

        # Show completion message
        if was_stopped:
            self.status_bar.showMessage("Download stopped by user", 5000)
            self.log_viewer.append("\nDownload stopped by user")

            # Show message about saved files if any
            if self._run_files:
                file_word = "file" if len(self._run_files) == 1 else "files"
                self.status_bar.showMessage(
                    f"Messages saved successfully! Found {len(self._run_files)} {file_word}.",
                    5000,
                )
        else:
            done = (
                f"Download completed ({self._job_total} chats)"
                if self._job_total > 1
                else "Download completed"
            )
            self.status_bar.showMessage(done, 5000)
            self.log_viewer.append(f"\n{done}")

        # "Finish downloads, then exit" was chosen: close now that the
        # in-flight files are done.
        if self._close_after_finish:
            self._close_after_finish = False
            QTimer.singleShot(0, self.close)

    def _on_api_credentials_saved(self, settings: Dict[str, Any]):
        """Handle API credentials being saved.

        Args:
            settings: Dictionary containing API credentials
        """
        # Update status bar
        self.status_bar.showMessage("API credentials saved", 3000)

        # Update worker thread if running
        if self.worker_thread:
            self.worker_thread.api_id = settings.get("api_id", "")
            self.worker_thread.api_hash = settings.get("api_hash", "")

    def _on_auth_state_changed(self, is_authenticated: bool):
        """Handle authentication state changes.

        Args:
            is_authenticated: Whether the user is authenticated
        """
        # Update status bar
        status = "Authenticated" if is_authenticated else "Logged out"
        self.status_bar.showMessage(f"Telegram: {status}", 3000)

    def _resolve_open_folder(self) -> Path:
        """Best folder to reveal for 'Open downloads'.

        In priority order: the selected file's own directory (most precise),
        the selected chat's explicit download folder, that chat's default
        subfolder under the base download folder, and finally the base
        download folder itself (``settings.save_path`` or the OS default).
        """
        # 1) A selected output file → its containing directory.
        selected = self.file_list.get_selected_file()
        if selected:
            parent = Path(selected).parent
            if parent.exists():
                return parent

        base = get_downloads_dir()
        try:
            self.config.load()
            configured = self.config.get("settings.save_path")
            if configured:
                base = Path(configured)
        except Exception:
            pass

        # 2) The selected chat's config.
        try:
            cfg = self.download_tab._chats[self.download_tab._current_index]
        except Exception:
            cfg = {}
        explicit = (cfg.get("output_dir") or "").strip()
        if explicit and Path(explicit).exists():
            return Path(explicit)

        # 3) A subfolder of the base folder matching the chat (best-effort:
        #    the real name comes from the resolved entity, so match loosely).
        chat = (cfg.get("chat") or "").strip().lstrip("@").lower()
        if chat and base.exists():
            for child in base.iterdir():
                if child.is_dir() and chat in child.name.lower():
                    return child

        # 4) The base download folder.
        return base

    def _open_downloads_folder(self):
        """Open the resolved download folder in the system file manager."""
        folder = self._resolve_open_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                import subprocess

                subprocess.Popen(["open", str(folder)])
            else:  # Linux and other Unix-like
                import subprocess

                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as e:
            self.log_viewer.append(f"Error opening downloads folder: {e}")

    def _copy_file_to_clipboard(self):
        """Copy the selected file's content to clipboard."""
        selected_file = self.file_list.get_selected_file()
        if not selected_file:
            self.status_bar.showMessage("No file selected", 3000)
            return

        try:
            with open(selected_file, "r", encoding="utf-8") as f:
                content = f.read()

            clipboard = QApplication.clipboard()
            clipboard.setText(content)

            file_name = os.path.basename(selected_file)
            self.status_bar.showMessage(f"Copied {file_name} to clipboard", 3000)
            self.log_viewer.append(f"Copied {file_name} to clipboard")

        except Exception as e:
            error_msg = f"Error copying file to clipboard: {e}"
            self.status_bar.showMessage(error_msg, 5000)
            self.log_viewer.append(error_msg)

    def _show_file_preview(self, file_path: str):
        """Show a preview of the selected file.

        Args:
            file_path: Path to the file to preview
        """
        if not file_path or not os.path.exists(file_path):
            self.preview_widget.preview.clear()
            self.preview_widget.file_size_label.setText("Size: 0 B")
            return

        try:
            # Get file size
            file_size = os.path.getsize(file_path)
            self.preview_widget.file_size_label.setText(
                f"Size: {file_size / 1024:.1f} KB"
            )

            # Read first 100 lines for preview
            self.preview_widget.preview.clear()
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i >= 100:
                        self.preview_widget.preview.append(
                            "\n[Preview truncated to first 100 lines]"
                        )
                        break
                    self.preview_widget.preview.append(line.rstrip())

        except Exception as e:
            self.preview_widget.preview.setText(f"Error reading file: {e}")

    def setup_shortcuts(self):
        """Set up keyboard shortcuts."""
        # Copy to clipboard shortcut (Ctrl+C / Cmd+C)
        copy_shortcut = QShortcut(QKeySequence.Copy, self)
        copy_shortcut.activated.connect(self._on_copy_shortcut_activated)

    def _on_copy_shortcut_activated(self):
        """Handle copy shortcut activation."""
        if (
            self.file_list
            and self.file_list.isVisible()
            and self.file_list.get_selected_file()
        ):
            self._copy_file_to_clipboard()

    def _show_about_dialog(self):
        """Show the about dialog."""
        from telegram_download_chat import __version__

        QMessageBox.about(
            self,
            "About Telegram Download Chat",
            f"<h2>Telegram Download Chat</h2>"
            f"<p>Version {__version__}</p>"
            "<p>A tool to download Telegram chat history.</p>"
            "<p>Copyright 2026 Stanislav Popov. All rights reserved.</p>",
        )

    def closeEvent(self, event: QCloseEvent):
        """Handle window close: offer to finish in-flight files first.

        Args:
            event: Close event
        """
        if self.worker_thread and self.worker_thread.isRunning():
            if self._close_after_finish:
                # Already finishing in-flight files; keep waiting.
                event.ignore()
                return

            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("Download in Progress")
            box.setText(
                "Files are still downloading.\n\n"
                "Finish the files currently in progress before exiting? "
                "Exiting now deletes any partially-downloaded files so no "
                "corrupt attachments are left on disk."
            )
            finish_btn = box.addButton(
                "Finish downloads, then exit", QMessageBox.AcceptRole
            )
            now_btn = box.addButton(
                "Exit now (delete partial files)", QMessageBox.DestructiveRole
            )
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(finish_btn)
            box.exec()
            clicked = box.clickedButton()

            if clicked is finish_btn:
                # Graceful: stop new activity, let in-flight files complete,
                # then close automatically from _on_worker_finished.
                self._close_after_finish = True
                self._job_queue = []
                self.log_viewer.append(
                    "\nFinishing files in progress; the app will close when done..."
                )
                self.status_bar.showMessage(
                    "Finishing files in progress — exiting when done…"
                )
                self.worker_thread.stop(graceful=True)
                event.ignore()
                return
            if clicked is now_btn:
                # Hard stop: in-flight transfers are cancelled and their
                # partial files deleted by the core before the process exits.
                self._job_queue = []
                self.worker_thread.stop()
                self.worker_thread.wait(5000)
            else:
                event.ignore()
                return

        # Persist the Configuration tab's per-chat settings first (they are
        # otherwise only saved when a download/verify starts, so changes made
        # without running anything — download mode, verify hashes, dedup, … —
        # would be lost). Then save window settings (which reloads the config
        # and preserves what the tab just wrote).
        try:
            self.download_tab._save_settings()
        except Exception as e:
            logging.warning(f"Could not save chat settings on close: {e}")
        self._save_settings()

        # Emit about to close signal
        self.about_to_close.emit()

        # Accept the close event
        event.accept()
