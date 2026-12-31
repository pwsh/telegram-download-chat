"""Worker thread for handling background tasks."""

import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import List

from PySide6.QtCore import QThread, Signal

from telegram_download_chat.core.progress import PROGRESS_ENV_VAR, parse_progress_line
from telegram_download_chat.paths import get_downloads_dir

#: A download process that prints nothing for this long is considered hung.
#: Longer than the longest wait the downloader honors (a 1 h rate limit).
SILENCE_LIMIT_SECONDS = 2 * 3600
SILENCE_CHECK_SECONDS = 30
#: The same after the user pressed stop. Long enough to save a big chat.
STOP_SILENCE_SECONDS = 120
#: How long a closing window waits for the download process to stop by itself.
CLOSE_WAIT_MS = 10_000


def kill_process_tree(process) -> None:
    """End a process and its children.

    The one-file executable runs the program in a child process; ending only
    the parent would leave that child running and holding the output pipe.
    """
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        process.kill()


class WorkerThread(QThread):
    """Worker thread for running command line tasks in the background."""

    log = Signal(str)
    progress = Signal(int, int)  # current, maximum
    status_update = Signal(str)  # parsed status for status bar
    media_progress = Signal(int, int, str)  # current, total, file (relative path)
    media_event = Signal(dict)  # full structured media event (status, bytes, …)
    media_file_progress = Signal(dict)  # in-flight per-file event (received/total)
    media_plan = Signal(dict)  # planned media totals (files, bytes)
    file_entry = Signal(dict)  # one scanned media file (selective manager)
    file_list_done = Signal(int)  # file scan finished (total count)
    message_progress = Signal(int, str)  # fetched count, last message date (ISO)
    media_summary = Signal(dict)  # post-media-download summary counters
    chat_info = Signal(dict)  # resolved chat identity {chat, name}
    date_range = Signal(dict)  # message date span {chat, newest, oldest}
    watermark = Signal(str)  # incremental completeness date (YYYY-MM-DD)
    connections_event = Signal(dict)  # live connection limits/usage telemetry
    verify_progress = Signal(dict)  # verify audit progress (scan / files stage)
    comments_progress = Signal(int, int, int)  # posts_done, posts_total, comments
    finished = Signal(list, bool)  # files, was_stopped_by_user

    def __init__(self, cmd_args, output_dir):
        """Initialize the worker thread.

        Args:
            cmd_args: List of command line arguments
            output_dir: Directory where output files will be saved
        """
        super().__init__()
        self.cmd = cmd_args
        self.output_dir = output_dir
        self.current_max = 1000  # Initial maximum value
        self._is_running = True
        self._stopped_by_user = False
        self.timed_out = False  # ended by the silence watchdog
        self._closing = False
        self._saw_output = False
        self.process = None
        self._stop_file = None  # Path to stop file for inter-process communication

    def stop(self, graceful: bool = False):
        """Stop the worker's CLI subprocess via the stop file.

        Args:
            graceful: True = stop new activity but let files that are already
                transferring finish ("finish" mode); False = cancel in-flight
                transfers too (their partial files are deleted by the core).
        """
        self._stopped_by_user = True
        if not graceful:
            self._is_running = False
        if self.process:
            # The stop file's content selects the mode in the CLI subprocess.
            if not self._stop_file:
                import tempfile

                self._stop_file = (
                    Path(tempfile.gettempdir()) / "telegram_download_stop.tmp"
                )
            try:
                self._stop_file.write_text("finish" if graceful else "now")
                self.log.emit(
                    "\nFinishing files in progress, then stopping..."
                    if graceful
                    else "\nSending stop signal..."
                )
            except Exception:
                # Fallback to terminate if stop file creation fails
                self.process.terminate()

    def shut_down(self) -> None:
        """Stop for good because the window is closing.

        Returns only once the thread has ended: Qt aborts the whole app when a
        running thread is destroyed, which also left the process behind.
        """
        self._closing = True
        self.stop()
        if self.wait(CLOSE_WAIT_MS):
            return
        logging.warning("The download process did not stop in time; ending it")
        if self.process:
            kill_process_tree(self.process)
        self.wait()

    def _parse_status(self, line):
        """Parse log line and emit status update for the status bar.

        Args:
            line: Output line from the command
        """
        lower = line.lower()
        if "fetched:" in lower:
            # Extract count from "Fetched: N"
            try:
                count = line.split("Fetched:")[1].strip().split()[0]
                self.status_update.emit(f"Fetched {count} messages")
            except (IndexError, ValueError):
                pass
        elif "saved" in lower and "messages to" in lower:
            try:
                # "Saved N messages to ..."
                parts = line.split("Saved")[1].strip().split()
                count = parts[0]
                self.status_update.emit(f"Saved {count} messages")
            except (IndexError, ValueError):
                pass
        elif "resuming download from" in lower:
            self.status_update.emit("Resuming download...")
        elif "flood" in lower and "wait" in lower:
            self.status_update.emit("Rate limited, waiting...")
        elif "downloading media" in lower:
            self.status_update.emit("Downloading media...")

    def _handle_progress_event(self, event):
        """Turn a structured progress event into Qt signals.

        This replaces fragile log-text scraping for the events the core emits
        explicitly (media download progress and message-fetch progress). Plain
        log lines still flow through ``_parse_status``/``_extract_progress`` as a
        fallback.

        Args:
            event: Parsed progress event dict (see ``core/progress.py``).
        """
        etype = event.get("type")
        if etype == "media":
            try:
                current = int(event.get("current") or 0)
                total = int(event.get("total") or 0)
            except (TypeError, ValueError):
                return
            file = str(event.get("file") or "")
            self.media_progress.emit(current, total, file)
            self.media_event.emit(event)
            if total > 0:
                self.progress.emit(current, total)
                self.status_update.emit(f"Downloading media {current}/{total}")
        elif etype == "messages":
            try:
                fetched = int(event.get("fetched") or 0)
            except (TypeError, ValueError):
                return
            last_date = str(event.get("last_date") or "")
            self.message_progress.emit(fetched, last_date)
            self._update_progress(fetched)
            if last_date:
                self.status_update.emit(
                    f"Fetched {fetched} messages (up to {last_date})"
                )
            else:
                self.status_update.emit(f"Fetched {fetched} messages")
        elif etype == "media_plan":
            self.media_plan.emit(event)
        elif etype == "media_file":
            self.media_file_progress.emit(event)
        elif etype == "file_entry":
            self.file_entry.emit(event)
        elif etype == "file_list_done":
            try:
                self.file_list_done.emit(int(event.get("total") or 0))
            except (TypeError, ValueError):
                self.file_list_done.emit(0)
        elif etype == "chat_info":
            self.chat_info.emit(event)
        elif etype == "date_range":
            self.date_range.emit(event)
        elif etype == "watermark":
            date_str = str(event.get("date") or "")
            if date_str:
                self.watermark.emit(date_str)
        elif etype == "connections":
            self.connections_event.emit(event)
        elif etype == "verify":
            self.verify_progress.emit(event)
            try:
                if event.get("stage") == "scan":
                    scanned = int(event.get("scanned") or 0)
                    total = int(event.get("total") or 0)
                    if total:
                        self.status_update.emit(
                            f"Verifying: scanned {scanned:,}/{total:,} messages"
                        )
                    else:
                        self.status_update.emit(
                            f"Verifying: scanned {scanned:,} messages"
                        )
                elif event.get("stage") == "files":
                    checked = int(event.get("checked") or 0)
                    total = int(event.get("total") or 0)
                    self.status_update.emit(f"Verifying files {checked:,}/{total:,}")
            except (TypeError, ValueError):
                pass
        elif etype == "media_summary":
            self.media_summary.emit(event)
            self.status_update.emit(self._format_media_summary(event))
        elif etype == "comments":
            try:
                posts_done = int(event.get("posts_done") or 0)
                posts_total = int(event.get("posts_total") or 0)
                comments = int(event.get("comments") or 0)
            except (TypeError, ValueError):
                return
            self.comments_progress.emit(posts_done, posts_total, comments)
            if posts_total > 0:
                self.progress.emit(posts_done, posts_total)
                self.status_update.emit(
                    f"Fetching comments {posts_done}/{posts_total} "
                    f"({comments} comments)"
                )

    @staticmethod
    def _format_media_summary(event):
        """Build a concise status-bar string from a media_summary event."""
        try:
            total = int(event.get("total_files") or 0)
            downloaded = int(event.get("downloaded_files") or 0)
            cached = int(event.get("cached_files") or 0)
            total_mb = float(event.get("total_bytes") or 0) / (1024 * 1024)
            speed = float(event.get("speed_mbps") or 0)
        except (TypeError, ValueError):
            return "Media download complete"
        text = (
            f"Media: {total} files, {total_mb:.1f} MB "
            f"({downloaded} downloaded, {cached} cached)"
        )
        if speed > 0:
            text += f", {speed:.2f} MB/s"
        return text

    def _extract_progress(self, line):
        """Extract progress information from command output.

        Args:
            line: Output line from the command
        """
        try:
            # Look for progress information in the format: [current/max]
            if "[" in line and "]" in line and "/" in line:
                progress_part = line[line.find("[") + 1 : line.find("]")]
                if "/" in progress_part:
                    current, max_progress = progress_part.split("/")
                    try:
                        current = int(current.strip())
                        self._update_progress(current)
                    except (ValueError, TypeError):
                        pass
        except Exception as e:
            logging.debug(f"Error extracting progress: {e}")

    def _update_progress(self, current):
        """Update the progress bar with current progress.

        Args:
            current: Current progress value
        """
        new_max = self.current_max
        if current > self.current_max:
            if current <= 10000:
                new_max = 10000
            elif current <= 50000:
                new_max = 50000
            elif current <= 100000:
                new_max = 100000
            else:
                new_max = (current // 100000 + 1) * 100000

            if new_max != self.current_max:
                self.current_max = new_max

        self.progress.emit(current, self.current_max)

    def _watch_silence(self, finished: threading.Event) -> None:
        """End the process when it hangs, so queued chats still get their turn.

        Counts checks rather than clock time: sleep must not look like a hang.
        """
        silent = 0.0
        while not finished.wait(SILENCE_CHECK_SECONDS):
            if self._saw_output:
                self._saw_output = False
                silent = 0.0
                continue
            silent += SILENCE_CHECK_SECONDS
            if not self._is_running and silent >= STOP_SILENCE_SECONDS:
                message = "The download did not react to the stop; ending it."
                self.log.emit(message)
                logging.warning(message)
                kill_process_tree(self.process)
                return
            if silent >= SILENCE_LIMIT_SECONDS:
                self.timed_out = True
                message = (
                    f"No activity for {silent / 60:.0f} minutes: ending this "
                    "download. Unfinished files are retried on the next run."
                )
                self.log.emit(message)
                logging.warning(message)
                kill_process_tree(self.process)
                return

    def run(self):
        """Run the worker thread."""
        files = []
        finished = threading.Event()

        try:
            # Build the command using the module path directly
            cmd = [sys.executable, "-m", "telegram_download_chat"] + self.cmd

            self.log.emit(f"Executing: {' '.join(cmd)}")

            # Start the process
            env = os.environ.copy()
            # Force UTF-8 child stdio so Cyrillic (and other non-ASCII) chat
            # names in log lines/paths survive the pipe. setdefault would leave a
            # locale codepage in place if the parent env already set this.
            env["PYTHONIOENCODING"] = "utf-8"
            # Ask the CLI to emit structured progress events on stdout so we can
            # consume them instead of scraping human-readable log text.
            env[PROGRESS_ENV_VAR] = "1"

            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                bufsize=1,  # Line buffered
                universal_newlines=True,
                env=env,
            )

            threading.Thread(
                target=self._watch_silence, args=(finished,), daemon=True
            ).start()

            # Read output in real-time
            while self._is_running and self.process.poll() is None:
                line = self.process.stdout.readline()
                if not line:
                    break
                self._saw_output = True

                line = line.rstrip()

                # Prefer structured progress events; fall back to text scraping.
                event = parse_progress_line(line)
                if event is not None:
                    self._handle_progress_event(event)
                    continue

                self.log.emit(line)

                # Try to extract progress information from the output
                self._extract_progress(line)
                self._parse_status(line)

            # Read any remaining output
            if self.process.poll() is not None:
                for line in self.process.stdout:
                    line = line.rstrip()
                    if line:
                        event = parse_progress_line(line)
                        if event is not None:
                            self._handle_progress_event(event)
                            continue
                        self.log.emit(line)
                        self._extract_progress(line)
                        self._parse_status(line)

        except Exception as e:
            self.log.emit(f"Error in worker thread: {str(e)}")
            logging.error("Worker thread error", exc_info=True)
        finally:
            finished.set()
            # Ensure process is terminated
            if (
                hasattr(self, "process")
                and self.process
                and self.process.poll() is None
            ):
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()

            # If we broke out of the loop because stop was requested
            if (
                hasattr(self, "process")
                and self.process
                and self.process.poll() is None
            ):
                # Wait for the process to stop
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()

            # After completion, collect files in output_dir
            if not self.output_dir:
                self.output_dir = get_downloads_dir()
            p = Path(self.output_dir)
            # Slow for big folders on a network share, and nobody is left to see it.
            if not self._closing and p.exists():
                # Get list of files with full paths and sort by modification time, newest first
                all_files = []
                for ext in ("*.json", "*.txt"):
                    all_files.extend(f for f in p.rglob(ext) if f.is_file())
                files.extend(
                    str(f.absolute())
                    for f in sorted(
                        all_files, key=lambda x: x.stat().st_mtime, reverse=True
                    )
                )

            # Clean up stop file if it exists
            if self._stop_file and self._stop_file.exists():
                try:
                    self._stop_file.unlink()
                except Exception:
                    pass

            # Emit finished signal with collected files
            self.finished.emit(files, self._stopped_by_user)
