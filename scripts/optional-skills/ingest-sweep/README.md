# ingest-sweep

One command, or a background watcher, that runs every ingest skill installed
in your wiki: `raw/` first, then mail, Apple Notes, voice memos and (if
enabled) Otter, and Slack last. Clearly relevant items are ingested,
clear noise is recorded as noise, and anything uncertain becomes a question
that is asked once.

```text
/ingest-sweep               one pass now
/ingest-sweep every 30m     one pass now, then Slack every 2 minutes and the rest every 30 minutes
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

`/ingest-sweep every 30m` does not schedule the whole sweep. It starts
`ingest_watch.py` in the background (Claude Code's Monitor tool), which:

- checks Slack every 2 minutes (`[slack] check_interval`), whatever the
  cycle, and on a new message wakes the agent for a Slack-only pass;
- checks `raw/` and mail every 30 minutes (the cycle you named), and on
  something new wakes the agent for a full pass.

Quiet checks print nothing, so they cost no tokens. Mail matching your
`noise_senders`, `noise_subjects` or `other_projects` doesn't wake it.

- It ends with the session, and Claude Code restarts it about twice an hour
  (Monitor's 30-minute limit). Each restart is one short notice. The full
  check still runs on its own schedule across restarts.
- Watcher refreshes keep successful Slack refresh logs for 1 day.
- It never runs while a sweep is running.
- Agents without a background monitor, such as Codex, run single passes.

Try it by hand with `python3 .claude/skills/ingest-sweep/ingest_watch.py
--once` from the wiki root.
