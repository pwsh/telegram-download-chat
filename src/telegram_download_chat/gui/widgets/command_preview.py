"""Live CLI command preview widget.

Shows the exact ``telegram-download-chat`` command(s) the Download tab will
run — one line per enabled chat — kept in sync with the form controls. The
text is selectable and copyable, and can be edited directly: an edited command
wins over the form when the download starts, so power users can add flags the
form does not expose.
"""

import shlex
from typing import List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

#: The program name shown before the arguments (display only).
PROGRAM = "telegram-download-chat"


def format_command(args: List[str]) -> str:
    """Render an argument list as a copy-pasteable one-line command."""
    quoted = []
    for arg in args:
        if not arg or any(ch in arg for ch in " \"'"):
            quoted.append('"' + arg.replace('"', '\\"') + '"')
        else:
            quoted.append(arg)
    return " ".join([PROGRAM] + quoted)


def parse_commands(text: str) -> List[List[str]]:
    """Parse edited text into one argument list per non-empty line."""
    commands = []
    for line in text.splitlines():
        args = parse_command(line)
        if args:
            commands.append(args)
    return commands


def parse_command(text: str) -> Optional[List[str]]:
    """Parse an edited command line back into an argument list.

    The leading program name (``telegram-download-chat``, ``python -m
    telegram_download_chat`` etc.) is stripped when present. Windows paths are
    common in the arguments, so backslashes are kept literal (non-POSIX mode)
    while surrounding quotes are removed.

    Returns None when the text cannot be parsed.
    """
    text = text.strip().replace("\n", " ")
    if not text:
        return None
    try:
        tokens = shlex.split(text, posix=False)
    except ValueError:
        return None
    args = [
        t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t
        for t in tokens
    ]
    # Strip a leading program invocation if the user kept it.
    if args and args[0].lower().endswith(
        ("telegram-download-chat", "telegram-download-chat.exe")
    ):
        args = args[1:]
    elif len(args) >= 3 and args[0].lower().startswith("python") and args[1] == "-m":
        args = args[3:]
    return args


class CommandPreview(QWidget):
    """Collapsible, copyable, editable preview of the CLI command to run."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._auto_text = ""
        self._user_modified = False
        self._updating = False
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        label = QLabel("Command:")
        header.addWidget(label)

        self.state_label = QLabel("")
        self.state_label.setStyleSheet("color: #FF9800;")
        header.addWidget(self.state_label)
        header.addStretch()

        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setToolTip("Discard manual edits and follow the form again")
        self.reset_btn.setVisible(False)
        self.reset_btn.clicked.connect(self.reset_to_auto)
        header.addWidget(self.reset_btn)

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setToolTip("Copy the command to the clipboard")
        self.copy_btn.clicked.connect(self.copy_to_clipboard)
        header.addWidget(self.copy_btn)

        layout.addLayout(header)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.text_edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.text_edit.setPlaceholderText(
            f"{PROGRAM} <chat> [options] — generated from the form; edit to customize"
        )
        # Compact but able to show a few per-chat command lines with a
        # scrollbar beyond that.
        metrics = self.text_edit.fontMetrics()
        self.text_edit.setMinimumHeight(int(metrics.height() * 2.8) + 8)
        self.text_edit.setMaximumHeight(int(metrics.height() * 6) + 8)
        self.text_edit.textChanged.connect(self._on_text_changed)
        layout.addWidget(self.text_edit)

    # ------------------------------------------------------------------
    # Form synchronization
    # ------------------------------------------------------------------

    def set_command_args(self, args: List[str]):
        """Update the preview from a single form-generated argument list."""
        self.set_commands([args] if args else [])

    def set_commands(self, commands: List[List[str]]):
        """Update the preview from form-generated commands (one per chat).

        Manual edits are preserved: once the user has typed into the box, the
        form no longer overwrites it until Reset is clicked.
        """
        self._auto_text = "\n".join(format_command(args) for args in commands)
        if self._user_modified:
            return
        self._updating = True
        try:
            self.text_edit.setPlainText(self._auto_text)
        finally:
            self._updating = False

    def is_user_modified(self) -> bool:
        """Whether the user has manually edited the command."""
        return self._user_modified

    def current_args(self) -> Optional[List[str]]:
        """The first argument list currently shown (parsed from the text)."""
        commands = self.current_commands()
        return commands[0] if commands else None

    def current_commands(self) -> List[List[str]]:
        """All argument lists currently shown, one per non-empty line."""
        return parse_commands(self.text_edit.toPlainText())

    def reset_to_auto(self):
        """Discard manual edits and re-sync with the form."""
        self._user_modified = False
        self._updating = True
        try:
            self.text_edit.setPlainText(self._auto_text)
        finally:
            self._updating = False
        self._set_modified_ui(False)

    def _on_text_changed(self):
        if self._updating:
            return
        modified = self.text_edit.toPlainText() != self._auto_text
        if modified != self._user_modified:
            self._user_modified = modified
            self._set_modified_ui(modified)

    def _set_modified_ui(self, modified: bool):
        self.state_label.setText("(edited — overrides the form)" if modified else "")
        self.reset_btn.setVisible(modified)

    # ------------------------------------------------------------------
    # Clipboard
    # ------------------------------------------------------------------

    def copy_to_clipboard(self):
        from PySide6.QtGui import QGuiApplication

        text = self.text_edit.toPlainText().strip()
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        self.copy_btn.setText("Copied!")
        QTimer.singleShot(1200, lambda: self.copy_btn.setText("Copy"))
