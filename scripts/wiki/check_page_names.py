#!/usr/bin/env python3
"""Report page names that more than one page under wiki/ uses.

Wiki pages link by name (see the Links section of CLAUDE.md or AGENT.md), so
`[[budget]]` must match exactly one page. Two pages named `budget.md` in
different folders make every such link ambiguous. Names are compared without
regard to case, because many file systems and viewers ignore case too.

Each problem lists the pages that share the name and how many wikilinks across
wiki/ use it, so the most-linked collisions can be fixed first. Fix one by
renaming the less canonical page and updating its links.

Exit status is 0 when every name is unique, 1 when any name is shared and 2
when the wiki directory does not exist. Output is JSON. Nothing is modified.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

WIKILINK = re.compile(r"\[\[([^\]\n]+?)\]\]")


def link_name(target: str) -> str:
    """Return the page name a wikilink target refers to, case-folded."""
    target = target.split("|", 1)[0].split("#", 1)[0].strip()
    name = target.rsplit("/", 1)[-1]
    if name.lower().endswith(".md"):
        name = name[:-3]
    return name.casefold()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Report page names used by more than one page under wiki/."
    )
    parser.add_argument(
        "--root", type=Path, default=Path("."), help="wiki root (default: .)"
    )
    parser.add_argument(
        "--wiki-dir",
        type=Path,
        default=Path("wiki"),
        help="wiki pages directory, relative to the root",
    )
    args = parser.parse_args()

    root = args.root.resolve()
    wiki = root / args.wiki_dir
    if not wiki.is_dir():
        print(f"check_page_names: no such directory: {wiki}", file=sys.stderr)
        return 2

    pages = sorted(wiki.rglob("*.md"))
    by_name: dict[str, list[str]] = defaultdict(list)
    links: Counter[str] = Counter()
    for page in pages:
        by_name[page.stem.casefold()].append(str(page.relative_to(root)))
        text = page.read_text(encoding="utf-8", errors="replace")
        for target in WIKILINK.findall(text):
            if not target.strip().startswith("raw/"):
                links[link_name(target)] += 1

    problems = [
        {"name": name, "pages": paths, "links": links[name], "problem": "ambiguous_name"}
        for name, paths in sorted(by_name.items())
        if len(paths) > 1
    ]
    problems.sort(key=lambda item: (-item["links"], item["name"]))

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
