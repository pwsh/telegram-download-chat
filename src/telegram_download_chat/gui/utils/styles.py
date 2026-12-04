"""Shared GUI styling helpers.

Centralizes small Qt stylesheet snippets so the look stays consistent across
tabs without duplicating CSS in every widget: the app-wide theme
(``apply_app_theme``), the progress-bar styling, and high-contrast checkbox
indicators (unchecked = input background with a Text-color border; checked =
accent fill with an embedded white checkmark) that read clearly in both the
light and dark theme.
"""

from __future__ import annotations

from typing import Iterable, Optional

from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QCheckBox, QWidget


def input_background_color(widget: Optional[QWidget] = None) -> str:
    """Return the hex color used as the background of input widgets.

    QLineEdit paints its background using the palette's ``Base`` role, so
    reading that role yields the exact color the text inputs use. When a
    ``widget`` is given its palette is used; otherwise the application palette
    is consulted.

    Args:
        widget: Optional widget whose palette should be sampled.

    Returns:
        The background color as a ``#rrggbb`` hex string.
    """
    palette = widget.palette() if widget is not None else QApplication.palette()
    return palette.color(QPalette.Base).name()


# A white checkmark, embedded as an SVG data URI so it needs no external
# asset (the strict Artifact CSP / offline installs have no file to load).
_CHECK_SVG = (
    'url("data:image/svg+xml;utf8,'
    "%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20width='14'%20height='14'"
    "%20viewBox='0%200%2014%2014'%3E%3Cpath%20d='M3%207.5L6%2010.5L11%204'"
    "%20fill='none'%20stroke='white'%20stroke-width='2'"
    "%20stroke-linecap='round'%20stroke-linejoin='round'/%3E%3C/svg%3E\")"
)


def checkbox_stylesheet(widget: Optional[QWidget] = None) -> str:
    """Build a high-contrast checkbox indicator stylesheet.

    The unchecked indicator uses the input (``Base``) background with a border
    in the theme's ``Text`` color, which is by definition readable against
    ``Base`` — so the empty box is clearly visible in both light and dark
    themes (the previous faint ``Mid`` border washed out on dark). The checked
    state fills with the accent color and shows an embedded white checkmark.

    Args:
        widget: Optional widget whose palette should be sampled.

    Returns:
        A Qt stylesheet string targeting the checkbox indicator states.
    """
    palette = widget.palette() if widget is not None else QApplication.palette()
    base = palette.color(QPalette.Base).name()
    # Text-on-Base contrast is guaranteed readable; soften it slightly so the
    # empty box reads as an outline rather than a hard black square.
    border = palette.color(QPalette.Text).name()
    return (
        "QCheckBox::indicator {\n"
        "    width: 16px;\n"
        "    height: 16px;\n"
        "    border-radius: 3px;\n"
        "}\n"
        "QCheckBox::indicator:unchecked {\n"
        f"    background-color: {base};\n"
        f"    border: 1px solid {border};\n"
        "}\n"
        "QCheckBox::indicator:unchecked:hover {\n"
        f"    border: 1px solid {ACCENT};\n"
        "}\n"
        "QCheckBox::indicator:checked {\n"
        f"    background-color: {ACCENT};\n"
        f"    border: 1px solid {ACCENT};\n"
        f"    image: {_CHECK_SVG};\n"
        "}\n"
        "QCheckBox::indicator:disabled {\n"
        "    opacity: 0.5;\n"
        "}\n"
    )


def style_checkboxes(
    checkboxes: Iterable[QCheckBox], widget: Optional[QWidget] = None
) -> None:
    """Apply the shared unchecked-gray stylesheet to each checkbox.

    Args:
        checkboxes: The checkboxes to style.
        widget: Optional widget whose palette should be sampled for colors.
    """
    sheet = checkbox_stylesheet(widget)
    for checkbox in checkboxes:
        checkbox.setStyleSheet(sheet)


# The green used for the filled portion of progress bars. A single source of
# truth so every progress bar in the GUI reads the same; the default (Fusion)
# progress chunk can render as a flat red/highlight color depending on the
# palette, which reads as an error rather than healthy progress.
PROGRESS_GREEN = "#4CAF50"


def progress_bar_stylesheet(color: str = PROGRESS_GREEN) -> str:
    """Build the shared stylesheet for a determinate/indeterminate progress bar.

    The filled chunk (and the indeterminate sweep) are painted green so progress
    reads as healthy rather than as the default highlight/red. A rounded track,
    centered text, and a thin chunk gap give a clearer "progress line" than the
    flat native bar.

    Args:
        color: The chunk fill color as a ``#rrggbb`` hex string.

    Returns:
        A Qt stylesheet string targeting ``QProgressBar`` and its chunk.
    """
    return (
        "QProgressBar {\n"
        "    border: 1px solid #cccccc;\n"
        "    border-radius: 4px;\n"
        "    text-align: center;\n"
        "    background-color: #f5f5f5;\n"
        "    height: 24px;\n"
        "}\n"
        "QProgressBar::chunk {\n"
        f"    background-color: {color};\n"
        "    border-radius: 2px;\n"
        "    width: 10px;\n"
        "    margin: 0.5px;\n"
        "}\n"
        "QProgressBar:indeterminate::chunk {\n"
        f"    background-color: {color};\n"
        "    border-radius: 2px;\n"
        "    width: 10px;\n"
        "    margin: 0.5px;\n"
        "}\n"
    )


def style_progress_bar(progress_bar, color: str = PROGRESS_GREEN) -> None:
    """Apply the shared green progress-bar stylesheet to ``progress_bar``.

    Args:
        progress_bar: The ``QProgressBar`` to style.
        color: The chunk fill color as a ``#rrggbb`` hex string.
    """
    progress_bar.setStyleSheet(progress_bar_stylesheet(color))


# ---------------------------------------------------------------------------
# Application-wide theme
# ---------------------------------------------------------------------------

#: Telegram-blue accent used across the app theme.
ACCENT = "#2AABEE"
ACCENT_DARK = "#229ED9"

_LIGHT = {
    "window": "#f5f6f7",
    "surface": "#ffffff",
    "border": "#d9dde1",
    "text": "#1c2733",
    "subtext": "#708499",
    "hover": "#eef3f7",
    "selection": "#d8ecfa",
    "accent": ACCENT,
    "accent_dark": ACCENT_DARK,
}

_DARK = {
    "window": "#17212b",
    "surface": "#1f2b38",
    "border": "#2b3a4a",
    "text": "#e9edf0",
    "subtext": "#7f91a4",
    "hover": "#24303d",
    "selection": "#2b5278",
    "accent": ACCENT,
    "accent_dark": ACCENT_DARK,
}

_THEME_TEMPLATE = """
QWidget {{
    background-color: {window};
    color: {text};
    font-size: 10pt;
}}
QLabel, QCheckBox, QRadioButton {{
    background: transparent;
}}

/* --- Tabs -------------------------------------------------------------- */
QTabWidget::pane {{
    border: 1px solid {border};
    border-radius: 6px;
    background-color: {surface};
    top: -1px;
}}
QTabBar::tab {{
    background: transparent;
    color: {subtext};
    padding: 8px 18px;
    margin-right: 2px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 600;
}}
QTabBar::tab:selected {{
    color: {accent};
    border-bottom: 2px solid {accent};
}}
QTabBar::tab:hover:!selected {{
    color: {text};
}}

/* --- Inputs ------------------------------------------------------------ */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateEdit,
QComboBox {{
    background-color: {surface};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: {selection};
    selection-color: {text};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QDateEdit:focus, QComboBox:focus {{
    border: 1px solid {accent};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox::down-arrow {{
    image: {down_arrow};
    width: 11px;
    height: 10px;
}}

/* --- Spin-box up/down buttons (QDateEdit is a spin box too) ------------- */
QSpinBox::up-button, QDoubleSpinBox::up-button, QDateEdit::up-button,
QTimeEdit::up-button, QDateTimeEdit::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
    border-left: 1px solid {border};
    border-bottom: 1px solid {border};
    border-top-right-radius: 6px;
    background: transparent;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button, QDateEdit::down-button,
QTimeEdit::down-button, QDateTimeEdit::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
    border-left: 1px solid {border};
    border-bottom-right-radius: 6px;
    background: transparent;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QDateEdit::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::down-button:hover, QDateEdit::down-button:hover {{
    background-color: {hover};
}}
/* High-contrast arrows: drawn in the theme's text color (embedded SVG), so
   they are always readable — the Fusion defaults faded into the surface. */
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QDateEdit::up-arrow,
QTimeEdit::up-arrow, QDateTimeEdit::up-arrow {{
    image: {up_arrow};
    width: 11px;
    height: 10px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QDateEdit::down-arrow,
QTimeEdit::down-arrow, QDateTimeEdit::down-arrow {{
    image: {down_arrow};
    width: 11px;
    height: 10px;
}}
QSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off,
QDoubleSpinBox::up-arrow:disabled, QDateEdit::up-arrow:disabled {{
    image: {up_arrow_dim};
}}
QSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off,
QDoubleSpinBox::down-arrow:disabled, QDateEdit::down-arrow:disabled {{
    image: {down_arrow_dim};
}}
QComboBox QAbstractItemView {{
    background-color: {surface};
    border: 1px solid {border};
    border-radius: 6px;
    selection-background-color: {selection};
    selection-color: {text};
    outline: none;
}}

/* --- Buttons (unstyled ones; accent buttons keep their inline styles) -- */
QPushButton {{
    background-color: {surface};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 6px 14px;
}}
QPushButton:hover {{
    background-color: {hover};
    border-color: {accent};
}}
QPushButton:pressed {{
    background-color: {selection};
}}
QPushButton:disabled {{
    color: {subtext};
}}
QToolButton {{
    background: transparent;
    border: none;
    color: {accent};
}}

/* --- Item views --------------------------------------------------------- */
QTreeWidget, QTreeView, QListWidget, QListView, QTableView {{
    background-color: {surface};
    alternate-background-color: {hover};
    border: 1px solid {border};
    border-radius: 6px;
    outline: none;
}}
QTreeWidget::item, QListWidget::item {{
    padding: 3px 2px;
}}
QTreeWidget::item:selected, QListWidget::item:selected,
QTreeView::item:selected {{
    background-color: {selection};
    color: {text};
}}
QHeaderView::section {{
    background-color: {window};
    color: {subtext};
    border: none;
    border-bottom: 1px solid {border};
    padding: 5px 8px;
    font-weight: 600;
}}

/* --- Group boxes -------------------------------------------------------- */
QGroupBox {{
    border: 1px solid {border};
    border-radius: 8px;
    margin-top: 12px;
    padding-top: 8px;
    background-color: {surface};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: {accent};
    font-weight: 700;
}}

/* --- Splitter / scrollbars / status bar --------------------------------- */
QSplitter::handle {{
    background-color: {border};
}}
QSplitter::handle:vertical {{
    height: 5px;
    border-radius: 2px;
    margin: 1px 40px;
}}
QSplitter::handle:hover {{
    background-color: {accent};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {border};
    border-radius: 4px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{
    background: {accent};
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {border};
    border-radius: 4px;
    min-width: 30px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {accent};
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    height: 0; width: 0;
}}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent;
}}
QStatusBar {{
    background-color: {window};
    color: {subtext};
    border-top: 1px solid {border};
}}

/* --- Menus / tooltips ---------------------------------------------------- */
QMenuBar {{
    background-color: {window};
    border-bottom: 1px solid {border};
}}
QMenuBar::item {{
    padding: 5px 10px;
    background: transparent;
}}
QMenuBar::item:selected {{
    background-color: {hover};
    border-radius: 4px;
}}
QMenu {{
    background-color: {surface};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 24px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {selection};
}}
QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {border};
    border-radius: 4px;
    padding: 4px 6px;
}}
"""


def _chevron_svg(direction: str, color: str) -> str:
    """An up/down chevron as an SVG data URI in the given color.

    Embedded like the checkbox checkmark so it needs no external asset and
    can be colored per theme (Qt stylesheets cannot recolor built-in arrows).
    """
    path = "M2 6.5L5.5 3L9 6.5" if direction == "up" else "M2 3.5L5.5 7L9 3.5"
    return (
        'url("data:image/svg+xml;utf8,'
        "%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20width='11'%20height='10'"
        "%20viewBox='0%200%2011%2010'%3E%3Cpath%20d='"
        + path.replace(" ", "%20")
        + "'%20fill='none'%20stroke='"
        + color.replace("#", "%23")
        + "'%20stroke-width='2'%20stroke-linecap='round'"
        "%20stroke-linejoin='round'/%3E%3C/svg%3E\")"
    )


def app_theme_stylesheet(dark: bool) -> str:
    """The application stylesheet for the dark or light variant."""
    theme = dict(_DARK if dark else _LIGHT)
    # Spin/combo arrows drawn in the text color (full contrast); disabled
    # arrows use the muted subtext color.
    theme["up_arrow"] = _chevron_svg("up", theme["text"])
    theme["down_arrow"] = _chevron_svg("down", theme["text"])
    theme["up_arrow_dim"] = _chevron_svg("up", theme["subtext"])
    theme["down_arrow_dim"] = _chevron_svg("down", theme["subtext"])
    return _THEME_TEMPLATE.format(**theme)


def apply_app_theme(app) -> None:
    """Apply the modern app-wide theme to ``app`` (QApplication).

    Uses the Fusion base style plus a Telegram-blue-accented stylesheet.
    The dark or light variant is picked from the current palette so the app
    follows the OS preference Qt detected at startup.
    """
    app.setStyle("Fusion")
    dark = app.palette().color(QPalette.Window).lightness() < 128
    # Append the high-contrast checkbox styling so every checkbox reads well
    # in both themes (not only the ones passed to style_checkboxes).
    app.setStyleSheet(app_theme_stylesheet(dark) + "\n" + checkbox_stylesheet())
