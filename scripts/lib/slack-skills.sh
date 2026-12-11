# Shared by the Codex and Claude optional-skill installers.
source "$(dirname "${BASH_SOURCE[0]}")/gitignore.sh"
slack_skill_names=(ingest-slack refresh-slack slackdump slackdump-source slackdump-sqlite3)

# Paths under .llm-wiki/slack/ that must stay out of Git. Refresh logs and
# latest.json are regenerated on every refresh (.llm-wiki/slack/refresh/ is
# where older refresh-slack versions wrote them); send-slack.env holds the
# webhook secret. Manifests, decisions.jsonl and rules.jsonl stay tracked.
slack_gitignore_patterns=(".llm-wiki/slack/*/refresh/" ".llm-wiki/slack/refresh/" ".llm-wiki/slack/send-slack.env")
slack_send_env=".llm-wiki/slack/send-slack.env"

slack_gitignore_checked=false

ensure_slack_gitignore() {
  local last_commit
  # Setup can reach this more than once (the Slack bundle, then send-slack's
  # prerequisite check); check tracked files only once per run.
  [ "$slack_gitignore_checked" = true ] && return 0
  slack_gitignore_checked=true
  ensure_gitignore_patterns "LLM Wiki Slack: regenerable refresh logs and the webhook secret" \
    "${slack_gitignore_patterns[@]}"

  git -C "$repo_root" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  # A webhook URL that was ever committed stays in history even once the file
  # is untracked, so anyone with the repository can still post with it.
  last_commit="$(git -C "$repo_root" log --all --format=%h -1 -- "$slack_send_env" 2>/dev/null || true)"
  if [ -n "$last_commit" ]; then
    printf 'Warning: %s has been committed to Git (latest in commit %s).\n' "$slack_send_env" "$last_commit" >&2
    printf '  It holds the webhook URL, which stays in history after the file is untracked.\n' >&2
    printf '  Regenerate the webhook in Slack and put the new URL in the file.\n' >&2
  fi
  offer_untrack_ignored ':(glob).llm-wiki/slack/*/refresh/**' .llm-wiki/slack/refresh "$slack_send_env"
}

# Older installers copied refresh-slack and the slackdump skills into the
# installed ingest-slack folder as well. Updates now exclude those folders, so
# a nested copy goes stale while schedules or notes may still run it.
remove_nested_slack_copies() {
  local target_root="$1" child nested
  local -a outdated=() orphaned=()
  for child in "${slack_skill_names[@]:1}"; do
    nested="$target_root/ingest-slack/$child"
    [ -d "$nested" ] || continue
    if [ -f "$target_root/$child/SKILL.md" ]; then
      outdated+=("$child")
    else
      orphaned+=("$child")
    fi
  done
  [ "${#outdated[@]}" -gt 0 ] || [ "${#orphaned[@]}" -gt 0 ] || return 0

  printf 'Found outdated copies of Slack skills inside %s/ingest-slack/:\n' "${target_root#"$repo_root"/}"
  for child in "${outdated[@]}"; do
    printf '  %s (the current copy is %s/%s)\n' "$child" "${target_root#"$repo_root"/}" "$child"
  done
  for child in "${orphaned[@]}"; do
    printf '  %s (kept: no current copy is installed)\n' "$child"
  done
  [ "${#outdated[@]}" -gt 0 ] || return 0
  printf '  Setup no longer updates these nested copies.\n'
  if yes_no_prompt "Remove the ${#outdated[@]} outdated nested copies?"; then
    for child in "${outdated[@]}"; do
      rm -rf -- "$target_root/ingest-slack/$child"
    done
    printf 'Removed them. Point any schedule or note that ran one at the current copy.\n'
  else
    printf '  Kept them. Anything that runs them still gets the old version.\n'
  fi
}

install_slack_archive_skills() {
  local source_root="$1" target_root="$2" mode="$3"
  local name source target
  local -a missing=()
  for name in "${slack_skill_names[@]}"; do
    if [ ! -f "$target_root/$name/SKILL.md" ]; then
      missing+=("$name")
    fi
  done

  if [ "$mode" = prerequisite ]; then
    if [ "${#missing[@]}" -eq 0 ]; then
      remove_nested_slack_copies "$target_root"
      ensure_slack_gitignore
      return 0
    fi
    printf 'Missing Slack archive skills: %s\n' "${missing[*]}"
    yes_no_prompt "Install the missing Slack archive skills and continue with send-slack?" || return 1
  fi

  for name in "${slack_skill_names[@]}"; do
    target="$target_root/$name"
    if [ "$mode" = prerequisite ] && [ -f "$target/SKILL.md" ]; then continue; fi
    source="$source_root/$name"
    if [ "$name" = ingest-slack ]; then source="$source_root"; fi
    if [ ! -f "$source/SKILL.md" ]; then
      printf 'Missing Slack skill template: %s\n' "$source/SKILL.md" >&2
      return 1
    fi
    # Supporting skills get their own installation directories. Preserve local
    # files on updates, including state left by earlier installer versions.
    local -a options=(-a --exclude config.md --exclude config.toml --exclude state.jsonl
      --exclude processed.txt --exclude last_scan.txt --exclude __pycache__/ --exclude '*.pyc')
    if [ "$name" = ingest-slack ]; then
      local child
      for child in "${slack_skill_names[@]:1}"; do options+=(--exclude "/$child/"); done
    fi
    mkdir -p "$target" && rsync "${options[@]}" "$source/" "$target/" && [ -f "$target/SKILL.md" ] || return 1
    printf 'Installed Slack archive skill: %s\n' "$name"
  done
  remove_nested_slack_copies "$target_root"
  ensure_slack_gitignore
}
