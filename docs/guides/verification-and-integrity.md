# Guide: Verifying downloads and file integrity

Three layers confirm an archive is complete and uncorrupted, from cheapest
to strongest. All are available in the GUI (the **Verify** button and the
per-chat **Verify hashes** checkbox) and the CLI.

## Layer 1 — Completeness audit (`--verify`)

Re-walks the chat's message *metadata* on the server (no media bytes) for
the configured date window and compares it with the local export:

```bash
telegram-download-chat @chat --verify --min-date 2026-01-01 --max-date 2026-01-31
telegram-download-chat @chat --verify --media          # also check attachments
telegram-download-chat --batch --verify --results-json # audit every enabled chat
```

Reported:

- server vs local **message counts** and the missing message ids;
- messages **deleted on the server** since your download (informational);
- expected **attachments** (respecting your size/type filters), those
  missing from disk, and zero-byte/size-mismatched files;
- files recorded as **permanently unavailable** (see below) — listed
  separately, not counted as missing.

Exit code is `0` only when everything is present, so scheduled jobs can gate
on it. In the GUI, click **Verify** next to Start Download; results appear
in the Log tab.

## Layer 2 — Cryptographic integrity (`--verify-hashes`)

Telegram serves SHA-256 hashes of every file in 128 KiB chunks. With the
**Verify hashes** checkbox (or `--verify-hashes`):

- **During downloads** each file is checked against those hashes right after
  transfer; a corrupt file is deleted on the spot and re-fetched next run.
- Each verified file's **full-file SHA-256** is recorded in
  `<chat>/attachments/.hashes.json`, so later checks run **offline** — no
  API needed, just re-hashing local files.
- **With `--verify`**, existing files are deep-checked against that
  manifest (files not yet recorded are checked against Telegram once, then
  recorded). Any content mismatch marks the verification incomplete.

```bash
telegram-download-chat @chat --media --verify-hashes            # while downloading
telegram-download-chat @chat --verify --media --verify-hashes   # deep audit later
```

Chunk hashes are not served for every media type (some photos); such files
are still recorded with their local SHA-256 so later corruption is caught.

## Layer 3 — Check-and-repair (`--repair`)

The *Retrieve missing / fix corrupt files (repair)* download mode (GUI) or
`--repair` (CLI) combines resume with re-validation:

- missing messages are fetched (normal resume);
- every already-downloaded file is re-validated — on-disk size against
  Telegram's declared size, and SHA-256 against the hash manifest when an
  entry exists;
- invalid files are deleted and re-downloaded in the same run.

```bash
telegram-download-chat @chat --media --repair
```

## Deduplicating repeated content

`--dedup` (Configuration → Download media → **Skip duplicates**) skips
downloading a file whose content was already fetched from another message.
Telegram gives the same underlying **document id** to the same file wherever
it is posted, so a duplicate is recognized *before* any bytes transfer; the
duplicate message's `attachment_path` points at the existing file and it is
counted as successful. The id→file map lives in `attachments/.dedup.json`.

## Files Telegram will not serve

Some media can never be downloaded — deleted or self-destructing content,
signaled by a file reference that expires and cannot be refreshed. Terminal
failures are recorded in `<chat>/attachments/.unavailable.json` with the
message id, reason, attempt count, and whether the failure is permanent.
`--verify` reports these separately so an archive with unfetchable files can
still verify as COMPLETE; a later successful download removes the entry
automatically.

## Recommended routine

```bash
telegram-download-chat --batch                    # incremental download
telegram-download-chat --batch --verify           # audit; alert on exit != 0
# monthly, or after disk trouble:
telegram-download-chat --batch --verify --verify-hashes
```
