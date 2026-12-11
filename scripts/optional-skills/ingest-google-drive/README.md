# ingest-google-drive

Track Google Drive files as live wiki sources. The file stays on Drive; the
wiki keeps one summary page per file in `wiki/sources/`. When the file
changes, the summary is updated, superseded by a new page, or deprecated if
the file is deleted.

```text
/ingest-google-drive                              check every tracked file
/ingest-google-drive <link>                       check one file
/ingest-google-drive add <link> [read|read-write] start tracking a file
/ingest-google-drive access <link> read|read-write change what the agent may do with it
/ingest-google-drive remove <link>                stop tracking a file
```

Links can be any Drive, Docs, Sheets or Slides link, or a bare file ID.
An unchanged file costs one metadata call. If you use `ingest-sweep`, its
`drive` channel runs this check for you.

## Requirements

- Python 3.11 or newer (for reading the TOML config).
- A Google Drive connector in your agent (see below).
- Optional: `openpyxl` to compare spreadsheets row by row
  (`python3 -m pip install openpyxl`). Without it, sheets are compared as
  text.

## Connect Google Drive

The skill reads files only through your agent's own Google Drive connector.
Nothing is configured in the repository.

**Claude Code**

1. In claude.ai, open **Settings → Connectors → Google Drive → Connect** and
   sign in with the Google account that can open your files. On Team or
   Enterprise plans, an Owner must first add the Google Drive connector for
   the organization.
2. Restart Claude Code and run `/mcp`: Google Drive should be listed.
3. If you later see "signed out" or "token expired", run `/mcp` and
   re-authenticate.

**Codex**

1. Run `/plugins`, install the Google Drive plugin, authenticate when
   prompted and allow the Google Drive app.
2. Start a new session and run `/mcp` to check it is listed.
3. Some plugins are not available when Codex is signed in with an API key.
   Codex subagents may not get Drive access, so run the skill in the main
   session.
4. Alternative: a third-party Google Drive MCP server added with
   `codex mcp add`. Re-authenticate with `codex mcp login <server>` if needed.

Without a connector, `/ingest-google-drive` stops and prints these steps, and
an ingest sweep reports `unavailable: drive`.

## Files

| Path | Holds | Git |
|---|---|---|
| `.llm-wiki/google-drive/config.toml` | Tracked files | committed |
| `.llm-wiki/google-drive/state.jsonl` | Which Drive version each summary reflects (append-only) | committed |
| `.llm-wiki/google-drive/cache/` | Last read of each file, used to diff | ignored: Drive content stays out of Git |

`/ingest-google-drive add` creates the config for you. To write it by hand,
copy `config.example.toml` from this skill folder:

```toml
[[files]]
id = "https://docs.google.com/document/d/<file-id>/edit"
name = "Project brief"

[[files]]
id = "https://docs.google.com/spreadsheets/d/<file-id>/edit"
name = "Buyer tracker"
access = "read-write"
sheets = ["Buyers"]
header_row = 2
key_columns = ["Buyer ID"]
label_columns = ["Company"]
watch_columns = ["Status", "Owner", "Next step"]
```

Because `state.jsonl` is committed, another machine knows which version was
summarized even without the cache; its first check compares the file with the
existing summary page instead of a previous read.

## Permissions

Each file has an `access` setting, chosen when you add it:

| `access` | The agent may |
|---|---|
| `read` (default) | read the file and keep its summary current |
| `read-write` | also edit the file's content when you ask, e.g. update a tracker cell, add a row, revise a paragraph |

For a `read-write` file, every edit is shown to you first (file, range or
paragraph, old → new) and made only after you approve it. A sweep never
edits. Drive must also allow the edit (`canEdit`); the connector can refuse
edits to files it did not create, even ones you own.

The agent never deletes, trashes, shares, moves, renames, copies or creates
Drive files, or requests access, whatever `access` says. Do those in Drive
yourself.

### Claude Code deny rules

As a hard guard, Claude Code setup offers (default yes) to add **deny** rules
to the wiki's `.claude/settings.json` for the Drive tools this skill must
never use:

```json
{
  "permissions": {
    "deny": [
      "mcp__claude_ai_Google_Drive__trash_file",
      "mcp__claude_ai_Google_Drive__share_file",
      "mcp__claude_ai_Google_Drive__copy_file",
      "mcp__claude_ai_Google_Drive__create_file",
      "mcp__claude_ai_Google_Drive__request_access"
    ]
  }
}
```

Deny rules apply to everything Claude Code does in this wiki, not only this
skill. If you want those tools for other work here, open
`.claude/settings.json` and delete the lines you need from
`permissions.deny` (or the whole list), then restart Claude Code. Rules in
`.claude/settings.local.json` or your user settings can add denies but not
remove these.

### Codex

Codex plugin tool names are not documented, so setup writes nothing. To get
the same guard, disable the Drive server's delete, trash, share, copy and
create tools in your Codex config (`disabled_tools` for that MCP server), or
set their `approval_mode` so Codex asks every time. The skill's own rules
apply either way.

## Moving a tracked spreadsheet out of ingest-sweep

If your wiki had a `[[drive.files]]` block in the installed ingest-sweep
`config.toml` (an earlier, local version of this feature):

1. Copy each block into `.llm-wiki/google-drive/config.toml`, renamed from
   `[[drive.files]]` to `[[files]]`. The keys (`id`, `name`, `sheets`,
   `header_row`, `key_columns`, `label_columns`, `watch_columns`) are the
   same; add `access = "read"` or `"read-write"`.
2. Delete the block from ingest-sweep's `config.toml`.
3. Delete the old baseline in `.llm-wiki/ingest-sweep/drive/<id>.json`.
4. Run `/ingest-google-drive`. The first check is a baseline: it compares
   the sheet with the existing tracker page and records it, and later checks
   diff row by row again. Make sure the page has `drive_file_id`.

## Tests

```bash
cd scripts/optional-skills/ingest-google-drive
python3 -m pytest tests
```

Spreadsheet tests are skipped when `openpyxl` is not installed.
