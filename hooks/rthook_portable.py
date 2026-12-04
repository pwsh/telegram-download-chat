"""PyInstaller runtime hook: make a one-file build portable.

Baked into ``telegram-download-chat-portable-<version>.exe`` only (via
``--runtime-hook``), this points the application data directory at a ``data``
folder next to the executable, so the single .exe is fully self-contained:
copy it anywhere and its config, session, logs and downloads live beside it.

``sys.executable`` is the .exe itself in a one-file build (the unpacked code
lives in the temporary ``sys._MEIPASS``), so its directory is the stable,
user-visible location — the temp dir would vanish between runs.

``setdefault`` means an explicit ``TDC_DATA_DIR`` in the environment still
wins, and the regular (non-portable) one-file build is unaffected because the
hook is not compiled into it.
"""

import os
import sys

_exe_dir = os.path.dirname(os.path.abspath(sys.executable))
os.environ.setdefault("TDC_DATA_DIR", os.path.join(_exe_dir, "data"))
