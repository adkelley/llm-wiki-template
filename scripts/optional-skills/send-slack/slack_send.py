#!/usr/bin/env python3
"""Find Slack bot mentions, send confirmed webhook responses, and dismiss
mentions that need no reply."""

from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import re
import sqlite3
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

try:
    from datetime import UTC
except ImportError:  # Python 3.10
    from datetime import timezone

    UTC = timezone.utc  # noqa: UP017 -- datetime.UTC was added in Python 3.11.

ROOT = Path(__file__).resolve().parents[3]
INGEST_PATHS = (
    ROOT / "skills/ingest-slack/slack_ingest.py",
    ROOT / "scripts/optional-skills/ingest-slack/slack_ingest.py",
)
CONFIG_PATH = ROOT / ".llm-wiki/slack/send-slack.env"
MANIFEST_PATH = ROOT / ".llm-wiki/slack/send-slack-manifest.jsonl"
MENTION_RE = re.compile(r"<@([A-Z0-9]+)>")
# Slack message timestamps look like "1789210991.000123".
TS_RE = re.compile(r"^\d+\.\d+$")
DISMISSED = "dismissed"
# Slack's ts is assigned on receipt; sent_at is written after curl returns.
RECONCILE_WINDOW_SECONDS = 120


def load_ingest_module():
    ingest_path = next((path for path in INGEST_PATHS if path.is_file()), None)
    if ingest_path is None:
        raise RuntimeError("Unable to locate the installed Slackdump helper")
    spec = importlib.util.spec_from_file_location("slack_ingest", ingest_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load the Slackdump helper")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class SendSlackError(RuntimeError):
    pass


def load_config(path: Path = CONFIG_PATH) -> dict[str, str]:
    if not path.is_file():
        raise SendSlackError(f"Configuration file not found: {path}")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SendSlackError("Configuration file must have mode 600")

    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip().strip('"').strip("'")

    required = (
        "SLACK_CHANNEL_ID",
        "SLACK_BOT_NAME",
        "SLACK_WEBHOOK_URL",
    )
    if any(not values.get(key) for key in required):
        raise SendSlackError(
            "Configuration must define channel ID, bot name, and webhook URL"
        )
    if not values["SLACK_WEBHOOK_URL"].startswith("https://hooks.slack.com/"):
        raise SendSlackError("SLACK_WEBHOOK_URL must be a Slack HTTPS webhook URL")
    return values


def archives_for_channel(ingest, databases: list[Path], config: dict[str, str]) -> list[Path]:
    """Return the archives whose channel is the configured one."""
    matching = []
    for candidate in databases:
        try:
            validate_channel(ingest, candidate, config)
        except (SendSlackError, RuntimeError, sqlite3.Error):
            continue  # another channel's archive, or not a Slackdump database
        matching.append(candidate)
    return matching


def discover_database(
    ingest, raw_dir: Path, explicit: Path | None, config: dict[str, str]
) -> Path:
    """Pick the archive to use: --database, the only archive, or the only one
    holding the configured channel when raw/Slack/ has several."""
    if explicit:
        return explicit
    paths = ingest.find_slackdump_databases(raw_dir)
    if len(paths) == 1:
        return paths[0]
    if not paths:
        raise SendSlackError("No Slackdump SQLite database found under the raw directory")
    matching = archives_for_channel(ingest, paths, config)
    if len(matching) == 1:
        return matching[0]
    if not matching:
        raise SendSlackError(
            f"None of the {len(paths)} Slackdump archives holds the configured channel "
            f"{config['SLACK_CHANNEL_ID']}"
        )
    raise SendSlackError(
        f"{len(matching)} Slackdump archives hold the configured channel; "
        "choose one with --database"
    )


def validate_channel(ingest, database: Path, config: dict[str, str]):
    with ingest.open_database(database) as connection:
        ingest.validate_slackdump_database(connection)
        ingest.validate_schema(connection)
        channel = ingest.resolve_archive_channel(connection)
        user_names = ingest.load_user_names(connection)
        aliases = {}
        for row in connection.execute("SELECT ID, USERNAME, DATA FROM S_USER"):
            data = ingest.parse_json_object(row["DATA"])
            profile = data.get("profile", {})
            names = {
                row["USERNAME"],
                data.get("name"),
                data.get("real_name"),
                profile.get("display_name"),
                profile.get("real_name"),
            }
            for name in filter(None, names):
                aliases.setdefault(name.casefold(), set()).add(row["ID"])
    # Match on the immutable channel ID only. Slack channels can be renamed and
    # the archive keeps old names, so SLACK_CHANNEL_NAME is just a display label.
    if channel.channel_id != config["SLACK_CHANNEL_ID"]:
        raise SendSlackError(
            f"Archive channel {channel.name} ({channel.channel_id}) does not match "
            f"configured channel ID {config['SLACK_CHANNEL_ID']}"
        )
    return channel, user_names, aliases


# Leave Slack markup, URLs, and inline/fenced code intact.
MENTION_TOKEN = re.compile(
    r"```[\s\S]*?```|`[^`\n]*`|<[^>\n]+>|https?://[^\s]+|"
    r"(?<![\w@.+-])@([\w-]+(?:\.[\w-]+)*)"
)


def resolve_mentions(text, aliases):
    def replace(match):
        name = match.group(1)
        if name is None:
            return match.group()
        ids = aliases.get(name.casefold(), set())
        if len(ids) != 1:
            raise SendSlackError(f"@{name} matched {len(ids)} archive users; expected one")
        return f"<@{next(iter(ids))}>"

    return MENTION_TOKEN.sub(replace, text)


def resolve_archive(value: str | Path, raw_dir: Path) -> str:
    """Normalize an archive path to a resolved absolute POSIX path.

    Relative values may be relative to raw_dir (current identities) or to the
    repository root (legacy records such as "raw/Slack/..."). Legacy records
    name the archive directory rather than the database, so a directory maps to
    the slackdump.sqlite inside it, matching current identities.
    """
    path = Path(value)
    if path.is_absolute():
        resolved = path.resolve()
    else:
        resolved = (raw_dir / path).resolve()
        for base in (raw_dir, ROOT):
            if (base / path).exists():
                resolved = (base / path).resolve()
                break
    if resolved.is_dir():
        resolved = resolved / "slackdump.sqlite"
    return resolved.as_posix()


def handled_key(message, raw_dir: Path) -> tuple[str, str, str]:
    return (
        resolve_archive(message.archive_path, raw_dir),
        message.channel_id,
        message.message_ts,
    )


def read_manifest(
    path: Path | None = None, raw_dir: Path = Path("raw")
) -> set[tuple[str, str, str]]:
    """Return resolved (archive, channel, message_ts) keys of answered messages.

    Records without a triggering message (standalone posts, legacy records)
    cannot be deduped and are skipped. A record that has a message but no
    archive path is reported with its line number. Dismissals are not answers;
    read them with read_dismissed.
    """
    return set(_manifest_keys(path, raw_dir, dismissed=False))


def read_dismissed(
    path: Path | None = None, raw_dir: Path = Path("raw")
) -> dict[tuple[str, str, str], dict]:
    """Return the latest dismissal record for each dismissed message key."""
    return _manifest_keys(path, raw_dir, dismissed=True)


def _manifest_keys(
    path: Path | None, raw_dir: Path, dismissed: bool
) -> dict[tuple[str, str, str], dict]:
    path = path or MANIFEST_PATH
    if not path.exists():
        return {}
    keys = {}
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise SendSlackError(f"Manifest line {line_no} is not valid JSON: {error}") from error
        channel = record.get("channel_id")
        ts = record.get("message_ts")
        if not (channel and ts):
            continue
        if (record.get("trigger") == DISMISSED) != dismissed:
            continue
        archive = record.get("archive_path") or record.get("archive")
        if not archive:
            raise SendSlackError(f"Manifest line {line_no} has message_ts but no archive_path")
        keys[(resolve_archive(archive, raw_dir), channel, ts)] = record
    return keys


def find_duplicate_top_level(
    answer_sha256: str, channel_id: str, path: Path | None = None
) -> dict | None:
    """Return an earlier top-level record with the same text in this channel."""
    path = path or MANIFEST_PATH
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("channel_id") != channel_id or record.get("thread_ts"):
            continue  # other channel, or a threaded reply
        if record.get("command") == "reconcile":
            continue  # points back at an original post record
        digest = record.get("answer_sha256") or record.get("answer_sha")
        if digest == answer_sha256:
            return record
    return None


def read_manifest_records(path: Path | None = None) -> list[dict]:
    path = path or MANIFEST_PATH
    if not path.exists():
        return []
    records = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as error:
            raise SendSlackError(f"Manifest line {line_no} is not valid JSON: {error}") from error
    return records


def sent_record_key(record: dict) -> tuple[str, str, str]:
    return (record.get("channel_id") or "", record.get("sent_at") or "", record.get("answer_sha256") or "")


def archived_text_digests(text: str) -> set[str]:
    """Digests the archived copy of a sent message may match.

    The manifest hashes the text as sent. Slack stores &, < and > escaped as
    HTML entities, so the unescaped form is checked as well.
    """
    return {hashlib.sha256(variant.encode()).hexdigest() for variant in (text, html.unescape(text))}


def is_bot_post(message) -> bool:
    return message.data.get("subtype") == "bot_message" or bool(message.data.get("bot_id"))


def reconcile_records(
    records: list[dict], messages: list, window_seconds: float = RECONCILE_WINDOW_SECONDS
) -> tuple[list[tuple[dict, object]], list[dict]]:
    """Match sent records lacking an archived ts to their archived bot posts.

    A match needs the same channel, the same thread (none for top-level
    posts), a bot-authored message whose text hashes to answer_sha256, and an
    archived ts within window_seconds of sent_at. Each archived message is
    claimed at most once; the closest in time wins. Returns (matches,
    unmatched) where matches are (sent record, archived message) pairs.
    """
    reconciled = {sent_record_key(r) for r in records if r.get("command") == "reconcile"}
    claimed = {
        (r.get("channel_id"), r.get("posted_ts"))
        for r in records
        if r.get("command") == "reconcile"
    }
    pending = [
        r for r in records
        if r.get("command") in {"send", "post"}
        and r.get("sent_at") and r.get("answer_sha256")
        and sent_record_key(r) not in reconciled
    ]
    bot_posts = [
        (m, archived_text_digests(m.text)) for m in messages if is_bot_post(m)
    ]

    matches, unmatched = [], []
    for record in sorted(pending, key=lambda r: r["sent_at"]):
        try:
            sent = datetime.fromisoformat(record["sent_at"]).timestamp()
        except ValueError:
            unmatched.append(record)
            continue
        thread_ts = record.get("thread_ts")
        best = None
        for message, digests in bot_posts:
            if message.channel_id != record.get("channel_id"):
                continue
            if (message.channel_id, message.message_ts) in claimed:
                continue
            message_thread = (
                None if message.thread_ts in (None, message.message_ts) else message.thread_ts
            )
            if message_thread != thread_ts or record["answer_sha256"] not in digests:
                continue
            distance = abs(float(message.message_ts) - sent)
            if distance <= window_seconds and (best is None or distance < best[0]):
                best = (distance, message)
        if best is None:
            unmatched.append(record)
            continue
        claimed.add((best[1].channel_id, best[1].message_ts))
        matches.append((record, best[1]))
    return matches, unmatched


def reconcile_command(ingest, databases, raw_dir, channel_id, window_seconds) -> dict:
    records = read_manifest_records()
    messages = [
        message
        for database in databases
        for message in ingest.fetch_canonical_messages(database, channel_id)
    ]
    matches, unmatched = reconcile_records(records, messages, window_seconds)
    reconciled_at = datetime.now(UTC).isoformat()
    for record, message in matches:
        append_manifest({
            "command": "reconcile",
            "archive_path": resolve_archive(message.archive_path, raw_dir),
            "channel_id": record["channel_id"],
            "sent_at": record["sent_at"],
            "answer_sha256": record["answer_sha256"],
            "thread_ts": record.get("thread_ts"),
            "posted_ts": message.message_ts,
            "bot_id": message.data.get("bot_id"),
            "reconciled_at": reconciled_at,
        })
    return {
        "ok": True,
        "reconciled": [
            {"sent_at": r["sent_at"], "label": r.get("label"), "posted_ts": m.message_ts}
            for r, m in matches
        ],
        "unmatched": [
            {"sent_at": r["sent_at"], "label": r.get("label"), "thread_ts": r.get("thread_ts")}
            for r in unmatched
        ],
    }


def parse_since(value: str) -> float:
    """Return a Slack-style epoch for --since: a Slack ts, or an ISO date/time.

    A date or a time without a zone is read as UTC.
    """
    text = value.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise SendSlackError(
            f"--since must be a Slack ts or an ISO date such as 2026-12-01, not {value!r}"
        ) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


def validate_ts(value: str, option: str) -> str:
    if not TS_RE.fullmatch(value or ""):
        raise SendSlackError(f"{option} must be a Slack message ts such as 1789210991.000123")
    return value


def find_candidates(
    ingest, database, raw_dir, config, validated,
    include_dismissed: bool = False, since: float | None = None,
):
    """List unanswered bot mentions.

    Dismissed messages are left out unless include_dismissed is set, in which
    case they carry "dismissed": true and the dismissal's reason and time.
    """
    channel, user_names, aliases = validated
    bot_name = config["SLACK_BOT_NAME"].removeprefix("@").casefold()
    bot_ids = aliases.get(bot_name, set())
    if len(bot_ids) != 1:
        raise SendSlackError(f"Configured Slack bot name matched {len(bot_ids)} users; expected one")
    messages = ingest.fetch_canonical_messages(database, channel.channel_id)
    handled = read_manifest(raw_dir=raw_dir)
    dismissed = read_dismissed(raw_dir=raw_dir)
    groups = ingest.group_messages(messages)
    candidates = []
    for group in groups:
        matches = []
        for message in group.messages:
            if message.data.get("subtype") in {"channel_join", "channel_leave"}:
                continue
            if bot_ids.intersection(MENTION_RE.findall(message.text)):
                matches.append(message)
        if not matches:
            continue
        trigger = matches[-1]
        key = handled_key(trigger, raw_dir)
        if key in handled:
            continue
        dismissal = dismissed.get(key)
        if dismissal is not None and not include_dismissed:
            continue
        if since is not None and float(trigger.message_ts) < since:
            continue
        candidate = {
            "archive_path": key[0],
            "channel_id": channel.channel_id,
            "channel_name": channel.name,
            "message_ts": trigger.message_ts,
            "thread_ts": group.thread_ts,
            "author": ingest.message_author(user_names, trigger),
            "messages": [
                {"ts": m.message_ts, "author": ingest.message_author(user_names, m), "text": m.text}
                for m in group.messages
            ],
        }
        if dismissal is not None:
            candidate["dismissed"] = True
            candidate["dismiss_reason"] = dismissal.get("reason")
            candidate["dismissed_at"] = dismissal.get("dismissed_at")
        candidates.append(candidate)
    return candidates


def append_manifest(record: dict, path: Path | None = None) -> None:
    path = path or MANIFEST_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def send_webhook(url: str, text: str, thread_ts: str | None = None) -> None:
    body = {"text": text}
    if thread_ts:
        body["thread_ts"] = thread_ts
    payload = json.dumps(body, ensure_ascii=False)
    try:
        subprocess.run(
            ["curl", "--fail-with-body", "--silent", "--show-error", "-X", "POST",
             "-H", "Content-type: application/json", "--data", payload, url],
            check=True, capture_output=True, text=True, timeout=30,
        )
    except subprocess.CalledProcessError as error:
        if error.returncode == 6:
            detail = "DNS lookup failed"
        elif error.returncode == 28:
            detail = "request timed out"
        else:
            detail = "webhook rejected the request"
        raise SendSlackError(f"Slack webhook delivery failed: {detail}") from error
    except subprocess.TimeoutExpired as error:
        raise SendSlackError("Slack webhook delivery failed: request timed out") from error
    except OSError as error:
        raise SendSlackError("Slack webhook delivery failed: curl is unavailable") from error


def dismiss_command(ingest, database, args, config, validated) -> int:
    """Record that a bot candidate needs no reply. No Slack call is made."""
    candidates = find_candidates(
        ingest, database, args.raw_dir, config, validated, include_dismissed=True
    )
    selected = next((c for c in candidates if c["message_ts"] == args.message_ts), None)
    if selected is None:
        raise SendSlackError("Message is not an unanswered bot candidate")
    if selected.get("dismissed"):
        print(json.dumps({
            "ok": True, "message_ts": args.message_ts, "already_dismissed": True,
            "dismissed_at": selected.get("dismissed_at"),
        }))
        return 0
    channel = validated[0]
    record = {
        "archive_path": selected["archive_path"],
        "channel_id": channel.channel_id,
        "message_ts": args.message_ts,
        "thread_ts": selected["thread_ts"],
        "command": "dismiss",
        "trigger": DISMISSED,
        "reason": args.reason.strip(),
        "dismissed_at": datetime.now(UTC).isoformat(),
    }
    append_manifest(record)
    print(json.dumps({"ok": True, "message_ts": args.message_ts, "dismissed": True}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("candidates", "send", "post", "reconcile", "dismiss"):
        sub = subparsers.add_parser(command)
        sub.add_argument("--database", type=Path)
        sub.add_argument("--raw-dir", type=Path, default=ROOT / "raw")
    subparsers.choices["reconcile"].add_argument(
        "--window-seconds", type=float, default=RECONCILE_WINDOW_SECONDS,
        help="Largest gap between sent_at and the archived ts (default: %(default)s)")
    candidates = subparsers.choices["candidates"]
    candidates.add_argument("--include-dismissed", action="store_true",
                            help="Also list dismissed messages, flagged \"dismissed\": true")
    candidates.add_argument("--since",
                            help="Only list mentions at or after this Slack ts or ISO date (UTC)")
    dismiss = subparsers.choices["dismiss"]
    dismiss.add_argument("--message-ts", required=True,
                         help="Bot candidate that needs no reply")
    dismiss.add_argument("--reason", required=True,
                         help="Why no reply is needed; recorded in the manifest")
    send = subparsers.choices["send"]
    send.add_argument("--message-ts", required=True,
                      help="Archived message to reply to in its thread")
    post = subparsers.choices["post"]
    target = post.add_mutually_exclusive_group(required=True)
    target.add_argument("--message-ts",
                        help="Archived message to reply to in its thread")
    target.add_argument("--top-level", action="store_true",
                        help="Post a new top-level message (requires --label)")
    post.add_argument("--allow-duplicate", action="store_true",
                      help="Send a top-level post even if identical text was already posted")
    post.add_argument("--label",
                      help="Why this top-level post is being made; recorded in the manifest")
    post.add_argument("--answers", metavar="MESSAGE_TS",
                      help="With --top-level: the bot candidate this post answers, "
                           "so candidates stops listing it")
    for command in ("send", "post"):
        sub = subparsers.choices[command]
        sub.add_argument("--message", required=True)
        sub.add_argument("--confirm", action="store_true")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command in {"send", "post"} and not args.confirm:
            raise SendSlackError("Sending requires --confirm after conversational confirmation")
        top_level = getattr(args, "top_level", False)
        label = (getattr(args, "label", None) or "").strip()
        if top_level and not label:
            raise SendSlackError("--top-level requires a non-empty --label")
        if args.command == "post" and not top_level and label:
            raise SendSlackError("--label is only used with --top-level")
        answers = getattr(args, "answers", None)
        if answers is not None:
            if not top_level:
                raise SendSlackError(
                    "--answers is only used with --top-level; a thread reply "
                    "already records the message it replies to"
                )
            validate_ts(answers, "--answers")
        if args.command == "dismiss":
            validate_ts(args.message_ts, "--message-ts")
            if not args.reason.strip():
                raise SendSlackError("dismiss requires a non-empty --reason")
        since = getattr(args, "since", None)
        since = parse_since(since) if since is not None else None
        ingest = load_ingest_module()
        config = load_config()
        if args.command == "reconcile":
            # Check every archive for the configured channel, not just one.
            databases = (
                [args.database] if args.database
                else ingest.find_slackdump_databases(args.raw_dir)
            )
            matching = archives_for_channel(ingest, databases, config)
            if not matching:
                raise SendSlackError("No Slackdump archive holds the configured channel")
            result = reconcile_command(
                ingest, matching, args.raw_dir, config["SLACK_CHANNEL_ID"],
                args.window_seconds,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        database = discover_database(ingest, args.raw_dir, args.database, config)
        validated = validate_channel(ingest, database, config)
        channel, _, aliases = validated
        if args.command == "candidates":
            candidates = find_candidates(
                ingest, database, args.raw_dir, config, validated,
                include_dismissed=args.include_dismissed, since=since,
            )
            print(json.dumps(candidates, ensure_ascii=False, indent=2))
            return 0
        if args.command == "dismiss":
            return dismiss_command(ingest, database, args, config, validated)
        if args.command == "send":
            # A dismissed message can still be answered if the user decides to.
            candidates = find_candidates(
                ingest, database, args.raw_dir, config, validated, include_dismissed=True
            )
            selected = next((item for item in candidates if item["message_ts"] == args.message_ts), None)
            if selected is None:
                raise SendSlackError("Message is not an unanswered bot candidate")
            thread_ts = selected["thread_ts"] or args.message_ts
        else:
            handled = read_manifest(raw_dir=args.raw_dir)
            thread_ts = None
            if args.message_ts is not None:
                messages = ingest.fetch_canonical_messages(database, channel.channel_id)
                target = next((m for m in messages if m.message_ts == args.message_ts), None)
                if target is None:
                    raise SendSlackError("Reply target is absent from the configured channel")
                if handled_key(target, args.raw_dir) in handled:
                    raise SendSlackError("Reply target already has a recorded response")
                thread_ts = target.thread_ts or target.message_ts
            if answers is not None:
                candidates = find_candidates(
                    ingest, database, args.raw_dir, config, validated, include_dismissed=True
                )
                if not any(item["message_ts"] == answers for item in candidates):
                    raise SendSlackError(
                        "--answers is not an unanswered bot candidate; run candidates to check"
                    )
        if not args.message.strip():
            raise SendSlackError("Message text is empty")
        text = resolve_mentions(args.message, aliases)
        record = {
            "archive_path": resolve_archive(database, args.raw_dir),
            "channel_id": channel.channel_id,
            "message_ts": answers if answers is not None else args.message_ts,
            "thread_ts": thread_ts,
            "command": args.command,
            "trigger": "top-level" if top_level else "reply",
            "answer_sha256": hashlib.sha256(text.encode()).hexdigest(),
        }
        if top_level:
            record["label"] = label
            if answers is not None:
                record["answers"] = answers
            earlier = (
                None if args.allow_duplicate
                else find_duplicate_top_level(record["answer_sha256"], channel.channel_id)
            )
            if earlier is not None:
                when = earlier.get("sent_at", "an unknown time")
                what = earlier.get("label") or "no label"
                raise SendSlackError(
                    f"Identical top-level text was already posted at {when} ({what}). "
                    "Pass --allow-duplicate to send it again."
                )
        send_webhook(config["SLACK_WEBHOOK_URL"], text, thread_ts)
        record["sent_at"] = datetime.now(UTC).isoformat()
        try:
            append_manifest(record)
        except OSError:
            raise SendSlackError("Slack accepted the message but manifest recording failed. Do not resend.")
        print(json.dumps({"ok": True, "message_ts": record["message_ts"]}))
        return 0
    except (RuntimeError, ValueError, KeyError, OSError, sqlite3.Error) as error:
        detail = f"missing key {error}" if isinstance(error, KeyError) else str(error)
        print(json.dumps({"ok": False, "error": detail, "error_type": type(error).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
