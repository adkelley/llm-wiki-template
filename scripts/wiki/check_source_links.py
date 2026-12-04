#!/usr/bin/env python3
"""Report wiki source pages whose raw/ links no longer resolve.

Source pages point at their raw material with `source_file` and `renditions`
frontmatter, stored as quoted wikilinks into raw/. When a raw file is renamed,
moved or replaced by a later version, those links go dead and nothing notices.
This check reads the frontmatter of every page under wiki/sources/ and reports
each link that does not resolve to an existing file.

Exit status is 0 when every link resolves and 1 when any problem is found, so
it can run from the lint workflow. Output is JSON.

Links resolve relative to the wiki root and follow symlinks, because raw/ often
holds symlinks to folders outside the project. A target without an extension is
also tried with `.md`, matching how Obsidian resolves `[[raw/note]]`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

WIKILINK = re.compile(r"^\[\[(?P<target>[^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]$")
LIST_ITEM = re.compile(r"^\s+-\s+(?P<value>.+?)\s*$")
SCALAR = re.compile(r"^(?P<key>source_file|renditions):\s*(?P<value>.*?)\s*$")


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
                for item in re.findall(r"\[\[[^\]]*\]\]", value):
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


def resolve(root: Path, target: str) -> bool:
    path = root / target.strip()
    return path.exists() or (not path.suffix and path.with_suffix(".md").exists())


def check_page(root: Path, page: Path) -> list[dict]:
    frontmatter = read_frontmatter(page)
    if frontmatter is None:
        return []

    problems: list[dict] = []
    for field, value in link_fields(frontmatter):
        base = {"page": str(page.relative_to(root)), "field": field, "link": value}
        match = WIKILINK.match(value)
        if match is None:
            problems.append({**base, "problem": "not_a_wikilink"})
        elif not match["target"].strip().startswith("raw/"):
            problems.append({**base, "problem": "not_under_raw"})
        elif not resolve(root, match["target"]):
            problems.append({**base, "problem": "missing_file"})
    return problems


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
    problems = [item for page in pages for item in check_page(root, page)]

    print(
        json.dumps(
            {
                "status": "problems" if problems else "ok",
                "pages_checked": len(pages),
                "problems": problems,
            },
            indent=2,
        )
    )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
