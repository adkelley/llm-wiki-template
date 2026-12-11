#!/usr/bin/env python3
"""Report wiki source pages whose source links are missing or do not resolve.

Source pages point at their raw material with `source_file` and `renditions`
frontmatter, stored as quoted wikilinks into raw/. When a raw file is renamed,
moved or replaced by a later version, those links go dead and nothing notices.
This check reads the frontmatter of every page under wiki/sources/ and reports
each link that does not resolve to an existing file.

A raw file that is gone for good is recorded on its page with
`source_file_missing: YYYY-MM-DD`, the date it was found missing. Such a page
is counted under `known_missing` instead of being reported on every run. If the
file exists again, the flag is reported as `missing_flag_stale`, so it can be
removed. The flag covers `source_file` only; a dead rendition is removed from
`renditions` instead.

A live Google Drive source is not copied into raw/: its page has `source_url`
(and `drive_file_id`, the stable key) instead of `source_file`. Such a page is
valid without `source_file`. Three more problems are reported:

- `no_source`: the page has neither `source_file` nor `source_url`.
- `missing_drive_file_id`: `source_url` points at Google Drive, Docs, Sheets
  or Slides, but the page has no `drive_file_id`.
- `duplicate_active_drive_file`: two or more active pages (status `active` or
  absent) share a `drive_file_id`; each of them is reported. Superseded and
  deprecated pages do not count.

Exit status is 0 when every link resolves (or is recorded as missing) and 1
when any problem is found, so it can run from the lint workflow. Output is JSON.

Links resolve as the schema's Links section defines (CLAUDE.md or AGENT.md):
relative to the wiki root, following symlinks, because raw/ often holds
symlinks to folders outside the project. A target without an extension is also
tried with `.md`, so `[[raw/note]]` matches `raw/note.md`. File names
may contain `#`, `[` or `]`: the literal path is tried first, then the path
cut at each `#` from the right, reading the rest as a heading anchor.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

LIST_ITEM = re.compile(r"^\s+-\s+(?P<value>.+?)\s*$")
SCALAR = re.compile(r"^(?P<key>source_file|renditions):\s*(?P<value>.*?)\s*$")
MISSING_FLAG = re.compile(r"^source_file_missing:\s*(?P<value>.*?)\s*$")
QUOTED_ITEM = re.compile(r'"([^"]*)"|\'([^\']*)\'')
PLAIN_FIELD = re.compile(
    r"^(?P<key>source_url|drive_file_id|status):\s*(?P<value>.*?)\s*$"
)
DRIVE_HOSTS = {
    "drive.google.com", "docs.google.com", "sheets.google.com",
    "slides.google.com",
}


def wikilink_target(value: str) -> str | None:
    """Return the path inside a `[[...]]` link, without its `|alias`.

    The target is taken literally, so `#`, `[` and `]` in a file name survive.
    Returns None when the value is not a wikilink.
    """
    value = value.strip()
    if not (value.startswith("[[") and value.endswith("]]")) or len(value) <= 4:
        return None
    target = value[2:-2].split("|", 1)[0].strip()
    return target or None


def strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def read_frontmatter(path: Path) -> list[str] | None:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines[1:index]
    return None


def link_fields(frontmatter: list[str]) -> list[tuple[str, str]]:
    """Return (field, raw value) pairs for source_file and each rendition."""

    found: list[tuple[str, str]] = []
    current: str | None = None

    for line in frontmatter:
        match = SCALAR.match(line)
        if match:
            current = match["key"]
            value = strip_quotes(match["value"])
            if current == "source_file" and value:
                found.append((current, value))
            elif current == "renditions" and value.startswith("["):
                # Inline list: renditions: ["[[raw/a.pdf]]", "[[raw/b.pptx]]"]
                quoted = [a or b for a, b in QUOTED_ITEM.findall(value)]
                items = quoted or re.findall(r"\[\[.*?\]\](?=\s*(?:,|\]\s*$))", value)
                for item in items:
                    found.append((current, item))
            continue

        if current == "renditions":
            item = LIST_ITEM.match(line)
            if item:
                found.append((current, strip_quotes(item["value"])))
                continue
            if line.strip() and not line.startswith((" ", "\t")):
                current = None

    return found


def missing_flag(frontmatter: list[str]) -> str | None:
    """Return the raw `source_file_missing` value, or None when absent or empty."""
    for line in frontmatter:
        match = MISSING_FLAG.match(line)
        if match:
            value = strip_quotes(match["value"])
            return value or None
    return None


def plain_fields(frontmatter: list[str]) -> dict[str, str]:
    """Return non-empty source_url, drive_file_id and status values.

    An unquoted value loses a trailing ` # comment`, as YAML reads it.
    """
    fields: dict[str, str] = {}
    for line in frontmatter:
        match = PLAIN_FIELD.match(line)
        if not match:
            continue
        value = match["value"]
        if value[:1] not in "\"'":
            value = value.split(" #", 1)[0].strip()
        value = strip_quotes(value).strip()
        if value:
            fields[match["key"]] = value
    return fields


def is_drive_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in DRIVE_HOSTS


def resolve(root: Path, target: str) -> bool:
    # Try the literal name first, then cut at each "#" from the right, so a
    # heading anchor works even when the file name itself contains "#":
    # [[raw/note#Heading]] and [[raw/Plan #2.md#Heading]].
    candidates = [target]
    head = target
    while "#" in head:
        head = head.rsplit("#", 1)[0]
        candidates.append(head)
    for candidate in candidates:
        path = root / candidate.strip()
        if path.exists() or (not path.suffix and path.with_suffix(".md").exists()):
            return True
    return False


def check_page(root: Path, page: Path) -> tuple[list[dict], int, str | None]:
    """Return (problems, 1 if source_file is known missing else 0, drive key).

    The drive key is the page's `drive_file_id` when the page is active
    (status `active` or absent), else None.
    """
    frontmatter = read_frontmatter(page)
    if frontmatter is None:
        return [], 0, None

    page_name = str(page.relative_to(root))
    flag = missing_flag(frontmatter)
    flag_valid = False
    problems: list[dict] = []
    if flag is not None:
        try:
            date.fromisoformat(flag)
            flag_valid = True
        except ValueError:
            problems.append({
                "page": page_name, "field": "source_file_missing", "link": flag,
                "problem": "invalid_missing_date",
            })

    known_missing = 0
    has_source_file = False
    for field, value in link_fields(frontmatter):
        base = {"page": page_name, "field": field, "link": value}
        target = wikilink_target(value)
        if target is None:
            problems.append({**base, "problem": "not_a_wikilink"})
            continue
        if not target.startswith("raw/"):
            problems.append({**base, "problem": "not_under_raw"})
            continue
        exists = resolve(root, target)
        if field == "source_file":
            has_source_file = True
            if flag_valid and not exists:
                known_missing = 1
                continue
            if flag is not None and exists:
                problems.append({**base, "problem": "missing_flag_stale"})
                continue
            if flag is not None:
                continue  # already reported as invalid_missing_date
        if not exists:
            problems.append({**base, "problem": "missing_file"})

    if flag is not None and not has_source_file:
        problems.append({
            "page": page_name, "field": "source_file_missing", "link": flag,
            "problem": "missing_flag_without_source_file",
        })

    fields = plain_fields(frontmatter)
    source_url = fields.get("source_url")
    drive_id = fields.get("drive_file_id")
    listed = any(field == "source_file" for field, _ in link_fields(frontmatter))
    if not listed and source_url is None:
        problems.append({
            "page": page_name, "field": "source_file", "link": "",
            "problem": "no_source",
        })
    if source_url is not None and drive_id is None and is_drive_url(source_url):
        problems.append({
            "page": page_name, "field": "source_url", "link": source_url,
            "problem": "missing_drive_file_id",
        })
    active = fields.get("status", "active").lower() == "active"
    return problems, known_missing, drive_id if active else None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Report source_file and renditions links that do not "
        "resolve, and source pages with no usable source link."
    )
    parser.add_argument(
        "--root", type=Path, default=Path("."), help="wiki root (default: .)"
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("wiki") / "sources",
        help="source pages directory, relative to the root",
    )
    args = parser.parse_args()

    root = args.root.resolve()
    sources = root / args.sources_dir
    if not sources.is_dir():
        print(f"check_source_links: no such directory: {sources}", file=sys.stderr)
        return 2

    pages = sorted(sources.rglob("*.md"))
    problems: list[dict] = []
    known_missing = 0
    active_drive: dict[str, list[str]] = {}
    for page in pages:
        page_problems, page_known_missing, drive_id = check_page(root, page)
        problems.extend(page_problems)
        known_missing += page_known_missing
        if drive_id is not None:
            active_drive.setdefault(drive_id, []).append(
                str(page.relative_to(root))
            )
    for drive_id, names in active_drive.items():
        if len(names) > 1:
            problems.extend(
                {"page": name, "field": "drive_file_id", "link": drive_id,
                 "problem": "duplicate_active_drive_file"}
                for name in names
            )

    print(
        json.dumps(
            {
                "status": "problems" if problems else "ok",
                "pages_checked": len(pages),
                "known_missing": known_missing,
                "problems": problems,
            },
            indent=2,
        )
    )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
