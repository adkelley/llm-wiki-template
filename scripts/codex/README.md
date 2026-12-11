# Codex Setup

If you use Codex, this setup script helps configure the repository for a Codex-based LLM wiki workflow.

Run:

```bash
scripts/codex/setup.sh
```

## What the script does

The script can:

1. create `./skills/`
2. copy `scripts/codex/AGENT.md` to `AGENT.md` in the repository root, or
   update it when `AGENT.md` still matches the last installed template hash
3. optionally install shared optional skills into `./skills/`

The installer copies optional skills into your active Codex environment. It does not remove them from the source directory.

The `send-slack` skill may prompt Codex for approval before running its
webhook-send command. Approve the command only after reviewing the target
database, channel, and message text.

When `send-slack` is installed, setup offers to create
`.codex/rules/send-slack.rules`, a Codex rule that lets
`python3 skills/send-slack/slack_send.py send ...` and `post ...` run without
that second prompt (allowed commands run outside the sandbox, which the
webhook post needs). The skill still previews every message and waits for your
approval. Codex loads project rules only for a trusted project, and rules are
experimental in Codex. Setup never edits an existing rules file; to check the
rule, run
`codex execpolicy check --pretty --rules .codex/rules/send-slack.rules -- python3 skills/send-slack/slack_send.py post --top-level`.

When `ingest-google-drive` is installed, setup ignores
`.llm-wiki/google-drive/cache/` and prints how to connect Google Drive: run
`/plugins`, install the Google Drive plugin, authenticate and allow the Google
Drive app, then start a new session and check `/mcp`. Some plugins are not
available with API-key sign-in; a third-party Drive MCP server added with
`codex mcp add` is the alternative. Run the skill in the main session, since
subagents may not get Drive access.

The skill never trashes, shares, copies or creates Drive files, or requests
access. To enforce that in Codex too, look up the tool names with `/mcp` and
list them under `disabled_tools` for the Drive MCP server in
`~/.codex/config.toml` (or give them a per-tool `approval_mode` that asks first,
where your Codex version supports it). Setup only prints this; it writes no
Codex config.

Template hashes are tracked in `.llm-wiki/template-manifest.jsonl` so local
edits to `AGENT.md` are preserved.

## Optional skills

Shared optional skills are available under `scripts/optional-skills/`.

During setup, you can choose to:

- install new optional skills into `./skills/`
- update existing optional skills by synchronizing maintained files while
  preserving local configuration and state
- review all optional skills before deciding whether to install or update each one
- skip optional skill installation and updates entirely

When updating an existing skill, the setup script preserves files such as
`config.md`, `config.toml`, `state.jsonl`, and `last_scan.txt`.

See the [optional-skills catalog](../README.md#available-skills) for the current
list and dependency notes.

## After setup

After running the script, review and customize `AGENT.md` for your workflow.

In particular, make sure to update the `Domain` section so it reflects the subject area of your wiki.

## Upgrading an existing wiki

The generated `AGENT.md` uses the current wiki schema and directory structure.
Updating that template does not migrate existing wiki pages. Preview and apply
the migrations in numerical order:

```bash
python3 scripts/wiki/migrate_v1.py --wiki-dir wiki
python3 scripts/wiki/migrate_v1.py --wiki-dir wiki --apply
python3 scripts/wiki/migrate_v2.py --wiki-dir wiki
python3 scripts/wiki/migrate_v2.py --wiki-dir wiki --apply
```

Commit or back up the wiki first. See
[Migration of Wiki frontmatter](../README.md#migration-of-wiki-frontmatter) for
schema details, validation behavior, and JSON reporting.

## Obsidian

Obsidian is optional; the wiki is plain markdown with wikilinks. If you use [Obsidian](https://obsidian.md/) to browse it, you may want to install Obsidian-related skills and create `.obsidian/app.json`.

For that setup flow, see `scripts/obsidian/README.md`.

## Notes

- The repository should already be initialized as a Git repository.
- Existing files are preserved where possible.
- The setup script is meant to save time, but you should still review generated configuration files before committing them.
