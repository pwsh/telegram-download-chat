"""Handle OS-specific paths for the application.

Portable mode: when a ``portable.txt`` marker file sits next to the
application (the folder holding the launchers of the embeddable build, the
executable, or a source checkout root), all application data — ``config.yml``,
``session.session``, logs, and the default downloads folder — lives in a
``data`` folder beside that marker instead of the per-user OS location, so the
whole installation is self-contained in one folder. The marker may name a
different data folder on its first non-comment line (relative to the marker or
absolute). The ``TDC_DATA_DIR`` environment variable overrides everything.
"""

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

#: Marker file that switches the app into portable mode.
PORTABLE_MARKER = "portable.txt"

#: Environment variable naming the data directory directly (highest priority).
DATA_DIR_ENV_VAR = "TDC_DATA_DIR"


def _candidate_roots() -> List[Path]:
    """Directories searched (in order) for the portable marker.

    Walks a few levels up from both the running interpreter and this package,
    which covers the two-part embeddable layout
    (``<root>\\runtime\\python\\python.exe`` / ``<root>\\app\\...`` → marker at
    ``<root>``), a frozen executable, and a source checkout.
    """
    roots: List[Path] = []
    seen = set()
    for anchor in (Path(sys.executable), Path(__file__)):
        try:
            current = anchor.resolve().parent
        except OSError:
            continue
        for _ in range(4):
            if current not in seen:
                seen.add(current)
                roots.append(current)
            if current.parent == current:
                break
            current = current.parent
    return roots


@lru_cache(maxsize=1)
def get_portable_data_dir() -> Optional[Path]:
    """The portable-mode data directory, or ``None`` when not portable.

    Cached for the process lifetime (the marker cannot appear mid-run);
    tests reset via ``get_portable_data_dir.cache_clear()``.
    """
    env = os.environ.get(DATA_DIR_ENV_VAR)
    if env:
        return Path(env).expanduser()
    for root in _candidate_roots():
        marker = root / PORTABLE_MARKER
        try:
            if not marker.is_file():
                continue
            # First non-comment, non-empty line optionally names the data
            # folder; otherwise "data" next to the marker.
            custom = ""
            for line in marker.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    custom = line
                    break
        except OSError:
            continue
        if custom:
            path = Path(custom).expanduser()
            return path if path.is_absolute() else root / path
        return root / "data"
    return None


def get_app_dir() -> Path:
    """
    Get the application directory based on the OS.

    Returns:
        Path: Path to the application directory
    """
    portable = get_portable_data_dir()
    if portable is not None:
        return portable

    if sys.platform == "win32":
        base_dir = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base_dir = Path.home() / "Library" / "Application Support"
    else:  # Linux and other UNIX-like
        base_dir = Path.home() / ".local" / "share"

    return base_dir / "telegram-download-chat"


def get_downloads_dir() -> Path:
    return get_app_dir() / "downloads"


def get_relative_to_downloads_dir(path: Path) -> Path:
    try:
        return path.relative_to(get_downloads_dir())
    except ValueError:
        return path


def get_default_config() -> Dict[str, Any]:
    """
    Get the default configuration.

    Returns:
        dict: Default configuration
    """
    return {
        "settings": {
            "api_id": "YOUR_API_ID",
            "api_hash": "YOUR_API_HASH",
            "proxy_url": "",
        },
        "presets": [],
    }


def ensure_app_dirs() -> None:
    """Ensure all required application directories exist."""
    app_dir = get_app_dir()
    dirs = [
        app_dir,
        app_dir / "downloads",
    ]

    for directory in dirs:
        directory.mkdir(parents=True, exist_ok=True)


def get_default_config_path() -> Path:
    """
    Get the path to the default config file.

    Returns:
        Path: Path to the default config file
    """
    return get_app_dir() / "config.yml"


def resolve_session_path(configured: Any = None) -> Path:
    """The Telegram session file to use, given the config's ``session_path``.

    A stored default-named path (``session.session``) that points into a
    *different* data directory is stale and gets re-derived from the current
    app dir: a ``config.yml`` copied into (or out of) a portable install
    carries the previous location's absolute path, which would silently make
    a portable install authenticate against the ``%APPDATA%`` session — and
    display that path — instead of its own ``data\\session.session``. A path
    with a custom file name is preserved as-is.
    """
    default = get_app_dir() / "session.session"
    raw = str(configured or "").strip()
    if not raw:
        return default
    path = Path(raw).expanduser()
    if path.name == default.name and path.parent != default.parent:
        return default
    return path
