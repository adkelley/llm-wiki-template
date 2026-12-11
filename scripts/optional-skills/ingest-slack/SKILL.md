---
name: ingest-slack
description: |
  Slack archive ingestion skill for LLM Wiki users. Trigger whenever the user
  says "ingest Slack", "ingest Slack messages", asks to process a Slackdump
  archive, or requests Slack messages be added to the wiki. Also use during
  /scan-raw when Slackdump SQLite archives are present under raw/Slack/.
  The user creates and updates Slackdump archives; the LLM discovers new
  messages, presents them for selection, creates one wiki source page per
  selected thread or standalone message, and records successful ingestion.
---

# /ingest-slack - Slack Message Ingest

## Purpose

Turn messages from Slackdump SQLite archives into durable LLM Wiki source
pages. Slackdump is responsible for creating and updating the archive. This
skill is responsible for the wiki-side discovery and ingestion workflow.

The user-facing entry points are natural-language requests such as:

- `ingest Slack`
- `ingest Slack messages`
- `process the new Slack messages`
- `ingest the Slack archive`

The general `/scan-raw` workflow also invokes this skill when it finds
Slackdump archives under `raw/Slack/`.

## Requirements

The Slackdump support bundle must be installed:

- `slackdump`
- `slackdump-source`
- `slackdump-sqlite3`
- `refresh-slack` (included inside the `ingest-slack` skill directory)

Use the repository's installed skill copies and the helper at:

```text
scripts/optional-skills/ingest-slack/slack_ingest.py
```

Check the bundle at `scripts/optional-skills/ingest-slack/`. It contains
`slack_ingest.py` and a `SKILL.md` in each of `refresh-slack/`, `slackdump/`,
`slackdump-source/`, and `slackdump-sqlite3/`. Copies installed by setup also
qualify. Report the specific missing file only after checking both layouts.
The refresh step additionally needs the `slackdump` executable.

If the required Slackdump skills are unavailable, stop and report the missing
dependencies. Do not infer archive contents from filenames or fabricate Slack
messages.

## User responsibilities

The user creates and updates Slackdump archives and places the complete archive
under `raw/Slack/`, for example:

```text
raw/Slack/project-alpha/slackdump_20260912_110311/
├── __uploads/
└── slackdump.sqlite
```

Before inspecting an archive, run the bundled refresh workflow. It updates the
archive and removes duplicate records:

```bash
scripts/optional-skills/ingest-slack/refresh-slack/refresh_slack.sh \
  raw/Slack/project-alpha/slackdump_20260912_110311
```

If no archive is supplied, the script discovers archives below `raw/Slack/`.
Do not continue if refresh fails. Refresh logs and the latest machine-readable
status are kept under `.llm-wiki/slack/{archive-directory-name}/refresh/`.

Do not rename or manually edit archive files from the wiki workflow. The
refresh workflow is the only operation here that updates Slackdump archive
contents; SQLite, WAL/SHM files, uploads, and avatars remain Slackdump-managed
source material.

The helper opens archives read-only. For a WAL-mode archive whose `-wal` sidecar
is absent or empty, it may use SQLite's immutable read-only mode so SQLite does
not try to create `-shm` files under `raw/`. If a non-empty `-wal` sidecar is
present and the normal read-only open fails, stop and ask the user to close
Slackdump or checkpoint the archive; do not ignore pending WAL changes.

## Step 1 - Discover Slack archives

Run the helper internally from the repository root:

```bash
python3 scripts/optional-skills/ingest-slack/slack_ingest.py inspect
```

The helper discovers `slackdump.sqlite` files recursively under `raw/Slack/`
and validates the required Slackdump schema. If the user refers to one
specific archive, pass its database with `--database`.

Do not ask the user to run the helper. The LLM owns this workflow.

## Step 2 - Find newly ingestible messages

Run the helper's thread-discovery operation internally for each relevant
archive, always with `--no-prompt`:

```bash
python3 scripts/optional-skills/ingest-slack/slack_ingest.py threads --no-prompt
```

Add `--format json` to get machine-readable output with full message text,
resolved author names and mentions, `thread_ts`, file and attachment metadata,
and a payload hash; it never prompts. Add `--full` to the text view to avoid the
120-character preview truncation. Use these whenever you need the complete
message to write a source page. `messages` accepts the same two flags.
In JSON, each file has `local_path` (relative to the archive directory, `null`
when no local copy exists) and each message has `author_resolved`, which is
`false` when the author is only a raw Slack ID. In `threads` JSON each
candidate message also has a `state`: `candidate` for new messages, or
`ingested` / `skipped` (with `skipped_reason`) for older messages shown because
a reactivated thread is listed whole. Only `candidate` messages are new.

### Shared messages

When someone shares another Slack message into the channel, the message's own
`text` is often empty and the shared content sits in its attachments. The
helper exposes it as `shared` (a list with `author`, `author_id`, `time`,
`channel_name`, `source_url` and `text`/`text_resolved`) and appends it to
`text_resolved` under a `[shared from AUTHOR, TIME, LINK]` label. The text view
shows the same label instead of `<no text>`.

The message's `author` is the person who shared it. The shared content's
author is the original poster in `shared[].author`. On the source page,
attribute the words to the original poster, note who shared them and when, and
keep `source_url` as the link to the original message.

Without `--no-prompt` the helper waits for an interactive selection and will
hang when run from an agent shell. The user's selection happens in
conversation, not in the helper. The operation:

1. loads canonical messages from the SQLite archive;
2. deduplicates repeated Slackdump session and chunk records;
3. resolves channel and user names from the database;
4. groups parent messages and replies into thread candidates;
5. omits message identities already recorded, skipped, or matched by a rule;
   and
6. attaches read-only channel context to each top-level candidate.

### Context and replies to bot posts

People often answer a bot post in the channel instead of in its thread, so the
answer arrives as a standalone message such as "I'll ask them this afternoon". To keep
that answer readable, every candidate whose first message is top-level carries
up to five earlier channel messages from the previous 30 minutes as `Context`
(`context` in JSON). Change the count with `--context-messages N`; `0` turns
it off.

Context includes messages that are not candidates: already ingested messages
and skipped ones, including bot posts excluded by a rule such as
`subtype: bot_message`. Each context message is labelled with its state
(`candidate`, `ingested`, or `skipped`) and, when skipped, a `skipped_reason`
such as `rule: subtype=bot_message` or `decision: skip`.

When a human candidate most likely answers a top-level bot post, it also gets
`LIKELY REPLY TO: ts=...` (`likely_reply_to` in JSON) with the reasons: posted
within 30 minutes of the bot post, the author was @-mentioned in it, or it
mentions a user the bot post @-mentioned (the mention links look back 24
hours). This is a lead, not a conclusion. Read both messages and decide.

Bot posts are archived like any other message. A skip rule decides which
messages get source pages, not what you may read for context. Do not create a
source page for a skipped bot post, and do not treat it as evidence: it was
written from the wiki, so citing it as a source would make the wiki cite
itself. Do quote or cite it on the page of the human reply that answers it, as
described in Step 4.

Present the resulting thread candidates to the user in a readable form and ask
which candidates to ingest. Accept selections such as individual candidates,
several candidates, all candidates, or none. A selection is only a conversational
handoff; it is not successful ingestion.

If no candidates remain, report that the archive has no new Slack messages to
ingest. Do not create or modify a manifest in that case.

## Step 3 - Read wiki instructions

Before creating source pages, read the active agent instructions:

1. In a Codex installation, read `AGENT.md`.
2. In a Claude installation, read `CLAUDE.md`.
3. If both exist, prefer the instructions for the active agent.

Follow the repository's source-page schema, YAML frontmatter, naming, linking,
index, and log requirements. Each Slack thread group normally gets one source
page containing the parent and replies. Standalone messages remain separate
unless adjacent messages clearly form one coherent conversation and the user
has explicitly approved combining them.

## Step 4 - Create source pages

For every selected thread group, create one Markdown page under `wiki/sources/`.
For a standalone message, create one page for that message.
Name the page `{title-slug}-slack-{YYYY-MM-DD}-{parent-message-ts}.md`.
All messages in one thread group must use the same source path.
Include enough provenance to identify the original Slack message, including:

- archive path;
- channel name and channel ID;
- Slack message timestamp;
- author name and user ID;
- thread timestamp, when applicable;
- message text with Slack user mentions resolved when possible;
- relevant attachment metadata; and
- for an unthreaded reply to a bot post, the bot post it answers.

When a message answers a skipped bot post (see "Context and replies to bot
posts"), add a short `In reply to` line before the message text. Give the bot
post's archive timestamp and quote or summarize the part being answered, so a
reader can tell what "him" or "the process" refers to. Label it as the wiki's
own outbound post, not as a source. Do not record the bot post with `record`.

Include the parent and replies together when the selected item is a Slack
thread. Keep separate non-threaded messages separate by default. If several
appear to form one coherent conversation, ask the user to approve combining
them before creating one source page. Do not combine unrelated Slack messages
into one page. Do not mark any message in a group ingested until the shared
source page has been created successfully.

For an approved combination of separate non-threaded messages, place this
audit block at the very top of the Markdown body, immediately after YAML
frontmatter and before the narrative:

```markdown
- Channel: `channel-name` (`CHANNEL_ID`)
- Message range: FIRST_TIMESTAMP–LAST_TIMESTAMP
- Messages: N standalone messages combined with user approval
```

Use the actual channel, first and last message timestamps, count, and approval
status. This makes the grouping decision visible and auditable.

### Combining pages that are already recorded

Sometimes separate pages are created and recorded first, and the user later
approves combining them. After writing the combined page (and marking the old
pages superseded, per the wiki's instructions), point each message that was
recorded against an old page at the combined page:

```bash
python3 scripts/optional-skills/ingest-slack/slack_ingest.py repoint \
  --database raw/Slack/project-alpha/slackdump_20260912_110311/slackdump.sqlite \
  --message-ts MESSAGE_TIMESTAMP \
  --source-path wiki/sources/COMBINED-PAGE.md
```

Run it once per message. `--channel-id` is optional when the manifest records
that timestamp in only one channel; `--raw-dir` works as for `record`.
`repoint` appends a new manifest record with the new `source_path`,
`supersedes_source_path` and `repointed_at`; earlier lines are never rewritten.
The latest record for a message wins, so `record` with the combined page is
then idempotent. `record` against a different page fails and suggests
`repoint`; do not work around it by editing the manifest. `repoint` refuses a
message that was never recorded; use `record` for that.

## Step 5 - Record successful pages

After each source page is successfully created, record every message in the
thread group internally. All messages in one group may point to the same source
path:

```bash
python3 scripts/optional-skills/ingest-slack/slack_ingest.py record \
  --database raw/Slack/project-alpha/slackdump_20260912_110311/slackdump.sqlite \
  --channel-id C0123456789 \
  --message-ts MESSAGE_TIMESTAMP \
  --source-path wiki/sources/slack-C0123456789-MESSAGE_TIMESTAMP.md
```

Call `record` only after the source file exists. It validates the source path,
channel, message timestamp, and duplicate metadata. Repeating an identical
recording is idempotent. If page creation or recording fails, report the
failure and leave that message available for a later scan.

## Ingestion state

The successful-ingestion manifest is maintained separately for each archive:

```text
.llm-wiki/slack/{archive-directory-name}/slack-ingest-manifest.jsonl
```

For example:

```text
.llm-wiki/slack/slackdump_20260912_110311/slack-ingest-manifest.jsonl
```

The manifest is mutable LLM Wiki bookkeeping outside `raw/`. It records the
archive path, channel ID, message timestamp, payload hash, source path, and
ingestion time. The same archive directory may also contain `decisions.jsonl`
for explicit permanent message exclusions and `rules.jsonl` for reusable
message filters such as `channel_join`. A permanent thread skip is expanded to
messages currently in that thread; future replies remain discoverable.

Each `rules.jsonl` line is one JSON object with `"decision": "skip"`, a
`scope`, the field that scope matches, and optionally `channel_id` and
`reason`:

| `scope` | Matches | Example |
| --- | --- | --- |
| `subtype` | `subtype` equals the message's Slack subtype | `{"scope": "subtype", "subtype": "channel_join", "decision": "skip"}` |
| `user` | `user_id` equals the message's `user` | `{"scope": "user", "user_id": "U0123", "decision": "skip"}` |
| `bot` | `bot_id` equals the message's `bot_id` or `bot_profile.id` | `{"scope": "bot", "bot_id": "B0123", "channel_id": "C0123", "decision": "skip"}` |

Use a `bot` rule for webhook or app posts: they usually have no `user`, so a
`user` rule cannot match them. Rules apply to every message on its own,
whatever its thread state, so a matching bot reply does not reopen an ingested
or skipped thread. If a human reply reopens it, the bot reply is still shown in
the thread for context, marked `skipped`. `threads` prints a warning on stderr
for a rule it cannot use, such as an unknown scope or a missing match field.

Commit these ingest files along with the wiki. Do not commit the
`refresh/` folder next to them: it holds regenerable refresh logs and is
gitignored by setup (see `refresh-slack`).

The per-archive state directory does not need to exist before the first
ingestion. The `record` command creates it automatically. If the LLM needs to
write `rules.jsonl` or `decisions.jsonl` first, create
`.llm-wiki/slack/{archive-directory-name}/` before writing those files.

To record a permanent skip, use the helper instead of editing
`decisions.jsonl` by hand, and only after the user explicitly asks for it
(for example "don't show this again"). A recommendation you made, or
"I'll take your recommendation", is not an explicit request: confirm first.

```bash
python3 scripts/optional-skills/ingest-slack/slack_ingest.py skip \
  --database PATH --channel-id C123 --message-ts 1767225600.000100 \
  --reason "bot chatter" --permanent
# or, for every message currently in a thread:
#   --thread-ts 1767225600.000100
```

Do not create a temporary selection manifest for this MVP. Ordinary declines
mean “defer for now”; only explicit requests such as “don't show this again”
create exclusions. If a new reply appears in a previously skipped thread, ask
whether to ingest the full current thread for context.

## Attachments

Slackdump archives may include uploaded files. Preserve relevant attachment
metadata in the message source page, including file ID, filename, type or mode,
and whether a local archive copy is available. Do not download or alter
attachments as part of this skill unless the user explicitly requests a
separately scoped operation.

## Completion report

After processing the selection, report:

- how many messages were selected;
- how many source pages were created;
- how many messages were recorded successfully; and
- any failures or messages left for a later scan.

If all selected messages were processed, a later scan should omit them. If the
archive has no remaining unrecorded messages, report that clearly.
