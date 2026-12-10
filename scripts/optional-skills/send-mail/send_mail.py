#!/usr/bin/env python3
"""Prepare and send email drafts through Himalaya."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from email import policy
from email.errors import MessageError
from email.headerregistry import Address
from email.parser import BytesParser
from pathlib import Path

class SendMailError(RuntimeError):
    pass


def email_address(value: str) -> str:
    """Parse one bare email address for a recipient flag."""
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise argparse.ArgumentTypeError("email address contains a control character")

    try:
        address = Address(addr_spec=value.strip())
    except (ValueError, MessageError):
        raise argparse.ArgumentTypeError(
            "expected one email address, such as buyer@example.com"
        ) from None

    if not address.username or not address.domain:
        raise argparse.ArgumentTypeError("email address needs both a name and a domain")

    return address.addr_spec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    sub = subparsers.add_parser(
        "prepare",
        help="Prepare a draft for review.",
        description="Compose a draft for review and return its draft ID.",
    )
    required = sub.add_argument_group("required arguments")
    optional = sub.add_argument_group("optional arguments")
    required.add_argument(
        "--account", required=True, help="Himalaya account to send from."
    )
    required.add_argument(
        "--to",
        required=True,
        metavar="ADDRESS",
        type=email_address,
        help="Primary recipient.",
    )
    optional.add_argument(
        "--cc",
        action="append",
        default=[],
        metavar="ADDRESS",
        type=email_address,
        help="Copy one recipient. Repeat for additional recipients.",
    )
    optional.add_argument(
        "--bcc",
        action="append",
        default=[],
        metavar="ADDRESS",
        type=email_address,
        help="Blind copy one recipient. Repeat for additional recipients.",
    )
    required.add_argument("--subject", required=True, help="Email subject line.")
    required.add_argument(
        "--body-file",
        type=Path,
        required=True,
        metavar="FILE",
        help="Read the plain-text message body from this UTF-8 file.",
    )
    optional.add_argument(
        "--attach",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help="Attach a file. Repeat for additional files.",
    )

    optional.add_argument("--json", action="store_true", help="Print the review details and draft ID as JSON.")

    sub = subparsers.add_parser(
        "send",
        help="Send an approved draft.",
        description="Submit the reviewed draft identified by its draft ID.",
    )
    required = sub.add_argument_group("required arguments")
    required.add_argument(
        "--draft", required=True, metavar="DRAFT_ID", help="ID returned by prepare."
    )
    required.add_argument(
        "--confirm",
        action="store_true",
        required=True,
        help="Confirm that the reviewed draft is approved for sending.",
    )

    return parser


def check_attachments(attach: list[Path]) -> None:
    for file in attach:
        if not file.is_file():
            raise FileNotFoundError(f"Attachment {file} does not exist.")


def compose_draft(
    *,
    account: str,
    to: str,
    subject: str,
    cc: list[str],
    bcc: list[str],
    body: str,
    attachments: list[Path],
) -> bytes:
    command = [
        "himalaya",
        "message",
        "compose",
        "--account",
        account,
        "--to",
        to,
        "--subject",
        subject,
    ]
    for address in cc:
        command.extend(["--cc", address])
    for address in bcc:
        command.extend(["--bcc", address])
    for path in attachments:
        command.extend(["--attach", str(path)])

    try:
        result = subprocess.run(
            command,
            input=body.encode("utf-8"),
            capture_output=True,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        diagnostic = exc.stderr.strip() or exc.stdout.strip()
        message = diagnostic.decode("utf-8", errors="replace")
        raise SendMailError(
            message or f"Himalaya exited with status {exc.returncode}"
        ) from exc

    return result.stdout


def save_draft(draft: bytes, *, account: str, path: Path) -> str:
    draft_id = uuid.uuid4().hex
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    drafts_dir = path / draft_id
    drafts_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
    metadata = {
        "account": account,
        "hash": hashlib.sha256(draft).hexdigest(),
        "status": "prepared",
    }
    metadata_name = drafts_dir / "metadata.json"

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL

    try:
        with os.fdopen(
            os.open(drafts_dir / f"{draft_id}.eml", flags, 0o600), "wb"
        ) as file:
            file.write(draft)
        with os.fdopen(
            os.open(metadata_name, flags, 0o600), "w", encoding="utf-8"
        ) as file:
            json.dump(metadata, file)

    except OSError as exc:
        shutil.rmtree(drafts_dir)
        raise SendMailError(f"Failed to save draft: {exc}") from exc

    return str(draft_id)


def drafts_root() -> Path:
    state_home = os.environ.get("XDG_STATE_HOME")
    if state_home and Path(state_home).is_absolute():
        return Path(state_home) / "llm-wiki" / "send-mail" / "drafts"
    return Path.home() / ".local" / "state" / "llm-wiki" / "send-mail" / "drafts"


def draft_details(draft: bytes) -> dict:
    message = BytesParser(policy=policy.default).parsebytes(draft)
    body = message.get_body(preferencelist=("plain",))
    if not message["From"] or not message["To"] or body is None:
        raise SendMailError("Cannot preview the sender, recipients, and plain-text body.")
    attachments = []
    for part in message.iter_attachments():
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            raise SendMailError("Cannot verify the composed attachment.")
        attachments.append({
            "filename": part.get_filename() or "(unnamed attachment)",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        })
    try:
        text = body.get_content()
    except (LookupError, UnicodeError) as exc:
        raise SendMailError("Cannot decode the draft body for review.") from exc
    return {
        "from": str(message["From"]), "to": str(message["To"]),
        "cc": str(message.get("Cc", "")), "bcc": str(message.get("Bcc", "")),
        "subject": str(message.get("Subject", "")),
        "body": text, "attachments": attachments,
    }


def preview_draft(details: dict) -> str:
    lines = [f"From: {details['from']}", f"To: {details['to']}"]
    if details["cc"]:
        lines.append(f"Cc: {details['cc']}")
    if details["bcc"]:
        lines.append(f"Bcc: {details['bcc']}")
    lines.append(f"Subject: {details['subject']}")
    if details["attachments"]:
        names = ", ".join(item["filename"] for item in details["attachments"])
        lines.append(f"Attachments: {names}")
    return "\n".join([*lines, "", details["body"]])


def load_draft(draft_id: str) -> tuple[bytes, str]:
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id):
        raise SendMailError(f"Invalid draft ID: {draft_id}")
    draft_dir = drafts_root() / draft_id
    try:
        message_bytes = (draft_dir / f"{draft_id}.eml").read_bytes()
        metadata = json.loads((draft_dir / "metadata.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SendMailError(f"Draft {draft_id} is missing or incomplete.") from exc
    except OSError as exc:
        raise SendMailError(f"Could not read draft {draft_id}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SendMailError(f"Draft {draft_id} has invalid metadata.") from exc

    account = validate_draft_metadata(draft_id, metadata, message_bytes)
    return message_bytes, account


def validate_draft_metadata(draft_id: str, metadata: object, message_bytes: bytes) -> str:
    if not isinstance(metadata, dict):
        raise SendMailError(f"Draft {draft_id} has invalid metadata.")

    account = metadata.get("account")
    if not isinstance(account, str) or not account.strip():
        raise SendMailError(f"Draft {draft_id} has a missing or invalid account.")
    if metadata.get("status") != "prepared":
        raise SendMailError(f"Draft {draft_id} is not ready to send.")
    if metadata.get("hash") != hashlib.sha256(message_bytes).hexdigest():
        raise SendMailError(f"Draft {draft_id} failed its integrity check.")
    return account


def claim_draft(draft_dir: Path) -> None:
    """Reserve the draft for one send attempt."""
    try:
        fd = os.open(draft_dir / "send.claim", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise SendMailError(
            "A send was already started for this draft. Check its status before retrying."
        ) from exc
    os.close(fd)


def send_draft(draft_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id):
        raise SendMailError(f"Invalid draft ID: {draft_id}")
    directory = drafts_root() / draft_id
    receipt = directory / "accepted"
    payload = directory / f"{draft_id}.eml"
    if receipt.is_file():
        payload.unlink(missing_ok=True)
        print(f"Draft {draft_id} was already accepted by Himalaya.")
        return
    if (directory / "send.claim").exists():
        raise SendMailError("Submission is in progress or its outcome is unknown. Check the sending account before retrying.")
    message, account = load_draft(draft_id)
    claim_draft(directory)
    try:
        subprocess.run(
            ["himalaya", "message", "send", "--account", account],
            input=message, capture_output=True, check=True, timeout=120,
        )
    except (FileNotFoundError, PermissionError) as exc:
        # The executable never started, so a corrected installation can retry.
        (directory / "send.claim").unlink()
        raise SendMailError(f"Could not start Himalaya: {exc}") from exc
    except (subprocess.SubprocessError, OSError) as exc:
        diagnostic = ""
        if isinstance(exc, subprocess.CalledProcessError):
            diagnostic = (exc.stderr or exc.stdout or b"").decode(errors="replace").strip()
        raise SendMailError(f"Submission outcome unknown. Check the sending account before retrying. {diagnostic}") from exc

    # Keep the exclusive claim even after acceptance to block racing callers.
    try:
        receipt.touch(mode=0o600, exist_ok=False)
    except OSError as exc:
        raise SendMailError(f"Himalaya accepted the draft, but recording acceptance failed: {exc}. Do not resend.") from exc
    try:
        payload.unlink(missing_ok=True)
    except OSError as exc:
        raise SendMailError(f"Himalaya accepted the draft, but local payload cleanup failed: {exc}") from exc
    print(f"Draft {draft_id} accepted by Himalaya.")


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "send":
            send_draft(args.draft)
            return 0
        if "\r" in args.subject or "\n" in args.subject:
            raise SendMailError("Subject must be a single line.")
        body = args.body_file.read_text(encoding="utf-8")
        check_attachments(args.attach)
        draft = compose_draft(
            account=args.account, to=args.to, subject=args.subject,
            cc=args.cc, bcc=args.bcc, body=body, attachments=args.attach,
        )
        details = draft_details(draft)
        draft_id = save_draft(draft, account=args.account, path=drafts_root())
        if args.json:
            print(json.dumps(dict(details, account=args.account, draft_id=draft_id)))
        else:
            print(preview_draft(details))
            print(f"Draft ID: {draft_id}")
    except (SendMailError, OSError, UnicodeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
