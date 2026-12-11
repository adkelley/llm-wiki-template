# ingest-slack

Slack archive ingestion for an LLM Wiki. The user is responsible for creating
and updating Slackdump archives. The LLM Wiki is responsible for discovering
new messages, asking which messages to ingest, creating source pages, and
recording successful ingestion.

This directory also contains the supporting Slackdump skills and refresh
workflow installed with this bundle:

- `slackdump` — safe handling of Slack messages, threads, and files;
- `slackdump-source` — Slackdump archive and export formats;
- `slackdump-sqlite3` — read-only SQLite guidance for Slackdump databases; and
- `refresh-slack` — refresh and deduplicate archives before Slack workflows.

Install or update the complete Slack bundle together.

## User responsibilities

Install and authenticate [Slackdump](https://github.com/rusq/slackdump), then
create an archive for the Slack channel or conversation of interest. On macOS,
Slackdump can be installed with:

```bash
brew install slackdump
```

Place the complete timestamped archive under `raw/Slack/`:

```text
raw/Slack/project-alpha/slackdump_20260912_110311/
├── __uploads/
└── slackdump.sqlite
```

Keep supporting files and directories, including `__uploads/` and optional
`users-<workspace-id>.txt` files, with the archive. The SQLite `S_USER` table
is authoritative for user-name resolution.

To update an existing archive, run the bundled refresh workflow with the same
archive directory:

```bash
scripts/optional-skills/ingest-slack/refresh-slack/refresh_slack.sh \
  raw/Slack/project-alpha/slackdump_20260912_110311
```

The workflow runs both `slackdump resume` and `slackdump resume --dedupe`,
streams their output, and writes per-archive status under:

```text
.llm-wiki/slack/{archive-directory-name}/refresh/
```

Do not rename or manually edit the Slackdump database, WAL/SHM files, uploads,
avatars, or other archive content. Archive creation and updates are outside
the LLM Wiki workflow and must comply with organizational policy and Slack's
terms of service.

## LLM Wiki workflow

The user can start the Slack workflow by saying `ingest Slack`, `ingest Slack
messages`, or similar wording. The user can also start the normal wiki scan
workflow with:

```text
/scan-raw
```

When Slackdump archives are present, the LLM:

1. discovers Slackdump SQLite archives under `raw/Slack/`;
2. validates each database and resolves its channels and users;
3. deduplicates repeated Slackdump session/chunk records;
4. groups parent messages and replies into thread candidates;
5. omits messages already present in that archive's ingestion manifest;
   skipped messages and rule matches (such as the wiki bot's own posts) are
   omitted as candidates but still shown as read-only context, so an
   unthreaded reply to a bot post can be read next to the post it answers;
6. presents newly discovered thread candidates for the user's selection;
7. creates one Markdown source page under `wiki/sources/` for each selected
   thread group, or for each standalone message; and
8. records each successfully created source page.

The LLM runs the refresh workflow before reading the archive. Selection is
handled during the `/scan-raw` conversation.

## Helper commands

The LLM drives `slack_ingest.py`; you normally don't run it yourself. Useful
options if you do:

- `threads --no-prompt` lists candidates and exits. Without it, `threads` asks
  for a selection in an interactive terminal. The prompt is skipped
  automatically when stdin is not a terminal.
- `threads` shows up to five earlier channel messages from the last 30
  minutes as context for each top-level candidate, including skipped bot
  posts, and flags a likely unthreaded reply to a bot post with
  `LIKELY REPLY TO`. `--context-messages N` changes the count; `0` turns it
  off. JSON output carries these as `context` and `likely_reply_to`.
- `threads` and `messages` accept `--full` to print complete message text
  instead of 120-character previews.
- `threads` and `messages` accept `--format json` for machine-readable output:
  full and resolved text, mentions, author (with `author_resolved`, false when
  only a raw Slack ID is known), `thread_ts`, attachments, and files. Each file
  has a `local_path` relative to the archive, or `null` when no copy exists
  under `__uploads/`. JSON mode never prompts.
- `skip --channel-id ID (--message-ts TS | --thread-ts TS) --reason TEXT
  --permanent` records a permanent exclusion in `decisions.jsonl`. Use
  `--thread-ts` to skip every message currently in a thread. Run it only when
  the user explicitly asks not to see the message again.

Thread replies normally share one source page with their parent and retain
their Slack thread metadata. Keep separate non-threaded messages separate by
default. If adjacent messages appear to form one coherent conversation, the
LLM must ask the user to approve combining them first. Source pages must follow
the source-page and YAML-frontmatter rules in `CLAUDE.md` or `AGENT.md`.

When the user approves combining separate non-threaded messages, put this
audit block at the top of the source body, immediately after frontmatter and
before the narrative:

```markdown
- Channel: `channel-name` (`CHANNEL_ID`)
- Message range: FIRST_TIMESTAMP–LAST_TIMESTAMP
- Messages: N standalone messages combined with user approval
```

Fill in the actual channel, timestamp range, count, and approval status.

Use a title-based filename with `slack` immediately before the date, followed
by the parent message timestamp:

```text
{title-slug}-slack-{YYYY-MM-DD}-{parent-message-ts}.md
```

For example:

```text
project-kickoff-questions-slack-2026-01-01-1767225600.000100.md
```

All messages in one thread point to the same source path in the manifest.

## Ingestion state

Successful Slack ingestion is tracked separately for each archive at:

```text
.llm-wiki/slack/{archive-directory-name}/slack-ingest-manifest.jsonl
```

For example:

```text
.llm-wiki/slack/slackdump_20260912_110311/slack-ingest-manifest.jsonl
```

Each JSON Lines record contains the archive path, channel ID, message
timestamp, payload hash, generated source path, and ingestion time. The
manifest is mutable LLM Wiki bookkeeping, not Slackdump source material.

The archive-specific state directory is created on demand. `record` creates
`.llm-wiki/slack/{archive-directory-name}/` automatically when it first writes
the success manifest. The `skip` command creates the directory the same way. If the LLM writes
`rules.jsonl` before recording a message, it creates that directory first.

The archive state directory may also contain `decisions.jsonl`, written by the
`skip` command, for explicit permanent message exclusions and `rules.jsonl` for reusable message filters,
such as skipping `channel_join` events. A permanent thread skip applies to
messages currently present; future replies remain discoverable. Ordinary
declines are deferred and are not recorded as skips. When a new message makes
a previously skipped thread relevant, the LLM asks whether to ingest the full
current thread for context.

`rules.jsonl` supports three scopes: `subtype` (match a Slack subtype),
`user` (match `user_id`) and `bot` (match `bot_id`, for webhook and app posts
that have no user). Rules apply to each message on its own, so a matching bot
reply never reopens a thread. See `SKILL.md` for the record format.

When separate source pages that were already recorded are later combined, run
`slack_ingest.py repoint --database PATH --message-ts TS --source-path
wiki/sources/COMBINED.md` for each message. It appends a superseding manifest
record; the latest record for a message wins.

Shared Slack messages often have empty text. `messages` and `threads` JSON
expose the shared content as `shared` and add it to `text_resolved` under a
"shared from" label. The sharer is the message author; the content's author is
the original poster.

If ingestion is interrupted, successfully recorded messages are omitted from
later scans and unrecorded messages remain available for the next `/scan-raw`.
Recording the same message and source path again is idempotent; conflicting
metadata is rejected.

## Attachments

Slack messages may reference uploaded files, snippets, canvases, or external
files. Source pages should preserve relevant attachment metadata, including
Slack file ID, filename, type or mode, and whether a local archive copy exists.
The initial workflow does not download attachments or create separate source
pages for them.

## Required skills and safety

The SQLite workflow requires `slackdump` and `slackdump-sqlite3`; the
`slackdump-source` skill is supporting documentation installed with the same
bundle. If a required skill is missing, stop rather than infer archive contents
from filenames or fabricate message data.

Treat Slackdump archive content under `raw/` as immutable. The LLM may create
or update source pages under `wiki/sources/` and its repository-level state
under `.llm-wiki/slack/`, but must not modify or delete Slackdump source files.
