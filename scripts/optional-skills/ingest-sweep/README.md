# ingest-sweep

One command, or a background watcher, that runs every ingest skill installed
in your wiki: `raw/` first, then mail, Apple Notes, voice memos and (if
enabled) Otter, and Slack last. Clearly relevant items are ingested,
clear noise is recorded as noise, and anything uncertain becomes a question
that is asked once.

```text
/ingest-sweep               one pass now
/ingest-sweep every 10m     one pass now, then a watcher checks every 10 minutes
/ingest-sweep stop          stop the watcher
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
- `watch.json`: what the watcher last reported.

These files can name personal mail and are never committed.

## Configuration

Optional. Copy `config.example.toml` to `config.toml` in the installed skill
folder. Two settings let the sweep act without asking:

- `[mail] auto_move = true` files ingested mail into ingest-mail's
  `project_folder`.
- `[slack] auto_reply = true` posts answers to Slack messages addressed to
  the bot, through `send-slack`.

You can also grant either one for the session when you start the watcher
("sweep every 10 minutes, and file ingested mail").

## Recurring sweeps

`/ingest-sweep every 10m` does not schedule the whole sweep. It starts
`ingest_watch.py` in the background (Claude Code's Monitor tool). The
watcher checks `raw/`, mail and Slack at that interval and wakes the agent
only when something new appears or a check starts failing, so quiet checks
cost no tokens. Mail matching your `noise_senders`, `noise_subjects` or
`other_projects` doesn't wake it.

- It ends with the session, and Claude Code restarts it about twice an hour
  (Monitor's 30-minute limit). Each restart is one short notice.
- It never runs while a sweep is running.
- Agents without a background monitor, such as Codex, run single passes.

Try it by hand with `python3 .claude/skills/ingest-sweep/ingest_watch.py
--once` from the wiki root.
