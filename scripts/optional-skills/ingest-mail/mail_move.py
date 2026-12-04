"""Opt-in move of approved, ingested messages into a project folder.

Himalaya message IDs are per mailbox, so a moved message gets a new ID. After a
move this module finds the new ID and appends a state record for the
destination folder, so a configured destination folder does not re-surface the
message as a new candidate.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.parser import HeaderParser
from pathlib import Path

from config import load_config
from errors import ConfigError
from himalaya_client import (
    himalaya_envelope_list,
    himalaya_folder_list,
    himalaya_message_move,
    himalaya_message_read,
)
from models import MailConfig, StateRecord
from state import append_state_records, load_decisions


def parse_headers(raw_text: str) -> tuple[str | None, str | None]:
    headers = HeaderParser().parsestr(raw_text, headersonly=True)
    message_id = " ".join((headers.get("Message-ID") or "").split()) or None
    subject = " ".join((headers.get("Subject") or "").split()) or None
    return message_id, subject


def find_new_id(
    config: MailConfig,
    account: str,
    destination: str,
    message_id: str | None,
    subject: str | None,
) -> str | None:
    """Return the destination-folder ID of a just-moved message, or None.

    Matches destination envelopes by subject, then confirms each with the
    Message-ID header. Returns None rather than guessing when the match is not
    certain.
    """

    if not subject:
        return None
    envelopes = himalaya_envelope_list(
        config,
        account,
        destination,
        page_size=config.max_messages_per_folder * 4,
    )
    matches = [
        e for e in envelopes if " ".join((e.subject or "").split()) == subject
    ]
    if not message_id:
        # Without a Message-ID we can only trust a unique subject match.
        return matches[0].id if len(matches) == 1 else None
    confirmed = []
    for envelope in matches:
        raw = himalaya_message_read(account, destination, envelope.id)
        if parse_headers(raw.text)[0] == message_id:
            confirmed.append(envelope.id)
    return confirmed[0] if len(confirmed) == 1 else None


def move_approved(
    skill_dir: Path,
    decisions_path: Path,
    to_folder: str | None,
    confirm: bool,
) -> dict:
    config = load_config(skill_dir)
    destination = to_folder or config.project_folder
    if not destination:
        raise ConfigError(
            "No destination folder: pass --to or set project_folder in config.toml"
        )

    rows = [d for d in load_decisions(decisions_path) if d.decision == "yes"]

    available: dict[str, list[str]] = {}
    for account in sorted({row.account for row in rows}):
        available[account] = himalaya_folder_list(account)
        if destination not in available[account]:
            raise ConfigError(
                f"Destination folder {destination!r} does not exist for account "
                f"{account}; nothing was moved"
            )

    planned, skipped = [], []
    for row in rows:
        if row.folder == destination:
            skipped.append(
                {"account": row.account, "envelope_id": row.envelope_id,
                 "reason": "already in destination folder"}
            )
        else:
            planned.append(row)

    result: dict = {
        "ok": True,
        "dry_run": not confirm,
        "destination": destination,
        "planned": [
            {"account": r.account, "from_folder": r.folder, "envelope_id": r.envelope_id}
            for r in planned
        ],
        "skipped": skipped,
        "moved": [],
    }
    if not confirm:
        return result

    for row in planned:
        raw = himalaya_message_read(row.account, row.folder, row.envelope_id)
        message_id, subject = parse_headers(raw.text)
        himalaya_message_move(row.account, row.folder, destination, row.envelope_id)
        new_id = find_new_id(config, row.account, destination, message_id, subject)
        if new_id is not None:
            append_state_records(
                skill_dir,
                [
                    StateRecord(
                        account=row.account,
                        folder=destination,
                        envelope_id=new_id,
                        decision="yes",
                        evaluated_at=datetime.now(UTC)
                        .replace(microsecond=0)
                        .isoformat()
                        .replace("+00:00", "Z"),
                        moved_from=f"{row.folder}:{row.envelope_id}",
                        message_id=message_id,
                    )
                ],
            )
        result["moved"].append(
            {
                "account": row.account,
                "from_folder": row.folder,
                "old_envelope_id": row.envelope_id,
                "to_folder": destination,
                "new_envelope_id": new_id,
                "state_recorded": new_id is not None,
            }
        )
    return result
