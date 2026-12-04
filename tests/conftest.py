"""Shared test configuration.

Critically, this isolates the *application data directory* (where the GUI's
``config.yml`` lives) to a throwaway temp location for the whole test session.

Without this, any test that constructs a real ``MainWindow`` / ``DownloadTab``
/ ``ConfigManager`` reads — and on close/save *overwrites* — the developer's
real config at ``%APPDATA%/telegram-download-chat/config.yml``, silently
destroying their saved chats. ``get_app_dir()`` derives that path from the
``APPDATA`` (Windows) / ``HOME`` (macOS/Linux) environment variables at call
time, so redirecting them here reroutes every otherwise-unisolated test to the
temp dir.
"""

import os
import tempfile

import pytest


@pytest.fixture(scope="session", autouse=True)
def _isolate_app_data_dir():
    tmp = tempfile.mkdtemp(prefix="tdc-test-appdata-")
    keys = ("APPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE")
    saved = {k: os.environ.get(k) for k in keys}
    for k in keys:
        os.environ[k] = tmp
    # Portable mode must not leak into the suite either: a TDC_DATA_DIR in the
    # developer's environment (or a cached detection) would reroute every
    # config/session path away from the temp dir above.
    saved_portable = os.environ.pop("TDC_DATA_DIR", None)
    from telegram_download_chat.paths import get_portable_data_dir

    get_portable_data_dir.cache_clear()
    try:
        yield tmp
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if saved_portable is not None:
            os.environ["TDC_DATA_DIR"] = saved_portable
        get_portable_data_dir.cache_clear()
