"""Persistent status header shown above the tabs.

Carries the run's live state — which chat is being worked on, the current
stage, and the progress bar — so it stays visible no matter which tab
(Configuration, Files, Log, …) the user is looking at.
"""

from PySide6.QtCore import QPropertyAnimation, Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..utils.styles import style_progress_bar


class StatusHeader(QWidget):
    """Progress bar + stage/chat line, always visible above the tabs."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(3)

        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        self.stage_label = QLabel("Idle")
        font = self.stage_label.font()
        font.setBold(True)
        self.stage_label.setFont(font)
        line.addWidget(self.stage_label)
        line.addStretch()
        self.detail_label = QLabel("")
        self.detail_label.setStyleSheet("color: #888888;")
        line.addWidget(self.detail_label)
        layout.addLayout(line)

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("Idle")
        self.progress.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        style_progress_bar(self.progress)
        layout.addWidget(self.progress)

        self._anim = QPropertyAnimation(self.progress, b"value")
        self._anim.setDuration(2000)
        self._anim.setStartValue(0)
        self._anim.setEndValue(100)
        self._anim.setLoopCount(-1)

        # Idle by default until a run starts.
        self.set_idle()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def set_stage(self, text: str):
        """Set the bold stage line ('' → 'Idle')."""
        self.stage_label.setText(text or "Idle")

    def set_detail(self, text: str):
        """Set the greyed detail text on the right (e.g. live counts)."""
        self.detail_label.setText(text or "")

    def show_busy(self, stage: str = ""):
        """Indeterminate (busy) bar for unknown-total stages."""
        if stage:
            self.set_stage(stage)
        self.progress.setMaximum(0)
        if self._anim.state() != QPropertyAnimation.Running:
            self._anim.start()

    def update_progress(self, current: int, total: int, label: str = "Downloading"):
        """Determinate progress with an inline label."""
        if total > 0:
            if self._anim.state() == QPropertyAnimation.Running:
                self._anim.stop()
            self.progress.setMaximum(total)
            self.progress.setValue(current)
            percent = (current / total) * 100
            self.progress.setFormat(f"{label} {current}/{total} ({percent:.0f}%)")
        else:
            self.show_busy()

    def set_idle(self):
        """Return to the idle look between runs."""
        if self._anim.state() == QPropertyAnimation.Running:
            self._anim.stop()
        self.progress.setMaximum(100)
        self.progress.setValue(0)
        self.progress.setFormat("Idle")
        self.set_stage("")
        self.set_detail("")

    def set_complete(self):
        """Brief 'completed' state at the end of a run."""
        if self._anim.state() == QPropertyAnimation.Running:
            self._anim.stop()
        self.progress.setMaximum(100)
        self.progress.setValue(100)
        self.progress.setFormat("Completed")
