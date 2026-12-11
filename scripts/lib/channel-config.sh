# Shared by the Codex and Claude installers: after installing optional skills,
# list ingest channels that are installed but not configured yet. Such a
# channel is reported as unavailable on every sweep until it is configured.

# channel_config_problem SKILL_DIR NAME
# Prints why the installed skill in SKILL_DIR is not configured, or nothing.
channel_config_problem() {
  local dir="$1" name="$2"
  case "$name" in
    ingest-just-record|ingest-voice)
      if [ ! -f "$dir/config.md" ]; then
        printf 'no config.md'
      elif grep -qE 'your-username|"Your Name"' "$dir/config.md"; then
        printf 'config.md still has template placeholders (recordings folder, speaker name)'
      fi
      ;;
    ingest-apple-notes|ingest-mail)
      if [ ! -f "$dir/config.toml" ]; then
        printf 'no config.toml (copy config.example.toml and edit it)'
      elif grep -q 'your-wiki-name' "$dir/config.toml"; then
        printf 'config.toml still has template placeholders (wiki name)'
      fi
      ;;
    send-slack)
      local env_file="$repo_root/.llm-wiki/slack/send-slack.env"
      if [ ! -f "$env_file" ] || ! grep -qE '^SLACK_WEBHOOK_URL=.+' "$env_file"; then
        printf '.llm-wiki/slack/send-slack.env has no webhook URL yet'
      fi
      ;;
    ingest-google-drive)
      local drive_config="$repo_root/.llm-wiki/google-drive/config.toml"
      if [ ! -f "$drive_config" ]; then
        printf 'no tracked Drive files yet (.llm-wiki/google-drive/config.toml); add one with /ingest-google-drive add <link>'
      elif ! grep -qE '^[[:space:]]*\[\[files\]\]' "$drive_config"; then
        printf '.llm-wiki/google-drive/config.toml lists no [[files]]; add one with /ingest-google-drive add <link>'
      fi
      ;;
  esac
}

# report_unconfigured_channels TARGET_SKILLS_DIR
report_unconfigured_channels() {
  local target="$1" name problem
  local -a lines=()
  for name in ingest-mail ingest-apple-notes ingest-just-record ingest-voice ingest-google-drive send-slack; do
    [ -f "$target/$name/SKILL.md" ] || continue
    problem="$(channel_config_problem "$target/$name" "$name")"
    [ -n "$problem" ] || continue
    lines+=("  ${target#"$repo_root"/}/$name: $problem")
  done
  [ "${#lines[@]}" -gt 0 ] || return 0
  printf '\nThese installed skills still need configuring before they can run:\n'
  printf '%s\n' "${lines[@]}"
  if [ -f "$target/ingest-sweep/SKILL.md" ]; then
    printf 'Until then ingest-sweep reports them as unavailable. To stop that, add the\n'
    printf 'channel to "disabled" in %s/ingest-sweep/config.toml.\n' "${target#"$repo_root"/}"
  fi
}
