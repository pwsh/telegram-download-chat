# Guide: Download performance tuning

What actually determines download speed, and which knobs to turn.

## The #1 factor: accelerated crypto (cryptg)

All Telegram traffic is encrypted. Without the `cryptg` module, every byte
is decrypted in pure Python, capping downloads around **100–300 KB/s** no
matter how fast your connection is; with it, decryption is hardware
accelerated (measured ~800× faster). `cryptg` is a standard dependency, but
if it's ever missing the GUI shows an orange warning banner and the log
prints a warning at the start of each media run:

```bash
pip install cryptg
```

## Concurrent downloads (live-adjustable)

Configuration tab → Global settings → **Concurrent downloads** (1–10,
default 5), stored as `settings.media_concurrency`.

- The setting is **live**: changing it during a run applies within a few
  seconds. Lowering it makes queued files wait for a free slot; raising it
  puts idle workers back to work.
- More is not always faster: each file also opens multiple MTProto
  connections (auto-tuned: 4 for Premium accounts, 2 otherwise), and the
  total fan-out is what Telegram rate-limits.

## Download speed limit

**Download speed limit** (MB/s, 0 = unlimited), stored as
`settings.media_speed_limit_mbps`, caps the *total* bandwidth across all
concurrent files with a shared token-bucket limiter — useful to keep bulk
downloads from saturating your connection.

## Understanding Telegram throttling

Telegram enforces a per-account bandwidth allowance (higher for Premium) and
does **not** expose it via the API — the only signals are FloodWait replies
and dropped/stalled sockets. When those appear:

1. The per-file connection count is halved (4 → 2 → 1).
2. If throttling persists at 1 connection, the number of simultaneous files
   is reduced next — ultimately down to one file at a time.
3. The run summary reports it: `Telegram throttled this run: parallelism
   reduced N× (finished at X connection(s) × Y file(s))`.

Messages like *"Rate limited by Telegram, retrying…"* and *"Telegram refused
an extra download connection"* are routine throttling signals, not errors —
the app retries and falls back automatically.

If throttling is persistent across runs, lower **Concurrent downloads**
(e.g. to 2–3) — counterintuitively this often raises total throughput,
because penalties stop compounding.

## Skipping work entirely

The cheapest bytes are the ones you don't download:

- **Media file size** min/max bounds skip files outside the range using
  Telegram's declared size — no bytes are transferred for skipped files.
- **Skip images** (or `--media-skip-types images,stickers,...`) excludes
  whole categories.
- The default resume mode never re-downloads files already on disk.
- **Skip duplicates** (`--dedup`, or the Configuration checkbox) recognizes
  the same file re-posted in other messages by its Telegram document id and
  reuses the already-downloaded copy instead of transferring it again —
  recorded in `attachments/.dedup.json`.

## Watching progress

`--progress-stats` appends downloaded/total size, current speed, and ETA to
the media progress log lines; the GUI shows the same in the window footer.

## Related config keys

```yaml
settings:
  media_concurrency: 5          # files at once (1-10, live)
  media_speed_limit_mbps: 0     # total cap in MB/s (0 = unlimited)
  media_max_size_mb: 0          # skip files larger than this
  media_min_size_mb: 0          # skip files smaller than this
  dedup_files: false            # skip duplicate content (same document id)
  media_parallel_connections: 4 # per-file connections override
  media_parallel_threshold_mb: 5 # min size for parallel chunking
  fast_download: true           # parallel chunked downloads on/off
```
