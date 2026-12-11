---
name: ingest-sweep
description: |
  Scheduled multi-channel ingest for LLM Wiki users. Trigger when the user
  types "/ingest-sweep", asks to "check everything", "sweep for new sources",
  "poll my ingest channels", or asks for a recurring ingest at an interval
  ("every 10 minutes", "every half hour"), which runs through a background
  watcher. Also trigger for "what did you
  ingest?" or "give me a rundown" after a sweep. Detects which ingest skills
  are installed and usable in this wiki, then runs one pass over them: source
  channels first (raw/, mail, notes, recordings, tracked Google Drive files)
  and Slack last, so questions
  in Slack are answered from an up-to-date wiki. Ingests what is clearly in
  scope, records clear noise, asks each real question once, and keeps a ledger
  of every action. Orchestrates the existing ingest skills; never reimplements
  them.
---

# /ingest-sweep - One pass over every available ingest channel

## Purpose

Keep the wiki current without the user watching each ingest. Each pass
follows the same rules as an attended ingest, asks the user only real
questions, and records every action so the user can ask later what happened.

This skill orchestrates. Every channel is handled by its own skill and helper
commands, following that skill's `SKILL.md`. When this file and a channel
skill differ on how to run a command, the channel skill wins. The wiki's
agent instructions (`CLAUDE.md` or `AGENT.md`) and memory override both.

**Standing authorization.** Asking for a sweep (once or on a schedule)
authorizes the agent, for that sweep, to:

- ingest items that are clearly in scope without asking about each one;
- record clear noise as do-not-ingest through the channel's own skip or
  decision command.

Two more actions need an authorization the user gives once, either in
`config.toml` or in the conversation that starts the sweep. Without it they
become pending questions:

- moving ingested mail to the configured project folder
  (`[mail] auto_move`); and
- posting replies to questions addressed to the bot in Slack
  (`[slack] auto_reply`).

Both are off by default. Permission given in a conversation covers only
sweeps started from that conversation, including the sweeps its watcher
starts. A sweep in a new session does not see it, so for sweeps that should
always move mail or post replies, set the option in `config.toml`.

A sweep never deletes, flags or changes the read state of mail, never
modifies `raw/` or Slack archives, never posts anywhere except through
`send-slack` to its configured channel, and never combines standalone Slack
messages into one page.

## Files

| Path | What it is | In Git? |
|---|---|---|
| `{skill_dir}/config.toml` | Optional machine settings. Copy from `config.example.toml`. | no (skill folder) |
| `.llm-wiki/ingest-sweep/rules.toml` | This wiki's rule lists (noise senders, subjects, globs, other projects) | **yes** (committed) |
| `.llm-wiki/ingest-sweep/ledger.jsonl` | Append-only record of every sweep action | no (gitignored) |
| `.llm-wiki/ingest-sweep/pending.jsonl` | Questions waiting for the user | no (gitignored) |
| `.llm-wiki/ingest-sweep/sweep.lock` | Present while a sweep runs | no (gitignored) |
| `.llm-wiki/ingest-sweep/watch.json` | What the watcher last reported, so a restart does not repeat it | no (gitignored) |
| `.llm-wiki/ingest-sweep/watch.pid` | Present while a watcher runs; keeps it to one per wiki | no (gitignored) |
| `{skill_dir}/ingest_watch.py` | The background watcher for recurring sweeps | installed with the skill |

`{skill_dir}` is where this skill is installed (`.claude/skills/ingest-sweep`
or `skills/ingest-sweep`). `{skills_root}` below is its parent folder. Setup
creates `.llm-wiki/ingest-sweep/` and ignores everything in it except
`rules.toml` (`.llm-wiki/ingest-sweep/*` plus
`!.llm-wiki/ingest-sweep/rules.toml` in `.gitignore`; an ignore line for the
folder itself, `.llm-wiki/ingest-sweep/`, would hide `rules.toml` too). The
rules are per wiki, so they travel with it to other machines and
colleagues. The ledger and pending files are local working state: they may name personal mail and must
not be committed. They are shared by every agent working on this wiki, so a
Codex session and a Claude session see the same ledger and lock.

## Invocation and scheduling

- `/ingest-sweep`: one pass now.
- `/ingest-sweep every 10m` (or "every 30 minutes", "hourly"): one pass now,
  then start the background watcher (see "Recurring sweeps: the watcher").
  The interval is the cycle for raw/, mail and the other channels; Slack is
  checked every 2 minutes whatever the cycle.
  Never use cron, `/loop`, CronCreate or a scheduled task for this: each tick
  would load this whole skill even when nothing is new.
- If the user gives no interval, run once and offer to start the watcher. Do
  not pick an interval yourself.
- When another skill runs the sweep as one of its steps (for example
  `/today`'s pre-briefing step), run one pass, report briefly, and do not
  offer to start the watcher.
- `/ingest-sweep stop`: stop the watcher.
- `/ingest-sweep only mail,raw` or `skip slack`: limit channels for this run
  or schedule.
- `/ingest-sweep only drive`: check only the Google Drive files tracked by
  `ingest-google-drive` (Step 0, Step 4b and Step 6).
- `/ingest-sweep rundown [today|since <time>]`, or "what did you ingest?":
  report from the ledger (see "Rundown"). This does no ingest.

## Recurring sweeps: the watcher

A recurring sweep is a background watcher plus one pass per change. The
watcher, `{skill_dir}/ingest_watch.py`, runs the cheap checks itself on two
schedules:

- **Slack, every 2 minutes** (`[slack] check_interval`), whatever the user's
  cycle: `refresh_slack.sh` and `slack_ingest.py threads` for every
  `slackdump.sqlite` under `raw/Slack/`, at any depth (for example
  `raw/Slack/<channel>/<export>/`), following a symlinked `raw/Slack`. If
  `raw/Slack/` holds files but no archive, it prints an `ERRORS:` line. A new
  message, whether or not it mentions the bot, prints
  `new slack=N - run /ingest-sweep only slack`.
- **Everything else, at the user's cycle** (`--interval`): raw/ with
  `ingest_guard.py audit`, keeping `new` files outside `raw/Slack/` and
  `raw/assets/`, minus `[raw] noise_globs`; and mail with an ingest-mail
  `scan` (headers only), minus `[mail] noise_senders`, `noise_subjects` and
  `other_projects` from `config.toml` and `rules.toml`. A change prints
  `new raw=N mail=N - run /ingest-sweep`.
- **Tracked Google Drive files, at the same cycle**, when `ingest-google-drive`
  is installed and `.llm-wiki/google-drive/config.toml` lists at least one
  `[[files]]` entry. The watcher cannot read Drive (only the agent's Drive
  connector can), so when the full check has nothing new to announce from
  raw/ or mail it prints `due drive=N - run /ingest-sweep only drive`. A
  full-pass line covers Drive instead. This wakes the agent once per cycle;
  an unchanged file costs one metadata call and no report.

It checks only channels that are installed and not in `disabled`. Apple
Notes, voice memos and Otter are not polled; a full pass checks them. The
watcher prints a line only when something new appears or a check starts
failing, and nothing otherwise, so quiet checks cost no tokens. It skips its
checks while `sweep.lock` is under 30 minutes old. It keeps what it has
announced and the time of the last full check in
`.llm-wiki/ingest-sweep/watch.json`, with the Slack archives it checks
(`slack.archives`), so a restarted watcher does not repeat
itself and runs the full check when it is due, not straight away and not
never. That is what makes cycles of 30 minutes or more work across Monitor's
30-minute restarts. An item that waits on the user is announced once; the
pending questions carry it from there. Refreshes started by the watcher keep
successful refresh logs for 1 day instead of 7, because a 2-minute check
writes one log per archive per check. Only one watcher runs per wiki: it
holds `watch.pid`, and a second one prints `watcher already running (pid N)`
and exits. A stale `watch.pid` (its process gone) is replaced.

**In Claude Code**, start it with the Monitor tool, from the wiki root:

- command: `python3 {skill_dir}/ingest_watch.py --interval <interval>`
- description: `ingest-sweep watcher`
- timeout: the maximum, 30 minutes (`timeout_ms: 1800000`)

Then:

1. **On a watcher line**, run the pass it names. The pass holds `sweep.lock`,
   so the watcher stands aside while it runs. A line with `ERRORS:` is
   reported to the user like any failed channel; it is never "nothing new".
   - `... - run /ingest-sweep only slack`: a Slack-only pass. Run Step 0,
     Step 5 and Step 6 (Finish) only: ingest the new messages, handle
     replies, then finish as usual. Do not run
     raw/, mail, Apple Notes, voice or Otter; they wait for the user's cycle.
     Replies are answered from the wiki as it stands after the last full
     pass.
   - `... - run /ingest-sweep only drive`: Step 0, Step 4b and Step 6 only.
     If no tracked file changed, the pass ends silently: no report, ledger
     entry, log entry or commit. An unavailable connector is still reported.
   - `... - run /ingest-sweep`: a full pass over every channel, Slack last.
   - `watcher already running (pid N)`: another watcher already covers this
     wiki. Do not start one; tell the user the pid if it is not your own.

   The monitor stays armed after a line. Never restart it after an event;
   restart only on expiry.
2. **On the monitor's expiry notice**, start the watcher again with the same
   command, unless the user stopped it. Monitor ends every watch after at
   most 30 minutes, so this happens about twice an hour. Do not run a sweep
   for it, and say nothing, or one word ("re-armed"). Give a short status
   (last pass, open questions) only every few hours or when asked.
3. **`/ingest-sweep stop`**: stop the monitor (TaskStop with its task ID) and
   do not restart it. Confirm that it stopped.

When starting it, tell the user that Slack is checked every 2 minutes and
the other channels every `<interval>`, that the watcher ends with the
session, and how to stop it. Also say that each 30-minute restart costs one
short agent turn (about 48 a day, overnight included), so `/ingest-sweep
stop` is worth using when the watcher is not needed.

**Agents without a background monitor** (for example Codex): run one pass
and say that recurring sweeps need a background watcher this agent does not
have. Offer the agent's own scheduler only if the user asks for it, and say
that every scheduled pass then costs a full sweep even when nothing is new.

To test the watcher by hand: `python3 {skill_dir}/ingest_watch.py --once`
prints a line only if something new (or failing) changed since its last
check.

## Step 0 - Lock, load and discover

1. **Lock.** If `.llm-wiki/ingest-sweep/sweep.lock` exists and its
   `started_at` is less than 30 minutes old, report "previous sweep still
   running (started HH:MM by <agent>)" and stop. If it is older, report
   "stale sweep lock removed" and continue. Write the lock as one JSON line:
   `{"started_at": "<UTC>", "agent": "<agent and session>"}`. Remove it at
   the end of every path, including failures.
2. **Rules.** Read `CLAUDE.md` or `AGENT.md` (Domain, Ingest Workflow, Git
   Procedure) and any memory notes about ingest: senders, folders, document
   series, other projects, noise. Read `{skill_dir}/config.toml` and
   `.llm-wiki/ingest-sweep/rules.toml`, merging their rule lists.
3. **Pending questions.** Read `pending.jsonl`. An entry without
   `answered_at` is open. Do not ask it again (see "Pending questions").
4. **Discover channels.** A channel runs only when its skill is installed
   (a folder under `{skills_root}` whose `SKILL.md` has that `name:`; the
   folder name can differ) and usable (its required config
   exists and its read-only check passes). A channel that fails the check is
   reported as `unavailable: <reason>` and skipped; the rest still run.
   `disabled` in config removes a channel. Config never adds a channel whose
   skill is missing.

   A config that still holds template placeholders (`your-username`,
   `Your Name`, `example.com` paths) means setup was never finished. Report
   `unavailable: not configured (template placeholder)` rather than "folder
   missing", and suggest the one-line fix: add the channel to `disabled` in
   `config.toml` (for example `disabled = ["voice"]`), or run setup for it.

   | Order | Channel | Skill | Usable when |
   |---|---|---|---|
   | 1 | raw | `scan-raw` | `python3 scripts/wiki/ingest_guard.py audit` runs |
   | 2 | mail | `ingest-mail` | `config.toml` exists and `scan_mail.py preflight` passes |
   | 3 | apple-notes | `ingest-apple-notes` | `config.toml` exists and `scan_notes.py preflight` passes |
   | 4 | voice | `ingest-voice` (template folder `ingest-just-record`) | `config.md` names a recordings folder that exists |
   | 5 | otter | `ingest-otter-transcript` | `[otter] poll = true` in config and `OTTER_API_KEY` is set |
   | 6 | drive | `ingest-google-drive` | `.llm-wiki/google-drive/config.toml` lists at least one `[[files]]` entry and its Drive connector preflight passes |
   | last | slack | `ingest-slack` + `refresh-slack` (+ `send-slack` for replies) | a `slackdump.sqlite` exists under `raw/Slack/` (any depth) and the refresh succeeds |

   When the Drive connector is missing or signed out, report
   `unavailable: drive (no Google Drive connector — see /ingest-google-drive)`
   as one line (not one per file), the first time in a session like any
   unavailable channel. Later `only drive` passes in that session end
   silently until the connector is back.

   **Slack always runs last.** It is where people ask the bot questions, so
   it must see a wiki that already holds this pass's new files and mail.
   Raw goes first because it is local and cheap, and attachments and
   transcripts often land there too.

   Skills that work only on a given input (`ingest-youtube` needs a URL,
   `defuddle` needs a page) have nothing to poll. List them once as "on
   request only". Never invent inputs for them. Another installed `ingest-*`
   skill is polled only if its `SKILL.md` documents a non-interactive scan
   command; otherwise it is listed as "on request only".

## Step 1 - raw/

1. Run `python3 scripts/wiki/ingest_guard.py audit`. Keep the `new` files,
   and drop `raw/Slack/` (handled in Step 5), `raw/assets/`, and files
   already in an open pending question (unless it is a failed capture that
   has since been re-saved; see below).
2. Route each file, following `scan-raw` and the wiki's Ingest Workflow:
   - **Noise** (matches `[raw] noise_globs`, is empty, or the guard reports a
     byte-identical duplicate): `ingest_guard.py skip <path> --reason "<why>"`.
   - **Likely failed capture** (under about 200 bytes and holding only a
     title line, such as a saved article with no body): neither ingest nor
     skip it. Report it once, as a pending question ("raw/Articles/x.md
     looks like a failed capture: re-save it, or skip?"). When a later pass
     finds the file re-saved with a body, answer that question as
     `re-saved` and route the file normally.
   - **Moved file** (same hash as an ingested record, new path): repoint the
     existing source page and the pages citing the old path. Do not create a
     new page.
   - **New version of an ingested source** (the guard reports a possible
     version, or the name follows a known series): follow the wiki's rules for
     versions and supersession.
   - **Clearly in scope:** the standard Ingest Workflow, ending with
     `ingest_guard.py record`.
   - **Otherwise:** a pending question (path, size, best guess, options:
     ingest / skip / ignore this folder).

## Step 2 - Mail (ingest-mail)

Use `{skills_root}/ingest-mail/scan_mail.py` with `--skill-dir
{skills_root}/ingest-mail`.

1. Run `open`. Every open `ambiguous` message must have an open pending
   question. Add one for any that lacks it (for example, one recorded before
   this skill was installed).
2. Run `scan --include-messages --limit {scan_limit}`. If there are no
   candidates, go to the next channel. Judge each candidate from
   `message.headers`, `message.body_text` (decoded and trimmed; see
   `body_truncated`) and `message.attachments`. Do not add
   `--include-raw`; the triage never needs the raw source.
3. Run `decisions-template` and set each row:
   - **yes:** in scope, meaning the message carries a durable claim,
     decision, document, counterparty interaction or instruction about the
     wiki's Domain. A message that is only partly in scope is still `yes`.
   - **no:** noise. It matches `[mail] noise_senders`, `noise_subjects` or
     `other_projects`, or it is a newsletter, marketing, a receipt, an
     auto-reply, or a calendar invite with no content.
   - **ambiguous:** only when "Deciding vs. asking" gives no basis. Add a
     pending question with the subject, sender, a one-line summary and the
     options (ingest / ignore / ignore this sender).
4. Run `export-approved`, then the standard Ingest Workflow for each raw
   file.
5. Run `finalize` with **all** rows, `ambiguous` included. `scan` then stops
   offering an ambiguous message every pass, and `open` keeps listing it
   until it is answered.
6. **File ingested mail.** If the mail skill has `project_folder` set and
   moves are authorized, run `move-approved --decisions <file> --confirm`
   for the `yes` rows, and record each `old folder:id → new folder:id` in
   the ledger. A move without a confirmed new ID is recorded as unconfirmed;
   never guess an ID. If moves are not authorized, add one pending question:
   "Move N ingested message(s) to {project_folder}? Say 'always' to
   authorize future moves."

## Step 3 - Apple Notes and voice memos

Run each usable channel through its own skill, with the same yes / no /
ambiguous triage as mail, and follow that skill's rules on what qualifies.

- **Apple Notes** has scan, decisions and finalize commands, like mail.
- **Voice memos** (`ingest-voice`) have no scan command. Follow its steps:
  list the recordings folder, skip the file names already in its
  `processed.txt`, transcribe and evaluate the rest, then append them to
  `processed.txt`. Skip its own commit step; the sweep commits once at the
  end (Step 6).

## Step 4 - Otter (only when enabled)

Otter is polled only when `[otter] poll = true`. List recent conversations
with the helper's `--list` mode, check each against the guard, and ingest
transcripts only, never Otter's own summaries. When polling is off, Otter
stays on request only.

## Step 4b - Tracked Google Drive files

Run the `ingest-google-drive` workflow for every tracked file, following
`{skills_root}/ingest-google-drive/SKILL.md`: preflight, then for each file
its metadata and `drive_track.py seen`. An unchanged file stops there. A
changed file is compared with its last read, and its summary page is updated,
superseded or deprecated as that skill says. Record one `drive_changed`
ledger entry per changed file, with the page, a one-sentence `about`, and
that skill's action (`summarized`, `updated`, `superseded`, `deprecated`) in
`detail`. Skip its own commit step; the sweep commits once (Step 6).

A sweep is read-only on Drive: it never writes to a Drive file, whatever the
file's `access`. Writes happen only when the user asks, through
`/ingest-google-drive`.

## Step 5 - Slack (last in a full pass)

In a full pass, Slack runs last, so questions are answered from a wiki that
already holds this pass's sources. A Slack-only pass from the watcher runs
this step alone.

For each archive under `raw/Slack/`, meaning each folder holding a
`slackdump.sqlite`, at any depth (for example
`raw/Slack/<channel>/slackdump_20260101_120000/`):

1. Run `refresh_slack.sh <archive>` from the installed `refresh-slack`
   skill (`{skills_root}/refresh-slack/`). If an older copy also sits inside
   `{skills_root}/ingest-slack/refresh-slack/`, do not run it; it is no longer
   updated. Report it once so the user can remove it by re-running setup.
   - On "another refresh is already running", skip this archive for this
     pass and say so. That is a concurrent refresh, not a failure.
   - On any other failure, report it and skip the archive. A failed refresh
     is never "nothing new".
   - If `latest.json` shows a successful refresh within the last few minutes,
     you may reuse it instead of refreshing again. Never assume the watcher
     refreshed: first read `completed_at` in
     `.llm-wiki/slack/<archive folder name>/refresh/latest.json`. If it is
     older than a few minutes, refresh, and report the stale timestamp when
     a watcher is running.
2. Run `slack_ingest.py inspect --database <archive>/slackdump.sqlite`.
   If it fails (not a Slackdump database, missing tables, unreadable file),
   report it and skip the archive. Its output names the archive's channel;
   use that to decide whether the replies in item 5 apply to this archive.
3. Run `slack_ingest.py threads --no-prompt --database
   <archive>/slackdump.sqlite --format json`.
4. **Ingest first, answer second.** Ingest every new thread group (one
   source page per group, then `record`) before drafting any reply. A later
   message in the same pass may already answer an earlier one.
   - Bot posts are skipped by rule, so they are not candidates. Read them in
     each candidate's `context`. When a candidate has `likely_reply_to`,
     decide whether it answers that bot post. If it does, cite the bot post
     on the reply's page, as `ingest-slack` describes.
   - Never combine standalone messages. If adjacent messages look like one
     conversation, ingest them separately and add a pending question offering
     to combine them.
5. **Replies** (only if `send-slack` is installed and configured). Run
   `slack_send.py candidates --database <archive>/slackdump.sqlite`, for
   the same archive as step 3. Pass that `--database` to every
   `slack_send.py` call, so replies always go against the archive that was
   just refreshed. Run this step only for the archive of send-slack's
   configured channel; for other archives, skip it. For each unanswered
   message to the bot, first decide what it needs:
   - **A skill request** ("@bot /today", "@bot today"): it asks the bot to run
     a skill whose output is for the channel (`/today`, or any skill whose
     `SKILL.md` says it posts top-level). Run that skill and post its output
     the way that skill says, as a top-level post that records the request:
     `slack_send.py post --top-level --answers <message_ts> --label "<skill>
     for <asker>, request ts <message_ts>" --message '<text>' --confirm`
     (`--answers` works only with `--top-level`). `--answers` marks the request
     answered, so `candidates` stops listing it. Posting needs the same
     authorization as a reply (below); without it, the output becomes a
     pending question with the exact draft. Never answer a skill request in
     its thread.
   - **A question**: a thread reply, as below.
   - **Nothing to answer** (a setup or test message, a thank-you, a statement,
     a reply that answers the bot's own question and was already ingested):
     `slack_send.py dismiss --database <archive>/slackdump.sqlite
     --message-ts <ts> --reason "<why>"`, and a `dismissed` ledger entry.
     `candidates` stops listing it. Dismissing needs no authorization; it
     posts nothing.

   For a question:
   - Answer from the wiki only, including what this pass ingested. Give facts
     that change over time with their source and as-of date ("As of the
     January 14 status page…"). A question about a file tracked by
     `ingest-google-drive` is answered from a live read of that file (this
     pass's read, or a new one), stamped with its `modifiedTime` ("as of the
     tracker saved 12:30 today"), not from its summary page alone.
   - Before saying the wiki doesn't know, read anything the asker attached.
     If the wiki sits inside a larger project folder, also look in the
     project's folders that are not linked into `raw/` (the folders
     `link_raw_sources.sh` would link). A file found there is not yet a
     source: name it in the reply ("the latest budget, v5, is in Finance/ but
     not yet in the wiki"), do not answer from its contents, and add a
     pending question offering to link and ingest it. If the question is
     still unanswerable, say so and name what would settle it.
   - Sign each reply with the Slack sign-off from the `Briefings` section of
     `CLAUDE.md` or `AGENT.md`, if one is set. Mention people the way
     `send-slack` describes: a one-word `@handle`, or `<@USERID>` for anyone
     whose name is more than one word.
   - If replies are authorized (`[slack] auto_reply = true`, or the user
     said so when starting the sweep), send it with `slack_send.py send
     --database <archive>/slackdump.sqlite --message-ts <ts> --message
     '<text>' --confirm`, log a `query` entry in
     `wiki/log.md`, and record it in the ledger.
   - Otherwise add a pending question with the exact draft, so the user can
     approve it.
   - A question in any other channel is never answered. Add a pending
     question instead.
   - When the user asks for a reply in a thread that is not a candidate (for
     example a message that does not mention the bot), use `slack_send.py
     post --message-ts <ts>`. It marks nothing answered.

## Deciding vs. asking

Ask only when the evidence does not decide. Before adding a question, check:

1. **Memory.** Is there a note about this kind of item (a sender, a folder, a
   document series, another project)?
2. **The wiki.** Are the sender, counterparty, series or topic already on
   entity or source pages? Has a similar item been ingested or recorded as
   noise before (ingest manifest, mail state, Slack decisions)?
3. **The ledger.** Was a similar item decided in an earlier sweep?

If any of these points one way, decide that way and put the basis in the
ledger entry's `detail`. The user can reverse it, and a reversal becomes a
precedent too. Queue a question only when nothing points either way, or when
the action is irreversible and outside the standing authorization.

When the user answers, save the answer as a rule so the same kind of item is
not asked again: an entry in `.llm-wiki/ingest-sweep/rules.toml`
(`noise_senders`, `noise_subjects`, `noise_globs`, `other_projects`), an
`ingest_guard.py ignore-path`, a Slack skip rule, or a memory note. Early in
a project, with little memory, expect more questions. That is correct, and
the number should fall as rules build up.

**Rules the agent adds on its own.** The agent may add a rule without being
asked only for an exact sender address already recorded as noise at least
twice (`daily@newsletter.example.com`, never `*@newsletter.example.com`).
Any broader pattern (a domain, a wildcard subject, a glob, another project)
becomes a pending question. Every rule added, by the user's answer or on the
agent's own, goes in `rules.toml` with a comment naming its origin
(`# added by sweep 2026-01-15: recorded as noise 3 times`), is logged as
its own `rule_added` ledger entry, and is named in that sweep's report
("Added noise rule: daily@newsletter.example.com"). Never write rule lists
to `config.toml`; it is not committed.

**Mixed content.** A file or message with real information among noise is
ingested. Its source page covers the useful part, and the noise is left out
or noted in one line ("the remaining 40 pages are generic boilerplate").
Only an item that is noise throughout is recorded as noise.

## Pending questions

`pending.jsonl` holds one JSON object per line:

```json
{"id":"q-2026-01-15-001","asked_at":"2026-01-15T15:58:10Z","channel":"mail",
 "item":"Re: Q4 numbers","ref":{"account":"work","folder":"INBOX","envelope_id":"1043"},
 "question":"Ingest, ignore, or ignore this sender?","options":["ingest","ignore","ignore sender"]}
```

- Ask each question once, in the report of the sweep that added it. After
  that, the report shows only a count ("2 questions still open").
- To answer an entry, append a new line with the same `id` plus
  `answered_at` and `answer`. Never rewrite earlier lines. The latest line
  for an `id` is its current state.
- Apply the answer through the owning skill (ingest, guard `skip` or
  `ignore-path`, mail `finalize` with the new decision, Slack `skip`, an
  approved reply, a combine). After combining Slack pages, run
  `slack_ingest.py repoint --database <archive>/slackdump.sqlite
  --message-ts <ts> --source-path wiki/sources/<new page>.md [--channel-id
  <id>]` for each combined message, so its record points at the surviving
  page. Then record it in the ledger as
  `answered_question`.
- **Expiry.** A question unanswered for `expire_questions_after_days`
  (default 14; `0` never expires) is closed as do-not-ingest through the
  owning skill (mail `no`, guard `skip`, Slack permanent skip) with the
  reason "unanswered N days". It is recorded in the ledger as `expired`, and
  the next report names it once.
- If the wiki defines a daily briefing, open questions belong there, not in
  every sweep report (see "With /today").

## Ledger

Append one JSON line to `.llm-wiki/ingest-sweep/ledger.jsonl` for every
action, when it happens:

```json
{"at":"2026-01-15T15:58:10Z","sweep":"2026-01-15T15:55:02Z","channel":"mail",
 "action":"ingested","item":"Draft project plan","from":"A. Sender","date":"2026-01-14",
 "page":"wiki/sources/summary-email-draft-project-plan-2026-01-14.md",
 "about":"Sends the draft plan for review and asks for owners for three milestones"}
{"at":"2026-01-15T15:58:40Z","sweep":"2026-01-15T15:55:02Z","channel":"mail",
 "action":"moved","item":"Draft project plan","detail":"INBOX:1042 → Project:36"}
```

Actions: `ingested`, `repointed`, `superseded`, `moved`, `replied`, `noise`,
`dismissed` (a Slack mention that needs no reply), `drive_changed` (a
tracked Drive file changed; see Step 4b), `rule_added`,
`queued_question`, `answered_question`, `expired`, `channel_unavailable`,
`error`.

- `sweep` is the start time of the pass, so its actions can be grouped.
- `about` is one sentence on what the item says, written at ingest time, so
  a rundown never has to re-read the source.
- `detail` holds the basis of a decision made without asking.
- A pass with nothing to do writes nothing.

## Rundown

For "what did you ingest?" or `/ingest-sweep rundown`, read the ledger for
the window asked for. The default is since the user's last message before the
sweep started, or else today. Group by channel, in sweep order:

- **Ingested:** one line per item: what it is, who it is from, what it says
  (`about`), a link to its page, and any follow-up (moved, superseded an
  earlier version).
- **Replies posted:** who asked, the question, and the gist of the answer.
- **Noise:** a count per channel; list subjects only when asked.
- **Open questions:** whatever is still pending.

Answer from the ledger and the linked pages. Do not rescan. Log the rundown
as a `query` entry in `wiki/log.md`.

If the ledger is missing, rebuild what you can from durable records:
`wiki/log.md` and `git log` for ingests, `send-slack-manifest.jsonl` for bot
posts, mail `state.jsonl` (`moved_from`) for moves, and guard skips, mail
`no` records and Slack decisions for noise. Say that the rundown was
rebuilt, and that noise shows as counts only.

## Step 6 - Finish

1. If any wiki page changed, run `python3 scripts/wiki/check_supersession.py`,
   `python3 scripts/wiki/check_source_links.py` and, if this pass created a
   page, `python3 scripts/wiki/check_page_names.py`. Fix only unambiguous
   issues; report the rest. Never rename a page during a sweep; a shared name
   becomes a pending question.
2. Commit only when a wiki page, tracked ingest state or `rules.toml`
   changed. A pass with
   nothing new makes no commit and no `wiki/log.md` entry. Follow the wiki's
   Git Procedure: one commit per pass, with a message naming each ingested
   item. Stage `.llm-wiki/ingest-sweep/rules.toml` when this pass added a
   rule; never stage anything else in `.llm-wiki/ingest-sweep/`. Stage
   `.llm-wiki/google-drive/state.jsonl` when Step 4b recorded a change; never
   its `cache/`.
3. If recall is configured, run its index update once.
4. Remove `sweep.lock`.

## Report

Nothing new and no new questions: one line naming the channels swept.

    nothing new (raw, mail, slack) · 2 questions still open

Report an unavailable channel the first time in a session, not on every pass.

Otherwise, at most one line per item, in sweep order:

    Raw: status page v4, 3 new action items (supersedes v3)
    Mail: ingested 1 (Draft project plan); 8 noise; moved 1 to Project
    Drive: project tracker (saved 12:30): 2 status changes, 1 row added; summary updated
    Slack: ingested 1, B. Member: will review the plan this afternoon
    Replies: answered B. Member in thread 1700000000.000100 ("is the plan logged?")
    Added noise rule: daily@newsletter.example.com (recorded as noise 3 times)
    Questions for you (new):
      1. Mail "Re: Q4 numbers" from x@example.com: ingest, ignore, or ignore sender?

## With /today

`/today` reads the wiki as it is. To have it sweep first, add a line to the
wiki's agent instructions, such as "Before `/today`, run `/ingest-sweep`
once." `/today` Step 0 runs whatever step the instructions name. If a sweep
finished within the last few minutes, `/today` can skip it and say "swept at
HH:MM". `/today` builds its "Ingested since last briefing" block from `wiki/log.md`
and the ledger, and lists the open questions from `pending.jsonl` in its
terminal briefing. Open questions never go into the Slack version.

## Optional config and rules

Every key is optional. Discovery decides what runs; config only narrows or
tunes it. Settings for this machine go in `{skill_dir}/config.toml` (see
`config.example.toml`):

```toml
disabled = []                    # channels to skip, e.g. ["apple-notes"]
expire_questions_after_days = 14 # 0 keeps open questions forever

[mail]
scan_limit = 25
auto_move = false                # move ingested mail to project_folder without asking

[otter]
poll = false

[slack]
auto_reply = false               # post answers to bot mentions without asking
check_interval = "2m"            # how often the watcher checks Slack
```

`auto_reply = true` lets the sweep decide to post, but Claude Code may still
ask for permission on each `slack_send.py` call. For unattended replies,
accept the project permission rule for `send-slack` that setup offers; the
skill's own preview and `--confirm` stay the safeguard.

This wiki's rule lists go in `.llm-wiki/ingest-sweep/rules.toml`, which is
committed, so they survive a reinstall and reach other machines and
colleagues. Create it when the first rule is saved:

```toml
[raw]
noise_globs = ["**/~$*", "**/.DS_Store", "**/*.tmp"]

[mail]
noise_senders = []               # exact addresses; patterns only with the user's answer
noise_subjects = []              # e.g. ["Meeting Summary for *"]
other_projects = []              # names that mark mail for a different project
```

The watcher and the sweep read both files and merge the lists. Lists left
in an older `config.toml` still apply; move them to `rules.toml` when
convenient. Any other key in `rules.toml` is ignored and reported.

## Safety rules

- Every action goes in the ledger. If it is not in the ledger, it did not
  happen.
- Post only through `send-slack`, to its configured channel, and only replies
  the user authorized. Never use Slack OAuth or the Web API.
- Never modify `raw/` or Slack archives. In the mailbox, only move ingested
  messages to the configured project folder, and only when authorized. Never
  delete, flag, or change read state.
- Never decide an item that is still ambiguous after "Deciding vs. asking".
  Never ask a question twice, or one an earlier answer already settles.
- Never combine standalone Slack messages without the user.
- Never answer a Slack question before this pass's source channels have been
  ingested.
- A failed or unavailable channel is reported, never treated as "nothing
  new".
- Stop and report on malformed state, manifests or config. Do not fall back
  to a directory listing.
