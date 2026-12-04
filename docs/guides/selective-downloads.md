# Guide: Selective downloads (Files tab)

Download exactly the files you want from a chat — instead of everything —
using the file manager on the **Files** tab.

## Workflow

1. **Configure the chat** on the Configuration tab (identifier, date window,
   media filters). The Files tab operates on the currently selected chat.
2. Click **Retrieve file list**. The app scans the chat's message metadata
   (nothing is downloaded) and lists every media file with:
   - **Status** — *Downloaded* (present on disk) or *Not downloaded*
   - **Size** — Telegram's declared file size
   - **Type** — images / videos / audio / documents / stickers / archives / other
   - **Date** — when the message was posted
   - **Author** — the sender's id
3. **Filter** the list with the bar above it:
   - *Status*: Not downloaded / Downloaded / Failed-or-unavailable
   - *Type*: one media category
   - *Size ≥ / ≤*: bounds in MB
   - *Name*: substring match on the file name
   - *Author*: substring match on the sender id
4. **Select** files with the checkboxes. Files not yet downloaded are
   checked by default. **Select all (filtered)** checks everything currently
   visible; **Select none** clears every checkbox.
5. Click **Download selected**. Only the checked files are queued: the CLI
   fetches just those messages by id (batched `get_messages` calls — the
   chat history is **not** re-downloaded), then downloads their media.
   Already-present files you re-selected are validated (size + recorded
   hash) and re-fetched only when invalid; delete a file first to force a
   clean re-download.

Progress appears in the status header and the file rows update live
(per-file percentage, bytes, and speed).

## Examples

- **Only large videos**: Type = `videos`, Size ≥ `10` → Select all
  (filtered) → Download selected.
- **Retry failures**: Status = `Failed/unavailable` → Select all (filtered)
  → Download selected.
- **One author's documents**: Type = `documents`, Author = `123456` →
  Download selected.

## From the command line

The same mechanics are scriptable:

```bash
# List a chat's media files as structured events (id, name, size, status…)
telegram-download-chat @chat --media --list-files

# Download specific message ids only
telegram-download-chat @chat --media --media-ids 5410,5404,5391   # by-id fetch, no history walk

# Thousands of ids: put one id per line in a file
telegram-download-chat @chat --media --media-ids @ids.txt
```

## Notes

- The scan respects the chat's configured date window (`--min-date` /
  `--max-date` / last-days).
- "Author" is the numeric sender id; map ids to names via the `users_map`
  section of your config.
- The default run (Start Download) still downloads everything the chat's
  filters allow; the Files tab is for surgical picks and retries.
