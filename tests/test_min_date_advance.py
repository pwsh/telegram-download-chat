"""The only-new-messages min-date advance must persist to disk.

Regression for the bug where advancing the *currently selected* chat was
logged but silently reverted: `_save_settings` syncs the form widgets back
over the selected chat's dict, and the form still showed the old min date —
so saving before refreshing the form clobbered the advance.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def tab(qapp, tmp_path, monkeypatch):
    from telegram_download_chat.gui.tabs.download_tab import DownloadTab
    from telegram_download_chat.gui.utils.config import ConfigManager

    cfg_path = tmp_path / "config.yml"
    orig = ConfigManager.__init__
    monkeypatch.setattr(
        ConfigManager, "__init__", lambda self, config_path=None: orig(self, cfg_path)
    )
    with patch.object(DownloadTab, "_load_settings", lambda self: None):
        t = DownloadTab()
    t._cfg_path = cfg_path
    return t


def _disk_until(chat):
    from telegram_download_chat.gui.utils.config import ConfigManager

    check = ConfigManager()
    check.load()
    for cfg in check.get("form_settings.chats") or []:
        if cfg.get("chat") == chat:
            return cfg.get("until")
    return None


def test_advance_persists_for_selected_chat(tab):
    """The exact failure mode: the advanced chat is the selected one, and the
    form still shows the old min date — the advance must still persist."""
    tab._set_chats(
        [
            {"chat": "@animal", "until": "2026-07-01"},
            {"chat": "@other", "until": ""},
        ],
        current=0,  # @animal is selected; its form shows until=2026-07-01
    )

    assert tab.advance_only_new_window("@animal", "2026-07-08") == (
        "advanced",
        "2026-07-07",
    )

    # In memory, on the form, and — critically — on disk.
    assert tab._chats[0]["until"] == "2026-07-07"
    assert tab.until_edit.date().toString("yyyy-MM-dd") == "2026-07-07"
    assert _disk_until("@animal") == "2026-07-07"

    # A subsequent ordinary save (the old clobber vector) must not revert it.
    tab._save_settings()
    assert _disk_until("@animal") == "2026-07-07"


def test_advance_persists_for_non_selected_chat(tab):
    tab._set_chats(
        [
            {"chat": "@animal", "until": "2026-07-01"},
            {"chat": "@dc", "until": ""},
        ],
        current=0,  # @dc is NOT selected
    )
    assert tab.advance_only_new_window("@dc", "2026-07-08")[0] == "advanced"
    assert _disk_until("@dc") == "2026-07-07"
    # The selected chat is untouched.
    assert _disk_until("@animal") == "2026-07-01"


def test_advance_skipped_for_repair_and_overwrite(tab):
    tab._set_chats(
        [
            {"chat": "@r", "repair": True, "until": ""},
            {"chat": "@o", "overwrite": True, "until": ""},
        ]
    )
    assert tab.advance_only_new_window("@r", "2026-07-08") == ("wrong_mode", None)
    assert tab.advance_only_new_window("@o", "2026-07-08") == ("wrong_mode", None)
    assert tab.advance_only_new_window("@missing", "2026-07-08") == ("no_chat", None)
    assert tab.chat_is_only_new("@r") is False
    assert tab.chat_is_only_new("@missing") is False


def test_advance_noop_and_bad_date(tab):
    tab._set_chats([{"chat": "@a", "until": "2026-07-07"}])
    assert tab.chat_is_only_new("@a") is True
    # Already at newest-1d -> noop carries the (unchanged) date.
    assert tab.advance_only_new_window("@a", "2026-07-08") == ("noop", "2026-07-07")
    assert tab.advance_only_new_window("@a", "garbage") == ("bad_date", None)


# ---------------------------------------------------------------------------
# Unavailable media must not block the end-of-run advance
# ---------------------------------------------------------------------------


def test_unavailable_files_do_not_mark_job_failed(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        w._job_failed = False
        # A summary with only permanently-unavailable files (no failures).
        w._track_media_failures(
            {"failed_files": 0, "hash_failures": 0, "unavailable_files": 12}
        )
        assert w._job_failed is False
        # Genuine failures still block the advance.
        w._track_media_failures({"failed_files": 1})
        assert w._job_failed is True
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_media_stats_unavailable_summary_lines():
    from telegram_download_chat.core.media import MediaStats

    s = MediaStats(downloaded_files=3, unavailable_files=2)
    assert s.to_event()["unavailable_files"] == 2
    assert "2 file(s) permanently unavailable" in s.summary_line()
    report = s.repair_summary()
    assert "permanently unavailable" in report
    assert "COMPLETE" in report  # unavailable does not make the audit fail


# ---------------------------------------------------------------------------
# Completeness flag: incomplete runs block the advance until a clean repair
# ---------------------------------------------------------------------------


def test_incomplete_flag_blocks_advance_until_cleared(tab):
    tab._set_chats([{"chat": "@dc", "until": "", "incomplete": True}])
    assert tab.advance_only_new_window("@dc", "2026-07-08") == (
        "blocked_incomplete",
        None,
    )
    assert _disk_until("@dc") in ("", None)  # nothing advanced

    # A clean run clears the flag; the next advance works again.
    assert tab.mark_chat_completeness("@dc", incomplete=False) is True
    assert tab.advance_only_new_window("@dc", "2026-07-08")[0] == "advanced"
    assert _disk_until("@dc") == "2026-07-07"


def test_incomplete_label_follows_selected_chat(tab):
    """The paused advance must be visible: the amber label shows for a
    flagged chat and hides when the flag clears."""
    # isHidden() reflects the label's own visibility flag, independent of the
    # collapsed settings panel it sits in.
    tab._set_chats([{"chat": "@dc", "until": "", "incomplete": True}], current=0)
    assert tab.incomplete_label.isHidden() is False
    tab.mark_chat_completeness("@dc", incomplete=False)
    assert tab.incomplete_label.isHidden() is True
    tab.mark_chat_completeness("@dc", incomplete=True)
    assert tab.incomplete_label.isHidden() is False


def test_mark_chat_completeness_persists(tab):
    from telegram_download_chat.gui.utils.config import ConfigManager

    tab._set_chats([{"chat": "@m", "until": ""}])
    assert tab.mark_chat_completeness("@m", incomplete=True) is True
    check = ConfigManager()
    check.load()
    chats = check.get("form_settings.chats") or []
    assert chats[0]["incomplete"] is True
    # No change -> no-op.
    assert tab.mark_chat_completeness("@m", incomplete=True) is False


def test_media_stats_run_complete_accounts_for_unprocessed():
    from telegram_download_chat.core.media import MediaStats

    assert MediaStats(downloaded_files=3).run_complete is True
    assert MediaStats(failed_files=1).run_complete is False
    assert MediaStats(hash_failures=1).run_complete is False
    # Files never attempted (graceful stop) must not report COMPLETE.
    s = MediaStats(downloaded_files=3, unprocessed_files=2)
    assert s.run_complete is False
    assert s.to_event()["run_complete"] is False
    assert s.to_event()["unprocessed_files"] == 2
    report = s.repair_summary()
    assert "never attempted" in report
    assert "INCOMPLETE" in report


def test_advance_reasons_surface_in_log_panel(qapp):
    """Every skipped or successful advance for an only-new chat must be
    visible in the Log tab — a non-moving min date was previously silent."""
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        w.download_tab._set_chats([{"chat": "@a", "until": "2026-07-01"}])
        w._current_job = {"chat": "@a", "args": ["@a", "--media"]}
        w._job_failed = False
        w._job_media_summary = None
        w._job_newest_date = "2026-07-08"

        w._maybe_advance_only_new_window(was_stopped=False)
        assert "advanced to 2026-07-07" in w.log_viewer.log_text.toPlainText()

        w._maybe_advance_only_new_window(was_stopped=True)
        assert "run was stopped" in w.log_viewer.log_text.toPlainText()

        w._job_failed = True
        w._job_media_summary = {"failed_files": 2, "hash_failures": 0}
        w._maybe_advance_only_new_window(was_stopped=False)
        assert "2 file(s) failed this run" in w.log_viewer.log_text.toPlainText()

        w._job_failed = False
        w.download_tab._set_chats([{"chat": "@b", "until": "", "incomplete": True}])
        w._current_job = {"chat": "@b", "args": ["@b", "--media"]}
        w._maybe_advance_only_new_window(was_stopped=False)
        assert "marked incomplete" in w.log_viewer.log_text.toPlainText() or (
            "NOT advanced for @b" in w.log_viewer.log_text.toPlainText()
        )

        # Repair/audit jobs skip quietly — no misleading note.
        before = w.log_viewer.log_text.toPlainText()
        w._current_job = {"chat": "@b", "args": ["@b", "--media", "--repair"]}
        w._maybe_advance_only_new_window(was_stopped=False)
        assert w.log_viewer.log_text.toPlainText() == before
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_job_outcomes_update_completeness(qapp):
    from telegram_download_chat.gui.windows.main_window import MainWindow

    w = MainWindow()
    try:
        calls = []
        w.download_tab.mark_chat_completeness = lambda chat, incomplete: calls.append(
            (chat, incomplete)
        )

        # Stopped resume run (media cut short) -> flagged incomplete.
        w._current_job = {"chat": "@a", "args": ["@a", "--media"]}
        w._job_failed = False
        w._job_media_summary = None
        w._update_chat_completeness(was_stopped=True)
        assert calls[-1] == ("@a", True)

        # Failed repair -> stays incomplete.
        w._current_job = {"chat": "@a", "args": ["@a", "--media", "--repair"]}
        w._job_failed = True
        w._update_chat_completeness(was_stopped=False)
        assert calls[-1] == ("@a", True)

        # Clean repair -> certified complete.
        w._job_failed = False
        w._update_chat_completeness(was_stopped=False)
        assert calls[-1] == ("@a", False)

        # Self-healing: a clean resume whose media phase attempted everything
        # (run_complete summary) also certifies the chat.
        w._current_job = {"chat": "@a", "args": ["@a", "--media"]}
        w._job_media_summary = {"run_complete": True, "failed_files": 0}
        w._update_chat_completeness(was_stopped=False)
        assert calls[-1] == ("@a", False)

        # A stop AFTER the media phase finished everything does not flag the
        # chat — this is the gracefully-stopped repair that printed COMPLETE.
        w._current_job = {"chat": "@a", "args": ["@a", "--media", "--repair"]}
        w._update_chat_completeness(was_stopped=True)
        assert calls[-1] == ("@a", False)

        # A stop with the media phase cut short (run_complete False) flags it.
        w._job_media_summary = {"run_complete": False, "unprocessed_files": 5}
        w._update_chat_completeness(was_stopped=True)
        assert calls[-1] == ("@a", True)

        # Media-less clean resume -> leaves the flag untouched (no call).
        n = len(calls)
        w._current_job = {"chat": "@a", "args": ["@a", "--media"]}
        w._job_media_summary = None
        w._update_chat_completeness(was_stopped=False)
        assert len(calls) == n

        # Audits never change completeness.
        w._current_job = {"chat": "@a", "args": ["@a", "--verify"]}
        w._update_chat_completeness(was_stopped=True)
        assert len(calls) == n
    finally:
        w.config = MagicMock()
        w.close()
        w.deleteLater()
        qapp.processEvents()
