# ingest-sweep

One command, or a recurring schedule, that runs every ingest skill installed
in your wiki: `raw/` first, then mail, Apple Notes, voice memos and (if
enabled) Otter, and Slack last. Clearly relevant items are ingested,
clear noise is recorded as noise, and anything uncertain becomes a question
that is asked once.

```text
/ingest-sweep               one pass now
/ingest-sweep every 30m     one pass now, then every 30 minutes
/ingest-sweep stop          stop the schedule
what did you ingest today?  rundown from the ledger
```

## Requirements

Nothing beyond the ingest skills you already use. A channel whose skill is
not installed, or whose config or preflight fails, is reported as
unavailable and skipped.

## Local state

Setup creates `.llm-wiki/ingest-sweep/` and adds it to `.gitignore`:

- `ledger.jsonl`: every action the sweep took, used for rundowns.
- `pending.jsonl`: questions waiting for you.
- `sweep.lock`: present while a pass is running.

These files can name personal mail and are never committed.

## Configuration

Optional. Copy `config.example.toml` to `config.toml` in the installed skill
folder. Two settings let the sweep act without asking:

- `[mail] auto_move = true` files ingested mail into ingest-mail's
  `project_folder`.
- `[slack] auto_reply = true` posts answers to Slack messages addressed to
  the bot, through `send-slack`.

You can also grant either one for a single schedule when you start it ("sweep
every 30 minutes, and file ingested mail").
