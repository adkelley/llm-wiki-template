from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MailConfig:
    lookback_days: int
    raw_output_dir: str
    accounts: list[str]
    folders: list[str]
    max_messages_per_folder: int
    max_thread_context_messages: int
    wiki: str | None = None


@dataclass(frozen=True)
class Address:
    name: str | None
    addr: str | None


@dataclass(frozen=True)
class Envelope:
    account: str
    folder: str
    id: str
    flags: list[str]
    subject: str | None
    from_addr: Address | None
    to_addrs: list[Address]
    date: str | None
    has_attachment: bool


@dataclass(frozen=True)
class Message:
    account: str
    folder: str
    id: str
    text: str
