"""Standalone file-preview widget (its own tab).

Shows the first lines of the selected output file plus its size. Split out
of the files panel so preview lives on its own tab with more room.
"""

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class PreviewWidget(QWidget):
    """A read-only text preview of the selected file."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(3)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(QLabel("Preview (first 100 lines):"))
        self.file_size_label = QLabel("Size: 0 B")
        header.addWidget(self.file_size_label)
        header.addStretch()
        layout.addLayout(header)

        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAcceptDrops(False)
        layout.addWidget(self.preview)

    def clear(self):
        self.preview.clear()
        self.file_size_label.setText("Size: 0 B")

    def set_text(self, text: str):
        self.preview.setPlainText(text)
