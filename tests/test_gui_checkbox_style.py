"""Tests for the shared GUI checkbox styling (gui/utils/styles.py).

Verifies that the unchecked checkbox indicator is styled with the text-input
(QLineEdit) background color, that the checked state is left untouched, and that
the download tab actually applies the shared stylesheet to its checkboxes.
"""

import os
from unittest.mock import patch

import pytest

# Allow the Qt-based tests to run without a display (e.g. CI).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    for widget in app.allWidgets():
        widget.close()
        widget.deleteLater()
    app.processEvents()


def test_input_background_matches_lineedit(qapp):
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QLineEdit

    from telegram_download_chat.gui.utils.styles import input_background_color

    edit = QLineEdit()
    expected = edit.palette().color(QPalette.Base).name()
    assert input_background_color(edit) == expected


def test_checkbox_stylesheet_targets_unchecked_with_input_bg(qapp):
    from telegram_download_chat.gui.utils.styles import (
        checkbox_stylesheet,
        input_background_color,
    )

    sheet = checkbox_stylesheet()
    assert "QCheckBox::indicator:unchecked" in sheet
    # Unchecked indicator background must equal the input background color.
    assert input_background_color() in sheet
    # The checked state is now styled with the accent + an embedded checkmark
    # for clear contrast (was previously left to the native style).
    assert ":checked" in sheet
    assert "#2AABEE" in sheet
    assert "image:" in sheet


def test_style_checkboxes_applies_sheet(qapp):
    from PySide6.QtWidgets import QCheckBox

    from telegram_download_chat.gui.utils.styles import (
        input_background_color,
        style_checkboxes,
    )

    boxes = [QCheckBox(), QCheckBox()]
    style_checkboxes(boxes)
    for box in boxes:
        assert "indicator:unchecked" in box.styleSheet()
        assert input_background_color() in box.styleSheet()


def test_download_tab_checkboxes_styled(qapp):
    from telegram_download_chat.gui.tabs.download_tab import DownloadTab

    # Avoid touching the real config during construction.
    with patch.object(DownloadTab, "_load_settings", lambda self: None):
        tab = DownloadTab()

    for chk in (
        tab.debug_chk,
        tab.media_chk,
        tab.html_chk,
        tab.pdf_chk,
        tab.comments_chk,
    ):
        assert "indicator:unchecked" in chk.styleSheet()


def test_theme_styles_spinbox_arrows_high_contrast(qapp):
    """Spin-box up/down arrows (message limit, last days, connection limits…)
    are drawn in the theme's text color via embedded SVGs — the Fusion
    defaults faded into the themed surface."""
    from telegram_download_chat.gui.utils.styles import (
        _DARK,
        _LIGHT,
        app_theme_stylesheet,
    )

    for dark, theme in ((False, _LIGHT), (True, _DARK)):
        sheet = app_theme_stylesheet(dark)
        assert "QSpinBox::up-arrow" in sheet
        assert "QSpinBox::down-arrow" in sheet
        assert "QDateEdit::up-button" in sheet  # date fields are spin boxes too
        assert "QComboBox::down-arrow" in sheet
        # Arrows are SVGs stroked in the theme's full-contrast text color.
        encoded = theme["text"].replace("#", "%23")
        assert encoded in sheet
