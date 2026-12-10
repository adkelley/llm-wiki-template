#!/usr/bin/env python3
"""Report wiki source pages whose raw/ links no longer resolve.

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

LIST_ITEM = re.compile(r"^\s+-\s+(?P<value>.+?)\s*$")
SCALAR = re.compile(r"^(?P<key>source_file|renditions):\s*(?P<value>.*?)\s*$")
MISSING_FLAG = re.compile(r"^source_file_missing:\s*(?P<value>.*?)\s*$")
QUOTED_ITEM = re.compile(r'"([^"]*)"|\'([^\']*)\'')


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


def check_page(root: Path, page: Path) -> tuple[list[dict], int]:
    """Return (problems, 1 if the page's source_file is known missing else 0)."""
    frontmatter = read_frontmatter(page)
    if frontmatter is None:
        return [], 0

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
    return problems, known_missing


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Report source_file and renditions links that do not resolve."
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
    for page in pages:
        page_problems, page_known_missing = check_page(root, page)
        problems.extend(page_problems)
        known_missing += page_known_missing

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
