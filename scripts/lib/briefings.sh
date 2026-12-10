# Shared by the Codex and Claude setup scripts: the "## Briefings" settings in
# CLAUDE.md or AGENT.md that the today and ingest-sweep skills read.
#
# Each setting is one line, "- <label> <value> <!-- comment -->". A value of
# "none" (or a missing line) means the setting is off. The prompts come from
# the calling setup script (yes_no_prompt, yes_no_default_yes_prompt).

briefing_run_label="Before a briefing, run:"
briefing_signoff_label="Slack sign-off:"

# Print one Briefings value without its trailing comment, or nothing when the
# file, the section or the line is missing.
read_briefing_value() {
  local file="$1" label="$2"
  [ -f "$file" ] || return 0
  python3 - "$file" "$label" <<'PY'
import re
import sys
from pathlib import Path

path, label = Path(sys.argv[1]), sys.argv[2]
match = re.search(r"^## Briefings\n(.*?)(?=^## |\Z)", path.read_text(), re.M | re.S)
if match:
    for line in match.group(1).splitlines():
        if line.startswith("- " + label):
            value = re.sub(r"\s*<!--.*?-->\s*$", "", line[len("- " + label):])
            print(value.strip())
            break
PY
}

# Set one Briefings value, keeping the line's trailing comment.
apply_briefing_value() {
  local file="$1" label="$2" value="$3"
  python3 - "$file" "$label" "$value" <<'PY'
import re
import sys
from pathlib import Path

path, label, value = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = path.read_text()
match = re.search(r"^## Briefings\n(.*?)(?=^## |\Z)", text, re.M | re.S)
if not match:
    raise SystemExit(f"Briefings section not found in {path}")
lines = match.group(1).split("\n")
for index, line in enumerate(lines):
    if line.startswith("- " + label):
        comment = re.search(r"\s*<!--.*?-->\s*$", line)
        lines[index] = f"- {label} {value}" + (comment.group(0) if comment else "")
        break
else:
    raise SystemExit(f"'{label}' not found in the Briefings section of {path}")
path.write_text(text[: match.start(1)] + "\n".join(lines) + text[match.end(1):])
PY
}

briefing_value_is_set() {
  [ -n "$1" ] && [ "$1" != "none" ]
}

# Called after a managed template has replaced the agent file. The old values
# would otherwise be lost to the template's "none".
restore_briefings() {
  local file="$1" old_run="$2" old_signoff="$3" name="$4"

  if ! briefing_value_is_set "$old_run" && ! briefing_value_is_set "$old_signoff"; then
    return 0
  fi
  if [ -z "$(read_briefing_value "$file" "$briefing_signoff_label")" ]; then
    echo "The new $name has no Briefings section; set these again by hand:"
    echo "  $briefing_run_label $old_run"
    echo "  $briefing_signoff_label $old_signoff"
    return 0
  fi

  echo "Existing Briefings settings:"
  echo "  $briefing_run_label ${old_run:-none}"
  echo "  $briefing_signoff_label ${old_signoff:-none}"
  if yes_no_default_yes_prompt "Copy these Briefings settings into the new $name?"; then
    briefing_value_is_set "$old_run" &&
      apply_briefing_value "$file" "$briefing_run_label" "$old_run"
    briefing_value_is_set "$old_signoff" &&
      apply_briefing_value "$file" "$briefing_signoff_label" "$old_signoff"
    echo "Copied the Briefings settings to the new $name"
  else
    echo "Left the Briefings settings at the template's defaults"
  fi
}

# Called when the today or ingest-sweep skill is installed or updated. Asks
# only for settings that are still off, and only when /today is installed.
configure_briefings() {
  local file="$1" skills_dir="$2"
  local name run signoff answer

  name="$(basename "$file")"
  [ -f "$skills_dir/today/SKILL.md" ] || return 0
  signoff="$(read_briefing_value "$file" "$briefing_signoff_label")"
  run="$(read_briefing_value "$file" "$briefing_run_label")"
  if [ -z "$signoff" ] && [ -z "$run" ]; then
    echo "No Briefings section in $name; skipped the /today settings."
    return 0
  fi

  if ! briefing_value_is_set "$signoff"; then
    printf '%s ' "Slack sign-off for /today posts and sweep replies, e.g. \"— wiki-bot\" (leave blank for none):"
    if read -r answer; then
      answer="${answer#"${answer%%[![:space:]]*}"}"
      answer="${answer%"${answer##*[![:space:]]}"}"
      if [ -n "$answer" ] && [ "$answer" != none ]; then
        apply_briefing_value "$file" "$briefing_signoff_label" "$answer"
        signoff="$answer"
      fi
    else
      printf '\nUnable to read the sign-off; leaving it unset.\n' >&2
    fi
  fi

  if ! briefing_value_is_set "$run" && [ -f "$skills_dir/ingest-sweep/SKILL.md" ] &&
    yes_no_prompt "Run /ingest-sweep once before each /today briefing?"; then
    apply_briefing_value "$file" "$briefing_run_label" "/ingest-sweep"
    run="/ingest-sweep"
  fi

  echo "Briefings settings in $name:"
  echo "  $briefing_run_label ${run:-none}"
  echo "  $briefing_signoff_label ${signoff:-none}"
}
