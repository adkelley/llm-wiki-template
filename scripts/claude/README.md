# Claude Code Setup

If you use Claude Code, this setup script helps configure the repository for a Claude-based LLM wiki workflow.

Run:

```bash
scripts/claude/setup.sh
```

## What the script does

The script can:

1. create `.claude/`
2. create `.claude/skills/`
3. create `.claude/memory/`
4. create `.claude/settings.local.json` with the following configuration:

```json
{
  "autoMemoryDirectory": ".claude/memory"
}
```

5. copy `scripts/claude/CLAUDE.md` to `CLAUDE.md` in the repository root, or
   update it when `CLAUDE.md` still matches the last installed template hash
6. optionally install Claude-specific skills into `.claude/skills/`

The generated `.claude/settings.local.json` tells Claude Code to store repository-specific auto-memory in `.claude/memory` inside the project, rather than in Claude Code’s default global memory location.

When `send-slack` is installed, setup offers to add two project permission
rules to `.claude/settings.json`, so a post you already approved in the
conversation is not blocked by a second permission check:

```json
{
  "permissions": {
    "allow": [
      "Bash(python3 .claude/skills/send-slack/slack_send.py send *)",
      "Bash(python3 .claude/skills/send-slack/slack_send.py post *)"
    ]
  }
}
```

The skill still previews every message and waits for your approval. Setup
merges the rules into an existing file without changing anything else in it,
and adds nothing unless you say yes. If the file is not valid JSON, setup
leaves it alone and prints the rules to add by hand. To keep the rules
personal rather than shared with everyone who uses the wiki, put them in
`.claude/settings.local.json` instead.

When `ingest-google-drive` is installed, setup offers, default yes, project
deny rules in `.claude/settings.json` for the Google Drive tools the skill never
uses:

```json
{
  "permissions": {
    "deny": [
      "mcp__claude_ai_Google_Drive__trash_file",
      "mcp__claude_ai_Google_Drive__share_file",
      "mcp__claude_ai_Google_Drive__copy_file",
      "mcp__claude_ai_Google_Drive__create_file",
      "mcp__claude_ai_Google_Drive__request_access"
    ]
  }
}
```

Deny rules apply to the whole project, not only to the skill: no task in this
wiki can trash, share, copy or create Drive files, or request access, while they
are there. To allow those tools again, delete the lines from `permissions.deny`.
The rules are merged the same way as the send-slack rules, and setup does not
ask again once they are in `.claude/settings.json` or
`.claude/settings.local.json`. Setup also ignores `.llm-wiki/google-drive/cache/`
and prints how to connect Google Drive: in claude.ai, Settings → Connectors →
Google Drive → Connect (on Team or Enterprise plans an Owner adds the connector
first), then restart Claude Code and check that `/mcp` lists Google Drive.

The installer copies optional skills into your active Claude environment. It does not remove them from the source directory.
Template hashes are tracked in `.llm-wiki/template-manifest.jsonl` so local
edits to `CLAUDE.md` are preserved.

## Optional skills

Shared optional skills are available under `scripts/optional-skills/`.

During setup, you can choose to:

- install new optional skills into `.claude/skills/`
- update existing optional skills by synchronizing maintained files while
  preserving local configuration and state
- review all optional skills before deciding whether to install or update each one
- skip optional skill installation and updates entirely

When updating an existing skill, the setup script preserves files such as
`config.md`, `config.toml`, `state.jsonl`, and `last_scan.txt`.

See the [optional-skills catalog](../README.md#available-skills) for the current
list and dependency notes.

## After setup

After running the script, review and customize `CLAUDE.md` for your workflow.

In particular, make sure to update the `Domain` section so it reflects the subject area of your wiki.

## Upgrading an existing wiki

The generated `CLAUDE.md` uses the current wiki schema and directory structure.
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

## Notes

- The repository should already be initialized as a Git repository.
- Existing files are preserved where possible.
- The setup script is meant to save time, but you should still review generated configuration files before committing them.
