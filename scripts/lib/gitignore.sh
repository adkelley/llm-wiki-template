# Shared by the Codex and Claude installers: add .gitignore lines idempotently.
# Every function here leaves the file mode of .gitignore unchanged: lines are
# appended with >>, and rewrites go through `cat tmp > .gitignore`.

gitignore_mode_checked=false

# Ignore rules only need read access. A .gitignore that became executable
# (an editor or sync tool can do this) shows up as a mode change in Git.
note_executable_gitignore() {
  local gitignore="$repo_root/.gitignore"
  [ "$gitignore_mode_checked" = true ] && return 0
  gitignore_mode_checked=true
  if [ -f "$gitignore" ] && [ -x "$gitignore" ]; then
    printf 'Note: .gitignore is executable. It does not need to be; to reset it: chmod 644 .gitignore\n'
  fi
}

# ensure_gitignore_patterns COMMENT PATTERN...
# Appends any PATTERN not already present (as an exact line) to
# $repo_root/.gitignore under a "# COMMENT" heading. Never fails setup.
ensure_gitignore_patterns() {
  local comment="$1"
  shift
  local gitignore="$repo_root/.gitignore" pattern
  local -a missing=()
  note_executable_gitignore
  for pattern in "$@"; do
    if [ ! -f "$gitignore" ] || ! grep -qxF -- "$pattern" "$gitignore"; then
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

# ingest-sweep keeps local state (ledger, questions, lock, watcher state) in
# .llm-wiki/ingest-sweep/, except rules.toml: the wiki's sweep rules, which
# are committed. Git cannot re-include a file inside an ignored directory, so
# the folder's contents are ignored with /* and rules.toml is excepted.
# Earlier setups wrote ".llm-wiki/ingest-sweep/"; that line is rewritten in
# place.
ensure_ingest_sweep_gitignore() {
  local gitignore="$repo_root/.gitignore" tmp
  if [ -f "$gitignore" ] && grep -qxF ".llm-wiki/ingest-sweep/" "$gitignore"; then
    if tmp="$(mktemp "${TMPDIR:-/tmp}/llm-wiki-gitignore.XXXXXX")" &&
      awk -v keep="$(grep -qxF '!.llm-wiki/ingest-sweep/rules.toml' "$gitignore" && echo yes)" '
        $0 == ".llm-wiki/ingest-sweep/" {
          print ".llm-wiki/ingest-sweep/*"
          if (keep != "yes") print "!.llm-wiki/ingest-sweep/rules.toml"
          next
        }
        { print }
      ' "$gitignore" > "$tmp" && cat "$tmp" > "$gitignore"; then
      printf 'Updated .gitignore: .llm-wiki/ingest-sweep/ is now .llm-wiki/ingest-sweep/* so rules.toml can be committed\n'
    else
      printf 'Warning: could not update %s\n' "$gitignore" >&2
    fi
    [ -z "${tmp:-}" ] || rm -f "$tmp"
  fi
  ensure_gitignore_patterns "LLM Wiki ingest-sweep: local ledger, pending questions and lock (rules.toml is committed)" \
    ".llm-wiki/ingest-sweep/*" "!.llm-wiki/ingest-sweep/rules.toml"
}

# offer_untrack_ignored PATHSPEC...
# Ignore rules do not untrack files Git already tracks. List tracked files
# under PATHSPEC that .gitignore now matches and, only with the user's
# consent, remove them from the index (the files stay on disk). Expects a
# yes_no_prompt function from the calling setup script. Never fails setup.
offer_untrack_ignored() {
  local file shown=0
  local -a files=()
  git -C "$repo_root" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  while IFS= read -r -d '' file; do
    files+=("$file")
  done < <(git -C "$repo_root" ls-files -z --cached --ignored --exclude-standard -- "$@" 2>/dev/null)
  [ "${#files[@]}" -gt 0 ] || return 0

  printf '%d file(s) tracked in Git now match .gitignore. Ignore rules do not\n' "${#files[@]}"
  printf 'untrack files Git already has, so they keep showing up in git status:\n'
  for file in "${files[@]}"; do
    if [ "$shown" -ge 5 ]; then
      printf '  ... and %d more\n' "$((${#files[@]} - shown))"
      break
    fi
    printf '  %s\n' "$file"
    shown=$((shown + 1))
  done
  if yes_no_prompt "Untrack them now? The files stay on disk; only Git's index changes"; then
    if (cd "$repo_root" && printf '%s\0' "${files[@]}" |
      GIT_LITERAL_PATHSPECS=1 xargs -0 git rm -r --cached --quiet --); then
      printf 'Untracked %d file(s). Commit this together with the .gitignore change:\n' "${#files[@]}"
      printf '  git add .gitignore && git commit -m "Stop tracking local LLM Wiki state"\n'
    else
      printf 'Warning: git rm --cached did not complete; nothing else was changed.\n' >&2
    fi
  else
    printf 'Left them tracked. To untrack them later (keeping the files), run from the wiki root:\n'
    printf '  git ls-files -z -ci --exclude-standard --'
    printf " '%s'" "$@"
    printf ' | GIT_LITERAL_PATHSPECS=1 xargs -0 git rm --cached --quiet --\n'
  fi
}

# ingest-google-drive keeps the last read of each tracked Drive file in
# .llm-wiki/google-drive/cache/, only to diff the next read. Drive content
# stays off Git. config.toml (the tracked links) and state.jsonl (what was
# summarized when) sit beside it and are committed.
ensure_google_drive_gitignore() {
  ensure_gitignore_patterns "LLM Wiki ingest-google-drive: cached Drive content (config.toml and state.jsonl are committed)" \
    ".llm-wiki/google-drive/cache/"
}
