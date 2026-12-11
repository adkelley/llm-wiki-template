#!/usr/bin/env python3
"""Background watcher for ingest-sweep.

Runs the cheap checks of a sweep itself and prints one line only when
something new appears or a check starts failing. Started through the agent's
background monitor (Claude Code's Monitor tool), every printed line wakes the
agent, which then runs the pass the line names. Quiet checks print nothing,
so they cost no model tokens.

Two schedules (only for channels that are installed and not disabled):
- Slack, every [slack] check_interval (default 2 minutes): refresh-slack
  refresh_slack.sh, then slack_ingest.py threads, for every slackdump.sqlite
  under raw/Slack/ at any depth. A new message prints
  "new slack=N - run /ingest-sweep only slack".
- Full check, every --interval (the user's cycle): ingest_guard.py audit for
  raw/ and an ingest-mail scan (headers only, minus [mail] noise_senders,
  noise_subjects and other_projects). A change prints
  "new raw=N mail=N - run /ingest-sweep".
- Google Drive files tracked by ingest-google-drive ([[files]] in the wiki's
  .llm-wiki/google-drive/config.toml), at the same cycle. Only the agent's
  Drive connector can read them, so when the full check has nothing new to
  announce from raw/ or mail it prints "due drive=N - run /ingest-sweep only
  drive"; a "new raw=..." line runs a full pass, which covers Drive anyway.

Apple Notes, voice memos and Otter are not polled here; a full sweep checks
them when it runs.

State lives in .llm-wiki/ingest-sweep/watch.json (gitignored): what was
already announced, and when the last full check ran, so a restarted watcher
neither repeats itself nor runs the full check early or never. While a sweep
holds .llm-wiki/ingest-sweep/sweep.lock (under 30 minutes old), nothing runs.
Only one watcher runs per wiki: it holds .llm-wiki/ingest-sweep/watch.pid, and
a second one exits with "watcher already running (pid N)".

Rule lists ([raw] noise_globs, [mail] noise_senders, noise_subjects,
other_projects) are read from the skill's config.toml and from the wiki's
committed .llm-wiki/ingest-sweep/rules.toml, and merged.
"""
from __future__ import annotations

import argparse
import atexit
import fnmatch
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

SKILL_DIR = Path(__file__).resolve().parent
SKILLS_ROOT = SKILL_DIR.parent
STALE_LOCK_SECONDS = 30 * 60
COMMAND_TIMEOUT = 15 * 60
CHANNELS = ("raw", "mail", "drive", "slack")
FULL_CHANNELS = ("raw", "mail")
DEFAULT_SLACK_INTERVAL = 120
# A 2-minute Slack refresh writes a log per archive per check. Keep the logs of
# successful watcher refreshes for 1 day instead of 7 unless the user set it.
WATCHER_LOG_RETENTION_DAYS = "1"
# Per-wiki rule lists, committed with the wiki. Merged with the same lists in
# the skill's config.toml, which holds machine settings.
RULES_PATH = Path(".llm-wiki") / "ingest-sweep" / "rules.toml"
RULE_KEYS = {
    "raw": ("noise_globs",),
    "mail": ("noise_senders", "noise_subjects", "other_projects"),
}
PID_FILE = "watch.pid"
# Tracked Drive files, owned by the ingest-google-drive skill.
DRIVE_CONFIG_PATH = Path(".llm-wiki") / "google-drive" / "config.toml"
DRIVE_HELPER = Path("ingest-google-drive") / "drive_track.py"


def emit(line: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%H:%MZ")
    print(f"ingest-watch {stamp}: {line}", flush=True)


def find_wiki_root(start: Path) -> Path | None:
    for candidate in (start, *start.parents):
        if (candidate / "raw").is_dir() and (candidate / "scripts" / "wiki").is_dir():
            return candidate
    return None


def parse_interval(text: str) -> int:
    match = re.fullmatch(r"\s*(\d+)\s*(s|sec|m|min|h|hr)?\s*", text.lower())
    if not match:
        raise argparse.ArgumentTypeError(f"not an interval: {text!r} (try 10m)")
    value, unit = int(match.group(1)), match.group(2) or "m"
    seconds = value * {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600}[unit]
    if seconds < 60:
        raise argparse.ArgumentTypeError("the interval must be at least 1 minute")
    return seconds


def read_toml(path: Path, label: str) -> tuple[dict, str | None]:
    if not path.is_file():
        return {}, None
    if tomllib is None:
        return {}, f"{label} ignored (needs Python 3.11+)"
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle), None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return {}, f"{label} unreadable ({exc})"


def load_config(wiki: Path) -> tuple[dict, list[str]]:
    """Machine settings from {skill_dir}/config.toml, plus the wiki's committed
    rule lists from .llm-wiki/ingest-sweep/rules.toml. Rule lists from both
    files are merged; any other key in rules.toml is ignored and reported."""
    config, config_note = read_toml(SKILL_DIR / "config.toml", "config.toml")
    rules, rules_note = read_toml(wiki / RULES_PATH, "rules.toml")
    notes = [note for note in (config_note, rules_note) if note]
    ignored = []
    for section, value in rules.items():
        keys = value if isinstance(value, dict) else {None: value}
        for key, items in keys.items():
            name = f"{section}.{key}" if key else section
            if key not in RULE_KEYS.get(section, ()) or not isinstance(items, list):
                ignored.append(name)
                continue
            merged = config.setdefault(section, {}).get(key) or []
            if not isinstance(merged, list):
                merged = []
            config[section][key] = merged + [i for i in items if i not in merged]
    if ignored:
        notes.append("rules.toml: ignored " + ", ".join(ignored)
                     + " (only rule lists belong there; settings go in config.toml)")
    return config, notes


def run_json(args: list[str], cwd: Path) -> tuple[object | None, str | None]:
    try:
        result = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, timeout=COMMAND_TIMEOUT
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, type(exc).__name__
    if result.returncode != 0:
        return None, f"exit {result.returncode}"
    try:
        return json.loads(result.stdout), None
    except json.JSONDecodeError:
        return None, "unreadable output"


def check_raw(wiki: Path, config: dict) -> tuple[list[str], list[str]]:
    data, error = run_json(
        [sys.executable, "scripts/wiki/ingest_guard.py", "audit"], wiki
    )
    if error:
        return [], [f"raw-audit ({error})"]
    globs = config.get("raw", {}).get("noise_globs", [])
    items = []
    for entry in data.get("files", []):
        path = entry.get("source_path", "")
        if entry.get("status") != "new":
            continue
        if path.startswith(("raw/Slack/", "raw/assets/")):
            continue
        if any(fnmatch.fnmatch(path, pattern) for pattern in globs):
            continue
        items.append(f"raw:{path}")
    return items, []


def is_mail_noise(envelope: dict, mail_config: dict) -> bool:
    sender = (envelope.get("from_addr") or {}).get("addr") or ""
    subject = envelope.get("subject") or ""
    if any(
        fnmatch.fnmatch(sender.lower(), pattern.lower())
        for pattern in mail_config.get("noise_senders", [])
    ):
        return True
    if any(
        fnmatch.fnmatch(subject.lower(), pattern.lower())
        for pattern in mail_config.get("noise_subjects", [])
    ):
        return True
    return any(
        name.lower() in subject.lower() for name in mail_config.get("other_projects", [])
    )


def check_mail(wiki: Path, config: dict) -> tuple[list[str], list[str]]:
    mail_dir = SKILLS_ROOT / "ingest-mail"
    mail_config = config.get("mail", {})
    limit = str(mail_config.get("scan_limit", 25))
    data, error = run_json(
        [sys.executable, str(mail_dir / "scan_mail.py"), "scan",
         "--skill-dir", str(mail_dir), "--limit", limit],
        wiki,
    )
    if error or not data.get("ok", False):
        return [], [f"mail-scan ({error or 'not ok'})"]
    items = []
    for candidate in data.get("candidates", []):
        envelope = candidate.get("envelope") or {}
        if is_mail_noise(envelope, mail_config):
            continue
        items.append(
            f"mail:{envelope.get('account')}/{envelope.get('folder')}:{envelope.get('id')}"
        )
    return items, []


def find_slack_archives(wiki: Path) -> tuple[list[Path], bool]:
    """Every slackdump.sqlite under raw/Slack/, at any depth, as refresh_slack.sh
    finds them (`find -H`: a symlinked raw/Slack is followed, links inside it
    are not). Also says whether raw/Slack/ holds any file at all."""
    root = wiki / "raw" / "Slack"
    databases, has_files = [], False
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        has_files = has_files or any(name != ".DS_Store" for name in files)
        if "slackdump.sqlite" in files:
            databases.append(Path(folder) / "slackdump.sqlite")
            dirs[:] = []  # an archive's own folders hold no other archive
    return databases, has_files


def check_slack(wiki: Path) -> tuple[list[str], list[str], list[str], list[str]]:
    """Returns the pending items, errors, notes and the archives checked."""
    refresh = SKILLS_ROOT / "refresh-slack" / "refresh_slack.sh"
    ingest = SKILLS_ROOT / "ingest-slack" / "slack_ingest.py"
    items, errors, notes = [], [], []
    databases, has_files = find_slack_archives(wiki)
    archives = [str(db.parent.relative_to(wiki)) for db in databases]
    if not databases and has_files:
        errors.append("slack: no slackdump.sqlite found under raw/Slack")
    for database in databases:
        archive = database.parent
        name = archive.name
        if refresh.is_file():
            env = dict(os.environ)
            env.setdefault("REFRESH_LOG_RETENTION_DAYS", WATCHER_LOG_RETENTION_DAYS)
            try:
                result = subprocess.run(
                    ["bash", str(refresh), str(archive.relative_to(wiki))],
                    cwd=wiki, env=env, capture_output=True, text=True,
                    timeout=COMMAND_TIMEOUT,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                errors.append(f"slack-refresh:{name} ({type(exc).__name__})")
                continue
            if result.returncode != 0:
                if "already running" in result.stdout + result.stderr:
                    notes.append(f"slack-refresh:{name} skipped (another refresh is running)")
                else:
                    errors.append(f"slack-refresh:{name} (exit {result.returncode})")
                continue
        data, error = run_json(
            [sys.executable, str(ingest), "threads", "--no-prompt",
             "--database", str(database.relative_to(wiki)), "--format", "json"],
            wiki,
        )
        if error:
            errors.append(f"slack-threads:{name} ({error})")
            continue
        for json_archive in data.get("archives", []):
            for group in json_archive.get("thread_groups", []):
                for message in group.get("messages", []):
                    # A reopened thread also lists its ingested and skipped
                    # messages; only candidates are new.
                    if message.get("state", "candidate") != "candidate":
                        continue
                    items.append(
                        f"slack:{message.get('channel_id')}:{message.get('message_ts')}"
                    )
    return items, errors, notes, archives


def drive_files(wiki: Path) -> tuple[list[dict], str | None]:
    """The [[files]] entries with an id in the wiki's ingest-google-drive
    config, or none when that skill is not installed."""
    if not (SKILLS_ROOT / DRIVE_HELPER).is_file():
        return [], None
    data, note = read_toml(wiki / DRIVE_CONFIG_PATH, "google-drive config.toml")
    files = data.get("files", [])
    if not isinstance(files, list):
        return [], note
    return [f for f in files if isinstance(f, dict) and f.get("id")], note


def enabled_channels(config: dict, drive: int = 0) -> list[str]:
    disabled = set(config.get("disabled", []))
    available = {
        "raw": True,
        "mail": (SKILLS_ROOT / "ingest-mail" / "scan_mail.py").is_file()
        and (SKILLS_ROOT / "ingest-mail" / "config.toml").is_file(),
        "drive": drive > 0,
        "slack": (SKILLS_ROOT / "ingest-slack" / "slack_ingest.py").is_file(),
    }
    return [name for name in CHANNELS if available[name] and name not in disabled]


def sweep_lock_age(state_dir: Path) -> float | None:
    lock = state_dir / "sweep.lock"
    try:
        return time.time() - lock.stat().st_mtime
    except FileNotFoundError:
        return None


def signature_of(items: list[str], errors: list[str]) -> str:
    return hashlib.sha256(
        "\n".join(sorted(items) + ["--"] + sorted(errors)).encode()
    ).hexdigest()[:16]


def read_state(state_dir: Path) -> dict:
    try:
        state = json.loads((state_dir / "watch.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return state if isinstance(state, dict) else {}


def write_state(state_dir: Path, state: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "watch.json").write_text(json.dumps(state, indent=1) + "\n")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slack_interval_from(config: dict) -> tuple[int, str | None]:
    value = config.get("slack", {}).get("check_interval")
    if value is None:
        return DEFAULT_SLACK_INTERVAL, None
    try:
        return parse_interval(str(value)), None
    except argparse.ArgumentTypeError as exc:
        return DEFAULT_SLACK_INTERVAL, f"[slack] check_interval ignored ({exc})"


def slack_tick(wiki: Path, state: dict) -> None:
    """Check Slack and announce messages not announced before."""
    previous = state.get("slack", {})
    announced = set(previous.get("announced", []))
    items, errors, notes, archives = check_slack(wiki)
    pending = set(items)
    new = sorted(pending - announced)
    error_signature = signature_of([], errors)
    errors_changed = bool(errors) and error_signature != previous.get("error_signature")
    # Keep everything still pending as announced. While a check fails, also keep
    # what was announced before, so a recovered archive is not re-announced.
    state["slack"] = {
        "announced": sorted(pending | (announced if errors else set())),
        "error_signature": error_signature,
        "checked_at": now_iso(),
        "archives": archives,
    }
    if not (new or errors_changed):
        return
    line = f"new slack={len(new)}"
    if errors:
        line += " ERRORS: " + "; ".join(errors)
    if notes:
        line += " NOTE: " + "; ".join(notes)
    emit(line + " - run /ingest-sweep only slack")


def full_tick(wiki: Path, state: dict, config: dict, channels: list[str],
              alerts: list[str], drive: int = 0) -> None:
    """Check raw/ and mail at the user's cycle; say when Drive files are due."""
    items, errors = [], list(alerts)
    if "raw" in channels:
        found, failed = check_raw(wiki, config)
        items += found
        errors += failed
    if "mail" in channels:
        found, failed = check_mail(wiki, config)
        items += found
        errors += failed
    signature = signature_of(items, errors)
    previous = state.get("full", {}).get("signature")
    state["full"] = {
        "signature": signature,
        "checked_at": now_iso(),
        "checked_epoch": time.time(),
        "counts": {c: sum(i.startswith(c + ":") for i in items) for c in channels},
        "errors": errors,
    }
    if signature == previous or not (items or errors):
        if drive:  # nothing for a full pass, which would have covered Drive
            emit(f"due drive={drive} - run /ingest-sweep only drive")
        return
    counts = " ".join(f"{c}={sum(i.startswith(c + ':') for i in items)}" for c in channels)
    line = f"new {counts}"
    if errors:
        line += " ERRORS: " + "; ".join(errors)
    emit(line + " - run /ingest-sweep")


def full_check_due(state: dict, interval: int) -> bool:
    last = state.get("full", {}).get("checked_epoch")
    return not isinstance(last, (int, float)) or time.time() - last >= interval


def tick(wiki: Path, state_dir: Path, interval: int, only: list[str] | None,
         force_full: bool = False) -> int:
    """Run the Slack check, and the full check when it is due.

    Returns the number of seconds until the next tick."""
    config, config_notes = load_config(wiki)
    slack_interval, interval_note = slack_interval_from(config)
    tracked, drive_note = drive_files(wiki)
    channels = [c for c in enabled_channels(config, len(tracked)) if not only or c in only]
    slack_on = "slack" in channels
    full_channels = [c for c in channels if c in FULL_CHANNELS]
    drive = len(tracked) if "drive" in channels else 0
    if "drive" in config.get("disabled", []) or (only and "drive" not in only):
        drive_note = None

    alerts = config_notes + [note for note in (interval_note, drive_note) if note]
    age = sweep_lock_age(state_dir)
    if age is not None:
        if age < STALE_LOCK_SECONDS:
            # A sweep is running; it will pick everything up. Check again soon.
            return slack_interval if slack_on else min(interval, DEFAULT_SLACK_INTERVAL)
        alerts.append("stale sweep lock (over 30 min old)")

    state = read_state(state_dir)
    if slack_on:
        slack_tick(wiki, state)
    if (full_channels or drive) and (force_full or full_check_due(state, interval)):
        full_tick(wiki, state, config, full_channels, alerts, drive)
    elif alerts and not (full_channels or drive):
        emit("ERRORS: " + "; ".join(alerts) + " - run /ingest-sweep")
    write_state(state_dir, state)

    if slack_on:
        return slack_interval
    last = state.get("full", {}).get("checked_epoch", time.time())
    return max(60, int(interval - (time.time() - last)))


def pid_alive(pid: int) -> bool:
    """True if pid is a running process that looks like this watcher."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    try:  # after a reboot the pid may belong to another program
        command = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                 capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return True
    return not command.strip() or "ingest_watch" in command


def claim_pid_file(state_dir: Path) -> int | None:
    """Write watch.pid for this process. Returns the pid of a live watcher
    already holding it instead, if there is one. A stale file is replaced."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / PID_FILE
    for _ in range(2):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            try:
                other = int(path.read_text().strip() or 0)
            except (OSError, ValueError):
                other = 0
            if other != os.getpid() and pid_alive(other):
                return other
            path.unlink(missing_ok=True)  # stale: its watcher is gone
            continue
        with os.fdopen(fd, "w") as handle:
            handle.write(f"{os.getpid()}\n")
        return None
    return None


def release_pid_file(state_dir: Path) -> None:
    path = state_dir / PID_FILE
    try:
        if int(path.read_text().strip()) == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--interval", type=parse_interval, default=600,
                        help="the user's cycle for raw/, mail and Drive, e.g. 30m (default 10m)")
    parser.add_argument("--once", action="store_true",
                        help="run one tick (Slack, plus the full check if due) and exit")
    parser.add_argument("--full", action="store_true",
                        help="with --once: run the full check now even if not due")
    parser.add_argument("--wiki", type=Path, help="wiki root (default: found from here)")
    parser.add_argument("--only", help="comma-separated channels to check: raw,mail,drive,slack")
    args = parser.parse_args(argv)

    wiki = args.wiki.resolve() if args.wiki else find_wiki_root(Path.cwd()) or find_wiki_root(SKILL_DIR)
    if wiki is None or not (wiki / "raw").is_dir():
        emit("error: wiki root not found (no raw/ and scripts/wiki/); watcher stopped")
        return 1
    only = [c.strip() for c in args.only.split(",")] if args.only else None
    state_dir = wiki / ".llm-wiki" / "ingest-sweep"

    if not args.once:  # one watcher per wiki; --once is a manual check
        other = claim_pid_file(state_dir)
        if other is not None:
            emit(f"watcher already running (pid {other}); not starting another")
            return 1
        atexit.register(release_pid_file, state_dir)
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(signum, lambda *_: sys.exit(0))

    while True:
        wait = DEFAULT_SLACK_INTERVAL
        try:
            wait = tick(wiki, state_dir, args.interval, only, force_full=args.full)
        except Exception as exc:  # a failed check must never end the watcher silently
            emit(f"ERRORS: watcher check failed ({type(exc).__name__}: {exc}) - run /ingest-sweep")
        if args.once:
            return 0
        time.sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
