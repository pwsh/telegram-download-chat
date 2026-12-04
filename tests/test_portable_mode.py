"""Portable mode: a ``portable.txt`` marker next to the application (or the
``TDC_DATA_DIR`` environment variable) reroutes all application data —
config.yml, session, logs, downloads — into a folder beside the executable,
so an install is self-contained in one directory."""

import os

import pytest

from telegram_download_chat import paths
from telegram_download_chat.paths import (
    get_app_dir,
    get_default_config_path,
    get_downloads_dir,
    get_portable_data_dir,
)


@pytest.fixture(autouse=True)
def _reset_portable_cache(monkeypatch):
    """Each test starts and ends with a clean detection cache and env."""
    monkeypatch.delenv("TDC_DATA_DIR", raising=False)
    get_portable_data_dir.cache_clear()
    yield
    get_portable_data_dir.cache_clear()


def test_default_is_not_portable():
    assert get_portable_data_dir() is None
    # The regular per-user location still applies (isolated by conftest).
    assert get_app_dir().name == "telegram-download-chat"


def test_env_var_overrides_everything(monkeypatch, tmp_path):
    monkeypatch.setenv("TDC_DATA_DIR", str(tmp_path / "my-data"))
    get_portable_data_dir.cache_clear()
    assert get_app_dir() == tmp_path / "my-data"
    assert get_default_config_path() == tmp_path / "my-data" / "config.yml"
    assert get_downloads_dir() == tmp_path / "my-data" / "downloads"


def test_marker_file_enables_portable_data_dir(monkeypatch, tmp_path):
    (tmp_path / "portable.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(paths, "_candidate_roots", lambda: [tmp_path])
    assert get_app_dir() == tmp_path / "data"
    assert get_default_config_path() == tmp_path / "data" / "config.yml"
    assert get_downloads_dir() == tmp_path / "data" / "downloads"


def test_marker_comments_are_ignored(monkeypatch, tmp_path):
    (tmp_path / "portable.txt").write_text(
        "# data lives in the data folder next to this file\n\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "_candidate_roots", lambda: [tmp_path])
    assert get_app_dir() == tmp_path / "data"


def test_marker_can_name_a_relative_data_dir(monkeypatch, tmp_path):
    (tmp_path / "portable.txt").write_text(
        "# custom location\nmy-settings\n", encoding="utf-8"
    )
    monkeypatch.setattr(paths, "_candidate_roots", lambda: [tmp_path])
    assert get_app_dir() == tmp_path / "my-settings"


def test_marker_can_name_an_absolute_data_dir(monkeypatch, tmp_path):
    target = tmp_path / "elsewhere"
    (tmp_path / "portable.txt").write_text(f"{target}\n", encoding="utf-8")
    monkeypatch.setattr(paths, "_candidate_roots", lambda: [tmp_path])
    assert get_app_dir() == target


def test_candidate_roots_cover_embed_layout(monkeypatch, tmp_path):
    """The two-part build's marker (next to the launchers) must be found from
    <root>\\runtime\\python\\python.exe walking up."""
    root = tmp_path / "install"
    pydir = root / "runtime" / "python"
    pydir.mkdir(parents=True)
    exe = pydir / "python.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(paths.sys, "executable", str(exe))
    roots = paths._candidate_roots()
    assert root in roots


def test_ensure_app_dirs_creates_portable_tree(monkeypatch, tmp_path):
    (tmp_path / "portable.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(paths, "_candidate_roots", lambda: [tmp_path])
    paths.ensure_app_dirs()
    assert (tmp_path / "data").is_dir()
    assert (tmp_path / "data" / "downloads").is_dir()


def test_resolve_session_path_heals_stale_default(monkeypatch, tmp_path):
    """A config.yml copied into a portable install carries the old machine's
    absolute session path — the default-named session must be re-derived from
    the current data dir, while custom session files are preserved."""
    from telegram_download_chat.paths import resolve_session_path

    monkeypatch.setenv("TDC_DATA_DIR", str(tmp_path / "pdata"))
    get_portable_data_dir.cache_clear()
    default = tmp_path / "pdata" / "session.session"

    stale = r"C:\Users\old\AppData\Roaming\telegram-download-chat\session.session"
    assert resolve_session_path(stale) == default
    assert resolve_session_path("") == default
    assert resolve_session_path(None) == default
    # A default-named path already in the current data dir is kept.
    assert resolve_session_path(str(default)) == default
    # A custom-named session file is respected wherever it points.
    custom = tmp_path / "elsewhere" / "work.session"
    assert resolve_session_path(str(custom)) == custom


def test_gui_config_manager_follows_portable_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("TDC_DATA_DIR", str(tmp_path / "pdata"))
    get_portable_data_dir.cache_clear()
    from telegram_download_chat.gui.utils.config import ConfigManager

    mgr = ConfigManager()
    assert mgr.config_path == tmp_path / "pdata" / "config.yml"
