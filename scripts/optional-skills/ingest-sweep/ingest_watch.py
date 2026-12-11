#!/usr/bin/env python3
"""Background watcher for ingest-sweep.

Runs the cheap checks of a sweep itself and prints one line only when the set
of pending items or errors changes. Started through the agent's background
monitor (Claude Code's Monitor tool), every printed line wakes the agent,
which then runs /ingest-sweep once. Quiet checks print nothing, so they cost
no model tokens.

Checks (only for channels that are installed and not disabled in config.toml):
- raw:   scripts/wiki/ingest_guard.py audit -> files with status "new"
- mail:  ingest-mail scan_mail.py scan (headers only) -> candidates, minus
         [mail] noise_senders, noise_subjects and other_projects
- slack: refresh-slack refresh_slack.sh, then slack_ingest.py threads ->
         messages not yet ingested or skipped

Apple Notes, voice memos and Otter are not polled here; the sweep checks them
when it runs.

State lives in .llm-wiki/ingest-sweep/watch.json (gitignored), so a restarted
watcher does not announce the same items again. While a sweep holds
.llm-wiki/ingest-sweep/sweep.lock (under 30 minutes old), checks are skipped.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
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
CHANNELS = ("raw", "mail", "slack")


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


def load_config() -> tuple[dict, str | None]:
    path = SKILL_DIR / "config.toml"
    if not path.is_file():
        return {}, None
    if tomllib is None:
        return {}, "config.toml ignored (needs Python 3.11+)"
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle), None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return {}, f"config.toml unreadable ({exc})"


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


def check_slack(wiki: Path) -> tuple[list[str], list[str], list[str]]:
    refresh = SKILLS_ROOT / "refresh-slack" / "refresh_slack.sh"
    ingest = SKILLS_ROOT / "ingest-slack" / "slack_ingest.py"
    items, errors, notes = [], [], []
    for database in sorted((wiki / "raw" / "Slack").glob("*/slackdump.sqlite")):
        archive = database.parent
        name = archive.name
        if refresh.is_file():
            try:
                result = subprocess.run(
                    ["bash", str(refresh), str(archive.relative_to(wiki))],
                    cwd=wiki, capture_output=True, text=True, timeout=COMMAND_TIMEOUT,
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
                    items.append(
                        f"slack:{message.get('channel_id')}:{message.get('message_ts')}"
                    )
    return items, errors, notes


def enabled_channels(config: dict) -> list[str]:
    disabled = set(config.get("disabled", []))
    available = {
        "raw": True,
        "mail": (SKILLS_ROOT / "ingest-mail" / "scan_mail.py").is_file()
        and (SKILLS_ROOT / "ingest-mail" / "config.toml").is_file(),
        "slack": (SKILLS_ROOT / "ingest-slack" / "slack_ingest.py").is_file(),
    }
    return [name for name in CHANNELS if available[name] and name not in disabled]


def sweep_lock_age(state_dir: Path) -> float | None:
    lock = state_dir / "sweep.lock"
    try:
        return time.time() - lock.stat().st_mtime
    except FileNotFoundError:
        return None


def check_once(wiki: Path, state_dir: Path, only: list[str] | None = None) -> None:
    age = sweep_lock_age(state_dir)
    # errors and alerts are part of the signature, so each is announced once;
    # notes only ride along when something else is announced.
    errors, notes = [], []
    if age is not None:
        if age < STALE_LOCK_SECONDS:
            return  # a sweep is running; it will pick everything up
        errors.append("stale sweep lock (over 30 min old)")

    config, config_note = load_config()
    if config_note:
        errors.append(config_note)
    channels = [c for c in enabled_channels(config) if not only or c in only]
    items = []
    if "raw" in channels:
        found, failed = check_raw(wiki, config)
        items += found
        errors += failed
    if "mail" in channels:
        found, failed = check_mail(wiki, config)
        items += found
        errors += failed
    if "slack" in channels:
        found, failed, skipped = check_slack(wiki)
        items += found
        errors += failed
        notes += skipped

    signature = hashlib.sha256(
        "\n".join(sorted(items) + ["--"] + sorted(errors)).encode()
    ).hexdigest()[:16]
    state_file = state_dir / "watch.json"
    try:
        previous = json.loads(state_file.read_text()).get("signature")
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        previous = None
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "signature": signature,
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "counts": {c: sum(i.startswith(c + ":") for i in items) for c in channels},
                "errors": errors,
            }
        )
        + "\n"
    )

    if signature == previous or not (items or errors):
        return
    counts = " ".join(
        f"{c}={sum(i.startswith(c + ':') for i in items)}" for c in channels
    )
    line = f"new {counts}"
    if errors:
        line += " ERRORS: " + "; ".join(errors)
    if notes:
        line += " NOTE: " + "; ".join(notes)
    emit(line + " - run /ingest-sweep")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--interval", type=parse_interval, default=600,
                        help="time between checks, e.g. 10m (default 10m)")
    parser.add_argument("--once", action="store_true", help="run one check and exit")
    parser.add_argument("--wiki", type=Path, help="wiki root (default: found from here)")
    parser.add_argument("--only", help="comma-separated channels to check: raw,mail,slack")
    args = parser.parse_args(argv)

    wiki = args.wiki.resolve() if args.wiki else find_wiki_root(Path.cwd()) or find_wiki_root(SKILL_DIR)
    if wiki is None or not (wiki / "raw").is_dir():
        emit("error: wiki root not found (no raw/ and scripts/wiki/); watcher stopped")
        return 1
    only = [c.strip() for c in args.only.split(",")] if args.only else None
    state_dir = wiki / ".llm-wiki" / "ingest-sweep"

    while True:
        try:
            check_once(wiki, state_dir, only)
        except Exception as exc:  # a failed check must never end the watcher silently
            emit(f"ERRORS: watcher check failed ({type(exc).__name__}: {exc}) - run /ingest-sweep")
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
