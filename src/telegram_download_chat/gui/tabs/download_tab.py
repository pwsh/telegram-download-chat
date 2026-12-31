"""Configuration tab (chat setup + download form) for the GUI.

Chats are managed as a list of per-chat configurations: a selector combo with
Add/Remove buttons, and every chat carrying its own enabled flag, download
location, and download preferences (limits, dates, media/size limit, exports,
comments, …). Pressing Start runs one CLI command per enabled chat; the live
command preview shows them one per line.
"""

import logging
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QDate, QModelIndex, QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from telegram_download_chat.core.chat_config import (
    DEFAULT_CHAT_CONFIG,
    chat_config_to_cli_args,
)
from telegram_download_chat.gui.widgets.command_preview import CommandPreview
from telegram_download_chat.paths import get_downloads_dir

# What a user can type in the "Chat" field. Single source of truth, rendered
# both as a plain-text tooltip and as an HTML help block.
CHAT_HINT_ITEMS = [
    ("Saved Messages", "me"),
    ("User or group", "@username or a t.me/… link"),
    ("Public channel", "@channelname or https://t.me/channelname"),
    ("Private chat / by id", "123456 (channel/supergroup: -100…)"),
    (
        "Private group by invite link",
        "https://t.me/+AbCdEf123456 (you must be a member)",
    ),
    ("Phone (must be in your contacts)", "+1234567890"),
    ("Whole folder", "folder:Work"),
    ("Convert an existing export", "path/to/messages.json"),
]

# Worked examples shown in the collapsible help block.
CHAT_HINT_EXAMPLES = [
    (
        "Download several channels in one run",
        "@durov",
        "Click <b>Add</b> to configure more chats — each keeps its own "
        "settings (media, size limit, dates, …) and is downloaded one after "
        "another. Untick <b>Enabled</b> to keep a chat configured but skip it.",
    ),
    (
        "Keep an archive up to date",
        "@mychannel",
        "Leave the download mode on <b>Only new messages</b> and run again "
        "whenever you like — the tool remembers the last downloaded message "
        "and only fetches what's new.",
    ),
    (
        "Grab last week of a busy group",
        "@workgroup",
        "Set <b>Last days</b> to 7 under Settings to fetch only the last "
        "7 days of messages.",
    ),
    (
        "Channel posts with comments and media",
        "@newschannel",
        "Tick <b>Download media</b> and <b>Download channel post comments</b>. "
        "Use <b>Max file size</b> to skip huge videos (e.g. 50 MB).",
    ),
]

# The per-chat config shape (DEFAULT_CHAT_CONFIG) and the config→CLI-args
# mapping live in core.chat_config so the GUI and the headless --batch mode
# stay in sync; re-exported here for backward compatibility.


def _chat_hint_tooltip() -> str:
    """Plain-text hint for the Chat field tooltip."""
    lines = ["What to type in the Chat ID/link field:"]
    lines += [f"• {label} — {example}" for label, example in CHAT_HINT_ITEMS]
    return "\n".join(lines)


def _chat_hint_html() -> str:
    """HTML hint for the collapsible help block: accepted formats + examples."""
    rows = "".join(
        f"<li><b>{label}:</b> {example}</li>" for label, example in CHAT_HINT_ITEMS
    )
    examples = "".join(
        "<li><b>{title}</b><br/>"
        "<code style='white-space:pre'>{chat}</code><br/>{note}</li>".format(
            title=title, chat=chat.replace("\n", "<br/>"), note=note
        )
        for title, chat, note in CHAT_HINT_EXAMPLES
    )
    return (
        "<p style='margin:4px 0 0;'><b>What the Chat ID/link field accepts.</b> "
        "Use <b>Add</b>/<b>Remove</b> to manage several chats — each chat has "
        "its own settings and download folder (default: a subfolder of your "
        "Downloads folder named after the chat), and is downloaded in its own "
        "run:</p>"
        f"<ul style='margin:4px 0 0; padding-left:18px;'>{rows}</ul>"
        "<p style='margin:8px 0 0;'><b>Examples</b></p>"
        f"<ul style='margin:4px 0 0; padding-left:18px;'>{examples}</ul>"
    )


class DownloadTab(QWidget):
    """Configuration tab: per-chat setup, global settings, run controls."""

    # Emitted when the download starts: a list of job dicts, one per enabled
    # chat: {"args": [...], "output": "<dir or ''>", "chat": "<identifier>"}.
    download_started = Signal(list)

    # Signal emitted when the download is stopped
    download_stopped = Signal()

    # Emitted when the configuration section is expanded/collapsed, so the
    # main window can re-balance the splitter panes.
    config_toggled = Signal(bool)  # expanded

    # Emitted when global settings change (scheduler needs re-arming).
    global_settings_changed = Signal()

    def __init__(self, parent=None):
        """Initialize the download tab.

        Args:
            parent: Parent widget
        """
        super().__init__(parent)
        self._chats: List[Dict[str, Any]] = [dict(DEFAULT_CHAT_CONFIG)]
        self._current_index = 0
        self._loading_form = False
        self._setup_ui()
        self._connect_signals()
        self._load_settings()

    def _is_date_set(self, date_edit: QDateEdit) -> bool:
        """Check if a date edit has a real date set (not cleared).

        Args:
            date_edit: The QDateEdit widget to check

        Returns:
            True if a real date is set, False if cleared
        """
        return date_edit.date() > date_edit.minimumDate()

    def _setup_ui(self):
        """Set up the user interface."""
        # Main layout
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(10)

        # Collapsible configuration section header. Collapsing hides the whole
        # form (chats, settings, command preview) leaving only Start/Stop and
        # the progress bar — and shrinks the tab pane's minimum height so the
        # splitter can be dragged small.
        toggle_row = QHBoxLayout()
        toggle_row.setContentsMargins(0, 0, 0, 0)
        self.config_toggle_btn = QToolButton()
        self.config_toggle_btn.setText("Configuration ▼")
        self.config_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.config_toggle_btn.setAutoRaise(True)
        font = self.config_toggle_btn.font()
        font.setBold(True)
        self.config_toggle_btn.setFont(font)
        self.config_toggle_btn.setStyleSheet("QToolButton { border: none; }")
        self.config_toggle_btn.clicked.connect(self.toggle_config)
        toggle_row.addWidget(self.config_toggle_btn)

        # Compact summary shown while collapsed ("2 of 3 chats enabled").
        self.config_summary_label = QLabel("")
        self.config_summary_label.setStyleSheet("color: #888888;")
        toggle_row.addWidget(self.config_summary_label)
        toggle_row.addStretch()
        layout.addLayout(toggle_row)

        # Everything configurable lives inside this collapsible widget.
        self.config_widget = QWidget()
        config_layout = QVBoxLayout(self.config_widget)
        config_layout.setContentsMargins(0, 0, 0, 0)
        config_layout.setSpacing(10)

        # Global settings (apply to every chat): base folder + performance.
        self._setup_global_settings(config_layout)

        # Chat selector + per-chat fields
        self._setup_chat_selector(config_layout)

        # Settings container
        self._setup_settings_container(config_layout)

        # Live CLI command preview (copyable; editable to override the form)
        self.command_preview = CommandPreview()
        config_layout.addWidget(self.command_preview)

        # Where the selected chat's files will actually land. The CLI has no
        # --output when a chat uses no explicit folder, so spell out the
        # effective destination (global base folder + per-chat subfolder).
        self.dest_label = QLabel("")
        self.dest_label.setStyleSheet("color: #888888;")
        self.dest_label.setWordWrap(True)
        self.dest_label.setToolTip(
            "The folder the selected chat downloads into. With no per-chat "
            "folder set, files go to a subfolder (named after the chat) under "
            "the global base download folder."
        )
        config_layout.addWidget(self.dest_label)
        # Reflect base-folder edits live in the destination hint and the
        # per-chat 'Save to folder' placeholder.
        self.base_folder_edit.textChanged.connect(self._update_destination_hint)
        self.base_folder_edit.textChanged.connect(self._update_output_placeholder)

        layout.addWidget(self.config_widget)

        # Buttons
        self._setup_buttons(layout)

        # Add stretch to push everything to the top
        layout.addStretch()

    def _setup_global_settings(self, parent_layout):
        """Collapsible 'Global settings' group: base folder + performance.

        These apply to every chat and persist to ``settings.*`` in the config
        (base download folder, concurrency, speed limit). Concurrency is
        live-adjustable — changing it affects a running download.
        """
        # Collapse header (same pattern as the Configuration toggle): an
        # arrow button that shows/hides the settings form entirely.
        self.global_toggle_btn = QToolButton()
        self.global_toggle_btn.setText("Global settings (all chats) ▶")
        self.global_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.global_toggle_btn.setAutoRaise(True)
        gfont = self.global_toggle_btn.font()
        gfont.setBold(True)
        self.global_toggle_btn.setFont(gfont)
        self.global_toggle_btn.setStyleSheet("QToolButton { border: none; }")
        self.global_toggle_btn.clicked.connect(self._toggle_global_settings)
        parent_layout.addWidget(self.global_toggle_btn)

        self.global_settings_widget = QWidget()
        form = QFormLayout(self.global_settings_widget)
        form.setContentsMargins(14, 2, 8, 6)
        form.setSpacing(6)

        # Base download folder — used when a chat's "Save to folder" is empty.
        self.base_folder_edit = QLineEdit()
        self.base_folder_edit.setPlaceholderText(str(get_downloads_dir()))
        self.base_folder_edit.setToolTip(
            "Default download location. When a chat's 'Save to folder' is "
            "empty, files go to a subfolder here named after the chat."
        )
        base_browse = QPushButton("Browse…")
        base_browse.clicked.connect(self._browse_base_folder)
        base_row = QHBoxLayout()
        base_row.addWidget(self.base_folder_edit)
        base_row.addWidget(base_browse)
        form.addRow("Base download folder:", base_row)

        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 10)
        self.concurrency_spin.setValue(5)
        self.concurrency_spin.setMaximumWidth(120)
        self.concurrency_spin.setToolTip(
            "Media files downloaded at once (1–10). Changing this applies to "
            "a running download within a few seconds."
        )
        self.concurrency_spin.valueChanged.connect(self._save_global_settings)
        # Live effective value (differs from the setting when Telegram's rate
        # limiting has stepped the run's parallelism down).
        self.concurrency_live_label = QLabel("")
        self.concurrency_live_label.setStyleSheet("color: #FF9800;")
        conc_row = QHBoxLayout()
        conc_row.addWidget(self.concurrency_spin)
        conc_row.addWidget(self.concurrency_live_label)
        conc_row.addStretch()
        form.addRow("Concurrent downloads:", conc_row)

        # Parallel connections per file (0 = auto: 8 for Premium, 2 otherwise).
        self.parallel_conn_spin = QSpinBox()
        self.parallel_conn_spin.setRange(0, 16)
        self.parallel_conn_spin.setSpecialValueText("Auto")
        self.parallel_conn_spin.setMaximumWidth(120)
        self.parallel_conn_spin.setToolTip(
            "Connections opened per file for parallel downloading (1–16). "
            "Auto = 8 on a Premium account, 2 otherwise. Total in-flight "
            "requests ≈ concurrent downloads × this; Telegram throttles "
            "roughly beyond 16 total."
        )
        self.parallel_conn_spin.valueChanged.connect(self._save_global_settings)
        self.parallel_live_label = QLabel("")
        self.parallel_live_label.setStyleSheet("color: #FF9800;")
        par_row = QHBoxLayout()
        par_row.addWidget(self.parallel_conn_spin)
        par_row.addWidget(self.parallel_live_label)
        par_row.addStretch()
        form.addRow("Parallel connections/file:", par_row)

        # Aggregate view: configured vs currently-limited vs actively in use.
        self.aggregate_conn_label = QLabel("")
        self.aggregate_conn_label.setStyleSheet("color: #888888;")
        self.aggregate_conn_label.setWordWrap(True)
        form.addRow("Aggregate connections:", self.aggregate_conn_label)

        self.speed_limit_spin = QSpinBox()
        self.speed_limit_spin.setRange(0, 1000)
        self.speed_limit_spin.setSuffix(" MB/s")
        self.speed_limit_spin.setSpecialValueText("Unlimited")
        self.speed_limit_spin.setMaximumWidth(140)
        self.speed_limit_spin.valueChanged.connect(self._save_global_settings)
        form.addRow("Download speed limit:", self.speed_limit_spin)

        # Scheduled refresh: periodically re-run all enabled chats. With the
        # default resume mode this only fetches new content.
        self.auto_refresh_chk = QCheckBox(
            "Automatically download new content from enabled chats"
        )
        self.auto_refresh_interval_combo = QComboBox()
        for label, minutes in (
            ("Every 15 minutes", 15),
            ("Every 30 minutes", 30),
            ("Every hour", 60),
            ("Every 3 hours", 180),
            ("Every 6 hours", 360),
            ("Every 12 hours", 720),
            ("Every 24 hours", 1440),
        ):
            self.auto_refresh_interval_combo.addItem(label, minutes)
        self.auto_refresh_interval_combo.setCurrentIndex(2)  # Every hour
        self.auto_refresh_interval_combo.setMaximumWidth(180)
        self.auto_refresh_interval_combo.setEnabled(False)
        self.auto_refresh_chk.toggled.connect(
            self.auto_refresh_interval_combo.setEnabled
        )
        self.auto_refresh_chk.toggled.connect(self._save_global_settings)
        self.auto_refresh_interval_combo.currentIndexChanged.connect(
            self._save_global_settings
        )
        scheduler_row = QHBoxLayout()
        scheduler_row.addWidget(self.auto_refresh_chk)
        scheduler_row.addWidget(self.auto_refresh_interval_combo)
        scheduler_row.addStretch()
        form.addRow("Scheduled refresh:", scheduler_row)

        self.base_folder_edit.editingFinished.connect(self._save_global_settings)
        self.global_settings_widget.setVisible(False)  # collapsed by default
        parent_layout.addWidget(self.global_settings_widget)
        self._load_global_settings()

    def _toggle_global_settings(self):
        """Expand/collapse the global settings form."""
        visible = self.global_settings_widget.isHidden()
        self.global_settings_widget.setVisible(visible)
        self.global_toggle_btn.setText(
            "Global settings (all chats) ▼"
            if visible
            else "Global settings (all chats) ▶"
        )

    def _browse_base_folder(self):
        directory = QFileDialog.getExistingDirectory(
            self,
            "Select Base Download Folder",
            self.base_folder_edit.text().strip() or str(get_downloads_dir()),
        )
        if directory:
            self.base_folder_edit.setText(directory)
            self._save_global_settings()

    def _load_global_settings(self):
        self._loading_global = True
        try:
            from ..utils.config import ConfigManager

            config = ConfigManager()
            config.load()
            self.base_folder_edit.setText(
                str(config.get("settings.save_path", "") or "")
            )
            self.concurrency_spin.setValue(
                int(config.get("settings.media_concurrency", 5) or 5)
            )
            self.parallel_conn_spin.setValue(
                int(config.get("settings.media_parallel_connections", 0) or 0)
            )
            self.speed_limit_spin.setValue(
                int(float(config.get("settings.media_speed_limit_mbps", 0) or 0))
            )
            self.auto_refresh_chk.setChecked(
                bool(config.get("settings.auto_refresh_enabled", False))
            )
            minutes = int(
                config.get("settings.auto_refresh_interval_minutes", 60) or 60
            )
            idx = self.auto_refresh_interval_combo.findData(minutes)
            if idx >= 0:
                self.auto_refresh_interval_combo.setCurrentIndex(idx)
        except Exception as e:
            logging.debug("Could not load global settings: %s", e)
        finally:
            self._loading_global = False

    def _save_global_settings(self, *args):
        # Guard against saves fired while _load_global_settings populates the
        # widgets (each setValue would emit valueChanged).
        if getattr(self, "_loading_global", False):
            return
        try:
            from ..utils.config import ConfigManager

            config = ConfigManager()
            config.load()
            base = self.base_folder_edit.text().strip()
            if base:
                config.set("settings.save_path", base)
            config.set("settings.media_concurrency", self.concurrency_spin.value())
            config.set(
                "settings.media_parallel_connections", self.parallel_conn_spin.value()
            )
            config.set("settings.media_speed_limit_mbps", self.speed_limit_spin.value())
            config.set(
                "settings.auto_refresh_enabled", self.auto_refresh_chk.isChecked()
            )
            config.set(
                "settings.auto_refresh_interval_minutes",
                self.auto_refresh_interval_combo.currentData(),
            )
            config.save()
            self.global_settings_changed.emit()
        except Exception as e:
            logging.debug("Could not save global settings: %s", e)

    def set_connection_status(self, event: Dict[str, Any]) -> None:
        """Render live connection telemetry from the running download.

        Shows the effective (throttle-reduced) limits next to their settings
        when they differ, plus an aggregate line: configured total, the
        current in-flight ceiling, and what is actively in use right now.
        """
        files_limit = int(event.get("files_limit") or 0)
        per_file = int(event.get("per_file") or 0)
        conf_files = int(event.get("configured_files") or files_limit)
        conf_pf = int(event.get("configured_per_file") or per_file)
        active = int(event.get("active_files") or 0)
        if files_limit and files_limit < conf_files:
            self.concurrency_live_label.setText(
                f"now {files_limit} (reduced by rate limiting)"
            )
        else:
            self.concurrency_live_label.setText("")
        if per_file and conf_pf and per_file < conf_pf:
            self.parallel_live_label.setText(
                f"now {per_file} (reduced by rate limiting)"
            )
        else:
            self.parallel_live_label.setText("")
        if files_limit and per_file:
            self.aggregate_conn_label.setText(
                f"configured {conf_files * conf_pf} "
                f"({conf_files} files × {conf_pf}) • "
                f"current limit {files_limit * per_file} "
                f"({files_limit} × {per_file}) • "
                f"in use {active * per_file} ({active} active file(s) × {per_file})"
            )

    def clear_connection_status(self) -> None:
        """Reset the live connection labels between runs."""
        self.concurrency_live_label.setText("")
        self.parallel_live_label.setText("")
        self.aggregate_conn_label.setText("")

    def is_config_expanded(self) -> bool:
        """Whether the configuration section is currently expanded."""
        return not self.config_widget.isHidden()

    def toggle_config(self):
        """Toggle the collapsible configuration section."""
        self.set_config_expanded(not self.is_config_expanded())

    def set_config_expanded(self, expanded: bool):
        """Show/hide the configuration section and update the header.

        Args:
            expanded: True to show the full form, False to leave only the
                Start/Stop buttons and the progress bar visible.
        """
        expanded = bool(expanded)
        if expanded == self.is_config_expanded():
            return
        self.config_widget.setVisible(expanded)
        self.config_toggle_btn.setText(
            "Configuration ▼" if expanded else "Configuration ▶"
        )
        self.config_summary_label.setText("" if expanded else self._config_summary())
        self.config_toggled.emit(expanded)

    def _config_summary(self) -> str:
        """One-line summary of the configured chats for the collapsed header."""
        named = [c for c in self._chats if (c.get("chat") or "").strip()]
        enabled = [c for c in named if c.get("enabled", True)]
        if not named:
            return "no chats configured"
        if len(named) == 1:
            chat = (named[0].get("chat") or "").strip()
            return chat if enabled else f"{chat} (disabled)"
        return f"{len(enabled)} of {len(named)} chats enabled"

    def _chat_hint_flags(self):
        """Return ``(show_tooltip, show_help)`` for the Chat-field hint.

        The collapsible help block is shown by default; the ⓘ icon + tooltip is
        off by default. Override via ``settings.gui_chat_hint_tooltip`` /
        ``settings.gui_chat_hint_help``.
        """
        try:
            from ..utils.config import ConfigManager

            config = ConfigManager()
            config.load()
            return (
                bool(config.get("settings.gui_chat_hint_tooltip", False)),
                bool(config.get("settings.gui_chat_hint_help", True)),
            )
        except Exception:
            return False, True

    def _setup_chat_selector(self, parent_layout):
        """Set up the chat selector (combo + add/remove) and per-chat fields.

        Args:
            parent_layout: Parent layout to add the selector to
        """
        show_tooltip, show_help = self._chat_hint_flags()
        self.chat_info_btn = None
        self.chat_help_btn = None
        self.chat_help_label = None

        # Selector row: big label + combo + Add/Remove buttons.
        selector_row = QHBoxLayout()
        selector_row.setContentsMargins(5, 5, 5, 0)
        selector_row.setSpacing(8)

        chat_label = QLabel("Chats:")
        label_font = chat_label.font()
        label_font.setPointSize(int(label_font.pointSize() * 1.6))
        chat_label.setFont(label_font)
        selector_row.addWidget(chat_label)

        if show_tooltip:
            self.chat_info_btn = QToolButton()
            self.chat_info_btn.setText("ⓘ")
            self.chat_info_btn.setToolTip(_chat_hint_tooltip())
            self.chat_info_btn.setCursor(Qt.PointingHandCursor)
            self.chat_info_btn.setAutoRaise(True)
            self.chat_info_btn.setStyleSheet(
                "QToolButton { border: none; color: #168acd; }"
            )
            if show_help:
                self.chat_info_btn.clicked.connect(self._toggle_chat_help)
            selector_row.addWidget(self.chat_info_btn)

        self.chat_combo = QComboBox()
        self.chat_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.chat_combo.setToolTip("Configured chats — each has its own settings")
        selector_row.addWidget(self.chat_combo, 1)

        self.add_chat_btn = QPushButton("Add")
        self.add_chat_btn.setToolTip("Add a new chat configuration")
        selector_row.addWidget(self.add_chat_btn)

        self.remove_chat_btn = QPushButton("Remove")
        self.remove_chat_btn.setToolTip("Remove the selected chat configuration")
        selector_row.addWidget(self.remove_chat_btn)

        parent_layout.addLayout(selector_row)

        # Per-chat fields: identifier, enabled flag, download location.
        chat_form = QFormLayout()
        chat_form.setContentsMargins(5, 0, 5, 0)
        chat_form.setSpacing(6)

        self.chat_id_edit = QLineEdit()
        id_font = self.chat_id_edit.font()
        id_font.setPointSize(int(id_font.pointSize() * 1.5))
        self.chat_id_edit.setFont(id_font)
        self.chat_id_edit.setPlaceholderText("@username, link or chat_id")
        self.chat_id_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        if show_tooltip:
            self.chat_id_edit.setToolTip(_chat_hint_tooltip())
        chat_form.addRow("Chat ID/link:", self.chat_id_edit)

        self.enabled_chk = QCheckBox("Download this chat when Start is pressed")
        self.enabled_chk.setChecked(True)
        chat_form.addRow("Enabled:", self.enabled_chk)

        self.chat_output_edit = QLineEdit()
        self.chat_output_edit.setPlaceholderText(self._output_placeholder_text())
        self.chat_output_edit.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Preferred
        )
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_chat_output)
        output_row = QHBoxLayout()
        output_row.addWidget(self.chat_output_edit)
        output_row.addWidget(browse_btn)
        chat_form.addRow("Save to folder:", output_row)

        parent_layout.addLayout(chat_form)

        # Collapsible "How to fill this?" help block under the fields.
        if show_help:
            self.chat_help_btn = QToolButton()
            self.chat_help_btn.setText("ⓘ How to fill this? ▶")
            self.chat_help_btn.setAutoRaise(True)
            self.chat_help_btn.setCursor(Qt.PointingHandCursor)
            # No explicit text color: inherit the theme palette so it stays
            # readable on both light and dark themes (matches the Settings tab).
            self.chat_help_btn.setStyleSheet("QToolButton { border: none; }")
            self.chat_help_btn.clicked.connect(self._toggle_chat_help)
            parent_layout.addWidget(self.chat_help_btn)

            self.chat_help_label = QLabel(_chat_hint_html())
            self.chat_help_label.setWordWrap(True)
            self.chat_help_label.setOpenExternalLinks(True)
            # Margin only, no color — inherit the theme's text color.
            self.chat_help_label.setStyleSheet("margin:2px 0 6px 6px;")
            self.chat_help_label.setVisible(False)
            parent_layout.addWidget(self.chat_help_label)

    def _toggle_chat_help(self):
        """Show/hide the collapsible Chat-field help block."""
        if self.chat_help_label is None or self.chat_help_btn is None:
            return
        visible = not self.chat_help_label.isVisible()
        self.chat_help_label.setVisible(visible)
        self.chat_help_btn.setText(
            "ⓘ How to fill this? ▼" if visible else "ⓘ How to fill this? ▶"
        )

    def _setup_settings_container(self, parent_layout):
        """Set up the settings container.

        Args:
            parent_layout: Parent layout to add the settings container to
        """
        # Create a container for settings with compact spacing
        settings_container = QWidget()
        settings_layout = QVBoxLayout(settings_container)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.setSpacing(0)
        settings_layout.setAlignment(Qt.AlignTop)

        # Add settings container to the main layout
        parent_layout.addWidget(settings_container)

        # Create a tree view for settings with minimal height
        self.settings_tree = QTreeView()
        self.settings_tree.setHeaderHidden(True)
        self.settings_tree.setIndentation(10)
        self.settings_tree.setRootIsDecorated(True)
        self.settings_tree.setExpandsOnDoubleClick(True)
        self.settings_tree.setEditTriggers(QTreeView.NoEditTriggers)
        self.settings_tree.setSelectionMode(QTreeView.SingleSelection)
        self.settings_tree.setMinimumHeight(24)
        self.settings_tree.setMaximumHeight(24)
        self.settings_tree.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        # Set size policy
        tree_size_policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.settings_tree.setSizePolicy(tree_size_policy)

        # Add tree to settings layout
        settings_layout.addWidget(self.settings_tree)

        # Create a widget that will be shown/hidden
        self.settings_widget = QWidget()
        widget_size_policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.settings_widget.setSizePolicy(widget_size_policy)
        settings_form = QFormLayout(self.settings_widget)
        settings_form.setContentsMargins(2, 2, 2, 2)
        settings_form.setSpacing(4)
        settings_form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        settings_form.setFormAlignment(Qt.AlignTop | Qt.AlignLeft)

        # Add settings widget to the layout
        settings_layout.addWidget(self.settings_widget)

        # Sort order (oldest-first is the default and the natural chat order).
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("Oldest first", "asc")
        self.sort_combo.addItem("Newest first", "desc")
        self.sort_combo.setCurrentIndex(0)
        self.sort_combo.setMaximumWidth(200)
        settings_form.addRow("Sort order:", self.sort_combo)

        # Split output
        self.split_combo = QComboBox()
        self.split_combo.addItem("Don't split", None)
        self.split_combo.addItem("By Month", "month")
        self.split_combo.addItem("By Year", "year")
        self.split_combo.addItem("By Topic", "topics")
        self.split_combo.setMaximumWidth(200)
        settings_form.addRow("Split output:", self.split_combo)

        # Limit messages
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 1000000)
        self.limit_spin.setMaximumWidth(200)
        settings_form.addRow("Message limit:", self.limit_spin)

        # Dates on a single row with clear buttons
        self.until_edit = QDateEdit()
        self.until_edit.setCalendarPopup(True)
        self.until_edit.setDisplayFormat("yyyy-MM-dd")
        self.until_edit.setSpecialValueText(" ")
        self.until_edit.setMinimumDate(QDate(1900, 1, 1))
        self.until_edit.setDate(self.until_edit.minimumDate())
        self.until_edit.setMaximumWidth(200)

        self.from_edit = QDateEdit()
        self.from_edit.setCalendarPopup(True)
        self.from_edit.setDisplayFormat("yyyy-MM-dd")
        self.from_edit.setSpecialValueText(" ")
        self.from_edit.setMinimumDate(QDate(1900, 1, 1))
        self.from_edit.setDate(self.from_edit.minimumDate())
        self.from_edit.setMaximumWidth(200)

        min_clear_btn = QPushButton("×")
        min_clear_btn.setFixedSize(24, 24)
        min_clear_btn.setToolTip("Clear min date")
        min_clear_btn.clicked.connect(
            lambda: self.until_edit.setDate(self.until_edit.minimumDate())
        )

        max_clear_btn = QPushButton("×")
        max_clear_btn.setFixedSize(24, 24)
        max_clear_btn.setToolTip("Clear max date")
        max_clear_btn.clicked.connect(
            lambda: self.from_edit.setDate(self.from_edit.minimumDate())
        )

        dates_layout = QHBoxLayout()
        dates_layout.addWidget(QLabel("Min:"))
        dates_layout.addWidget(self.until_edit)
        dates_layout.addWidget(min_clear_btn)
        dates_layout.addSpacing(10)
        dates_layout.addWidget(QLabel("Max:"))
        dates_layout.addWidget(self.from_edit)
        dates_layout.addWidget(max_clear_btn)
        dates_layout.addStretch()
        settings_form.addRow("Dates:", dates_layout)

        # Visible marker for the per-chat incomplete flag: while set, the
        # only-new-messages min-date advance is paused — without this label
        # the pause is invisible and a non-moving min date looks like a bug.
        self.incomplete_label = QLabel(
            "⚠ Incomplete earlier content — min-date advance paused until a "
            "clean completed run or 'Retrieve missing'"
        )
        self.incomplete_label.setStyleSheet("color: #e6a817;")
        self.incomplete_label.setWordWrap(True)
        self.incomplete_label.setVisible(False)
        settings_form.addRow("", self.incomplete_label)

        # Last days
        self.last_days_spin = QSpinBox()
        self.last_days_spin.setRange(0, 3650)
        self.last_days_spin.setMaximumWidth(200)
        settings_form.addRow("Last days:", self.last_days_spin)

        # Subchat
        self.subchat_edit = QLineEdit()
        self.subchat_edit.setPlaceholderText("Leave empty for main chat")
        self.subchat_edit.setMinimumWidth(200)
        self.subchat_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        settings_form.addRow("Subchat URL/ID:", self.subchat_edit)

        # User filter
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText(
            "@username or user_id (e.g., 12345 or user12345)"
        )
        self.user_edit.setMinimumWidth(200)
        self.user_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        settings_form.addRow("Filter by user:", self.user_edit)

        # Debug mode
        self.debug_chk = QCheckBox("Enable debug mode")
        settings_form.addRow("Debug mode:", self.debug_chk)

        # Download mode: incremental (resume — only new messages) vs full
        # re-download (--overwrite). Incremental is the default: the tool
        # remembers the newest saved message per chat and fetches only newer.
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Only new messages (resume)", "resume")
        self.mode_combo.addItem("Re-download everything (overwrite)", "overwrite")
        self.mode_combo.addItem(
            "Retrieve missing / fix corrupt files (repair)", "repair"
        )
        self.mode_combo.setToolTip(
            "Only new messages: keeps what is already downloaded and appends "
            "anything newer.\nRe-download everything: replaces the existing "
            "output files.\nRepair: re-walk the FULL history (the date window "
            "is ignored — the min date doubles as the only-new-messages "
            "cursor), re-validate every downloaded file (size + recorded "
            "hash), and re-download any that are missing, corrupt, or "
            "hash-mismatched."
        )
        self.mode_combo.setMaximumWidth(320)
        settings_form.addRow("Download mode:", self.mode_combo)

        # Exclude specific senders from the whole download.
        self.exclude_users_edit = QLineEdit()
        self.exclude_users_edit.setPlaceholderText(
            "sender ids, comma-separated (e.g. 12345, user6789)"
        )
        self.exclude_users_edit.setToolTip(
            "Messages from these senders (and their media) are dropped before "
            "saving. Accepts numeric ids, the user12345 form, or @-prefixed."
        )
        settings_form.addRow("Exclude users:", self.exclude_users_edit)

        # Download media checkbox with its extra toggles.
        self.media_chk = QCheckBox("Download media")
        self.verify_hashes_chk = QCheckBox("Verify hashes")
        self.verify_hashes_chk.setToolTip(
            "Check every downloaded file against Telegram's SHA-256 chunk "
            "hashes right after transfer (corrupt files are deleted and "
            "re-fetched next run), and record each file's SHA-256 in "
            "attachments/.hashes.json so integrity can be re-checked later "
            "without the API. Also makes the Verify button deep-check file "
            "contents."
        )
        self.verify_hashes_chk.setEnabled(False)
        self.media_chk.toggled.connect(self.verify_hashes_chk.setEnabled)
        self.dedup_chk = QCheckBox("Skip duplicates")
        self.dedup_chk.setToolTip(
            "Download the same file only once: when it was posted again, "
            "uploaded again, or already saved by another chat, the copy on "
            "disk is reused. New uploads are recognized by comparing samples "
            "of their content with files of the same size."
        )
        self.dedup_chk.setEnabled(False)
        self.media_chk.toggled.connect(self.dedup_chk.setEnabled)
        media_layout = QHBoxLayout()
        media_layout.addWidget(self.media_chk)
        media_layout.addWidget(self.verify_hashes_chk)
        media_layout.addWidget(self.dedup_chk)
        self.skip_programs_chk = QCheckBox("Skip programs")
        self.skip_programs_chk.setToolTip(
            "For chats where programs are not expected, such as 3D models: "
            "files like .exe, .msi or .bat are not downloaded, and a zip, rar "
            "or 7z archive with one inside is deleted right after its "
            "download. So are password-protected archives, unless you keep "
            "them. Damaged and split archives cannot be checked and are kept. "
            "Files already on disk are left alone. This does not replace "
            "antivirus software."
        )
        self.skip_programs_chk.setEnabled(False)
        self.media_chk.toggled.connect(self.skip_programs_chk.setEnabled)
        media_layout.addWidget(self.skip_programs_chk)
        self.keep_encrypted_chk = QCheckBox("Keep password-protected")
        self.keep_encrypted_chk.setToolTip(
            'With "Skip programs": keep archives that need a password. Their '
            "content cannot be inspected, so they are deleted after their "
            "download unless this is checked."
        )
        self.keep_encrypted_chk.setEnabled(False)
        for chk in (self.media_chk, self.skip_programs_chk):
            chk.toggled.connect(
                lambda _: self.keep_encrypted_chk.setEnabled(
                    self.media_chk.isChecked() and self.skip_programs_chk.isChecked()
                )
            )
        media_layout.addWidget(self.keep_encrypted_chk)
        media_layout.addStretch()
        settings_form.addRow("Download media:", media_layout)

        # Per-type media selection: which categories to download. Each is on
        # unless unchecked; unchecked types map to --media-skip-types. Enabled
        # only while media downloading is on.
        self.media_type_chks: Dict[str, QCheckBox] = {}
        types_layout = QHBoxLayout()
        for key, label in (
            ("media_images", "Images"),
            ("media_videos", "Videos"),
            ("media_audio", "Audio"),
            ("media_documents", "Documents"),
            ("media_archives", "Archives"),
            ("media_stickers", "Stickers"),
            ("media_polls", "Polls"),
            ("media_other", "Other files"),
        ):
            chk = QCheckBox(label)
            chk.setChecked(True)
            chk.setEnabled(False)
            self.media_chk.toggled.connect(chk.setEnabled)
            self.media_type_chks[key] = chk
            types_layout.addWidget(chk)
        types_layout.addStretch()
        settings_form.addRow("Media types:", types_layout)

        # Media file-size bounds on their own row.
        self.media_max_size_spin = QSpinBox()
        self.media_max_size_spin.setRange(0, 100000)
        self.media_max_size_spin.setSuffix(" MB")
        self.media_max_size_spin.setSpecialValueText("No max")
        self.media_max_size_spin.setMaximumWidth(120)
        self.media_max_size_spin.setEnabled(False)
        self.media_max_size_spin.setToolTip(
            "Skip media files larger than this (0 = no maximum)."
        )
        self.media_min_size_spin = QSpinBox()
        self.media_min_size_spin.setRange(0, 100000)
        self.media_min_size_spin.setSuffix(" MB")
        self.media_min_size_spin.setSpecialValueText("No min")
        self.media_min_size_spin.setMaximumWidth(120)
        self.media_min_size_spin.setEnabled(False)
        self.media_min_size_spin.setToolTip(
            "Skip media files smaller than this (0 = no minimum) — useful for "
            "excluding thumbnails and tiny files."
        )
        self.media_chk.toggled.connect(self.media_max_size_spin.setEnabled)
        self.media_chk.toggled.connect(self.media_min_size_spin.setEnabled)
        size_layout = QHBoxLayout()
        size_layout.addWidget(QLabel("Min:"))
        size_layout.addWidget(self.media_min_size_spin)
        size_layout.addSpacing(12)
        size_layout.addWidget(QLabel("Max:"))
        size_layout.addWidget(self.media_max_size_spin)
        size_layout.addStretch()
        settings_form.addRow("Media file size:", size_layout)

        # Filename extensions to always skip (independent of the type filter).
        self.media_skip_ext_edit = QLineEdit()
        self.media_skip_ext_edit.setPlaceholderText(
            "e.g. webp, tgs, mp4 — comma-separated (leading dot/case ignored)"
        )
        self.media_skip_ext_edit.setEnabled(False)
        self.media_skip_ext_edit.setToolTip(
            "Never download files with these extensions, even if their type is "
            "enabled above."
        )
        self.media_chk.toggled.connect(self.media_skip_ext_edit.setEnabled)
        settings_form.addRow("Always skip extensions:", self.media_skip_ext_edit)

        # Words in a filename that exclude it.
        self.media_skip_names_edit = QLineEdit()
        self.media_skip_names_edit.setPlaceholderText(
            "e.g. cracked, unlocked, premium desktop — comma-separated"
        )
        self.media_skip_names_edit.setEnabled(False)
        self.media_skip_names_edit.setToolTip(
            "Never download files with one of these words or phrases in their "
            "name. Whole words only, so 'cracked' does not match 'Nutcracker'."
        )
        self.media_chk.toggled.connect(self.media_skip_names_edit.setEnabled)
        settings_form.addRow("Skip names containing:", self.media_skip_names_edit)

        # HTML export
        self.html_chk = QCheckBox("Telegram-style interactive HTML")
        settings_form.addRow("HTML export:", self.html_chk)

        # PDF export
        self.pdf_chk = QCheckBox("PDF document")
        settings_form.addRow("PDF export:", self.pdf_chk)

        # Download comments (channel-only): a checkbox plus a per-post limit
        # combo on the same row. The combo is enabled only when the checkbox is
        # checked. "No limit" carries data ``None``; presets carry their int.
        self.comments_chk = QCheckBox("Download channel post comments")
        self.comments_limit_combo = QComboBox()
        self.comments_limit_combo.addItem("No limit", None)
        for preset in (10, 50, 100, 500, 1000):
            self.comments_limit_combo.addItem(str(preset), preset)
        self.comments_limit_combo.setMaximumWidth(120)
        self.comments_limit_combo.setEnabled(False)
        self.comments_chk.toggled.connect(self.comments_limit_combo.setEnabled)
        comments_layout = QHBoxLayout()
        comments_layout.addWidget(self.comments_chk)
        comments_layout.addWidget(QLabel("Comments per post:"))
        comments_layout.addWidget(self.comments_limit_combo)
        comments_layout.addStretch()
        settings_form.addRow("Comments:", comments_layout)

        # Style checkboxes so the unchecked indicator is gray, matching the
        # text-input (QLineEdit) background instead of a bright white box.
        from ..utils.styles import style_checkboxes

        style_checkboxes(
            [
                self.enabled_chk,
                self.debug_chk,
                self.media_chk,
                self.verify_hashes_chk,
                self.dedup_chk,
                self.skip_programs_chk,
                self.keep_encrypted_chk,
                self.html_chk,
                self.pdf_chk,
                self.comments_chk,
                *self.media_type_chks.values(),
            ],
            self,
        )

        # Create a model for the tree
        model = QStandardItemModel()
        model.setHorizontalHeaderLabels(["Settings"])

        # Add settings item with proper styling
        self.settings_item = QStandardItem(
            "Settings for this chat ▶"
        )  # Add arrow indicator (collapsed state)
        self.settings_item.setCheckable(False)
        self.settings_item.setSelectable(True)
        self.settings_item.setEditable(False)
        font = self.settings_item.font()
        font.setBold(True)
        self.settings_item.setFont(font)

        # Add to model
        model.appendRow(self.settings_item)

        # Set the model to the tree view
        self.settings_tree.setModel(model)

        # Make sure the item is expanded and visible
        index = model.indexFromItem(self.settings_item)
        self.settings_tree.setExpanded(index, False)  # Start collapsed
        self.settings_tree.setCurrentIndex(index)  # Ensure it's selected

        # Hide settings by default
        self.settings_widget.setVisible(False)

    def _setup_buttons(self, parent_layout):
        """Build the Start/Verify/Stop action bar.

        The bar is exposed as ``self.action_bar`` so the main window can host
        it under the persistent status header (visible on every tab). When
        used standalone (tests) it is added to ``parent_layout``.

        Args:
            parent_layout: Fallback layout for standalone use.
        """
        # Button container
        btn_layout = QHBoxLayout()
        btn_layout.setContentsMargins(6, 2, 6, 2)
        btn_layout.setSpacing(10)

        # Start button
        self.start_btn = QPushButton("Start Download")
        self.start_btn.setFixedHeight(40)
        self.start_btn.setCursor(Qt.PointingHandCursor)
        self.start_btn.setStyleSheet("""
            QPushButton {
                background-color: #4CAF50;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                padding: 8px 16px;
                min-width: 120px;
            }
            QPushButton:disabled {
                background-color: #666666;
                color: #aaaaaa;
            }
            QPushButton:hover:enabled {
                background-color: #45a049;
            }
            QPushButton:pressed:enabled {
                background-color: #3d8b40;
                padding: 9px 15px 7px 17px;  /* Creates a subtle press effect */
            }
        """)
        btn_layout.addWidget(self.start_btn)

        # Verify button: audit the enabled chats against Telegram instead of
        # downloading (same jobs with --verify; results appear in the log).
        self.verify_btn = QPushButton("Verify")
        self.verify_btn.setFixedHeight(40)
        self.verify_btn.setCursor(Qt.PointingHandCursor)
        self.verify_btn.setToolTip(
            "Check that all messages and attachments for the configured date "
            "range have been downloaded (nothing is downloaded during the "
            "check). Results appear in the log; run Start Download afterwards "
            "to fetch anything reported missing."
        )
        self.verify_btn.setStyleSheet("""
            QPushButton {
                background-color: #2AABEE;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                padding: 8px 16px;
                min-width: 90px;
            }
            QPushButton:disabled {
                background-color: #666666;
                color: #aaaaaa;
            }
            QPushButton:hover:enabled {
                background-color: #229ED9;
            }
            QPushButton:pressed:enabled {
                background-color: #1d8dc4;
            }
        """)
        btn_layout.addWidget(self.verify_btn)

        # Stop button
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setFixedHeight(40)
        self.stop_btn.setCursor(Qt.PointingHandCursor)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setStyleSheet("""
            QPushButton {
                background-color: #f44336;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                padding: 8px 16px;
                min-width: 80px;
                opacity: 1;
            }
            QPushButton:disabled {
                background-color: #666666;
                color: #aaaaaa;
                opacity: 0.7;
            }
            QPushButton:hover:enabled {
                background-color: #d32f2f;
            }
            QPushButton:pressed:enabled {
                background-color: #b71c1c;
                padding: 9px 15px 7px 17px;  /* Creates a subtle press effect */
            }
        """)
        btn_layout.addWidget(self.stop_btn)

        # Add stretch to push buttons to the left
        btn_layout.addStretch()

        # Persistent action bar — the main window reparents this under the
        # status header so the buttons are visible on any tab.
        self.action_bar = QWidget()
        self.action_bar.setLayout(btn_layout)
        parent_layout.addWidget(self.action_bar)

        # Run status (stage + progress) is shown in the window's persistent
        # header above the tabs. The tab delegates to it; a private header is
        # created here so the tab works standalone (and in tests), and the
        # main window replaces it with the shared one.
        from ..widgets.status_header import StatusHeader

        self.status_header = StatusHeader()

    def _connect_signals(self):
        """Connect signals to slots."""
        self.settings_tree.clicked.connect(self.toggle_settings_visibility)
        self.start_btn.clicked.connect(self.start_download)
        self.verify_btn.clicked.connect(self.start_verify)
        self.stop_btn.clicked.connect(self.stop_download)

        self.chat_combo.currentIndexChanged.connect(self._on_chat_selected)
        self.add_chat_btn.clicked.connect(self.add_chat)
        self.remove_chat_btn.clicked.connect(self.remove_chat)

        # Any form change writes through to the selected chat's config and
        # refreshes the command preview.
        for signal in (
            self.chat_id_edit.textChanged,
            self.chat_output_edit.textChanged,
            self.subchat_edit.textChanged,
            self.user_edit.textChanged,
            self.limit_spin.valueChanged,
            self.last_days_spin.valueChanged,
            self.media_max_size_spin.valueChanged,
            self.media_min_size_spin.valueChanged,
            self.media_skip_ext_edit.textChanged,
            self.media_skip_names_edit.textChanged,
            self.exclude_users_edit.textChanged,
            self.from_edit.dateChanged,
            self.until_edit.dateChanged,
            self.sort_combo.currentIndexChanged,
            self.split_combo.currentIndexChanged,
            self.mode_combo.currentIndexChanged,
            self.comments_limit_combo.currentIndexChanged,
            self.enabled_chk.toggled,
            self.debug_chk.toggled,
            self.media_chk.toggled,
            self.verify_hashes_chk.toggled,
            self.dedup_chk.toggled,
            self.skip_programs_chk.toggled,
            self.keep_encrypted_chk.toggled,
            self.html_chk.toggled,
            self.pdf_chk.toggled,
            self.comments_chk.toggled,
            *(chk.toggled for chk in self.media_type_chks.values()),
        ):
            signal.connect(self._on_form_changed)

        self._refresh_chat_combo()
        self._chat_to_form(self._chats[self._current_index])
        self._update_command_preview()

    # ------------------------------------------------------------------
    # Chat list management
    # ------------------------------------------------------------------

    def _combo_label(self, cfg: Dict[str, Any]) -> str:
        """Display label for a chat config in the selector combo."""
        label = (cfg.get("chat") or "").strip() or "(new chat)"
        if not cfg.get("enabled", True):
            label += " — disabled"
        return label

    def _refresh_chat_combo(self):
        """Rebuild the selector combo from the chats list."""
        self._loading_form = True
        try:
            self.chat_combo.clear()
            for cfg in self._chats:
                self.chat_combo.addItem(self._combo_label(cfg))
            self._current_index = max(0, min(self._current_index, len(self._chats) - 1))
            self.chat_combo.setCurrentIndex(self._current_index)
        finally:
            self._loading_form = False

    def _on_chat_selected(self, index: int):
        """Switch the form to the chat selected in the combo."""
        if self._loading_form or index < 0 or index >= len(self._chats):
            return
        if index == self._current_index:
            return
        self._current_index = index
        self._chat_to_form(self._chats[index])
        self._update_command_preview()

    def add_chat(self):
        """Append a new chat configuration and select it for editing."""
        self._chats.append(dict(DEFAULT_CHAT_CONFIG))
        self._current_index = len(self._chats) - 1
        self._refresh_chat_combo()
        self._chat_to_form(self._chats[self._current_index])
        self._update_command_preview()
        self.chat_id_edit.setFocus()

    def remove_chat(self):
        """Remove the selected chat configuration."""
        if not self._chats:
            return
        del self._chats[self._current_index]
        if not self._chats:
            self._chats.append(dict(DEFAULT_CHAT_CONFIG))
        self._current_index = min(self._current_index, len(self._chats) - 1)
        self._refresh_chat_combo()
        self._chat_to_form(self._chats[self._current_index])
        self._update_command_preview()

    def _on_form_changed(self, *args):
        """Write form edits through to the selected chat and refresh preview."""
        if self._loading_form:
            return
        cfg = self._chats[self._current_index]
        self._form_to_chat(cfg)
        # Keep the combo label in sync with identifier/enabled edits.
        self._loading_form = True
        try:
            self.chat_combo.setItemText(self._current_index, self._combo_label(cfg))
        finally:
            self._loading_form = False
        self._update_command_preview()
        # Persist shortly after the last edit so changes survive even without
        # starting a download (debounced to avoid a write per keystroke).
        self._schedule_persist()

    def _schedule_persist(self):
        """Debounced disk save of the per-chat settings."""
        timer = getattr(self, "_persist_timer", None)
        if timer is None:
            timer = self._persist_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._save_settings)
        timer.start(600)

    def _form_to_chat(self, cfg: Dict[str, Any]):
        """Read the form widgets into a chat config dict."""
        cfg.update(
            {
                "chat": self.chat_id_edit.text().strip(),
                "enabled": self.enabled_chk.isChecked(),
                "output_dir": self.chat_output_edit.text().strip(),
                "limit": self.limit_spin.value(),
                "from_date": (
                    self.from_edit.date().toString("yyyy-MM-dd")
                    if self._is_date_set(self.from_edit)
                    else ""
                ),
                "last_days": self.last_days_spin.value(),
                "until": (
                    self.until_edit.date().toString("yyyy-MM-dd")
                    if self._is_date_set(self.until_edit)
                    else ""
                ),
                "subchat": self.subchat_edit.text().strip(),
                "user": self.user_edit.text().strip(),
                "sort": self.sort_combo.currentData() or "asc",
                "split": self.split_combo.currentData() or "",
                "debug": self.debug_chk.isChecked(),
                "overwrite": self.mode_combo.currentData() == "overwrite",
                "repair": self.mode_combo.currentData() == "repair",
                "exclude_users": self.exclude_users_edit.text().strip(),
                "media": self.media_chk.isChecked(),
                "media_max_size_mb": self.media_max_size_spin.value(),
                "media_min_size_mb": self.media_min_size_spin.value(),
                "media_skip_extensions": self.media_skip_ext_edit.text().strip(),
                "verify_hashes": self.verify_hashes_chk.isChecked(),
                "dedup": self.dedup_chk.isChecked(),
                "skip_programs": self.skip_programs_chk.isChecked(),
                "keep_encrypted": self.keep_encrypted_chk.isChecked(),
                "media_skip_names": self.media_skip_names_edit.text().strip(),
                "html": self.html_chk.isChecked(),
                "pdf": self.pdf_chk.isChecked(),
                "comments": self.comments_chk.isChecked(),
                "comments_limit": self.comments_limit_combo.currentData(),
            }
        )
        for key, chk in self.media_type_chks.items():
            cfg[key] = chk.isChecked()

    def _chat_to_form(self, cfg: Dict[str, Any]):
        """Populate the form widgets from a chat config dict."""
        self._loading_form = True
        try:
            self.chat_id_edit.setText(cfg.get("chat", ""))
            self.enabled_chk.setChecked(bool(cfg.get("enabled", True)))
            self.chat_output_edit.setText(cfg.get("output_dir", ""))

            self.limit_spin.setValue(int(cfg.get("limit") or 0))
            self.last_days_spin.setValue(int(cfg.get("last_days") or 0))

            from_date = cfg.get("from_date") or ""
            if from_date:
                date = QDate.fromString(from_date, "yyyy-MM-dd")
                self.from_edit.setDate(
                    date if date.isValid() else self.from_edit.minimumDate()
                )
            else:
                self.from_edit.setDate(self.from_edit.minimumDate())

            until = cfg.get("until") or ""
            if until:
                date = QDate.fromString(until, "yyyy-MM-dd")
                self.until_edit.setDate(
                    date if date.isValid() else self.until_edit.minimumDate()
                )
            else:
                self.until_edit.setDate(self.until_edit.minimumDate())
            self._update_incomplete_label(cfg)

            self.subchat_edit.setText(cfg.get("subchat", ""))
            self.user_edit.setText(cfg.get("user", ""))

            sort_index = self.sort_combo.findData(cfg.get("sort") or "asc")
            self.sort_combo.setCurrentIndex(sort_index if sort_index >= 0 else 0)

            split_by = cfg.get("split") or None
            split_index = self.split_combo.findData(split_by)
            if split_index < 0:
                split_index = self.split_combo.findData(None)
            self.split_combo.setCurrentIndex(split_index)

            self.debug_chk.setChecked(bool(cfg.get("debug", False)))
            self._set_download_mode(cfg)
            self.exclude_users_edit.setText(cfg.get("exclude_users", "") or "")
            self.media_chk.setChecked(bool(cfg.get("media", False)))
            try:
                self.media_max_size_spin.setValue(
                    int(cfg.get("media_max_size_mb") or 0)
                )
            except (TypeError, ValueError):
                self.media_max_size_spin.setValue(0)
            try:
                self.media_min_size_spin.setValue(
                    int(cfg.get("media_min_size_mb") or 0)
                )
            except (TypeError, ValueError):
                self.media_min_size_spin.setValue(0)
            self.media_skip_ext_edit.setText(cfg.get("media_skip_extensions", "") or "")
            for key, chk in self.media_type_chks.items():
                # Back-compat: a legacy skip_images=True config unchecks Images.
                default = not (key == "media_images" and cfg.get("skip_images"))
                chk.setChecked(bool(cfg.get(key, default)))
            self.verify_hashes_chk.setChecked(bool(cfg.get("verify_hashes", False)))
            self.dedup_chk.setChecked(bool(cfg.get("dedup", False)))
            self.skip_programs_chk.setChecked(bool(cfg.get("skip_programs", False)))
            self.keep_encrypted_chk.setChecked(bool(cfg.get("keep_encrypted", False)))
            self.media_skip_names_edit.setText(cfg.get("media_skip_names", "") or "")
            self.html_chk.setChecked(bool(cfg.get("html", False)))
            self.pdf_chk.setChecked(bool(cfg.get("pdf", False)))
            self.comments_chk.setChecked(bool(cfg.get("comments", False)))
            self._set_comments_limit(cfg.get("comments_limit"))
        finally:
            self._loading_form = False

    def _update_command_preview(self, *args):
        """Show the command for the currently selected chat only."""
        cfg = self._chats[self._current_index]
        if (cfg.get("chat") or "").strip():
            self.command_preview.set_commands([chat_config_to_cli_args(cfg)])
        else:
            self.command_preview.set_commands([])
        self._update_destination_hint()

    def _current_base_folder(self) -> str:
        """The effective global base download folder (configured or default)."""
        base = ""
        if hasattr(self, "base_folder_edit"):
            base = self.base_folder_edit.text().strip()
        return base or str(get_downloads_dir())

    def _output_placeholder_text(self) -> str:
        """Placeholder for the per-chat 'Save to folder' field.

        Reflects the global base download folder so an empty per-chat folder
        clearly shows where files go: ``<base folder>/<chat name>``.
        """
        base = self._current_base_folder().rstrip("/\\")
        sep = "\\" if ("\\" in base and "/" not in base) else "/"
        return f"Default: {base}{sep}<chat name>"

    def _update_output_placeholder(self, *args):
        """Refresh the 'Save to folder' placeholder when the base changes."""
        if hasattr(self, "chat_output_edit"):
            self.chat_output_edit.setPlaceholderText(self._output_placeholder_text())

    def _update_destination_hint(self, *args):
        """Spell out where the selected chat's files will be saved.

        The CLI omits ``--output`` for a chat with no explicit folder, so the
        command preview alone does not reveal the destination. This makes the
        effective path visible: the per-chat folder if set, otherwise a
        subfolder named after the chat under the global base folder.
        """
        if not hasattr(self, "dest_label"):
            return
        cfg = self._chats[self._current_index]
        if not (cfg.get("chat") or "").strip():
            self.dest_label.setText("")
            return
        explicit = (cfg.get("output_dir") or "").strip()
        if explicit:
            self.dest_label.setText(f"⤓ Saves to: {explicit}")
            return
        base = self._current_base_folder()
        sep = "\\" if ("\\" in base and "/" not in base) else "/"
        self.dest_label.setText(
            f"⤓ Saves to: {base.rstrip('/\\')}{sep}<chat name>{sep}  "
            "(subfolder under the global base folder)"
        )

    # ------------------------------------------------------------------
    # Settings persistence
    # ------------------------------------------------------------------

    @staticmethod
    def _migrate_legacy_settings(settings: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Build per-chat configs from pre-list settings (single chat field).

        The old form stored one shared settings set plus a ``chat`` string
        (possibly multiple identifiers separated by newlines/commas). Each
        identifier becomes its own chat config inheriting those settings.
        """
        chats = []
        text = str(settings.get("chat") or "")
        identifiers = [
            part.strip()
            for part in text.replace(",", "\n").splitlines()
            if part.strip()
        ]
        for identifier in identifiers or [""]:
            cfg = dict(DEFAULT_CHAT_CONFIG)
            for key in cfg:
                if key in ("chat", "enabled", "output_dir"):
                    continue
                if key in settings and settings[key] is not None:
                    cfg[key] = settings[key]
            cfg["chat"] = identifier
            chats.append(cfg)
        return chats

    def _set_chats(self, chats: List[Dict[str, Any]], current: int = 0):
        """Install a chats list (sanitized) and refresh the UI."""
        sanitized = []
        for cfg in chats:
            if not isinstance(cfg, dict):
                continue
            merged = dict(DEFAULT_CHAT_CONFIG)
            merged.update(cfg)
            sanitized.append(merged)
        if not sanitized:
            sanitized = [dict(DEFAULT_CHAT_CONFIG)]
        self._chats = sanitized
        self._current_index = max(0, min(int(current or 0), len(sanitized) - 1))
        self._refresh_chat_combo()
        self._chat_to_form(self._chats[self._current_index])
        self._update_command_preview()

    def _update_incomplete_label(self, cfg) -> None:
        """Show/hide the amber incomplete marker for the selected chat."""
        label = getattr(self, "incomplete_label", None)
        if label is not None:
            label.setVisible(bool(cfg and cfg.get("incomplete")))

    def _find_chat(self, chat_identifier: str):
        """The chat config dict matching an identifier, or ``None``."""
        ident = (chat_identifier or "").strip()
        if not ident:
            return None
        for cfg in self._chats:
            if (cfg.get("chat") or "").strip() == ident:
                return cfg
        return None

    def chat_is_only_new(self, chat_identifier: str) -> bool:
        """True when the chat runs in the default 'only new messages' mode."""
        target = self._find_chat(chat_identifier)
        return target is not None and not (
            target.get("overwrite") or target.get("repair")
        )

    def advance_only_new_window(self, chat_identifier: str, newest_date: str):
        """Advance a chat's min date after a fully-completed 'only new' run.

        Sets the chat's min date (``until``) to the day before its most recent
        message so the next run only walks newer content. If the max date
        (``from_date``) is set and now precedes the min date, it is bumped to
        tomorrow so the window stays open. Only applies to chats in the default
        "only new messages" (resume) mode.

        Returns:
            ``(outcome, new_min)`` — outcome is one of ``"advanced"``,
            ``"noop"`` (already at that date), ``"blocked_incomplete"``,
            ``"wrong_mode"``, ``"no_chat"``, or ``"bad_date"``; ``new_min`` is
            the computed min date string for advanced/noop, else ``None``.
        """
        from datetime import datetime, timedelta

        ident = (chat_identifier or "").strip()
        target = self._find_chat(ident)
        if target is None:
            return ("no_chat", None)
        if target.get("overwrite") or target.get("repair"):
            return ("wrong_mode", None)
        if target.get("incomplete"):
            # A previous run for this chat was stopped or had failures, so
            # older media gaps exist that "only new messages" will never
            # retry. Advancing would falsely certify that range as complete —
            # a clean completed run or a repair (retrieve missing) clears the
            # flag.
            logging.info(
                "Only-new-messages: NOT advancing '%s' — the chat has "
                "incomplete earlier content (a clean completed run or "
                "'Retrieve missing' re-enables date advancement)",
                ident,
            )
            return ("blocked_incomplete", None)
        try:
            newest = datetime.fromisoformat(
                str(newest_date).replace("Z", "+00:00")
            ).date()
        except (TypeError, ValueError):
            return ("bad_date", None)

        new_until = (newest - timedelta(days=1)).strftime("%Y-%m-%d")
        if (target.get("until") or "") == new_until:
            return ("noop", new_until)  # already advanced; nothing to persist
        target["until"] = new_until
        from_date = (target.get("from_date") or "").strip()
        if from_date and from_date < new_until:
            # ISO dates compare lexicographically; max now precedes min, which
            # would be an empty window — reopen it at tomorrow.
            target["from_date"] = (datetime.now().date() + timedelta(days=1)).strftime(
                "%Y-%m-%d"
            )

        # Refresh the form BEFORE saving: _save_settings syncs the form
        # widgets back over the selected chat's dict, so if the advanced chat
        # is the selected one, saving first would overwrite the new min date
        # with the stale value still shown in the form — the advance would be
        # logged but silently reverted on disk.
        if self._chats[self._current_index] is target:
            self._loading_form = True
            try:
                self._chat_to_form(target)
            finally:
                self._loading_form = False
            self._update_command_preview()
        self._save_settings()
        logging.info(
            "Only-new-messages: advanced '%s' min date to %s", ident, new_until
        )
        return ("advanced", new_until)

    def mark_chat_completeness(self, chat_identifier: str, incomplete: bool) -> bool:
        """Record whether a chat's history has known media gaps.

        Set by the main window after each job: a stopped or partially-failed
        run leaves gaps that block the only-new-messages min-date advance;
        any clean, fully-attempted media run (plain resume included) clears
        it. Returns True when the flag actually changed.
        """
        target = self._find_chat(chat_identifier)
        if target is None:
            return False
        if bool(target.get("incomplete")) == incomplete:
            return False
        target["incomplete"] = incomplete
        self._save_settings()
        logging.info(
            "Chat '%s' marked %s",
            (chat_identifier or "").strip(),
            (
                "incomplete (min-date advance paused until a clean completed run)"
                if incomplete
                else "complete (min-date advance re-enabled)"
            ),
        )
        if self._chats and self._chats[self._current_index] is target:
            self._update_incomplete_label(target)
        return True

    def _load_settings(self):
        """Load settings from config."""
        try:
            from ..utils.config import ConfigManager

            # Initialize config manager
            config = ConfigManager()
            config.load()

            settings = config.get("form_settings", {}) or {}
            self.load_settings(settings)

        except Exception as e:
            logging.error(f"Error loading settings: {e}", exc_info=True)

    def _save_settings(self):
        """Save settings to config."""
        try:
            from ..utils.config import ConfigManager

            # Initialize config manager
            config = ConfigManager()
            config.load()

            # Get current settings
            settings = config.get("form_settings", {}) or {}
            self.save_settings(settings)

            # Save settings to config
            config.set("form_settings", settings)
            config.save()

        except Exception as e:
            logging.error(f"Error saving settings: {e}", exc_info=True)

    def save_settings(self, settings: Dict[str, Any]):
        """Save tab settings to a dictionary.

        Args:
            settings: Dictionary to save settings to
        """
        self._form_to_chat(self._chats[self._current_index])
        settings["chats"] = [dict(cfg) for cfg in self._chats]
        settings["current_chat"] = self._current_index
        settings["config_expanded"] = self.is_config_expanded()

    def load_settings(self, settings: Dict[str, Any]):
        """Load tab settings from a dictionary.

        Args:
            settings: Dictionary containing settings
        """
        chats = settings.get("chats")
        if isinstance(chats, list) and chats:
            self._set_chats(chats, settings.get("current_chat", 0))
        else:
            # Migrate from the pre-list single-chat settings layout.
            self._set_chats(self._migrate_legacy_settings(settings))
        self.set_config_expanded(bool(settings.get("config_expanded", True)))

    def toggle_settings_visibility(self, index: QModelIndex):
        """Toggle the settings visibility and update arrow indicator."""
        if (
            index.isValid() and index.row() == 0
        ):  # Only handle clicks on the settings item
            # Toggle visibility
            is_visible = self.settings_widget.isVisible()
            self.settings_widget.setVisible(not is_visible)

            # Update arrow indicator
            if is_visible:
                # Collapsing - show right arrow
                self.settings_item.setText("Settings for this chat ▶")
            else:
                # Expanding - show down arrow
                self.settings_item.setText("Settings for this chat ▼")

    def _set_download_mode(self, cfg) -> None:
        """Select the download-mode combo from a chat config (or a bool).

        Accepts a config dict (repair/overwrite keys) or, for backward
        compatibility, a plain ``overwrite`` bool.
        """
        if isinstance(cfg, dict):
            if cfg.get("repair"):
                mode = "repair"
            elif cfg.get("overwrite"):
                mode = "overwrite"
            else:
                mode = "resume"
        else:
            mode = "overwrite" if cfg else "resume"
        index = self.mode_combo.findData(mode)
        if index >= 0:
            self.mode_combo.setCurrentIndex(index)

    def _set_comments_limit(self, value):
        """Select the comments-limit combo entry matching ``value``.

        ``value`` is ``None`` (No limit) or an int preset. Falls back to the
        "No limit" entry when the value is missing or not one of the presets.
        """
        try:
            target = None if value in (None, "", 0, "0") else int(value)
        except (TypeError, ValueError):
            target = None
        index = self.comments_limit_combo.findData(target)
        if index < 0:
            index = self.comments_limit_combo.findData(None)
        if index >= 0:
            self.comments_limit_combo.setCurrentIndex(index)

    def _browse_chat_output(self):
        """Open a directory dialog to select the chat's download folder."""
        directory = QFileDialog.getExistingDirectory(
            self,
            "Select Download Folder",
            self.chat_output_edit.text().strip() or str(get_downloads_dir()),
        )
        if directory:
            self.chat_output_edit.setText(directory)

    # ------------------------------------------------------------------
    # Command building
    # ------------------------------------------------------------------

    def _build_cmd_args_for(self, cfg: Dict[str, Any]) -> List[str]:
        """Build the CLI argument list for one chat config (shared mapping)."""
        return chat_config_to_cli_args(cfg)

    def _build_jobs(self) -> List[Dict[str, Any]]:
        """One download job per enabled chat with a non-empty identifier."""
        jobs = []
        for cfg in self._chats:
            if not cfg.get("enabled", True):
                continue
            chat = (cfg.get("chat") or "").strip()
            if not chat:
                continue
            jobs.append(
                {
                    "args": self._build_cmd_args_for(cfg),
                    "output": (cfg.get("output_dir") or "").strip(),
                    "chat": chat,
                }
            )
        return jobs

    def start_download(self):
        """Start the download process."""
        self._start_run(verify=False)

    def start_verify(self):
        """Audit the enabled chats against Telegram (--verify, no download)."""
        self._start_run(verify=True)

    def _start_run(self, verify: bool):
        """Build the per-chat jobs and kick off the run.

        Args:
            verify: When True, each job gets ``--verify`` appended so the CLI
                audits completeness instead of downloading.
        """
        # Persist the current form into the selected chat + config file.
        self._save_settings()

        # A manually edited command overrides the form entirely: each
        # non-empty line runs as its own job.
        if self.command_preview.is_user_modified():
            commands = self.command_preview.current_commands()
            if not commands:
                QMessageBox.warning(
                    self, "Error", "The edited command could not be parsed."
                )
                return
            jobs = [
                {"args": args, "output": "", "chat": args[0] if args else ""}
                for args in commands
            ]
        else:
            jobs = self._build_jobs()
            if not jobs:
                QMessageBox.warning(
                    self,
                    "Error",
                    "Add at least one enabled chat with an ID, username, or link.",
                )
                return

        if verify:
            for job in jobs:
                if "--verify" not in job["args"]:
                    job["args"] = job["args"] + ["--verify"]

        # Update UI for download start
        self._set_download_in_progress(True)

        # Emit signal with the job list (one entry per enabled chat)
        self.download_started.emit(jobs)

    def stop_download(self):
        """Stop the download process."""
        self.download_stopped.emit()

    def on_download_finished(self, success: bool, was_stopped: bool = False):
        """Handle download completion.

        Args:
            success: Whether the download completed successfully
            was_stopped: Whether the download was stopped by the user
        """
        # Save settings first
        self._save_settings()

        # Update UI
        self._set_download_in_progress(False)

        if was_stopped:
            # User stopped the download
            QMessageBox.information(
                self,
                "Download Stopped",
                "The download was stopped by the user. Partial results have been saved.",
            )
        elif success:
            # Download completed successfully
            QMessageBox.information(
                self, "Download Complete", "The download has completed successfully!"
            )
        else:
            # Download failed
            QMessageBox.critical(
                self,
                "Download Failed",
                "The download failed. Please check the log for details.",
            )

    def _set_download_in_progress(self, in_progress: bool):
        """Update UI elements based on download state (status → header)."""
        self.start_btn.setEnabled(not in_progress)
        self.verify_btn.setEnabled(not in_progress)
        self.stop_btn.setEnabled(in_progress)

        if in_progress:
            # Collapse the configuration form so more room is free while a
            # download runs (the user can re-expand).
            self.set_config_expanded(False)
            self.status_header.show_busy("Starting…")
        else:
            self.status_header.set_complete()
            QTimer.singleShot(2000, self.status_header.set_idle)

    # Thin delegates so main-window handlers can drive the shared header.
    def set_stage(self, text: str):
        self.status_header.set_stage(text)

    def show_busy_progress(self):
        self.status_header.show_busy()

    def update_progress(self, current: int, total: int, label: str = "Downloading"):
        self.status_header.update_progress(current, total, label)
