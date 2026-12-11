# Shared by the Codex and Claude installers: set up ingest-google-drive's
# local folder and tell the user how to connect Google Drive. The skill works
# only through the agent's own Drive connector; setup configures nothing in it.

declare -F ensure_gitignore_patterns >/dev/null ||
  source "$(dirname "${BASH_SOURCE[0]}")/gitignore.sh"

# The Drive tools ingest-google-drive never uses, whatever a file's access.
google_drive_never_tools=(trash_file share_file copy_file create_file request_access)

# initialize_google_drive_state
# Creates .llm-wiki/google-drive/, ignores its cache/ and offers to untrack
# cached files Git already has. Expects a yes_no_prompt function.
initialize_google_drive_state() {
  mkdir -p "$repo_root/.llm-wiki/google-drive"
  ensure_google_drive_gitignore
  offer_untrack_ignored .llm-wiki/google-drive
}

# print_google_drive_connect_note claude|codex
print_google_drive_connect_note() {
  printf '\nConnect Google Drive: ingest-google-drive reads tracked files through your\n'
  printf "agent's Google Drive connector and stops with these steps when it is missing.\n"
  case "$1" in
    claude)
      printf '  1. In claude.ai, open Settings > Connectors > Google Drive > Connect and sign\n'
      printf '     in with the Google account that can open the files. On Team or Enterprise\n'
      printf '     plans an Owner must add the Google Drive connector for the organization first.\n'
      printf '  2. Restart Claude Code and check with /mcp that Google Drive is listed.\n'
      printf '  If it later says signed out or expired, re-authenticate from /mcp.\n'
      ;;
    codex)
      printf '  1. In Codex, run /plugins, install the Google Drive plugin, authenticate when\n'
      printf '     prompted and allow the Google Drive app.\n'
      printf '  2. Start a new session and check with /mcp that Google Drive is listed.\n'
      printf '  Some plugins are not available when Codex is signed in with an API key.\n'
      printf '  Run the skill in the main session; subagents may not get Drive access.\n'
      printf '  Alternative: add a third-party Drive MCP server with `codex mcp add`.\n'
      ;;
  esac
  printf 'Then track a file with: /ingest-google-drive add <link>\n'
}

# Codex: plugin tool names are not documented, so setup prints how to keep
# the never-used tools off instead of writing Codex config.
print_codex_google_drive_tool_note() {
  printf '\ningest-google-drive never trashes, shares, copies, creates or requests access to\n'
  printf 'Drive files. To block those tools in Codex as well, look up their exact names\n'
  printf 'with /mcp, then list them under disabled_tools for the Drive MCP server in\n'
  printf '~/.codex/config.toml (this applies to every project; setup writes no Codex config):\n'
  printf '  [mcp_servers.<drive-server>]\n'
  local tool joined=""
  for tool in "${google_drive_never_tools[@]}"; do
    joined+="${joined:+, }\"$tool\""
  done
  printf '  disabled_tools = [%s]\n' "$joined"
  printf 'For the Google Drive plugin, or if your Codex version offers per-tool\n'
  printf 'approval_mode instead, set those tools to ask before every call.\n'
}
