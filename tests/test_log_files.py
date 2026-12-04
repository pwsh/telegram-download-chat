"""Logs stay small and do not contain the account's phone number."""

import logging
import re

from telegram_download_chat.core.log_files import CappedFileHandler, mask_phone


def _log(handler, text):
    handler.emit(logging.LogRecord("x", logging.INFO, "", 0, text, (), None))


def test_log_is_capped_and_keeps_recent_history(tmp_path):
    path = tmp_path / "app.log"
    h = CappedFileHandler(path, max_bytes=100, backups=2)
    for i in range(50):
        _log(h, f"line {i:03d}")
    h.close()
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["app.log", "app.log.1", "app.log.2"]
    assert all(p.stat().st_size < 150 for p in tmp_path.iterdir())
    assert "line 049" in path.read_text()
    joined = "".join((tmp_path / n).read_text() for n in reversed(files))
    kept = [int(n) for n in re.findall(r"line (\d+)", joined)]
    assert kept == list(range(kept[0], 50))  # no gaps


def test_log_in_use_elsewhere_keeps_logging(tmp_path, monkeypatch):
    """Windows cannot rename a file another process has open."""
    path = tmp_path / "app.log"
    (tmp_path / "app.log.1").write_text("older")

    def refuse(*a):
        raise PermissionError

    monkeypatch.setattr("telegram_download_chat.core.log_files.os.replace", refuse)
    h = CappedFileHandler(path, max_bytes=20, backups=2)
    for i in range(10):
        _log(h, f"line {i}")
    h.close()
    assert len(path.read_text().splitlines()) == 10
    assert (tmp_path / "app.log.1").read_text() == "older"


def test_mask_phone():
    assert mask_phone("+15551234567") == "***67"
    assert mask_phone("") == "***"
    assert mask_phone(None) == "***"
