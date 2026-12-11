#!/usr/bin/env bash

set -Eeuo pipefail

# Refresh one or more Slackdump archive directories before Slack workflows use
# them. The archive itself is deliberately kept outside the mutable state
# directory; only refresh logs and status summaries are written here.

repo_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
state_root="$repo_root/.llm-wiki/slack"
slackdump="${SLACKDUMP_BIN:-slackdump}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# send-slack sits beside refresh-slack once installed (skills/refresh-slack and
# skills/send-slack), and two levels up in the template (ingest-slack/refresh-slack).
send_slack_candidates=("$script_dir/../send-slack/slack_send.py" "$script_dir/../../send-slack/slack_send.py")
send_slack_helper="${SEND_SLACK_HELPER:-}"
if [[ -z "$send_slack_helper" ]]; then
    for candidate in "${send_slack_candidates[@]}"; do
        if [[ -f "$candidate" ]]; then
            send_slack_helper="$candidate"
            break
        fi
    done
fi
log_retention_days="${REFRESH_LOG_RETENTION_DAYS:-7}"
failed_log_retention_days="${REFRESH_FAILED_LOG_RETENTION_DAYS:-30}"
lock_stale_minutes="${REFRESH_LOCK_STALE_MINUTES:-15}"

usage() {
    cat <<'EOF'
Usage: refresh_slack.sh ARCHIVE [ARCHIVE ...]

Run `slackdump resume` and `slackdump resume --dedupe` for each archive.
If no archive is supplied, archives are discovered below raw/Slack that contain
slackdump.sqlite.

After a successful refresh, if send-slack has a response manifest, run
`slack_send.py reconcile` to record the archived timestamps of posts that were
sent by webhook. A reconcile failure is reported as a warning only.

Each run writes a log under .llm-wiki/slack/ARCHIVE/refresh/logs/. Logs of
successful runs are kept for REFRESH_LOG_RETENTION_DAYS and other logs for
REFRESH_FAILED_LOG_RETENTION_DAYS, judged by the date in the file name.

Environment:
  SLACKDUMP_BIN                      Slackdump executable (default: slackdump)
  SEND_SLACK_HELPER                  send-slack helper to reconcile with
                                     (default: ../send-slack/slack_send.py when
                                     installed, else ../../send-slack/slack_send.py)
  REFRESH_LOG_RETENTION_DAYS         successful-run logs (default: 7)
  REFRESH_FAILED_LOG_RETENTION_DAYS  failed-run logs (default: 30)
  REFRESH_LOCK_STALE_MINUTES         age after which a lock with no owner
                                     record is treated as stale (default: 15)
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

for setting in log_retention_days failed_log_retention_days lock_stale_minutes; do
    if [[ ! "${!setting}" =~ ^[0-9]+$ ]]; then
        printf 'Error: %s must be a whole number, got: %s\n' "$setting" "${!setting}" >&2
        exit 2
    fi
done

if ! command -v "$slackdump" >/dev/null 2>&1; then
    printf 'Error: Slackdump executable not found: %s\n' "$slackdump" >&2
    exit 127
fi

declare -a archives=()
if (( $# > 0 )); then
    archives=("$@")
else
    while IFS= read -r -d '' database; do
        archives+=("$(dirname "$database")")
    done < <(find -H "$repo_root/raw/Slack" -type f -name slackdump.sqlite -print0 2>/dev/null)
fi

if (( ${#archives[@]} == 0 )); then
    printf 'Error: no Slackdump archives supplied or discovered.\n' >&2
    exit 1
fi

mkdir -p "$state_root"

json_summary() {
    local output_path="$1"
    local archive="$2"
    local started_at="$3"
    local completed_at="$4"
    local resume_status="$5"
    local dedupe_status="$6"
    local log_path="$7"
    local overall_status="$8"

    python3 - "$output_path" "$archive" "$started_at" "$completed_at" \
        "$resume_status" "$dedupe_status" "$log_path" "$overall_status" <<'PY'
import json
import sys
from pathlib import Path

(output, archive, started, completed, resume, dedupe, log, status) = sys.argv[1:]
payload = {
    "archive": archive,
    "started_at": started,
    "completed_at": completed,
    "resume": {"status": "success" if resume == "0" else "failed", "exit_code": int(resume)},
    "dedupe": {"status": "success" if dedupe == "0" else "failed", "exit_code": int(dedupe)},
    "status": status,
    "log": log,
}
Path(output).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
PY
}

# Delete old logs. Age comes from the UTC timestamp in the file name, not
# mtime, because cloud sync can reset mtimes. A log whose last
# "Refresh status:" line is not "success" is kept for the longer period.
prune_logs() {
    local log_dir="$1"
    local current_log="$2"
    python3 - "$log_dir" "$current_log" "$log_retention_days" "$failed_log_retention_days" <<'PY'
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

log_dir, current, keep_success, keep_failed = sys.argv[1:]
now = datetime.now(timezone.utc)
pattern = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{6}Z)\.log$")
removed = 0
for path in Path(log_dir).glob("*.log"):
    match = pattern.match(path.name)
    if not match or str(path) == current:
        continue
    created = datetime.strptime(match.group(1), "%Y-%m-%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    statuses = re.findall(r"Refresh status: (\w+)", path.read_text(encoding="utf-8", errors="replace"))
    days = int(keep_success) if statuses and statuses[-1] == "success" else int(keep_failed)
    if now - created > timedelta(days=days):
        path.unlink()
        removed += 1
if removed:
    print(f"Pruned {removed} old refresh log(s) in {log_dir}")
PY
}

held_lock=""

release_lock() {
    if [[ -n "$held_lock" ]]; then
        rm -f "$held_lock/owner"
        rmdir "$held_lock" 2>/dev/null || true
        held_lock=""
    fi
}

# A RETURN trap alone does not run when the script is interrupted or killed.
trap release_lock EXIT
trap 'release_lock; exit 130' INT
trap 'release_lock; exit 143' TERM

# Take the per-archive lock, recording this process as its owner. A lock left
# behind by a killed refresh is taken over when its owner PID is no longer
# running, or when it has no owner record and is older than the stale limit.
# A lock whose owner is still running is always respected.
acquire_lock() {
    local lock_dir="$1"
    local archive="$2"

    if ! mkdir "$lock_dir" 2>/dev/null; then
        local owner_pid="" owner_started="" stale_reason=""
        if [[ -f "$lock_dir/owner" ]]; then
            owner_pid="$(sed -n 's/^pid=//p' "$lock_dir/owner")"
            owner_started="$(sed -n 's/^started_at=//p' "$lock_dir/owner")"
        fi
        if [[ "$owner_pid" =~ ^[0-9]+$ ]]; then
            if ! kill -0 "$owner_pid" 2>/dev/null; then
                stale_reason="owner PID $owner_pid (started ${owner_started:-at an unknown time}) is no longer running"
            fi
        elif [[ -n "$(find "$lock_dir" -maxdepth 0 -mmin +"$lock_stale_minutes" 2>/dev/null)" ]]; then
            stale_reason="no owner record and older than $lock_stale_minutes minutes"
        fi

        if [[ -z "$stale_reason" ]]; then
            if [[ -n "$owner_pid" ]]; then
                printf 'Error: another refresh is already running for %s (PID %s, started %s)\n' \
                    "$archive" "$owner_pid" "${owner_started:-unknown}" >&2
            else
                printf 'Error: another refresh is already running for %s (lock has no owner record; it is treated as stale after %s minutes: %s)\n' \
                    "$archive" "$lock_stale_minutes" "$lock_dir" >&2
            fi
            return 1
        fi

        printf 'Stale lock removed for %s: %s\n' "$archive" "$stale_reason" >&2
        rm -f "$lock_dir/owner"
        rmdir "$lock_dir" 2>/dev/null || true
        if ! mkdir "$lock_dir" 2>/dev/null; then
            printf 'Error: another refresh took the lock for %s first\n' "$archive" >&2
            return 1
        fi
    fi

    held_lock="$lock_dir"
    printf 'pid=%s\nstarted_at=%s\n' "$$" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" > "$lock_dir/owner"
}

refresh_archive() {
    local archive="$1"
    local archive_name
    archive_name="$(basename "${archive%/}")"

    if [[ -z "$archive" ]]; then
        printf 'Error: empty archive path; pass a Slackdump archive directory or no argument to discover archives under raw/Slack.\n' >&2
        return 1
    fi

    if [[ ! -d "$archive" ]]; then
        printf 'Error: archive directory not found: %s\n' "$archive" >&2
        return 1
    fi

    # Check before running Slackdump or creating any state folder: a parent
    # folder such as `.` or raw/Slack/<channel> passes -d but is not an archive.
    if [[ ! -f "$archive/slackdump.sqlite" ]]; then
        printf 'Error: not a Slackdump archive (no slackdump.sqlite): %s\n' "$archive" >&2
        local -a nested=()
        local child
        for child in "${archive%/}"/*/; do
            [[ -f "${child}slackdump.sqlite" ]] && nested+=("${child%/}")
        done
        if (( ${#nested[@]} == 1 )); then
            printf 'Did you mean %s?\n' "${nested[0]}" >&2
        elif (( ${#nested[@]} > 1 )); then
            printf 'It contains %s archives; pass one of them, or no argument to refresh all.\n' "${#nested[@]}" >&2
        fi
        return 1
    fi

    local refresh_root="$state_root/$archive_name/refresh"
    local log_dir="$refresh_root/logs"
    local timestamp
    timestamp="$(date -u '+%Y-%m-%dT%H%M%SZ')"
    local log_path="$log_dir/$timestamp.log"
    local summary_path="$refresh_root/latest.json"
    local lock_dir="$refresh_root/.lock"
    local started_at
    started_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    local resume_status=1
    local dedupe_status=1

    mkdir -p "$log_dir"
    acquire_lock "$lock_dir" "$archive" || return 1

    {
        printf '[%s] Starting Slackdump refresh: %s\n' "$started_at" "$archive"
        printf '[%s] Command: %s resume %q\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$slackdump" "$archive"
    } | tee -a "$log_path"

    set +e
    "$slackdump" resume "$archive" 2>&1 | tee -a "$log_path"
    resume_status=${PIPESTATUS[0]}
    set -e
    printf '[%s] Resume exit code: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$resume_status" | tee -a "$log_path"

    if (( resume_status == 0 )); then
        printf '[%s] Command: %s resume --dedupe %q\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$slackdump" "$archive" | tee -a "$log_path"
        set +e
        "$slackdump" resume --dedupe "$archive" 2>&1 | tee -a "$log_path"
        dedupe_status=${PIPESTATUS[0]}
        set -e
        printf '[%s] Resume --dedupe exit code: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$dedupe_status" | tee -a "$log_path"
    else
        printf '[%s] Skipping dedupe because resume failed\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" | tee -a "$log_path"
    fi

    local completed_at
    completed_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    local overall_status="failed"
    if (( resume_status == 0 && dedupe_status == 0 )); then
        overall_status="success"
    fi
    json_summary "$summary_path" "$archive" "$started_at" "$completed_at" \
        "$resume_status" "$dedupe_status" "$log_path" "$overall_status"
    printf '[%s] Refresh status: %s\n' "$completed_at" "$overall_status" | tee -a "$log_path"

    if ! prune_logs "$log_dir" "$log_path"; then
        printf 'Warning: could not prune old refresh logs in %s\n' "$log_dir" >&2
    fi
    release_lock

    [[ "$overall_status" == "success" ]]
}

# Refresh state is kept per archive directory name. When an archive is deleted
# from raw/Slack, report its leftover refresh folder. Only the refresh folder
# is regenerable; the archive's manifests, decisions and rules are ingest
# history and must stay.
report_orphaned_refresh_state() {
    local refresh_dir archive_name
    [[ -d "$repo_root/raw/Slack" ]] || return 0
    for refresh_dir in "$state_root"/*/refresh; do
        [[ -d "$refresh_dir" ]] || continue
        archive_name="$(basename "$(dirname "$refresh_dir")")"
        if [[ -z "$(find -H "$repo_root/raw/Slack" -type d -name "$archive_name" -print -quit 2>/dev/null)" ]]; then
            printf 'Note: no archive named %s under raw/Slack; its refresh logs can be removed: %s\n' \
                "$archive_name" "$refresh_dir"
        fi
    done
}

# Webhook sends return no message timestamp. Once the refreshed archive holds
# the bot's posts, record their timestamps in the send-slack manifest so later
# work can cite them or reply in their threads. Never fails the refresh.
reconcile_send_manifest() {
    [[ -f "$state_root/send-slack-manifest.jsonl" ]] || return 0
    if [[ -z "$send_slack_helper" || ! -f "$send_slack_helper" ]]; then
        printf 'Note: send-slack manifest found but helper is missing: %s\n' \
            "${send_slack_helper:-${send_slack_candidates[*]}}" >&2
        return 0
    fi
    printf 'Reconciling send-slack manifest with the refreshed archive\n'
    if ! python3 "$send_slack_helper" reconcile; then
        printf 'Warning: send-slack reconcile failed; refresh results are unaffected.\n' >&2
    fi
}

overall_exit=0
for archive in "${archives[@]}"; do
    if ! refresh_archive "$archive"; then
        overall_exit=1
    fi
done

if (( overall_exit == 0 )); then
    reconcile_send_manifest
fi
report_orphaned_refresh_state

exit "$overall_exit"
