# send-slack

Answer Slack messages addressed to the configured bot by searching this LLM
Wiki's Slackdump archive and posting approved answers through the configured
Slack channel webhook.

This skill is scoped to one Slack channel per wiki. It does not use Slack
browser-session credentials, Slack OAuth tokens, or the Slack Web API.

## Requirements

- Python 3.10 or newer;
- the `ingest-slack` bundle, including `refresh-slack`, `slackdump`,
  `slackdump-source`, and `slackdump-sqlite3`;
- a read-only Slackdump SQLite archive under `raw/Slack/`; and
- a mode-`600` configuration file at `.llm-wiki/slack/send-slack.env`.

Example configuration:

```dotenv
SLACK_CHANNEL_ID=C0123456789
SLACK_CHANNEL_NAME=project-alpha
SLACK_BOT_NAME=my-bot
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
```

The user is responsible for creating and filling in this file. Skill
installation may create an empty starter template when the file does not yet
exist, but it never supplies a webhook URL or overwrites an existing file.

`SLACK_BOT_NAME` may optionally include a leading `@`. The skill resolves the
name case-insensitively against Slack usernames, display names, and real names
in the Slackdump archive and requires exactly one matching user.

The webhook URL is a secret. Keep the configuration file out of Git and do
not paste the URL into chat, logs, source pages, or shell history.

## Usage

Ask the LLM Wiki to check or answer Slack messages addressed to the configured
bot. The
workflow will:

1. refresh and deduplicate the Slackdump archive;
2. locate and validate the Slackdump SQLite archive: the one given with
   `--database`, the only archive under `raw/Slack/`, or, when there are
   several, the one holding the configured channel;
3. confirm that it represents the configured channel;
4. resolve `SLACK_BOT_NAME` to exactly one Slack user and find canonical
   messages containing a real mention targeting that user, such as Slack's
   stored `<@USER_ID>` form;
5. include the full parent thread and replies as context;
6. omit messages already recorded as successfully answered;
7. show candidates and exact proposed answers for review; and
8. send only user-selected, explicitly confirmed answers through the webhook.

After refresh succeeds, preview candidates explicitly with:

```bash
python3 scripts/optional-skills/send-slack/slack_send.py candidates \
  --database raw/Slack/slackdump_YYYYMMDD_HHMMSS/slackdump.sqlite
```

Refresh logs and the latest status are kept under
`.llm-wiki/slack/<archive-directory-name>/refresh/`. The responder does not
fetch new Slack messages outside this refresh workflow.

Use the helper for every approved delivery. For a bot candidate, use
`send --message-ts TS`. For another archived message, use
`post --message-ts TS`. Both reply under the parent of the selected message.
For a new top-level message, use `post --top-level --label "<why>"`. `post`
requires exactly one of `--message-ts` or `--top-level`, so a forgotten
`--message-ts` can no longer become a top-level post by accident. A
top-level post whose exact text was already posted to the channel is refused;
pass `--allow-duplicate` only when the user confirms a repeat is intended.

```bash
python3 scripts/optional-skills/send-slack/slack_send.py post \
  --message-ts '1789210991.000123' --message 'Thanks, @example.m.' --confirm

python3 scripts/optional-skills/send-slack/slack_send.py post \
  --top-level --label 'weekly check-in summary' \
  --message 'Summary for this week...' --confirm
```

Preview the destination, reply target, exact text, and intended recipients
before requesting approval. The helper converts single-token `@handles` to
Slack mentions using archive usernames, display names, and real names. An
unknown or ambiguous handle stops delivery. For multiword names, confirm the
recipient and use their explicit `<@USERID>` mention. Pass the approved text
as one argument without evaluating it as shell code.

Slack accepts the parent timestamp as `thread_ts`. A successful incoming
webhook response supplies no new message timestamp. The manifest therefore
stores the archived target timestamp, or null for a top-level post, a `trigger`
of `reply` or `top-level` (with the `label` for top-level posts), plus a
digest of the delivered text. [Slack webhook documentation](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/)

The bot's posts do reach the archive at the next Slackdump refresh. `reconcile`
links each sent record to its archived copy and appends a `reconcile` record
with the post's own archive timestamp as `posted_ts`:

```bash
python3 scripts/optional-skills/send-slack/slack_send.py reconcile
```

A match needs the same channel and thread, a bot-authored message whose text
matches `answer_sha256` (Slack's `&amp;`, `&lt;` and `&gt;` escaping is
undone first), and an archived timestamp within `--window-seconds` (default
120) of `sent_at`. Each archived post is claimed once. Earlier records are
never rewritten, and records that do not match are listed as `unmatched` and
retried on the next run. `refresh-slack` runs `reconcile` automatically after
a successful refresh when this manifest exists. With `posted_ts` known, a
top-level post can be cited by timestamp or replied to in its thread with
`post --message-ts`.

## Response tracking

Successful responses are tracked at
`.llm-wiki/slack/send-slack-manifest.jsonl`.

Only a confirmed successful webhook delivery is recorded. A failed or
ambiguous send remains eligible for later investigation or retry. Do not
automatically retry an ambiguous timeout because the message may already have
been accepted by Slack.

The manifest is mutable LLM Wiki bookkeeping. Slackdump archives under
`raw/Slack/` remain immutable and must not be edited, deleted, or deduplicated
by this workflow.

## Safety boundaries

- The workflow is explicit and on demand; it is not part of `/scan-raw`.
- It reads only the one channel configured for this wiki.
- It matches real Slack user mentions targeting the configured bot, not
  incidental text containing the bot name.
- Every external post requires confirmation of the exact answer text.
- It does not support uploads, reactions, edits, deletes, administration,
  scheduling, or broad multi-channel messaging.

## Troubleshooting

Stop with a clear error if the configuration is missing, malformed, or more
permissive than mode `600`; the Slackdump archive cannot be found or opened
read-only; the archive channel does not match the configured channel; the
webhook rejects the request or cannot be reached; or the response manifest
cannot be read or written.

No matching messages means there is currently nothing new to answer; it is not
an error.
