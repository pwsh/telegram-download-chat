#!/usr/bin/env python3
"""Main entry point for the telegram-download-chat package."""

import sys

from telegram_download_chat.cli import main

if __name__ == "__main__":
    # Propagate the exit code so headless callers (cron, Task Scheduler,
    # CI) can detect failed runs; the console-script entry point already
    # does this via setuptools.
    sys.exit(main())
