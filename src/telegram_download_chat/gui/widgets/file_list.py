"""Files panel: live download status + a selective-download manager.

Two roles in one tree:

* during a run, one live row per attachment (size + status), fed from the
  structured ``media``/``media_file`` progress events, plus the exported
  output files once a run finishes; and
* a selective-download manager: after "Retrieve file list" scans the chat,
  every media file is listed with its download status; filters (status, type,
  size, date, author, name) narrow the list, checkboxes pick items, and
  "Download selected" queues just those.

A stats bar shows overall progress (files done/total, bytes, speed, ETA).
"""

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

# Display text + row color per media event status.
_STATUS_DISPLAY = {
    "downloaded": ("Downloaded", "#4CAF50"),
    "cached": ("Cached", "#888888"),
    "skipped": ("Skipped (size limit)", "#FF9800"),
    "failed": ("Failed", "#f44336"),
    "blocked": ("Blocked (program or password-protected)", "#f44336"),
    "unavailable": ("Unavailable on Telegram", "#b58900"),
    "dedup": ("Duplicate (reused existing file)", "#7cb342"),
    "present": ("Downloaded", "#4CAF50"),
    "missing": ("Not downloaded", "#FF9800"),
}

# Columns: [checkbox+name, size, status, type, date, author]
_COL_NAME, _COL_SIZE, _COL_STATUS, _COL_TYPE, _COL_DATE, _COL_AUTHOR = range(6)

# Role storing an entry's message id on its row.
_ROLE_MSG_ID = Qt.UserRole + 1
_ROLE_SIZE = Qt.UserRole + 2
_ROLE_STATUS = Qt.UserRole + 3


def format_size(size: Optional[int]) -> str:
    """Human-readable size for a byte count (empty string when unknown)."""
    if size is None:
        return ""
    size = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return ""


def format_eta(seconds: Optional[float]) -> str:
    """Render seconds as m:ss / h:mm:ss (empty string when unknown)."""
    if seconds is None or seconds < 0:
        return ""
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


class FileListWidget(QWidget):
    """Download-status display plus a selective-download manager."""

    file_selected = Signal(str)
    open_requested = Signal()
    copy_requested = Signal()
    # "Retrieve file list" clicked — the main window runs a metadata scan.
    list_files_requested = Signal()
    # "Download selected" clicked — carries the checked message ids.
    download_requested = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._media_items: Dict[str, QTreeWidgetItem] = {}
        self._entry_items: Dict[str, QTreeWidgetItem] = {}  # msg id -> row
        self._run_start: Optional[float] = None
        self._file_progress: Dict[str, tuple] = {}
        self._channel_name: str = ""
        self._channel_header_item: Optional[QTreeWidgetItem] = None
        # Injected by the main window so preview lives on its own tab.
        self.preview = None
        self.file_size_label = None
        self._setup_ui()
        self._connect_signals()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(5)

        # Top bar: counts/stats + actions.
        header = QHBoxLayout()
        self.files_label = QLabel("Files (0):")
        header.addWidget(self.files_label)
        self.stats_label = QLabel("")
        self.stats_label.setStyleSheet("color: #888888;")
        header.addWidget(self.stats_label)
        header.addStretch()
        self.list_btn = QPushButton("Retrieve file list")
        self.list_btn.setToolTip(
            "Scan the selected chat's files and list them here with their "
            "download status (no media is downloaded)."
        )
        header.addWidget(self.list_btn)
        self.copy_btn = QPushButton("Copy to clipboard")
        self.copy_btn.setEnabled(False)
        header.addWidget(self.copy_btn)
        self.open_btn = QPushButton("Open downloads")
        header.addWidget(self.open_btn)
        layout.addLayout(header)

        # Filter bar (hidden until a file list is retrieved).
        self.filter_bar = QWidget()
        fb = QHBoxLayout(self.filter_bar)
        fb.setContentsMargins(0, 0, 0, 0)
        fb.addWidget(QLabel("Status:"))
        self.f_status = QComboBox()
        self.f_status.addItem("All", None)
        self.f_status.addItem("Not downloaded", "missing")
        self.f_status.addItem("Downloaded", "present")
        self.f_status.addItem("Failed/unavailable", "failed")
        fb.addWidget(self.f_status)
        fb.addWidget(QLabel("Type:"))
        self.f_type = QComboBox()
        self.f_type.addItem("All", None)
        for cat in (
            "images",
            "videos",
            "audio",
            "documents",
            "stickers",
            "archives",
            "other",
        ):
            self.f_type.addItem(cat, cat)
        fb.addWidget(self.f_type)
        fb.addWidget(QLabel("Size ≥"))
        self.f_min_mb = QLineEdit()
        self.f_min_mb.setPlaceholderText("MB")
        self.f_min_mb.setFixedWidth(50)
        fb.addWidget(self.f_min_mb)
        fb.addWidget(QLabel("≤"))
        self.f_max_mb = QLineEdit()
        self.f_max_mb.setPlaceholderText("MB")
        self.f_max_mb.setFixedWidth(50)
        fb.addWidget(self.f_max_mb)
        fb.addWidget(QLabel("Name:"))
        self.f_name = QLineEdit()
        self.f_name.setPlaceholderText("contains…")
        fb.addWidget(self.f_name)
        fb.addWidget(QLabel("Author:"))
        self.f_author = QLineEdit()
        self.f_author.setPlaceholderText("id/name…")
        self.f_author.setFixedWidth(90)
        fb.addWidget(self.f_author)
        self.filter_bar.setVisible(False)
        layout.addWidget(self.filter_bar)

        # File tree.
        self.file_list = QTreeWidget()
        self.file_list.setColumnCount(6)
        self.file_list.setHeaderLabels(
            ["File", "Size", "Status", "Type", "Date", "Author"]
        )
        self.file_list.setRootIsDecorated(False)
        self.file_list.setAlternatingRowColors(True)
        self.file_list.setSelectionMode(QTreeWidget.SingleSelection)
        h = self.file_list.header()
        # Fixed, user-adjustable widths (Interactive) rather than
        # ResizeToContents: the Status text changes every progress tick
        # (Cached → Downloading 42% • 3 MB/s → Downloaded), and auto-sizing
        # made the columns jump around on every update. The name column takes
        # the remaining space.
        h.setSectionResizeMode(_COL_NAME, QHeaderView.Stretch)
        for col in (_COL_SIZE, _COL_STATUS, _COL_TYPE, _COL_DATE, _COL_AUTHOR):
            h.setSectionResizeMode(col, QHeaderView.Interactive)
        # Size is wide enough for "999.9 MB / 999.9 MB" progress text (it was
        # cutting off); Status narrowed to compensate — the File column
        # (Stretch mode) absorbs whatever remains.
        for col, width in (
            (_COL_SIZE, 127),
            (_COL_STATUS, 90),
            (_COL_TYPE, 90),
            (_COL_DATE, 100),
            (_COL_AUTHOR, 150),
        ):
            self.file_list.setColumnWidth(col, width)
        # Type/Date/Author are only populated by the "Retrieve file list" scan;
        # hide them until then so live-download and output-file views don't show
        # three permanently empty columns.
        self._set_detail_columns_visible(False)
        layout.addWidget(self.file_list)

        # Selection actions (hidden until a file list is retrieved).
        self.select_bar = QWidget()
        sb = QHBoxLayout(self.select_bar)
        sb.setContentsMargins(0, 0, 0, 0)
        self.select_all_btn = QPushButton("Select all (filtered)")
        self.select_none_btn = QPushButton("Select none")
        sb.addWidget(self.select_all_btn)
        sb.addWidget(self.select_none_btn)
        sb.addStretch()
        self.download_selected_btn = QPushButton("Download selected")
        self.download_selected_btn.setStyleSheet(
            "QPushButton { background-color: #2AABEE; color: white; "
            "font-weight: bold; padding: 6px 14px; border: none; "
            "border-radius: 4px; } QPushButton:hover { background-color: #229ED9; }"
        )
        sb.addWidget(self.download_selected_btn)
        self.select_bar.setVisible(False)
        layout.addWidget(self.select_bar)

    def _set_detail_columns_visible(self, visible: bool) -> None:
        """Show/hide the scan-only columns (Type, Date, Author)."""
        for col in (_COL_TYPE, _COL_DATE, _COL_AUTHOR):
            self.file_list.setColumnHidden(col, not visible)

    def _connect_signals(self):
        self.file_list.currentItemChanged.connect(self._on_file_selected)
        self.open_btn.clicked.connect(self.open_requested)
        self.copy_btn.clicked.connect(self.copy_requested)
        self.list_btn.clicked.connect(self.list_files_requested)
        self.select_all_btn.clicked.connect(lambda: self._check_filtered(True))
        self.select_none_btn.clicked.connect(lambda: self._check_all(False))
        self.download_selected_btn.clicked.connect(self._emit_download_selected)
        for w in (self.f_name, self.f_author, self.f_min_mb, self.f_max_mb):
            w.textChanged.connect(self._apply_filters)
        self.f_status.currentIndexChanged.connect(self._apply_filters)
        self.f_type.currentIndexChanged.connect(self._apply_filters)

    # ------------------------------------------------------------------
    # Preview injection (main window shares one preview across a tab)
    # ------------------------------------------------------------------

    def attach_preview(self, preview_widget) -> None:
        """Use ``preview_widget`` for file previews (its own tab)."""
        self.preview = preview_widget.preview
        self.file_size_label = preview_widget.file_size_label

    def is_preview_visible(self) -> bool:  # kept for settings persistence
        return getattr(self, "_preview_visible", True)

    def set_preview_visible(self, visible: bool) -> None:
        self._preview_visible = bool(visible)

    # ------------------------------------------------------------------
    # Live media rows
    # ------------------------------------------------------------------

    def begin_media_run(self):
        self._media_items = {}
        self._file_progress = {}
        self._run_start = time.monotonic()
        self.stats_label.setText("")
        self.clear_files()
        # A live run only fills File/Size/Status.
        self._set_detail_columns_visible(False)

    def set_channel_name(self, name: str) -> None:
        """Show the channel/group being processed as the list's first row.

        A bold, spanned header row at the top of the file list names the chat
        the files below belong to (handy across multi-chat runs). Updated in
        place when the run moves to the next chat.
        """
        self._channel_name = name or ""
        if not name:
            return
        text = f"\U0001f4c1 {name}"
        header = self._channel_header_item
        if header is None:
            header = QTreeWidgetItem([text, "", "", "", "", ""])
            font = header.font(_COL_NAME)
            font.setBold(True)
            header.setFont(_COL_NAME, font)
            header.setFirstColumnSpanned(True)
            header.setFlags(Qt.ItemIsEnabled)  # not selectable / not checkable
            self._channel_header_item = header
            self.file_list.insertTopLevelItem(0, header)
        else:
            header.setText(_COL_NAME, text)
        self._update_files_label()

    def _media_item(self, key: str, name: str) -> QTreeWidgetItem:
        item = self._media_items.get(key)
        if item is None:
            item = QTreeWidgetItem([name, "", "", "", "", ""])
            item.setTextAlignment(_COL_SIZE, Qt.AlignRight | Qt.AlignVCenter)
            self._media_items[key] = item
            self.file_list.addTopLevelItem(item)
            self.file_list.scrollToItem(item)
        return item

    def update_media_file_progress(self, event: Dict[str, Any]):
        file = event.get("file")
        if not file:
            return
        try:
            received = int(event.get("received") or 0)
        except (TypeError, ValueError):
            return
        total = event.get("total")
        key = str(file)
        item = self._media_item(key, key)
        now = time.monotonic()
        speed_text = ""
        prev = self._file_progress.get(key)
        if prev:
            prev_time, prev_bytes = prev
            elapsed = now - prev_time
            if elapsed > 0 and received > prev_bytes:
                speed = (received - prev_bytes) / elapsed
                speed_text = f" • {format_size(int(speed))}/s"
        self._file_progress[key] = (now, received)
        if isinstance(total, int) and total > 0:
            pct = min(100, int(received / total * 100))
            item.setText(_COL_SIZE, f"{format_size(received)} / {format_size(total)}")
            item.setText(_COL_STATUS, f"Downloading {pct}%{speed_text}")
        else:
            item.setText(_COL_SIZE, format_size(received))
            item.setText(_COL_STATUS, f"Downloading…{speed_text}")
        item.setForeground(_COL_STATUS, QBrush(QColor("#2AABEE")))

    def update_media_progress(self, event: Dict[str, Any]):
        try:
            current = int(event.get("current") or 0)
            total = int(event.get("total") or 0)
        except (TypeError, ValueError):
            return
        file = event.get("file")
        status = str(event.get("status") or "")
        size = event.get("bytes")
        key = str(file) if file else f"#{current}"
        item = self._media_item(key, str(file or "(media file)"))
        self._file_progress.pop(key, None)
        if isinstance(size, int):
            item.setText(_COL_SIZE, format_size(size))
        display, color = _STATUS_DISPLAY.get(status, (status or "…", None))
        item.setText(_COL_STATUS, display)
        if color:
            item.setForeground(_COL_STATUS, QBrush(QColor(color)))
        self._update_files_label()

        parts = [f"{current}/{total} files"]
        downloaded_bytes = event.get("downloaded_bytes")
        elapsed = (
            time.monotonic() - self._run_start if self._run_start is not None else None
        )
        if isinstance(downloaded_bytes, int) and downloaded_bytes > 0:
            parts.append(format_size(downloaded_bytes))
            if elapsed and elapsed > 0.5:
                speed = downloaded_bytes / elapsed
                parts.append(f"{format_size(int(speed))}/s")
        if elapsed and current > 0 and total > current:
            eta = elapsed / current * (total - current)
            parts.append(f"ETA {format_eta(eta)}")
        self.stats_label.setText(" • ".join(parts))

    def set_media_summary(self, event: Dict[str, Any]):
        try:
            total = int(event.get("total_files") or 0)
            downloaded = int(event.get("downloaded_files") or 0)
            cached = int(event.get("cached_files") or 0)
            skipped = int(event.get("skipped_files") or 0)
            failed = int(event.get("failed_files") or 0)
            total_bytes = int(event.get("total_bytes") or 0)
            speed = float(event.get("speed_mbps") or 0)
        except (TypeError, ValueError):
            return
        parts = [
            f"{total} files • {format_size(total_bytes)}",
            f"{downloaded} downloaded, {cached} cached",
        ]
        if skipped:
            parts.append(f"{skipped} skipped (size limit)")
        if failed:
            parts.append(f"{failed} failed")
        if speed > 0:
            parts.append(f"{speed:.2f} MB/s")
        try:
            reductions = int(event.get("throttle_reductions") or 0)
        except (TypeError, ValueError):
            reductions = 0
        if reductions:
            parts.append(f"throttled by Telegram {reductions}×")
        try:
            deduped = int(event.get("deduplicated_files") or 0)
        except (TypeError, ValueError):
            deduped = 0
        if deduped:
            parts.append(f"{deduped} duplicates reused")
        if event.get("blocked_files"):
            parts.append(f"{event['blocked_files']} blocked")
        self.stats_label.setText(" • ".join(parts))

    def set_stats_text(self, text: str):
        self.stats_label.setText(text)

    # ------------------------------------------------------------------
    # Selective download: file entries from a metadata scan
    # ------------------------------------------------------------------

    def begin_file_list(self):
        """Start a fresh selective file list (clears media/output rows)."""
        self._entry_items = {}
        self.file_list.clear()
        self._media_items = {}
        self.filter_bar.setVisible(True)
        self.select_bar.setVisible(True)
        # The scan populates Type/Date/Author — reveal them.
        self._set_detail_columns_visible(True)
        self.stats_label.setText("Scanning…")

    def add_file_entry(self, entry: Dict[str, Any]):
        """Add one scanned media file as a checkable row.

        Args:
            entry: {id, name, category, size, date, author, downloaded(bool)}
        """
        mid = str(entry.get("id") or "")
        if not mid or mid in self._entry_items:
            return
        downloaded = bool(entry.get("downloaded"))
        status_key = "present" if downloaded else "missing"
        display, color = _STATUS_DISPLAY[status_key]
        item = QTreeWidgetItem(
            [
                str(entry.get("name") or ""),
                format_size(entry.get("size")),
                display,
                str(entry.get("category") or ""),
                str(entry.get("date") or "")[:10],
                str(entry.get("author") or ""),
            ]
        )
        item.setForeground(_COL_STATUS, QBrush(QColor(color)))
        item.setTextAlignment(_COL_SIZE, Qt.AlignRight | Qt.AlignVCenter)
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        # Default: check what's not yet downloaded (the useful default).
        item.setCheckState(_COL_NAME, Qt.Unchecked if downloaded else Qt.Checked)
        item.setData(_COL_NAME, _ROLE_MSG_ID, mid)
        item.setData(_COL_NAME, _ROLE_SIZE, entry.get("size") or 0)
        item.setData(_COL_NAME, _ROLE_STATUS, status_key)
        self._entry_items[mid] = item
        self.file_list.addTopLevelItem(item)

    def end_file_list(self, total: int):
        """Finish a scan; show a summary and apply filters."""
        missing = sum(
            1
            for it in self._entry_items.values()
            if it.data(_COL_NAME, _ROLE_STATUS) == "missing"
        )
        self.stats_label.setText(
            f"{total} media files • {missing} not downloaded • "
            f"{total - missing} present"
        )
        self._apply_filters()
        self._update_files_label()

    def _entry_rows(self):
        return list(self._entry_items.values())

    def _apply_filters(self):
        status = self.f_status.currentData()
        category = self.f_type.currentData()
        name_q = self.f_name.text().strip().lower()
        author_q = self.f_author.text().strip().lower()
        min_b = _mb_to_bytes(self.f_min_mb.text())
        max_b = _mb_to_bytes(self.f_max_mb.text())
        for item in self._entry_rows():
            item.setHidden(
                not self._entry_matches(
                    item, status, category, name_q, author_q, min_b, max_b
                )
            )
        self._update_files_label()

    @staticmethod
    def _entry_matches(item, status, category, name_q, author_q, min_b, max_b):
        row_status = item.data(_COL_NAME, _ROLE_STATUS)
        if status == "missing" and row_status != "missing":
            return False
        if status == "present" and row_status != "present":
            return False
        if status == "failed" and row_status not in ("failed", "unavailable"):
            return False
        if category and item.text(_COL_TYPE) != category:
            return False
        if name_q and name_q not in item.text(_COL_NAME).lower():
            return False
        if author_q and author_q not in item.text(_COL_AUTHOR).lower():
            return False
        size = item.data(_COL_NAME, _ROLE_SIZE) or 0
        if min_b is not None and size < min_b:
            return False
        if max_b is not None and size > max_b:
            return False
        return True

    def _check_filtered(self, checked: bool):
        state = Qt.Checked if checked else Qt.Unchecked
        for item in self._entry_rows():
            if not item.isHidden():
                item.setCheckState(_COL_NAME, state)

    def _check_all(self, checked: bool):
        state = Qt.Checked if checked else Qt.Unchecked
        for item in self._entry_rows():
            item.setCheckState(_COL_NAME, state)

    def selected_message_ids(self) -> List[str]:
        return [
            item.data(_COL_NAME, _ROLE_MSG_ID)
            for item in self._entry_rows()
            if item.checkState(_COL_NAME) == Qt.Checked
        ]

    def _emit_download_selected(self):
        ids = self.selected_message_ids()
        if ids:
            self.download_requested.emit(ids)

    # ------------------------------------------------------------------
    # Output files
    # ------------------------------------------------------------------

    def add_file(self, file_path: str, status: str = "Saved"):
        path = Path(file_path)
        if not path.exists() or not path.is_file():
            return
        for i in range(self.file_list.topLevelItemCount()):
            item = self.file_list.topLevelItem(i)
            if item and item.data(_COL_NAME, Qt.UserRole) == str(path):
                return
        size = None
        try:
            size = path.stat().st_size
        except OSError:
            pass
        item = QTreeWidgetItem([path.name, format_size(size), status, "", "", ""])
        item.setTextAlignment(_COL_SIZE, Qt.AlignRight | Qt.AlignVCenter)
        item.setData(_COL_NAME, Qt.UserRole, str(path))
        item.setToolTip(_COL_NAME, str(path))
        self.file_list.addTopLevelItem(item)
        self._update_files_label()
        if self.file_list.topLevelItemCount() == 1:
            self.file_list.setCurrentItem(item)

    def set_files(self, file_paths: List[str]):
        self.clear_files()
        for file_path in file_paths:
            self.add_file(file_path)

    def clear_files(self):
        self.file_list.clear()
        self._media_items = {}
        self._entry_items = {}
        self._channel_header_item = None
        # Reset to the default (live/output) view: scan-only columns hidden.
        self._set_detail_columns_visible(False)
        if self.preview is not None:
            self.preview.clear()
        if self.file_size_label is not None:
            self.file_size_label.setText("Size: 0 B")
        self._update_files_label()

    def select_first(self):
        if self.file_list.topLevelItemCount() > 0:
            self.file_list.setCurrentItem(self.file_list.topLevelItem(0))

    def get_selected_file(self) -> Optional[str]:
        item = self.file_list.currentItem()
        return item.data(_COL_NAME, Qt.UserRole) if item else None

    def _on_file_selected(self, current, previous=None):
        file_path = current.data(_COL_NAME, Qt.UserRole) if current else None
        if file_path:
            self.copy_btn.setEnabled(True)
            self.file_selected.emit(file_path)
        else:
            self.copy_btn.setEnabled(False)

    def _update_files_label(self):
        if self._entry_items:
            shown = sum(1 for it in self._entry_rows() if not it.isHidden())
            checked = len(self.selected_message_ids())
            self.files_label.setText(f"Files ({shown} shown, {checked} selected):")
        else:
            count = self.file_list.topLevelItemCount()
            if self._channel_header_item is not None:
                count -= 1  # the channel header row is not a file
            self.files_label.setText(f"Files ({count}):")


def _mb_to_bytes(text: str) -> Optional[int]:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return int(float(text) * 1024 * 1024)
    except ValueError:
        return None


def parse_date(value: Any) -> str:
    """Best-effort ISO date string for a message date."""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime(
            "%Y-%m-%d"
        )
    except ValueError:
        return str(value)
