# Shared by the Codex and Claude installers: add .gitignore lines idempotently.

# ensure_gitignore_patterns COMMENT PATTERN...
# Appends any PATTERN not already present (as an exact line) to
# $repo_root/.gitignore under a "# COMMENT" heading. Never fails setup.
ensure_gitignore_patterns() {
  local comment="$1"
  shift
  local gitignore="$repo_root/.gitignore" pattern
  local -a missing=()
  for pattern in "$@"; do
    if [ ! -f "$gitignore" ] || ! grep -qxF "$pattern" "$gitignore"; then
      missing+=("$pattern")
    fi
  done
  [ "${#missing[@]}" -gt 0 ] || return 0
  {
    if [ -s "$gitignore" ] && [ -n "$(tail -c 1 "$gitignore")" ]; then printf '\n'; fi
    printf '\n# %s\n' "$comment"
    printf '%s\n' "${missing[@]}"
  } >> "$gitignore" || { printf 'Warning: could not update %s\n' "$gitignore" >&2; return 0; }
  printf 'Added to .gitignore: %s\n' "${missing[*]}"
}
