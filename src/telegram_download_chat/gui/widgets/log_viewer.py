"""Log viewer widget for the Telegram Download Chat GUI."""

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class LogViewer(QWidget):
    """A widget for displaying and managing log messages.

    The widget no longer manages its own height: it lives inside the main
    window's vertical splitter, so the user drags the splitter handle to
    resize it. Auto-scroll is "smart": new lines only scroll the view when
    the user is already at the bottom, so scrolling up to read earlier
    output is never interrupted.
    """

    # Signal emitted when the log is copied to clipboard
    log_copied = Signal()

    # How close (in scrollbar units) to the bottom still counts as "at the
    # bottom" for auto-scroll purposes.
    _AUTOSCROLL_SLACK = 4

    def __init__(self, parent=None):
        """Initialize the log viewer.

        Args:
            parent: Parent widget
        """
        super().__init__(parent)
        self._setup_ui()
        self._connect_signals()

    def _setup_ui(self):
        """Set up the user interface."""
        # Main layout
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)

        # Log header with controls
        self._setup_header(layout)

        # Log text area
        self._setup_log_area(layout)

    def _setup_header(self, parent_layout):
        """Set up the log header with controls.

        Args:
            parent_layout: Parent layout to add the header to
        """
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)

        # Log label
        label = QLabel("Log:")
        header.addWidget(label)

        # Copy button
        self.copy_btn = QPushButton()
        self.copy_btn.setToolTip("Copy log to clipboard")
        self.copy_btn.setFixedSize(24, 24)
        self.copy_btn.setContentsMargins(0, 0, 0, 0)

        # Try to use system theme icon first, fallback to text
        copy_icon = QIcon.fromTheme("edit-copy")
        if copy_icon.isNull():
            # Try to load from resources
            try:
                from ... import resources_rc  # Import resources if available

                copy_icon = QIcon(":/icons/copy.png")
            except ImportError:
                # Fallback to text if no icon is available
                self.copy_btn.setText("Copy")
                self.copy_btn.setFixedWidth(60)

        if not copy_icon.isNull():
            self.copy_btn.setIcon(copy_icon)
            self.copy_btn.setIconSize(QSize(16, 16))

        self.copy_btn.setStyleSheet("""
            QPushButton {
                border: 1px solid #555;
                padding: 2px 6px;
                background: #505050;
                color: #e0e0e0;
                border-radius: 3px;
                padding: 0;
                margin: 0;
            }
            QPushButton:hover {
                background: #606060;
                border-color: #777;
            }
            QPushButton:pressed {
                background: #404040;
            }
            QPushButton:disabled {
                color: #888;
                background: #404040;
                border-color: #555;
            }
        """)
        header.addWidget(self.copy_btn)

        # Add stretch to push buttons to the right
        header.addStretch()

        parent_layout.addLayout(header)

    def _setup_log_area(self, parent_layout):
        """Set up the log text area.

        Args:
            parent_layout: Parent layout to add the log area to
        """
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setLineWrapMode(QTextEdit.NoWrap)
        self.log_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.log_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        font = self.log_text.font()
        font.setPointSize(10)
        self.log_text.setFont(font)

        # The splitter governs the height; just keep a sane minimum so the
        # widget never collapses to nothing.
        self.log_text.setMinimumHeight(int(self.log_text.fontMetrics().height() * 3))
        self.log_text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        parent_layout.addWidget(self.log_text)

    def _connect_signals(self):
        """Connect signals to slots."""
        self.copy_btn.clicked.connect(self.copy_to_clipboard)

    def _is_at_bottom(self) -> bool:
        """Whether the view is scrolled to (or near) the bottom."""
        bar = self.log_text.verticalScrollBar()
        return bar.value() >= bar.maximum() - self._AUTOSCROLL_SLACK

    def append(self, text: str):
        """Append text to the log, auto-scrolling only when already at the bottom.

        Every line gets a date+time stamp: lines from the CLI subprocess
        already carry one (its logging format), so only unstamped lines —
        GUI-side messages and raw subprocess output — are prefixed here.

        Args:
            text: Text to append
        """
        follow = self._is_at_bottom()
        self.log_text.append(self._stamp_lines(text))
        if follow:
            bar = self.log_text.verticalScrollBar()
            bar.setValue(bar.maximum())

    @staticmethod
    def _stamp_lines(text: str) -> str:
        """Prefix each non-empty line lacking a timestamp with date+time."""
        import re
        from datetime import datetime

        stamped = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        already = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")
        lines = []
        for line in str(text).split("\n"):
            if line.strip() and not already.match(line.strip()):
                lines.append(f"{stamped} - {line}")
            else:
                lines.append(line)
        return "\n".join(lines)

    def clear(self):
        """Clear the log."""
        self.log_text.clear()

    def copy_to_clipboard(self):
        """Copy the log content to the clipboard."""
        text = self.log_text.toPlainText()
        if text:
            # Get the application clipboard
            clipboard = QGuiApplication.clipboard()
            clipboard.setText(text)

            # Visual feedback
            original_style = self.copy_btn.styleSheet()
            self.copy_btn.setStyleSheet("""
                QPushButton {
                    border: 1px solid #4CAF50 !important;
                    background: #81C784 !important;
                    color: white !important;
                    border-radius: 3px;
                    padding: 0;
                    margin: 0;
                }
            """)

            # Reset style after 1 second
            QTimer.singleShot(1000, lambda: self.copy_btn.setStyleSheet(original_style))

            # Emit signal to notify parent
            self.log_copied.emit()
