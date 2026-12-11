---
name: refresh-slack
description: Refresh a Slackdump archive before Slack ingestion or outbound Slack work.
---

# /refresh-slack - Refresh Slackdump Archives

This skill refreshes one or more Slackdump archives before another Slack
workflow reads or sends against them.

Use `refresh_slack.sh` with one or more Slackdump archive directories. With no
arguments, it discovers archives below `raw/Slack/` that contain
`slackdump.sqlite`. The script runs both refresh phases for each selected
archive:

1. `slackdump resume <archive>`
2. `slackdump resume --dedupe <archive>`

Pass the archive directory itself, the one that holds `slackdump.sqlite`
(for example `raw/Slack/<channel>/slackdump_20261116_135207`), not its channel
folder, and pass a literal path or no argument rather than a
`$(dirname "$(find ...)")` substitution, which becomes `.` when `find` finds
nothing. Before calling Slackdump or writing any state, the script rejects an
empty argument and any directory without `slackdump.sqlite`, naming the path.
When that directory holds exactly one archive, the error ends with
`Did you mean <archive>?`; rerun with that path.

The script streams command output for immediate agent feedback and retains a
timestamped log plus a machine-readable `latest.json` summary for each archive
under `.llm-wiki/slack/<archive-directory-name>/refresh/`.

## Refresh logs are not wiki state

Everything under `.llm-wiki/slack/*/refresh/` can be regenerated and is not
committed. Setup adds `.llm-wiki/slack/*/refresh/` to `.gitignore`. Do not
stage these files. The Slack files that are tracked are the ingest history:
`slack-ingest-manifest.jsonl`, `decisions.jsonl` and `rules.jsonl` in each
archive folder, plus `send-slack-manifest.jsonl`.

After each run the script deletes old logs. The age comes from the UTC
timestamp in the log's file name, not the file's modification time, because
cloud sync can reset modification times:

- logs whose final `Refresh status:` line is `success` are kept for
  `REFRESH_LOG_RETENTION_DAYS` days (default 7); and
- all other logs are kept for `REFRESH_FAILED_LOG_RETENTION_DAYS` days
  (default 30).

When a folder under `.llm-wiki/slack/` has a `refresh/` directory but no
archive with that name exists under `raw/Slack/`, the script prints a `Note:`
naming it. Offer to delete only that `refresh/` directory. Keep the archive
folder's manifests, decisions and rules, because they are ingest history.

## Locking

Each archive is locked while it refreshes. The lock directory
`refresh/.lock` holds an `owner` file with the PID and start time. The lock is
released when the refresh ends, including when the script is interrupted.

- `another refresh is already running` means the owner process is still
  alive. Wait, do not delete the lock.
- `Stale lock removed` means the previous owner died (for example it was
  killed) and the lock was taken over. The refresh continues normally.
- A lock without an `owner` file (from an older version of this script) is
  treated as stale once it is older than `REFRESH_LOCK_STALE_MINUTES`
  (default 15).

Do not continue to `ingest-slack` or `send-slack` when either phase fails.

After every archive refreshes successfully, the script runs
`send-slack/slack_send.py reconcile` when
`.llm-wiki/slack/send-slack-manifest.jsonl` exists. This records the archive
timestamps of posts that send-slack sent by webhook. A reconcile failure is
printed as a warning and does not change the refresh result.

The script returns a nonzero status if any archive fails. Do not continue to
`ingest-slack` or `send-slack` when refresh fails.
