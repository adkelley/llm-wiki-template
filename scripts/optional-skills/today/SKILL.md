---
name: today
description:
  Morning daily briefing skill for LLM-wiki users. Trigger whenever the user types "/today",
  says "good morning", "morning briefing", "what should I focus on today", or asks for daily
  priorities. Reads the wiki's index.md, log.md, and any active task/daily-note pages to
  synthesize 3 priority focuses grounded in the wiki's current state. Also trigger when the
  user asks to post today's briefing, or part of it, to Slack; the Slack format is defined here.
  Always use this skill at the start of the user's workday — do not answer conversationally
  without reading the wiki first.
---

# /today — Morning Wiki Briefing

## Purpose

Give the user a grounded morning briefing by reading their LLM-wiki and surfacing exactly
**3 priority focuses** for the day — derived from the wiki's current state, not from generic advice.

The wiki (per Karpathy's LLM-wiki pattern) is a directory of LLM-maintained markdown files:
entity pages, concept pages, a running `index.md`, and an append-only `log.md`. It is the
compiled, cross-referenced synthesis of everything the user has ingested. The `/today` skill
reads this artifact — not a to-do list app — to understand what's active, what's stale, and
where attention is needed.

---

## Workflow

### Step 0 — Run any pre-briefing step the wiki defines

If the wiki's agent instructions (`CLAUDE.md` or `AGENT.md`, usually their
`Briefings` section) name a step to run before a briefing, such as an ingest
sweep, run it once first. Run it as part of the briefing: one pass, no offer to
schedule it, and no questions that would hold up the briefing. Anything it
needs to ask goes into the briefing (for a sweep, as open questions). If it
ran within the last few minutes, skip it and say when it ran (for example
"swept at 07:52"). If the instructions name no such step, go straight to Step 1.
`/today` itself never ingests.

### Step 1 — Orient via index.md and log.md

Read these three files first. They are the entry points into the wiki.

- **hot.md**: a compressed, structured snapshot of recent context: decisions made, concepts currently under investigation, open questions, and the last few ingest/query actions.
- **index.md**: catalog of all pages with one-line summaries. Look for pages tagged or titled
  with signals like: "active", "in progress", "blocked", "pending", "draft", or dated recently.
- **log.md**: chronological record of ingests, queries, and lint passes. Parse the last 5–10
  entries to understand what has been worked on recently, what was just ingested, and what
  questions the user has been asking.

If these files don't exist or can't be found, ask the user where their wiki lives before proceeding.

---

If `.llm-wiki/ingest-sweep/pending.jsonl` exists, read it too. Each line is a
question a sweep could not settle on its own. The latest line for an `id` is
its current state, and an `id` whose latest line has no `answered_at` is open.

### Step 2 — Read Relevant Wiki Pages

Based on what index.md and log.md reveal, read the specific wiki pages that seem most active
or relevant. Look for:

- Pages updated or ingested recently (per log.md timestamps)
- Entity or concept pages with open questions, contradictions flagged, or "TODO" notes
- Any page explicitly marked as a current focus, project, or active thread
- Orphan pages or stale summaries flagged during a recent lint pass

You are reading the **compiled synthesis** — the wiki's cross-references and summaries already
reflect the accumulated context. Trust them. You don't need to re-read raw sources.

---

### Step 3 — Identify 3 Priority Focuses

Reason over what you've read. A priority focus is not a single task — it is an **area of attention**
grounded in the wiki's current state. Consider:

- **Momentum**: what was just ingested or worked on that deserves follow-through today?
- **Staleness**: what pages haven't been touched in a while but are still marked active?
- **Synthesis gaps**: where does the wiki reveal a contradiction, an open question, or a
  missing cross-reference that would be valuable to resolve?
- **Blocked threads**: what is waiting on something the user controls?

Select exactly **3** focuses. Not 2, not 4. Prioritization is the skill.

---

### Step 4 — Output the Briefing (terminal)

```
☀️ Good morning. Here's what your wiki says to focus on today:

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
① [Focus Area]
   [1–2 sentences grounded in specific wiki pages or log entries.
    Reference the page by name if relevant.]

② [Focus Area]
   [1–2 sentences grounded in specific wiki pages or log entries.]

③ [Focus Area]
   [1–2 sentences grounded in specific wiki pages or log entries.]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

📋 Also worth noting:
   • [Optional: 1–3 smaller items surfaced by the wiki — recent ingests
     to review, orphan pages to link, a question the log shows was asked
     but not yet resolved]

❓ Open questions ([N]):
   • [Only when pending.jsonl has open questions. One line each, oldest
     first: the item, the question and its options, and how many days it
     has been open. Show at most 5 and say how many more there are.]

🔍 Wiki health: [One sentence on the state of the wiki — e.g. "Log shows
   no lint pass in 3 weeks" or "Index looks current as of yesterday's ingest"]
```

Mark any open question that will expire within 2 days (see the sweep's
`expire_questions_after_days`), because an unanswered question is then closed
as do-not-ingest. Answer a question only when the user does, and record the
answer the way the `ingest-sweep` skill describes.

Keep the tone direct. This is a briefing, not a summary. Every sentence should connect
to something real in the wiki.

---

### Step 5 — Post to Slack (only when asked)

Post only when the user asks for it, or when the wiki's instructions set up a
scheduled `/today` post. Send through the `send-slack` skill as a top-level
post. Never paste the terminal template into Slack.

The top-level rule also applies when the request arrives in Slack, for example
a message that mentions the bot with "/today" or "today" and is picked up by a
sweep or by `send-slack`. Treat that message as a skill request, not a
question: run this skill, then post the briefing top-level in the channel,
never as a thread reply to the asking message. Record which message it
answers so the request is not answered again:

```
post --top-level --answers <request ts> --label "today briefing YYYY-MM-DD"
```

The request counts as the user asking to post. It is not approval of the
text: still preview and wait for approval as below, unless the wiki's
instructions pre-authorize it.

#### Slack template

The Slack version has the same structure and icons as the terminal version,
written in Slack mrkdwn:

```
:sunny: Good morning. Here's what the wiki says to focus on today:

:inbox_tray: Ingested since last briefing:
• [Optional; omit the block when empty]

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
① *[Focus title]*
[1–3 sentences or • bullets. Mention anyone who owns an action.]

② *[Focus title]*
[...]

③ *[Focus title]*
[...]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

:clipboard: Also worth noting:
• [...]

[Sign-off, if the wiki defines one]
```

- Use `*bold*` for focus titles, never `**bold**`. Slack does not render
  Markdown headings, so the circled numbers and dividers carry the structure.
- Use emoji shortcodes: `:sunny:`, `:inbox_tray:`, `:clipboard:`, `:mag:`.
- Use `•` for bullets.
- Mention people so Slack notifies them. `send-slack` turns a single-word
  `@handle` into a mention. For anyone whose name is more than one word, use
  `<@USERID>`.
- Leave out `:mag: Wiki health` by default, because lint details are
  wiki-internal. Include it only when the user asks.
- `Ingested since last briefing` lists what was ingested since the previous
  briefing (or since the previous workday, if that is unknown) that passes the
  audience cut below. Build it from both sources, because not every ingest
  goes through a sweep:
  - `wiki/log.md` ingest entries, which every ingest writes; and
  - `.llm-wiki/ingest-sweep/ledger.jsonl` `ingested` entries, if the file
    exists, for their one-line `about` text.

  List each source page once. Where both describe it, use the ledger's
  `about` line. Omit the whole block when nothing qualifies.
- End with the sign-off set in the wiki's instructions (the `Briefings`
  section of `CLAUDE.md` or `AGENT.md`, for example the bot's name). If none
  is set, add no sign-off, and say in the preview that the post is unsigned.

#### Content changes, format does not

A cut-down request ("just the items for this channel", "only the first focus",
"just the open questions") changes which items appear, never the template. Keep the greeting,
dividers, circled numbers, bold titles and icons. Renumber what remains from
①. If fewer than three focuses remain, show only those, and do not pad the list
to reach three.

#### Audience cut

A shared channel is not the user's private briefing. Choose content for the
people in that channel. If the wiki's instructions define what belongs in that
channel, follow them. Otherwise:

- **Post to Slack:** the channel's own work, such as its people, documents,
  decisions, open questions and deadlines. Also include recent ingests about
  that work, and follow-ups to the bot's own earlier posts.
- **Keep in the session:** personal items and other projects; tooling, skill
  or setup issues; wiki-internal lint and health details; counts of skipped or
  noise messages; the sweep's open questions and draft replies; and sensitive
  or speculative points (contradictions, inferences) that nobody in the
  channel has raised yet.

When a focus has both a channel part and a private part, post only the channel
part and tell the user what you held back.

#### Preview, then send

Incoming-webhook posts cannot be edited or deleted after they are sent, so the
preview is the only chance to fix content or format.

1. Show the exact Slack text, already formatted, along with the destination
   channel. Also list any items you held back from the channel.
2. Wait for explicit approval, as `send-slack` requires. A scheduled post may
   skip this only when the wiki's instructions pre-authorize it.
3. Send it with `send-slack`, for example
   `post --top-level --label "today briefing YYYY-MM-DD"`. For a request made
   in Slack, add `--answers <request ts>`.
4. If the post fails, report the failure. Do not resend a near-duplicate to
   fix the formatting of a post that already went out.

---

## Behavior Guidelines

- **Read before responding.** Never generate priorities from memory or guesswork. If the wiki
  can't be found, say so and ask where it lives.
- **Be specific.** Name pages, topics, entities from the wiki. Generic advice ("review your goals")
  is a failure mode.
- **Respect the wiki's structure.** If the user's schema distinguishes entity pages from concept
  pages from source summaries, honor those distinctions in how you describe priorities.
- **The log is a timeline.** Use it to understand recency and momentum — not just the index.
- **Don't re-derive from raw sources.** The wiki is the compiled artifact. Read the wiki, not
  the raw folder.
- **Format is part of the skill.** Every briefing, full or cut down, uses the
  template for its destination (terminal or Slack). Don't improvise a format.
- **One focus per thread.** Don't collapse two unrelated active projects into one priority to
  hit the count of 3. If there are more than 3 genuinely active threads, pick the 3 that are
  most time-sensitive or highest leverage today.

---

## Fallback: Wiki Not Found

If index.md and log.md can't be located:

```
☀️ Good morning! I couldn't find your wiki to pull from.

To give you a real briefing, could you point me to your wiki directory?
I'm looking for index.md and log.md as entry points.

If you're just getting started with an LLM-wiki, I can help you set
one up — or if your notes live somewhere else, just let me know.
```

---

## Notes on the LLM-Wiki Pattern

This skill assumes the user's wiki follows Karpathy's llm-wiki pattern:

- **Raw sources** — immutable input documents (never modified)
- **Wiki** — LLM-maintained markdown pages (index.md, log.md, entity/concept pages)
- **Schema** — a CLAUDE.md or AGENTS.md describing the wiki's conventions

The `/today` skill reads the **wiki layer only**. It does not ingest sources, update pages,
or run lint. It is a read-only morning orientation, not a maintenance operation. Its only
outward action is an approved Slack post sent through `send-slack` (Step 5).
