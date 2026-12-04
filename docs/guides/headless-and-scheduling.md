# Guide: Headless runs and scheduling

Configure once in the GUI, then run unattended — from a terminal, cron, or
Windows Task Scheduler.

## One-time setup (GUI)

1. On the **Configuration** tab, add your chats — each with its own settings
   (media filters, date window, download mode, folder). Everything saves
   automatically to the app config.
2. Log in once (Settings tab or first CLI run) so a Telegram session exists;
   headless runs cannot prompt for a login code.

## Headless batch runs (`--batch`)

```bash
# Download every enabled chat with its saved settings, sequentially
telegram-download-chat --batch

# Machine-readable summary
telegram-download-chat --batch --results-json

# Audit instead of download
telegram-download-chat --batch --verify
```

With no argument, `--batch` reads the chats the GUI saved. Alternatively
point it at a JSON file:

```bash
telegram-download-chat --batch chats.json
```

```json
{
  "chats": [
    {"chat": "@durov", "media": true, "media_max_size_mb": 50},
    {"chat": "@news", "comments": true, "output_dir": "D:/archives/news"},
    {"chat": "@paused", "enabled": false}
  ]
}
```

Accepted shapes: a bare list of chat configurations, an object with a
`"chats"` key, or a full config dump with `form_settings.chats`. Keys mirror
the GUI's per-chat settings; omitted keys use defaults; disabled chats are
skipped.

**Exit codes**: `0` only when every chat succeeded — schedulers can detect
failures (this works for both `telegram-download-chat` and
`python -m telegram_download_chat`).

## Scheduling

### Built-in scheduler (GUI running)

Configuration → Global settings → **Scheduled refresh**: re-runs all enabled
chats every 15 minutes to 24 hours. With the default *Only new messages* mode
this is an incremental check for new content. Runs are skipped while a
download is active. (The setting saves the moment you change it.)

### External scheduler (GUI not running)

Windows Task Scheduler action / cron line:

```text
telegram-download-chat --batch
```

A more defensive nightly job:

```bash
telegram-download-chat --batch && telegram-download-chat --batch --verify
```

## Notes

- The default download mode is resume, so repeated batch runs only fetch new
  messages and missing files.
- Global performance settings (`settings.media_concurrency`,
  `settings.media_speed_limit_mbps`, `settings.save_path`) apply to batch
  runs too.
- Combine with `--verify-hashes` in per-chat configs for integrity-checked
  unattended archiving.
