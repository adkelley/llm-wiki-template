from __future__ import annotations

import hashlib
import re
from email import message_from_string, policy
from email.parser import HeaderParser
from email.message import Message as EmailMessage
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

from errors import RawWriteError
from models import (
    Address,
    Candidate,
    Envelope,
    MailConfig,
    Message,
    MessagePreview,
    RawWriteResult,
)


def slugify(value: str | None) -> str:
    if not value:
        return "untitled"

    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "untitled"


def short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def date_prefix(value: str | None) -> str:
    if value is not None and re.match(r"^\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    return datetime.now(UTC).date().isoformat()


def format_address(address: Address | None) -> str:
    if address is None:
        return ""
    if address.name and address.addr:
        return f"{address.name} <{address.addr}>"
    return address.name or address.addr or ""


def format_addresses(addresses: list[Address]) -> str:
    return ", ".join(value for value in (format_address(a) for a in addresses) if value)


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path

    for index in range(2, 1000):
        candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
        if not candidate.exists():
            return candidate

    raise RawWriteError(f"Could not find available filename for {path}")


def raw_output_dir(config: MailConfig, base_dir: Path) -> Path:
    output_dir = Path(config.raw_output_dir)
    if output_dir.is_absolute():
        return output_dir
    return base_dir / output_dir


def raw_filename(envelope: Envelope) -> str:
    date = date_prefix(envelope.date)
    slug = slugify(envelope.subject)
    digest = short_hash(f"{envelope.account}\t{envelope.folder}\t{envelope.id}")
    return f"{date}-email-{slug}-{digest}.md"


def raw_thread_context_text(envelopes: list[Envelope]) -> str:
    if not envelopes:
        return "None captured"

    lines: list[str] = []
    for envelope in envelopes:
        lines.extend(
            [
                f"- Envelope ID: {envelope.id}",
                f"  Subject: {envelope.subject or ''}",
                f"  From: {format_address(envelope.from_addr)}",
                f"  To: {format_addresses(envelope.to_addrs)}",
                f"  Date: {envelope.date or ''}",
            ]
        )
    return "\n".join(lines)


def part_text(part: EmailMessage) -> str:
    try:
        text = part.get_content()
    except (LookupError, UnicodeDecodeError):
        payload = part.get_payload(decode=True) or b""
        text = payload.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


class _HTMLTextExtractor(HTMLParser):
    """Convert an HTML mail body to readable plain text using only the stdlib.

    Block-level tags become line breaks, list items get a "- " prefix, link
    targets are kept in parentheses when they differ from the link text, and
    script/style/head content is dropped.
    """

    BLOCK_TAGS = {
        "address", "article", "blockquote", "dd", "div", "dl", "dt",
        "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
        "li", "ol", "p", "pre", "section", "table", "tr", "ul",
    }
    SKIP_TAGS = {"head", "script", "style", "title", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.skip_depth = 0
        self.links: list[tuple[str | None, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
        elif tag == "br":
            self.chunks.append("\n")
        elif tag in self.BLOCK_TAGS:
            self.chunks.append("\n\n" if tag != "li" else "\n- ")
        elif tag in ("td", "th"):
            self.chunks.append(" ")
        elif tag == "a":
            self.links.append((dict(attrs).get("href"), len(self.chunks)))

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
        elif tag in self.BLOCK_TAGS:
            if tag != "li":
                self.chunks.append("\n\n")
        elif tag == "a" and self.links:
            href, start = self.links.pop()
            text = "".join(self.chunks[start:]).strip()
            if (
                href
                and href.startswith(("http://", "https://"))
                and href != text
            ):
                self.chunks.append(f" ({href})")

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        self.chunks.append(re.sub(r"\s+", " ", data.replace("\xa0", " ")))

    def text(self) -> str:
        joined = "".join(self.chunks)
        lines = [line.strip() for line in joined.split("\n")]
        collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
        return collapsed.strip()


def html_to_text(html: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.text()


HTML_MARKER = "[Converted from HTML; this message has no plain-text part.]"


def _part_size(part: EmailMessage) -> int:
    return len(part.get_payload(decode=True) or b"")


def extract_body_parts(
    raw_source: str,
) -> tuple[str | None, list[tuple[str, int]], str, list[str]]:
    """Return (body text, attachments, body source, notes) from a raw message.

    text/plain parts are preferred. When a message has no non-empty
    text/plain part, its text/html parts are converted to plain text instead.
    The body source is "text/plain", "text/html" or "none". Base64 attachment
    data and routing headers are dropped; attachments, including inline
    images, are returned as (filename or content type, size in bytes).
    Charset, quoted-printable and base64 decoding is done by the stdlib
    ``email`` package. A part that cannot be decoded is skipped and described
    in the notes instead of stopping the whole message.
    """

    message = message_from_string(raw_source, policy=policy.default)
    plain: list[str] = []
    html: list[str] = []
    attachments: list[tuple[str, int]] = []
    notes: list[str] = []

    for part in message.walk():
        if part.is_multipart():
            continue
        try:
            content_type = part.get_content_type()
            filename = part.get_filename()
            if filename or part.get_content_disposition() == "attachment":
                attachments.append((filename or content_type, _part_size(part)))
            elif content_type == "text/plain":
                plain.append(part_text(part))
            elif content_type == "text/html":
                html.append(part_text(part))
            elif part.get_content_maintype() != "text":
                # An inline image or other part without a filename, such as an
                # image referenced from the HTML by Content-ID.
                attachments.append((content_type, _part_size(part)))
        except Exception as exc:  # noqa: BLE001 - one bad part must not stop the rest
            notes.append(f"Skipped an unreadable part: {type(exc).__name__}: {exc}")

    pieces = [piece.strip("\n") for piece in plain if piece.strip()]
    if pieces:
        return "\n\n".join(pieces), attachments, "text/plain", notes
    pieces = []
    for value in html:
        try:
            text = html_to_text(value)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"Could not convert an HTML part: {type(exc).__name__}: {exc}")
            continue
        if text:
            pieces.append(text)
    if pieces:
        return "\n\n".join(pieces), attachments, "text/html", notes
    return None, attachments, "none", notes


def extract_body_text(raw_source: str) -> tuple[str | None, list[str], str]:
    """Return (body text, attachment notes, body source) from a raw message.

    Attachment notes are "name (size)" strings for the raw file. See
    extract_body_parts for how the body is chosen.
    """

    body, attachments, body_source, _notes = extract_body_parts(raw_source)
    notes = [f"{label} ({format_size(size)})" for label, size in attachments]
    return body, notes, body_source


PREVIEW_HEADERS = ("From", "To", "Cc", "Date", "Subject", "Message-ID")


def preview_headers(raw_source: str) -> dict[str, str | None]:
    """Return the six triage headers, decoded, or None when absent."""

    try:
        message = message_from_string(raw_source, policy=policy.default)
    except Exception:  # noqa: BLE001
        message = None
    fallback = None
    headers: dict[str, str | None] = {}
    for name in PREVIEW_HEADERS:
        value: str | None
        try:
            raw_value = message.get(name) if message is not None else None
            value = None if raw_value is None else str(raw_value)
        except Exception:  # noqa: BLE001 - keep the undecoded header instead
            if fallback is None:
                fallback = HeaderParser().parsestr(raw_source, headersonly=True)
            value = fallback.get(name)
        if value is not None:
            value = " ".join(value.split()) or None
        headers[name] = value
    return headers


def message_preview(
    message: Message, preview_chars: int, include_raw: bool = False
) -> MessagePreview:
    """Build the decoded triage view of a message for `scan --include-messages`.

    Uses the same body decoder as export-approved. Never raises: a message
    whose body cannot be decoded gets an empty body_text and a body_note.
    """

    notes: list[str] = []
    try:
        body, attachments, body_source, notes = extract_body_parts(message.text)
    except Exception as exc:  # noqa: BLE001
        body, attachments, body_source = None, [], "none"
        notes = [f"Could not decode the message body: {type(exc).__name__}: {exc}"]
    if body is None:
        notes = ["This message has no readable text/plain or text/html body."] + notes

    body = body or ""
    body_chars = len(body)
    truncated = body_chars > preview_chars
    if truncated:
        body = (
            body[:preview_chars].rstrip()
            + f"\n\n[Truncated: showing {preview_chars} of {body_chars} characters.]"
        )

    return MessagePreview(
        account=message.account,
        folder=message.folder,
        id=message.id,
        headers=preview_headers(message.text),
        body_text=body,
        body_source=body_source,
        body_chars=body_chars,
        body_truncated=truncated,
        body_note=" ".join(notes) or None,
        attachments=[{"name": label, "size": size} for label, size in attachments],
        text=message.text if include_raw else None,
    )


def raw_message_text(candidate: Candidate) -> str:
    if candidate.message is None:
        raise RawWriteError("Cannot write raw source without message text")

    envelope = candidate.envelope
    body, attachments, body_source = extract_body_text(candidate.message.text)
    if body is None:
        body = "[This message has no readable text/plain or text/html body.]"
    elif body_source == "text/html":
        body = f"{HTML_MARKER}\n\n{body}"
    if attachments:
        body += "\n\nAttachments not included: " + "; ".join(attachments)
    return "\n".join(
        [
            f"Subject: {envelope.subject or ''}",
            f"Envelope ID: {envelope.id}",
            "Source: Himalaya",
            f"Account: {envelope.account}",
            f"Folder: {envelope.folder}",
            f"From: {format_address(envelope.from_addr)}",
            f"To: {format_addresses(envelope.to_addrs)}",
            f"Date: {envelope.date or ''}",
            "Capture method: Himalaya CLI",
            f"Body source: {body_source}",
            "",
            body,
            "",
            "---",
            "",
            "Thread context used for evaluation:",
            "",
            raw_thread_context_text(candidate.thread_context),
            "",
        ]
    )


def write_raw_candidate(
    config: MailConfig, candidate: Candidate, base_dir: Path | None = None
) -> RawWriteResult:
    base = base_dir if base_dir is not None else Path.cwd()
    output_dir = raw_output_dir(config, base)
    output_dir.mkdir(parents=True, exist_ok=True)

    target = unique_path(output_dir / raw_filename(candidate.envelope))
    target.write_text(raw_message_text(candidate), encoding="utf-8")
    return RawWriteResult(path=str(target))
