#!/usr/bin/env bash
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
fi

repo_root=""

yes_no_prompt() {
  local prompt="$1"
  local response

  while true; do
    printf '%s ' "$prompt (y/N):"
    if ! read -r response; then
      printf '\nUnable to read input; treating this as No.\n' >&2
      return 1
    fi

    case "$response" in
      y|Y|yes|YES)
        return 0
        ;;
      ""|n|N|no|NO)
        return 1
        ;;
      *)
        echo "Please answer yes or no."
        ;;
    esac
  done
}

yes_no_default_yes_prompt() {
  local prompt="$1"
  local response

  while true; do
    printf '%s ' "$prompt (Y/n):"
    if ! read -r response; then
      printf '\nUnable to read input; treating this as No.\n' >&2
      return 1
    fi

    case "$response" in
      ""|y|Y|yes|YES)
        return 0
        ;;
      n|N|no|NO)
        return 1
        ;;
      *)
        echo "Please answer yes or no."
        ;;
    esac
  done
}

prompt_for_domain() {
  local domain

  printf '%s ' "Wiki domain or project name (leave blank to configure later):" >&2
  if ! read -r domain; then
    printf '\nUnable to read the wiki domain; leaving it unconfigured.\n' >&2
    return 0
  fi

  # Trim leading/trailing whitespace
  domain="${domain#"${domain%%[![:space:]]*}"}"
  domain="${domain%"${domain##*[![:space:]]}"}"

  if [ -z "$domain" ]; then
    return 0
  fi

  printf '%s\n' "$domain"
}

apply_domain() {
  local target_file="$1"
  local domain="$2"

  python3 - "$target_file" "$domain" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
domain = sys.argv[2]
text = path.read_text()

heading = "## Domain\n"

if heading not in text:
    raise SystemExit(f"Domain heading not found in {path}")

before, after = text.split(heading, 1)
section_end = after.find("\n## ")

if section_end == -1:
    raise SystemExit(f"End of Domain section not found in {path}")

after = domain + "\n" + after[section_end:]
path.write_text(before + heading + after)
PY
}

read_domain() {
  local target_file="$1"

  python3 - "$target_file" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text()
heading = "## Domain\n"

if heading not in text:
    raise SystemExit(0)

after = text.split(heading, 1)[1]
section_end = after.find("\n## ")
if section_end == -1:
    raise SystemExit(0)

domain = after[:section_end].strip()
if domain.startswith("[Enter your wiki subject here"):
    raise SystemExit(0)

print(domain)
PY
}

normalize_domain() {
  local domain="$1"

  python3 - "$domain" <<'PY'
import re
import sys
import unicodedata

domain = sys.argv[1]
normalized_domain = unicodedata.normalize("NFKD", domain)
ascii_domain = normalized_domain.encode("ascii", "ignore").decode("ascii")
slug = re.sub(r'[^a-z0-9]+', '-', ascii_domain.lower()).strip("-")
print(slug)
PY
}

configure_domain() {
  local target_file="$1"
  local existing_domain="${2:-}"
  local target_name="${3:-$(basename "$target_file")}"
  local domain

  if [ -n "$existing_domain" ]; then
    echo "Existing wiki domain: $existing_domain"
    if yes_no_default_yes_prompt "Copy this domain into the new $target_name?"; then
      apply_domain "$target_file" "$existing_domain"
      echo "Copied existing wiki domain to the new $target_name"
      return 0
    fi
  fi

  domain="$(prompt_for_domain)"

  if [ -n "$domain" ]; then
    apply_domain "$target_file" "$domain"
    echo "Set wiki domain to: $domain"
  else
    echo "Left the Domain placeholder unchanged"
  fi
}

resolve_recall_collection_name() {
  local domain_file="$1"
  local domain
  local collection_name

  domain="$(read_domain "$domain_file")"
  if [ -z "$domain" ]; then
    printf 'No Domain is configured in %s. Configure ## Domain and rerun setup.sh\n' \
      "$(basename "$domain_file")" >&2
    return 1
  fi

  collection_name="$(normalize_domain "$domain")"
  if [ -z "$collection_name" ]; then
    printf 'The Domain in %s does not produce a usable collection name. Configure ## Domain and rerun setup.sh\n' \
      "$(basename "$domain_file")" >&2
    return 1
  fi

  printf '%s\n' "$collection_name"
}

prompt_for_recall_collection_name() {
  local default_name="$1"
  local collection_name

  while true; do
    printf '%s ' "qmd collection name [$default_name]:" >&2
    if ! IFS= read -r collection_name; then
      printf '\nUnable to read the qmd collection name.\n' >&2
      return 1
    fi

    # Pressing Enter accepts the Domain-derived collection name
    if [ -z "$collection_name" ]; then
      printf '%s\n' "$default_name"
      return 0
    fi

    if [[ "$collection_name" =~ ^[A-Za-z0-9_-]+$ ]]; then
      printf '%s\n' "$collection_name"
      return 0
    fi

    printf 'Invalid qmd collection name: %s\n' "$collection_name" >&2
    printf 'Use only letters, digits, hyphens, and underscores.\n' >&2
  done
}

ensure_qmd_available() {
  if command -v qmd >/dev/null 2>&1; then
    return 0
  fi

  if ! yes_no_prompt \
    "This skill requires qmd to be installed. Install qmd?"; then
    echo "Skipped installing qmd"
    echo "Install it manually with: npm install -g @tobilu/qmd"
    return 1
  fi

  if ! npm install -g @tobilu/qmd; then
    echo "Failed to install qmd."
    echo "Retry manually with: npm install -g @tobilu/qmd"
    return 1
  fi

  if ! command -v qmd >/dev/null 2>&1; then
    echo "qmd was installed, but it is not available on PATH."
    echo "Verify the npm global bin directory, then rerun setup.sh."
    return 1
  fi

  echo "qmd installed successfully"
  return 0
}

canonicalize_directory() {
  local directory="$1"

  if [ ! -d "$directory" ]; then
    printf 'Directory not found: %s\n' "$directory" >&2
    return 1
  fi

  (cd "$directory" && pwd -P)
}

parse_qmd_collection_names() {
  local output="$1"

  python3 - "$output" <<'PY'
import re
import sys

output = sys.argv[1]
lines = output.splitlines()

if output.strip() == "No collections found. Run 'qmd collection add .' to create one.":
    raise SystemExit(0)

if not lines:
    print("Unable to parse qmd collection list: empty output", file=sys.stderr)
    raise SystemExit(1)

header_match = re.fullmatch(r"Collections \((\d+)\):", lines[0])

if not header_match:
    print("Unable to parse qmd collection list header", file=sys.stderr)
    raise SystemExit(1)

expected_count = int(header_match.group(1))
names = []
seen = set()
saw_collection = False

for line in lines[1:]:
    if not line:
        continue

    collection_match = re.fullmatch(
        r"(.+?) \(qmd://([^/]+)/\)(?: \[excluded\])?",
        line,
    )

    if collection_match:
        display_name = collection_match.group(1)
        uri_name = collection_match.group(2)

        if display_name != uri_name:
            print(
                f"Collection name mismatch: {display_name!r} != {uri_name!r}",
                file=sys.stderr,
            )
            raise SystemExit(1)

        if display_name in seen:
            print(
                f"Duplicate collection name: {display_name!r}",
                file=sys.stderr,
            )
            raise SystemExit(1)
        seen.add(display_name)
        names.append(display_name)
        saw_collection = True
        continue

    detail_match = re.fullmatch(
        r"  (?:Pattern|Ignore|Files|Updated):.*",
        line,
    )

    if detail_match:
        if not saw_collection:
            print(
                f"Expected collection name before details: {line!r}",
                file=sys.stderr,
            )
            raise SystemExit(1)

        continue

    print(
        f"Unable to parse qmd collection list line: {line!r}",
        file=sys.stderr,
    )
    raise SystemExit(1)

if len(names) != expected_count:
    print(
        f"Expected {expected_count} collections, but found {len(names)}",
        file=sys.stderr,
    )
    raise SystemExit(1)

for name in names:
    print(name)
PY
}

list_qmd_collection_names() {
  local output

  if ! output="$(NO_COLOR=1 qmd collection list)"; then
    printf 'Unable to inspect qmd collections.\n' >&2
    printf 'Run these diagnostic commands:\n' >&2
    printf '  qmd collection list\n' >&2
    printf '  qmd status\n' >&2
    return 1
  fi

  if ! parse_qmd_collection_names "$output"; then
    printf 'Unable to safely interpret qmd collection output.\n' >&2
    printf 'Run these diagnostic commands:\n' >&2
    printf '  NO_COLOR=1 qmd collection list\n' >&2
    printf '  qmd status\n' >&2
    return 1
  fi
}

parse_qmd_collection_path() {
  local output="$1"
  local expected_name="$2"

  python3 - "$output" "$expected_name" <<'PY'
import re
import sys

output = sys.argv[1]
expected_name = sys.argv[2]
lines = output.splitlines()

if not lines:
    print("Unable to parse qmd collection path: empty output", file=sys.stderr)
    raise SystemExit(1)

header_match = re.fullmatch(r"Collection: (.+)", lines[0])

if not header_match:
    print("Unable to parse qmd collection path header", file=sys.stderr)
    raise SystemExit(1)

actual_name = header_match.group(1).strip()
if actual_name != expected_name:
    print(
        f"qmd collection name mismatch: expected {expected_name!r}, "
        f"got {actual_name!r}",
        file=sys.stderr,
    )
    raise SystemExit(1)

collection_path = None
for line in lines[1:]:
    if not line:
        continue

    path_match = re.fullmatch(r"  Path:\s+(.+)", line)
    if path_match:
        if collection_path is not None:
            print("Multiple path entries found for qmd collection", file=sys.stderr)
            raise SystemExit(1)

        collection_path = path_match.group(1).strip()

        if not collection_path:
            print("qmd collection path is empty", file=sys.stderr)
            raise SystemExit(1)

        continue

    detail_match = re.fullmatch(
        r"  (?:Pattern|Include|Update|Contexts):\s+.*",
        line,
    )

    if detail_match:
        continue

    print(
        f"Unable to parse qmd collection detail: {line!r}",
        file=sys.stderr,
    )
    raise SystemExit(1)

if collection_path is None:
    print("Unable to parse qmd collection path", file=sys.stderr)
    raise SystemExit(1)

print(collection_path)
PY
}

get_qmd_collection_path() {
  local collection_name="$1"
  local output

  if ! output="$(NO_COLOR=1 qmd collection show "$collection_name")"; then
    printf 'Unable to inspect qmd collection %s.\n' \
      "$collection_name" >&2
    printf 'Run these diagnostic commands:\n' >&2
    printf '  qmd collection show %s\n' "$collection_name" >&2
    printf '  qmd collection list\n' >&2
    return 1
  fi

  if ! parse_qmd_collection_path "$output" "$collection_name"; then
    printf 'Unable to safely interpret qmd collection %s.\n' \
      "$collection_name" >&2
    printf 'Run these diagnostic commands:\n' >&2
    printf '  NO_COLOR=1 qmd collection show %s\n' \
      "$collection_name" >&2
    printf '  NO_COLOR=1 qmd collection list\n' >&2
    return 1
  fi
}

resolve_or_add_qmd_collection() {
  local wiki_path="$1"
  local derived_name="$2"
  local names_output
  local collection_name
  local registered_path
  local canonical_registered_path
  local matching_path_name=""
  local derived_name_path=""

  if ! names_output="$(list_qmd_collection_names)"; then
    return 1
  fi

  while IFS= read -r collection_name; do
    [ -z "$collection_name" ] && continue

    registered_path="$(get_qmd_collection_path "$collection_name")" || return 1

    if ! canonical_registered_path="$(canonicalize_directory "$registered_path")"; then
      printf 'Unable to canonicalize registered path for qmd collection %s\n' \
        "$collection_name" >&2
      return 1
    fi

    # Record same-path and derived-name matches here
    if [ "$canonical_registered_path" = "$wiki_path" ]; then
      if [ -n "$matching_path_name" ]; then
        printf 'Multiple qmd collections point to %s: %s and %s.\n' \
          "$wiki_path" "$matching_path_name" "$collection_name" >&2
          printf 'No qmd collections were modified.\n' >&2
          return 1
      fi
        matching_path_name="$collection_name"
    fi

    if [ "$derived_name" = "$collection_name" ]; then
      derived_name_path="$canonical_registered_path"
    fi
  done <<< "$names_output"

  if [ -n "$matching_path_name" ]; then
    printf '%s\n' "$matching_path_name"
    return 0
  fi

  if [ -n "$derived_name_path" ]; then
    printf 'qmd collection name %s already points to %s.\n' \
      "$derived_name" "$derived_name_path" >&2
    printf 'The current wiki path is %s. No collections were modified.\n' \
      "$wiki_path" >&2
    printf 'Inspect with: qmd collection show %s\n' \
      "$derived_name" >&2
    return 1
  fi

  if ! qmd collection add "$wiki_path" --name "$derived_name" >&2; then
    printf 'Failed to add qmd collection %s for %s.\n' \
      "$derived_name" "$wiki_path" >&2
    printf 'Inspect with: qmd collection list\n' >&2
    return 1
  fi

  printf '%s\n' "$derived_name"
  return 0
}

prepare_qmd_collection() {
  local collection_name="$1"
  local domain="$2"
  local context

  context="Curated wiki about ${domain}, containing maintained knowledge pages and durable analysis."

  # context, update, embed
  if ! qmd context add "qmd://$collection_name" "$context"; then
    printf 'Failed to add context for qmd collection %s\n' \
      "$collection_name" >&2
    printf 'Retry with: qmd context add %q %q\n' \
      "qmd://$collection_name" "$context" >&2
    return 1
  fi

  if ! qmd update; then
    printf 'Failed to update qmd collections.\n' >&2
    printf 'Retry with: qmd update\n' >&2
    return 1
  fi

  if ! qmd embed --collection "$collection_name"; then
    printf 'Failed to embed qmd collection %s.\n' \
      "$collection_name" >&2
    printf 'Retry with: qmd embed --collection %q\n' \
      "$collection_name" >&2
    return 1
  fi

  return 0
}

initialize_recall_skill() {
  local destination_path="$1"
  local domain_file="$2"
  local config_file="$destination_path/config.md"
  local domain
  local derived_name
  local wiki_path
  local collection_name
  local selected_name

  if [ -f "$config_file" ]; then
    printf 'Preserved existing recall configuration: %s\n' "$config_file"
    return 0
  fi

  if ! derived_name="$(resolve_recall_collection_name "$domain_file")"; then
    return 1
  fi

  if ! selected_name="$(prompt_for_recall_collection_name "$derived_name")"; then
    return 1
  fi

  domain="$(read_domain "$domain_file")"

  if ! ensure_qmd_available; then
    return 1
  fi

  if ! wiki_path="$(canonicalize_directory "$repo_root/wiki")"; then
    return 1
  fi

  if ! collection_name="$(
    resolve_or_add_qmd_collection "$wiki_path" "$selected_name"
  )"; then
    return 1
  fi

  if ! prepare_qmd_collection "$collection_name" "$domain"; then
    return 1
  fi

  write_recall_config "$destination_path" "$collection_name"
}

write_recall_config() {
  local destination_path="$1"
  local collection_name="$2"
  local config_file="$destination_path/config.md"

  printf '# Recall configuration\n\nqmd_collection: %s\n' \
    "$collection_name" > "$config_file"

  printf 'Configured recall to use qmd collection: %s\n' \
    "$collection_name"
}

# Claude Code permission rules for send-slack's two delivery commands, as the
# installed skill runs them.
claude_send_slack_rules=(
  "Bash(python3 .claude/skills/send-slack/slack_send.py send *)"
  "Bash(python3 .claude/skills/send-slack/slack_send.py post *)"
)

# The Google Drive connector tools ingest-google-drive must never call.
claude_google_drive_deny_rules=(
  "mcp__claude_ai_Google_Drive__trash_file"
  "mcp__claude_ai_Google_Drive__share_file"
  "mcp__claude_ai_Google_Drive__copy_file"
  "mcp__claude_ai_Google_Drive__create_file"
  "mcp__claude_ai_Google_Drive__request_access"
)

# print_claude_permission_rules LIST RULE...
# LIST is "allow" or "deny". Prints a JSON snippet to merge by hand.
print_claude_permission_rules() {
  local list="$1" i
  shift
  printf '  {"permissions": {"%s": [\n' "$list"
  for ((i = 1; i <= $#; i++)); do
    if [ "$i" -lt "$#" ]; then
      printf '    "%s",\n' "${!i}"
    else
      printf '    "%s"\n' "${!i}"
    fi
  done
  printf '  ]}}\n'
}

print_claude_send_slack_rules() {
  print_claude_permission_rules allow "${claude_send_slack_rules[@]}"
}

# claude_permission_rules_status LIST RULE...
# Returns 0 when every RULE is already in permissions.LIST of
# .claude/settings.json or .claude/settings.local.json, 1 when some are
# missing, 2 when .claude/settings.json is not valid JSON.
claude_permission_rules_status() {
  local status=0
  python3 - "$repo_root/.claude/settings.json" "$repo_root/.claude/settings.local.json" "$@" <<'PY' || status=$?
import json, sys
from pathlib import Path
key = sys.argv[3]
found = set()
for name in sys.argv[1:3]:
    path = Path(name)
    if not path.exists():
        continue
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))["permissions"][key]
        if isinstance(rules, list):
            found.update(rule for rule in rules if isinstance(rule, str))
    except (KeyError, TypeError):
        pass
    except (OSError, ValueError):
        if name == sys.argv[1]:
            raise SystemExit(2)
raise SystemExit(0 if set(sys.argv[4:]) <= found else 1)
PY
  return "$status"
}

# merge_claude_permission_rules LIST LABEL RULE...
# Adds the missing RULEs to permissions.LIST in .claude/settings.json,
# keeping every other key. Prints the outcome; fails, writing nothing, when
# the file cannot be read or has an unexpected shape.
merge_claude_permission_rules() {
  python3 - "$repo_root/.claude/settings.json" "$@" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
key, label, rules = sys.argv[2], sys.argv[3], sys.argv[4:]
data = {}
if path.exists():
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        sys.exit(f"Could not read {path}: {error}")
if not isinstance(data, dict):
    sys.exit(f"{path}: the top level is not a JSON object")
permissions = data.setdefault("permissions", {})
if not isinstance(permissions, dict):
    sys.exit(f"{path}: \"permissions\" is not a JSON object")
existing = permissions.setdefault(key, [])
if not isinstance(existing, list):
    sys.exit(f"{path}: \"permissions.{key}\" is not a list")
added = [rule for rule in rules if rule not in existing]
existing.extend(added)
path.parent.mkdir(parents=True, exist_ok=True)
# write_text truncates in place, so an existing file keeps its mode.
path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"Added {len(added)} {label} permission rule(s) to .claude/settings.json")
PY
}

# Without an allow rule, Claude Code's permission check can block a send the
# user already approved in the conversation, and a watcher-driven reply has
# no one to approve it twice. The skill's own preview-then-approve step stays
# the safeguard. Offered, never added silently; merged into an existing
# .claude/settings.json without touching anything else in it.
offer_claude_send_slack_permission() {
  local status

  if ! command -v python3 >/dev/null 2>&1; then
    printf 'Skipped the send-slack permission rules: python3 is not available to edit .claude/settings.json.\n'
    printf 'To add them by hand, merge this into .claude/settings.json:\n'
    print_claude_send_slack_rules
    return 0
  fi

  status=0
  claude_permission_rules_status allow "${claude_send_slack_rules[@]}" || status=$?
  if [ "$status" -eq 0 ]; then
    printf 'Preserved existing send-slack permission rules.\n'
    return 0
  fi
  if [ "$status" -ne 1 ]; then
    printf 'Skipped the send-slack permission rules: .claude/settings.json is not valid JSON, so setup will not merge into it.\n'
    printf 'To add them by hand, merge this into its "permissions" section:\n'
    print_claude_send_slack_rules
    return 0
  fi

  printf '\nClaude Code can block a send-slack post even after you approve the text in\n'
  printf 'the conversation. These project permission rules let approved posts go through:\n'
  printf '  %s\n' "${claude_send_slack_rules[@]}"
  printf 'send-slack still shows each message and waits for your approval before posting.\n'
  printf '.claude/settings.json is usually committed, so the rules apply to everyone using\n'
  printf 'this wiki. To keep them personal, put them in .claude/settings.local.json instead.\n'
  if ! yes_no_prompt "Add these rules to .claude/settings.json?"; then
    printf 'Skipped the send-slack permission rules.\n'
    return 0
  fi

  if ! merge_claude_permission_rules allow send-slack "${claude_send_slack_rules[@]}"; then
    printf 'Skipped the send-slack permission rules; .claude/settings.json was left unchanged.\n'
    printf 'To add them by hand, merge this into .claude/settings.json:\n'
    print_claude_send_slack_rules
  fi
  return 0
}

# A hard guard on top of ingest-google-drive's own rules: deny the Drive
# tools it must never call (trash, share, copy, create, request access).
# Offered with a default of yes; merged like the send-slack rules.
offer_claude_google_drive_deny_rules() {
  local status

  if ! command -v python3 >/dev/null 2>&1; then
    printf 'Skipped the Google Drive deny rules: python3 is not available to edit .claude/settings.json.\n'
    printf 'To add them by hand, merge this into .claude/settings.json:\n'
    print_claude_permission_rules deny "${claude_google_drive_deny_rules[@]}"
    return 0
  fi

  status=0
  claude_permission_rules_status deny "${claude_google_drive_deny_rules[@]}" || status=$?
  if [ "$status" -eq 0 ]; then
    printf 'Preserved existing Google Drive deny rules.\n'
    return 0
  fi
  if [ "$status" -ne 1 ]; then
    printf 'Skipped the Google Drive deny rules: .claude/settings.json is not valid JSON, so setup will not merge into it.\n'
    printf 'To add them by hand, merge this into its "permissions" section:\n'
    print_claude_permission_rules deny "${claude_google_drive_deny_rules[@]}"
    return 0
  fi

  printf '\ningest-google-drive never trashes, shares, copies or creates Drive files, or\n'
  printf 'requests access to them. These project deny rules make Claude Code refuse those\n'
  printf 'Google Drive tools outright:\n'
  printf '  %s\n' "${claude_google_drive_deny_rules[@]}"
  printf 'They apply to the whole project, not only to the skill: no task in this wiki can\n'
  printf 'use those tools. To allow them again, remove the lines from "permissions.deny"\n'
  printf 'in .claude/settings.json.\n'
  if ! yes_no_default_yes_prompt "Add these deny rules to .claude/settings.json?"; then
    printf 'Skipped the Google Drive deny rules.\n'
    return 0
  fi

  if ! merge_claude_permission_rules deny "Google Drive deny" "${claude_google_drive_deny_rules[@]}"; then
    printf 'Skipped the Google Drive deny rules; .claude/settings.json was left unchanged.\n'
    printf 'To add them by hand, merge this into .claude/settings.json:\n'
    print_claude_permission_rules deny "${claude_google_drive_deny_rules[@]}"
  fi
  return 0
}

initialize_send_slack_config() {
  local config_file="$repo_root/.llm-wiki/slack/send-slack.env"

  if [ -e "$config_file" ]; then
    printf 'Preserved existing send-slack configuration: %s\n' "$config_file"
    offer_claude_send_slack_permission
    return 0
  fi

  mkdir -p "$(dirname "$config_file")"
  # The subshell keeps umask 077 from applying to files setup creates later.
  (
    umask 077
    cat > "$config_file" <<'EOF'
# User-managed send-slack configuration. Replace every placeholder.
SLACK_CHANNEL_ID=
SLACK_CHANNEL_NAME=
SLACK_BOT_NAME=
SLACK_WEBHOOK_URL=
EOF
  )
  chmod 600 "$config_file"
  printf 'Created send-slack configuration template: %s\n' "$config_file"
  offer_claude_send_slack_permission
}

# The Briefings helpers live in scripts/lib/briefings.sh. Load them when
# needed, as the Slack installer does, so this file can be sourced on its own.
load_briefings_lib() {
  source "$repo_root/scripts/lib/briefings.sh"
}

configure_briefings_for_skills() {
  local destination_path="$1"
  local domain_file="$2"

  load_briefings_lib
  configure_briefings "$domain_file" "$(dirname "$destination_path")"
}

initialize_optional_skill() {
  local skill_name="$1"
  local destination_path="$2"
  local domain_file="$3"

  if [ "$skill_name" = "send-slack" ]; then
    initialize_send_slack_config
    return 0
  fi

  if [ "$skill_name" = "ingest-sweep" ]; then
    # The sweep's ledger, pending questions and lock are local state shared by
    # every agent on this wiki. They are never committed.
    # rules.toml in the same folder holds the wiki's sweep rules and is
    # committed.
    mkdir -p "$repo_root/.llm-wiki/ingest-sweep"
    ensure_ingest_sweep_gitignore
    offer_untrack_ignored .llm-wiki/ingest-sweep
    configure_briefings_for_skills "$destination_path" "$domain_file"
    return 0
  fi

  if [ "$skill_name" = "ingest-google-drive" ]; then
    # Cached Drive content stays off Git; config.toml and state.jsonl are
    # committed.
    source "$repo_root/scripts/lib/google-drive.sh"
    initialize_google_drive_state
    offer_claude_google_drive_deny_rules
    print_google_drive_connect_note claude
    return 0
  fi

  if [ "$skill_name" = "today" ]; then
    configure_briefings_for_skills "$destination_path" "$domain_file"
    return 0
  fi

  if [ "$skill_name" != "recall" ]; then
    return 0
  fi

  if ! initialize_recall_skill "$destination_path" "$domain_file"; then
    printf 'Recall was installed, but qmd initialization did not complete.\n'
    printf 'Review the diagnostics above, then rerun setup.sh.\n'
  fi

  return 0
}

install_raw_protection_hook() {
  local hook_file="$repo_root/.git/hooks/pre-commit"

  if ! yes_no_prompt \
    "Install a pre-commit hook that makes committed raw/ files read-only?"; then
    echo "Skipped installing the raw/ protection hook"
    return 0
  fi

  if [ -e "$hook_file" ]; then
    echo "Skipped installing the raw/ protection hook"
    echo "A pre-commit hook already exists at $hook_file"
    return 0
  fi

  cat > "$hook_file" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail

git diff --cached --name-only --diff-filter=ACM -z |
while IFS= read -r -d '' file; do
  case "$file" in
    raw/*)
      if [ -f "$file" ]; then
        chmod a-w "$file"
        echo "Set read-only: $file"
      fi
      ;;
  esac
done
HOOK

  chmod +x "$hook_file"
  echo "Installed the raw/ protection hook at $hook_file"
}

is_valid_skill_dir() {
  local dir="$1"
  [ -d "$dir" ] && [ -f "$dir/SKILL.md" ]
}


read_skill_metadata() {
  local skill_md="$1"

  awk '
    BEGIN {
      in_frontmatter=0
      frontmatter_started=0
      in_description=0
      description=""
    }
    /^---[[:space:]]*$/ {
      if (frontmatter_started == 0) {
        frontmatter_started=1
        in_frontmatter=1
        next
      } else if (in_frontmatter == 1) {
        in_frontmatter=0
        in_description=0
        exit
      }
    }
    in_frontmatter == 1 {
      if ($0 ~ /^name:[[:space:]]*/) {
        sub(/^name:[[:space:]]*/, "", $0)
        name=$0
        in_description=0
      } else if ($0 ~ /^description:[[:space:]]*/) {
        sub(/^description:[[:space:]]*/, "", $0)
        description=$0
        in_description=1
      } else if (in_description == 1 && $0 ~ /^[[:space:]]+/) {
        line=$0
        sub(/^[[:space:]]+/, "", line)
        if (description != "" && line != "") {
          description=description " " line
        } else if (line != "") {
          description=line
        }
      } else if ($0 ~ /^[^[:space:]][^:]*:[[:space:]]*/) {
        in_description=0
      } else {
        in_description=0
      }
    }
    END {
      printf "NAME=%s\nDESCRIPTION=%s\n", name, description
    }
  ' "$skill_md"
}

install_new_skill() {
  local skill_path="$1"
  local destination_path="$2"
  local skill_name="$3"

  sync_skill_files "$skill_path" "$destination_path" || return 1
  echo "Installed $skill_name"
}

update_existing_skill() {
  local skill_path="$1"
  local destination_path="$2"
  local skill_name="$3"

  sync_skill_files "$skill_path" "$destination_path" true || return 1
  echo "Updated $skill_name files"
}

# A copy fails when the template files cannot be read, most often because the
# wiki sits in a cloud-synced folder and the files are online-only.
report_unreadable_skill() {
  local skill_name="$1"
  local skill_path="$2"

  printf 'Could not copy every file of %s, so it was not fully updated.\n' "$skill_name" >&2
  printf '  Source: %s\n' "${skill_path#"$repo_root"/}" >&2
  printf '  If this wiki is in OneDrive, iCloud Drive or Dropbox, make sure scripts/ is\n' >&2
  printf '  downloaded (for example "Always Keep on This Device"), then run setup again.\n' >&2
}

sync_skill_files() {
  local skill_path="$1"
  local destination_path="$2"
  local preserve_config="${3:-false}"

  mkdir -p "$destination_path"
  local -a rsync_args=(
    -a
    --delete
    --exclude 'config.toml'
    --exclude 'processed.txt'
    --exclude 'state.jsonl'
    --exclude 'last_scan.txt'
    --exclude '__pycache__/'
    --exclude '*.pyc'
  )

  if [[ "$preserve_config" == "true" ]]; then
    rsync_args+=(--exclude 'config.md')
  fi

  rsync "${rsync_args[@]}" \
    "$skill_path/" "$destination_path/"
}

template_status() {
  local template_file="$1"
  local target_file="$2"

  (cd "$repo_root" && python3 scripts/wiki/template_guard.py status \
    --template "$template_file" \
    --target "$target_file") \
    | python3 -c 'import json, sys; print(json.load(sys.stdin)["status"])'
}

record_installed_template() {
  local template_file="$1"
  local target_file="$2"

  (cd "$repo_root" && python3 scripts/wiki/template_guard.py record \
    --template "$template_file" \
    --target "$target_file") \
    >/dev/null
}

install_managed_template() {
  local template_file="$1"
  local target_file="$2"
  local target_name="$3"
  local template_state
  local backup_file
  local existing_domain
  local existing_run
  local existing_signoff

  template_state="$(template_status "$template_file" "$target_file")"
  load_briefings_lib
  existing_run="$(read_briefing_value "$target_file" "$briefing_run_label")"
  existing_signoff="$(read_briefing_value "$target_file" "$briefing_signoff_label")"

  case "$template_state" in
    missing)
      cp "$template_file" "$target_file"
      configure_domain "$target_file"
      record_installed_template "$template_file" "$target_file"
      echo "Copied $target_name to $target_file"
      ;;
    replace)
      existing_domain="$(read_domain "$target_file")"
      cp "$template_file" "$target_file"
      configure_domain "$target_file" "$existing_domain" "$target_name"
      restore_briefings "$target_file" "$existing_run" "$existing_signoff" "$target_name"
      record_installed_template "$template_file" "$target_file"
      echo "Updated $target_name from the latest template"
      ;;
    record)
      record_installed_template "$template_file" "$target_file"
      echo "Recorded current $target_name template hash"
      ;;
    current)
      echo "Skipped updating $target_name (already current)"
      ;;
    preserve)
      if yes_no_prompt "$target_name has local changes. Replace it with the latest template?"; then
        existing_domain="$(read_domain "$target_file")"
        backup_file="$target_file.backup-$(date +%Y%m%d-%H%M%S)"
        cp "$target_file" "$backup_file"
        echo "Backed up $target_name to $backup_file"
        cp "$template_file" "$target_file"
        configure_domain "$target_file" "$existing_domain" "$target_name"
        restore_briefings "$target_file" "$existing_run" "$existing_signoff" "$target_name"
        record_installed_template "$template_file" "$target_file"
        echo "Updated $target_name from the latest template; backup saved to $backup_file"
      else
        echo "Skipped updating $target_name (local changes detected)"
      fi
      ;;
    *)
      echo "Skipped updating $target_name (unrecognized template status: $template_state)"
      ;;
  esac
}

setup_claude() {
  local settings_file
  local claude_master_file
  local claude_template_file

  mkdir -p "$repo_root/.claude/skills"
  echo "Ensured .claude/skills directory exists (created if missing)"

  mkdir -p "$repo_root/.claude/memory"
  echo "Ensured .claude/memory directory exists (created if missing)"

  settings_file="$repo_root/.claude/settings.local.json"

  if [ ! -f "$settings_file" ]; then
    cat > "$settings_file" <<EOF
{
  "autoMemoryDirectory": ".claude/memory"
}
EOF
    echo "Created .claude/settings.local.json"
  else
    echo "Skipped creating .claude/settings.local.json (already exists)"
  fi

  claude_master_file="$repo_root/CLAUDE.md"
  claude_template_file="$repo_root/scripts/claude/CLAUDE.md"

  install_managed_template \
    "$claude_template_file" \
    "$claude_master_file" \
    "CLAUDE.md"
}

install_optional_skills() {
  local source_skills_dir="$repo_root/scripts/optional-skills"
  local target_skills_dir="$repo_root/.claude/skills"
  local found_any=false
  local shown_any=false
  local install_mode
  local skill_name
  local skill_path
  local destination_path
  local answer
  local metadata
  local skill_display_name
  local skill_description
  local item_name
  local any_existing
  local all_existing
  local metadata_skill_path
  local -a item_skill_names=()
  local -a item_destination_paths=()
  local domain_file="$repo_root/CLAUDE.md"

  mkdir -p "$target_skills_dir"

  if [ ! -d "$source_skills_dir" ]; then
    echo "No optional skills directory found at $source_skills_dir"
    return 0
  fi

  printf '%s ' "Optional skills: [i]nstall new, [u]pdate existing, [r]eview all, or [s]kip? [i/u/r/S]:"
  if ! read -r install_mode; then
    printf '\nUnable to read optional-skill choice; skipping optional skills.\n' >&2
    return 0
  fi

  case "$install_mode" in
    i|I|install|INSTALL|install-new|INSTALL-NEW)
      install_mode="install"
      ;;
    u|U|update|UPDATE|update-existing|UPDATE-EXISTING)
      install_mode="update"
      ;;
    r|R|review|REVIEW|review-all|REVIEW-ALL)
      install_mode="review"
      ;;
    ""|s|S|skip|SKIP)
      echo "Skipping optional skill installation."
      return 0
      ;;
    *)
      echo "Unrecognized choice. Skipping optional skill installation."
      return 0
      ;;
  esac

  source "$repo_root/scripts/lib/slack-skills.sh"
  local -a ordered_paths=()
  for skill_path in "$source_skills_dir"/*; do
    case "${skill_path##*/}" in
      send-slack|send-mail) continue ;;
    esac
    ordered_paths+=("$skill_path")
    if [ "$skill_path" = "$source_skills_dir/ingest-slack" ]; then
      ordered_paths+=("$source_skills_dir/send-slack")
    elif [ "$skill_path" = "$source_skills_dir/ingest-mail" ]; then
      ordered_paths+=("$source_skills_dir/send-mail")
    fi
  done
  if [ ! -d "$source_skills_dir/ingest-slack" ]; then
    ordered_paths+=("$source_skills_dir/send-slack")
  fi

  if [ ! -d "$source_skills_dir/ingest-mail" ]; then
    ordered_paths+=("$source_skills_dir/send-mail")
  fi

  for skill_path in "${ordered_paths[@]}"; do
    is_valid_skill_dir "$skill_path" || continue
    skill_name="$(basename "$skill_path")"
    found_any=true
    skill_display_name=""
    metadata_skill_path="$skill_path"
    item_skill_names=("$skill_name")
    if [ "$skill_name" = ingest-slack ]; then
      item_skill_names=("${slack_skill_names[@]}")
      skill_display_name="Slack archive skills"
      skill_description="Installs ingest-slack, refresh-slack, and three Slackdump supporting skills together."
    fi
    item_destination_paths=()
    for item_name in "${item_skill_names[@]}"; do
      item_destination_paths+=("$target_skills_dir/$item_name")
    done

    any_existing=false
    all_existing=true
    for destination_path in "${item_destination_paths[@]}"; do
      if [ -e "$destination_path" ]; then
        any_existing=true
      fi
      if [ "$skill_name" = ingest-slack ] && [ ! -f "$destination_path/SKILL.md" ]; then
        all_existing=false
      elif [ ! -e "$destination_path" ]; then
        all_existing=false
      fi
    done

    if [ "$install_mode" = "install" ] && [ "$all_existing" = true ]; then
      continue
    fi
    if [ "$install_mode" = "update" ] && [ "$any_existing" = false ]; then
      continue
    fi

    if [ -z "$skill_display_name" ]; then
      metadata="$(read_skill_metadata "$metadata_skill_path/SKILL.md" 2>/dev/null || true)"
      skill_display_name="$(printf '%s\n' "$metadata" | sed -n 's/^NAME=//p')"
      skill_description="$(printf '%s\n' "$metadata" | sed -n 's/^DESCRIPTION=//p')"
      if [ -z "$skill_display_name" ]; then
        skill_display_name="$skill_name"
        skill_description="(SKILL.md could not be read; if this wiki is in a cloud-synced folder, the file may not be downloaded yet)"
      fi
    fi

    shown_any=true
    echo
    echo "Optional skill: $skill_display_name"
    echo "Directories: ${item_skill_names[*]}"
    echo "Description: $skill_description"

    if [ "$any_existing" = true ]; then
      printf '%s ' "Update this optional skill item, preserving local config/state? [y/N/q]:"
      if ! read -r answer; then
        printf '\nUnable to read skill choice; stopping optional skill installation.\n' >&2
        break
      fi
    else
      printf '%s ' "Install this optional skill item? [y/N/q]:"
      if ! read -r answer; then
        printf '\nUnable to read skill choice; stopping optional skill installation.\n' >&2
        break
      fi
    fi

    case "$answer" in
      y|Y|yes|YES)
        if [ "$skill_name" = ingest-slack ]; then
          install_slack_archive_skills "$skill_path" "$target_skills_dir" bundle ||
            echo "Slack archive installation did not complete." >&2
          continue
        fi
        if [ "$skill_name" = send-mail ] && [ ! -f "$target_skills_dir/ingest-mail/SKILL.md" ]; then
          if ! yes_no_prompt "Send-mail requires ingest-mail. Install ingest-mail now and continue with send-mail?" ||
            ! is_valid_skill_dir "$source_skills_dir/ingest-mail" ||
            ! sync_skill_files "$source_skills_dir/ingest-mail" "$target_skills_dir/ingest-mail" true ||
            [ ! -f "$target_skills_dir/ingest-mail/SKILL.md" ]; then
            echo "Skipped send-mail because ingest-mail is required."
            continue
          fi
        fi
        if [ "$skill_name" = send-slack ] &&
          ! install_slack_archive_skills "$source_skills_dir/ingest-slack" "$target_skills_dir" prerequisite; then
          echo "Skipped send-slack because its Slack archive skills are required."
          continue
        fi
        destination_path="$target_skills_dir/$skill_name"
        if [ "$any_existing" = true ]; then
          if ! update_existing_skill "$skill_path" "$destination_path" "$skill_name"; then
            report_unreadable_skill "$skill_name" "$skill_path"
            continue
          fi
        elif ! install_new_skill "$skill_path" "$destination_path" "$skill_name"; then
          report_unreadable_skill "$skill_name" "$skill_path"
          continue
        fi
        initialize_optional_skill "$skill_name" "$destination_path" "$domain_file"
        ;;
      q|Q|quit|QUIT)
        echo "Stopped installing optional skills."
        break
        ;;
      *)
        echo "Skipped $skill_display_name"
        ;;
    esac
  done

  if [ "$found_any" = false ]; then
    echo "No optional skills were found in $source_skills_dir"
  elif [ "$shown_any" = false ]; then
    case "$install_mode" in
      install) echo "No new optional skills are available to install." ;;
      update) echo "No installed optional skills are available to update." ;;
    esac
  fi

  source "$repo_root/scripts/lib/channel-config.sh"
  report_unconfigured_channels "$target_skills_dir"
}

main() {
  repo_root="$(git rev-parse --show-toplevel)"
  setup_claude
  install_raw_protection_hook
  install_optional_skills
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
else
  (
    set -euo pipefail
    main "$@"
  )
fi
