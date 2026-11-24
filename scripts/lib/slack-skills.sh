# Shared by the Codex and Claude optional-skill installers.
slack_skill_names=(ingest-slack refresh-slack slackdump slackdump-source slackdump-sqlite3)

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
    if [ "${#missing[@]}" -eq 0 ]; then return 0; fi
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
}
