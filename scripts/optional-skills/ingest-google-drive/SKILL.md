---
name: ingest-google-drive
description: |
  Track Google Drive files (Docs, Sheets, Slides, PDFs, Office files) as live
  wiki sources without copying them into raw/. Trigger when the user types
  "/ingest-google-drive", asks to "track this Drive file", "add this Google
  Doc/Sheet to the wiki", "check my Drive files", "did the tracker change?",
  pastes a Drive, Docs, Sheets or Slides link and asks to follow it, asks to
  change a tracked file ("mark Acme as Contacted in the tracker"), or when
  ingest-sweep runs its drive channel. Reads each file through the agent's own
  Google Drive connector, costs one metadata call when nothing changed, diffs
  a changed file against its last read, and updates, supersedes or deprecates
  the file's summary page in wiki/sources/. Edits a file's content only when
  that file is configured read-write and the user approves the exact change.
  Never deletes, trashes, shares, moves, renames, copies or creates Drive
  files.
---

# /ingest-google-drive - Live Google Drive sources

## Purpose

Some sources live and change on Google Drive: a shared Doc, a tracker Sheet,
a deck several people edit. This skill keeps a per-wiki list of those files
and one summary page per file in `wiki/sources/`. The file stays on Drive;
nothing is copied into `raw/`. When the file changes, the summary is updated
in place, superseded by a new page, or deprecated when the file is gone.

The page format and change rules are defined in the wiki's agent
instructions (`CLAUDE.md` or `AGENT.md`), section **"Live Google Drive
sources"**. Follow that section; this skill adds the commands, the helper and
the safety rules. When they differ, the wiki's instructions win.

## Commands

```text
/ingest-google-drive                              check every tracked file
/ingest-google-drive <link>                       check one tracked file
/ingest-google-drive add <link> [read|read-write] track a file and write its first summary
/ingest-google-drive access <link> read|read-write change a file's permission (user request only)
/ingest-google-drive remove <link>                stop tracking a file
```

`<link>` is any Drive, Docs, Sheets or Slides link, or a bare file ID.

## Files

| Path (from the wiki root) | Holds | Git |
|---|---|---|
| `.llm-wiki/google-drive/config.toml` | Tracked files, one `[[files]]` block each (see `config.example.toml`) | committed |
| `.llm-wiki/google-drive/state.jsonl` | Append-only: file ID, `modifiedTime` summarized, page, action, time | committed |
| `.llm-wiki/google-drive/cache/` | Last read of each file, used only to diff | gitignored |
| `{skill_dir}/drive_track.py` | Helper: `list`, `seen`, `compare`, `record`, `access` | installed with the skill |

`{skill_dir}` is where this skill is installed (`.claude/skills/ingest-google-drive`
for Claude Code, `skills/ingest-google-drive` for Codex). Run the helper from
the wiki root; every command prints JSON and accepts a link or bare ID for
`--file-id`. Do not recreate its logic inline; if it is missing, ask the user
to reinstall the skill.

Never edit `state.jsonl` by hand or rewrite its lines. Never commit the cache:
it holds Drive content.

## Step 0 - Preflight: is Google Drive connected?

Run this before anything else, on every command.

The skill works only through the agent's own Google Drive connector. Check
that tools for these capabilities are available:

- **file metadata** (name, mimeType, `modifiedTime`, trashed, capabilities),
- **read file content** as text,
- **download / export file content** (to export a Google Sheet as `.xlsx`).

In Claude Code these are `mcp__claude_ai_Google_Drive__get_file_metadata`,
`mcp__claude_ai_Google_Drive__read_file_content` and
`mcp__claude_ai_Google_Drive__download_file_content`. Other agents name them
differently; match by capability.

If they are missing, stop before touching any file or page and tell the user
how to connect, for the agent in use:

- **Claude Code:** in claude.ai, open Settings → Connectors → Google Drive →
  Connect, and sign in with the Google account that can open the files. On
  Team or Enterprise plans an Owner must first add the Google Drive connector
  for the organization. Restart Claude Code and check with `/mcp` that Google
  Drive is listed.
- **Codex:** run `/plugins`, install the Google Drive plugin, authenticate
  when prompted and allow the Google Drive app. Start a new session and check
  with `/mcp`. Some plugins are unavailable when Codex is signed in with an
  API key, and subagents may not get Drive access, so run this skill in the
  main session. A third-party Drive MCP server added with `codex mcp add` also
  works if it offers the capabilities above.

If the tools exist but a call says the user is signed out or the token
expired, say so and point to the same steps (`/mcp` to re-authenticate in
Claude Code; `codex mcp login <server>` or the plugin settings in Codex).

Never fall back to a downloaded copy, a browser session, or the Drive API
with other credentials.

## Step 1 - Load the tracked files

```bash
python3 {skill_dir}/drive_track.py list
```

`configured: false` means no files are tracked yet: say so and offer
`/ingest-google-drive add <link>`. An `ok: false` result (a bad config, such
as an unknown `access` value) is reported to the user as is; do not guess a
fix to the config.

Skip files whose `last_action` is `deprecated` unless the user names one.

## Step 2 - Check each file

For each file (or the one named):

1. **Metadata.** Call file metadata with the file ID. Note `name`,
   `mimeType`, `modifiedTime`, `trashed` and, for writes, `canEdit`.
   - Connector missing or signed out: Step 0 message.
   - File refused (no access): report `unavailable: <name> (no access with
     the connected account)`; ask the user to request access in Drive or
     connect the right account. Leave the page as is.
   - Trashed, or not found (404) while other files still read fine: go to
     Step 5, **deprecate**.
2. **Changed?**

   ```bash
   python3 {skill_dir}/drive_track.py seen --file-id ID --modified-time T
   ```

   `changed: false` → nothing to do for this file. Report nothing for it
   unless the user asked about it.
3. **Read the content** into this session's scratch directory, never into
   `raw/` or `wiki/`:
   - Google Sheets and `.xlsx`: download/export as `.xlsx`
     (`exportMimeType`
     `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`
     for a Google Sheet). Connectors return the workbook in different
     forms; handle whichever comes back:
     - **Saved to disk** (Claude Code does this): the result names a file
       (for example `.../tool-results/...-blob-<n>.xlsx`) and its `content`
       says the file was sent separately. Copy that file into the scratch
       directory and pass the copy to `--xlsx`. Never pass the JSON reply
       itself.
     - **Inline base64**: save the base64 text to a file in the scratch
       directory and pass that file to `--xlsx` as is. Do not decode it by
       hand; `drive_track.py` accepts the workbook, base64 of it, or a JSON
       file whose `content` is base64.
     Either way `compare` checks that it really is a workbook and says so if
     it is not; do not fall back to `--text` for a spreadsheet, which loses
     the row and cell diff.
   - Docs, Slides, PDFs, Word and other files: read the content as text and
     save it to a `.md` or `.txt` file. A PDF read may stop at 80 pages; if
     it does, download the whole file before saying something is not in it.
4. **Compare** with the last read:

   ```bash
   python3 {skill_dir}/drive_track.py compare --file-id ID --modified-time T --text PATH
   python3 {skill_dir}/drive_track.py compare --file-id ID --modified-time T --xlsx PATH
   ```

   - Text: `changes` lists sections `added`, `removed` or `changed`
     (headings, then paragraphs; whitespace and re-wrapping ignored).
   - Sheets: rows `added` / `removed` and watched cells `changed`, matched by
     the key column (label column as fallback). `warnings` lists missing
     columns or duplicate keys; mention them to the user.
   - `"baseline": true` means there is no earlier read on this machine
     (first read, or the cache is on another machine). Compare the content
     with the existing summary page instead.
   - `--xlsx` needs `openpyxl`. If the helper says it is missing, tell the
     user (`python3 -m pip install openpyxl`) and fall back to reading the
     sheet as text with `--text`.
   - An empty diff with a new `modifiedTime` (formatting, comments, an
     unwatched column) still gets `record` with `--action updated` and a
     short `## Revisions` line ("no content change"), so it is not checked
     again.

## Step 3 - Decide: update, supersede or deprecate

Use the rules in "Live Google Drive sources":

- **Update in place** — the same document, refined: new rows, status
  changes, revised paragraphs. Rewrite the affected summary and
  `key_claims`, set `source_modified` to the new `modifiedTime`, and add a
  dated line under `## Revisions`, for example
  `- 2026-12-11 (modified 2026-12-11T17:30:00Z): Acme moved to Meeting; Delta added.`
- **Supersede** — a different document now: a rewrite, a new version or
  quarter, mostly replaced text. Create a new source page (same
  `drive_file_id`, `status: active`), and mark the old page
  `status: superseded` with `superseded_by` and the pointer line, as in
  "New versions of the same file". Only one page per `drive_file_id` may be
  `active`.
- **Deprecate** — only when the file is confirmed gone (trashed or not
  found). Set `status: deprecated` and open the body with the one-line
  reason. Lost access or a missing connector is not enough: report it and
  leave the page.

When unsure between update and supersede, show the diff summary and ask.

## Step 4 - Write the wiki

- The summary page in `wiki/sources/`, with the Drive fields
  (`source_url`, `drive_file_id`, `source_modified`; no `source_file`, no
  `renditions`). Sheets are usually `source_type: dataset`; Docs and decks
  use the type that fits the work (`report`, `presentation`, `note`, ...).
- A dated line on each entity or concept page a material change affects.
- `wiki/index.md` when a page is created or its status changes.
- `wiki/log.md`, one entry per file changed, stamped with `modifiedTime`:

  ```text
  ## [2026-12-11] ingest | Buyer tracker (Google Drive, modified 2026-12-11T17:30:00Z)
  Source: https://docs.google.com/spreadsheets/d/<id>/edit
  Action: updated
  Pages updated: wiki/sources/summary-buyer-tracker.md, wiki/entities/acme.md
  Changes: Acme Status Contacted -> Meeting; Delta added; Gamma removed
  ```

## Step 5 - Record

Only after the pages and log are written:

```bash
python3 {skill_dir}/drive_track.py record --file-id ID --modified-time T \
  --page wiki/sources/summary-x.md --action updated --xlsx PATH
```

`--action` is `summarized` (first summary), `updated`, `superseded` (with
`--page` the **new** page), `deprecated` (no content needed; `--modified-time`
optional) or `wrote` (after an approved edit). Pass the same `--text` or
`--xlsx` file you compared, so the cache matches the summary. `record` fails
if the page does not exist yet. If a pass fails before this step, nothing is
recorded and the next check reports the same change again.

## Step 6 - Commit

Commit per the wiki's Git procedure: the pages, `wiki/log.md`,
`wiki/index.md`, `.llm-wiki/google-drive/state.jsonl` and, after `add`,
`access` or `remove`, `config.toml`. Never the cache.

## Adding, changing and removing files

**`add <link> [read|read-write]`**

1. Preflight, then metadata for the link. Refuse folders (track files one by
   one) and files the account cannot open.
2. If `access` was not given, ask: "read (default) or read-write?" Explain
   that read-write lets you edit the file's content only when they ask and
   approve each change. Never choose read-write yourself.
3. Append a `[[files]]` block to `.llm-wiki/google-drive/config.toml`
   (create it from `{skill_dir}/config.example.toml` if missing) with `id`
   (the link or ID), `name` and `access`. For a spreadsheet, look at its
   sheets and header row and propose `sheets`, `header_row`, `key_columns`,
   `label_columns` and `watch_columns`; confirm with the user.
4. Run `list` to validate the config, then Step 2.3 onward with
   `--action summarized`. If a page for this `drive_file_id` already exists
   (a wiki that tracked it before), update that page instead of creating a
   second one.

**`access <link> read|read-write`** — only when the user asks. Edit that
file's `access` line, run `list` to validate, log it, commit.

**`remove <link>`** — delete the file's `[[files]]` block. Leave its page as
is unless the user asks to deprecate it (then Step 3 deprecate, `record
--action deprecated` before removing the block). The state history stays.

## Per-file permissions

Each tracked file has `access`:

| `access` | Allowed |
|---|---|
| `read` (default, also when missing) | metadata, read/export content, diff, summarize into the wiki |
| `read-write` | the above, plus editing the file's **content** when the user asks |

**Never allowed, whatever `access` says:** delete, trash, restore, share or
change permissions, move, rename, copy, change owner, create new Drive files,
or request access. Do not call those connector tools (in Claude Code:
`trash_file`, `share_file`, `copy_file`, `create_file`, `request_access`,
and `update_file` for metadata or moves) or their equivalents in other
agents. If the user asks for one of these, say the skill does not do it and
that they can do it in Drive.

### Writing to a file

A request such as "mark Acme as Contacted in the tracker" or "add a line to
the brief's next steps" follows these rules, every time:

1. Ask the helper, right before the write (never reuse an earlier answer):

   ```bash
   python3 {skill_dir}/drive_track.py access --file-id ID --action write
   ```

   Exit 3 / `allowed: false` → stop and tell the user the `reason` (for a
   `read` file: they can switch it with
   `/ingest-google-drive access <link> read-write`).
2. Check Drive allows it: `canEdit` from file metadata. If false, report it
   and stop; do not retry, copy the file or request access.
3. Show the exact change: file, sheet and range or paragraph, old → new.
   Get the user's approval for that change. A sweep or any unattended run
   never writes.
4. Edit only through content tools: Google Docs `update_doc`, Google Sheets
   `update_values` / `append_values`, or the agent's equivalent.
5. Afterwards re-read the file, update its summary as for any change
   (Steps 2.3–4), `record --action wrote`, and log it in `wiki/log.md`.

In Claude Code, setup can add project **deny** rules for the never-allowed
Drive tools as a hard guard (see README.md).

## Running inside ingest-sweep

ingest-sweep's `drive` channel delegates here: it runs Steps 0–6 for every
tracked file. In a sweep:

- A missing or signed-out connector is reported once per pass as
  `unavailable: drive (no Google Drive connector - see /ingest-google-drive)`;
  never skip it silently.
- Unchanged files produce no output.
- Never write to a Drive file; ask update-vs-supersede questions through the
  sweep's question queue instead of blocking.

## Failure modes

| Situation | Do |
|---|---|
| No Drive tools | Step 0 connect steps; touch nothing |
| Signed out / token expired | Say so; `/mcp` (Claude Code) or `codex mcp login` / plugin (Codex) |
| File refused | `unavailable` for that file; request access or connect the right account; page unchanged |
| File trashed or 404 | Deprecate the page, `record --action deprecated` |
| No tracked files | Say so; offer `add` |
| Config invalid (`ok: false`) | Show the error; let the user fix it |
| `openpyxl` missing | Tell the user; compare the sheet with `--text` instead |
| `baseline: true` | Compare with the existing summary page |
| Page write fails | Do not run `record`; the change is reported again next time |
| Write denied (exit 3) or `canEdit` false | Report the reason; no write |
| PDF read stops at 80 pages | Download the whole file before concluding |

## Safety rules

- Never copy Drive content into `raw/`, and never commit the cache.
- Never write to a file without `access = "read-write"`, a fresh `access`
  check, `canEdit`, and the user's approval of the exact change.
- Never delete, trash, share, move, rename, copy or create Drive files, or
  request access.
- Never raise a file to `read-write` unless the user asks.
- Record only after the wiki is written.
