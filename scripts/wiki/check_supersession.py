#!/usr/bin/env python3
"""Check source supersession fields under wiki/sources/.

A source page that a newer page replaces carries two frontmatter fields:

    status: superseded
    superseded_by:
      - "[[summary-forecast-v5]]"

Absence of `status` means `active`; `deprecated` marks a page that is retired
without a replacement and never has `superseded_by`. Only the older page stores
the link; the
reverse ("supersedes") is derived from backlinks and is never written. The body
keeps a `> Superseded by [[...]]` blockquote as the human-readable pointer.

This check reads every page under wiki/sources/ and reports:

Errors (exit status 1)
  invalid_status                       status is not active, superseded or
                                       deprecated
  superseded_without_successor         status: superseded, no superseded_by
  successor_without_superseded_status  superseded_by on a page that is not
                                       status: superseded (a deprecated page
                                       is retired, not replaced)
  not_a_wikilink                       a superseded_by entry is not [[...]]
  target_missing                       no page with that name exists
  target_not_source                    the page exists but is not under
                                       wiki/sources/
  self_reference                       a page names itself
  cycle                                following superseded_by loops
  dangling_successor                   the chain ends at a deprecated page, or
                                       at a superseded page with no successor

Warnings (exit status stays 0)
  blockquote_missing                   no `> Superseded by [[...]]` in the body
  blockquote_mismatch                  the blockquote names different pages
                                       than the field
  successor_ingested_earlier           the successor's date_ingested is earlier
  superseded_by_not_a_list             superseded_by is a bare string; the
                                       schema calls for a list
  deprecated_note_missing              a deprecated page has no body blockquote
                                       mentioning "deprecated" (the reason)

Exit status is 0 when there are no errors, 1 when any error is found and 2 when
the sources directory does not exist. Output is JSON. Nothing is modified.

Wikilinks resolve as the schema's Links section defines (CLAUDE.md or
AGENT.md): by file name, so `[[b]]`, `[[b.md]]`, `[[wiki/sources/b|alias]]` and
`[[b#heading]]` all mean the page named `b`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

WIKILINK = re.compile(r"^\[\[(?P<target>[^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]$")
ANY_WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
KEY_LINE = re.compile(r"^(?P<key>[A-Za-z_][\w-]*):\s*(?P<value>.*?)\s*$")
LIST_ITEM = re.compile(r"^\s+-\s+(?P<value>.+?)\s*$")
INLINE_ITEM = re.compile(r"\"[^\"]*\"|'[^']*'|[^,]+")
BLOCKQUOTE = re.compile(r"^>.*superseded by", re.IGNORECASE)
DEPRECATED_NOTE = re.compile(r"^>.*deprecated", re.IGNORECASE)

VALID_STATUSES = {"active", "superseded", "deprecated"}
MAX_CHAIN = 50  # safety bound; real chains are short


def strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def strip_comment(value: str) -> str:
    """Drop a trailing ` # comment` from an unquoted scalar."""

    if value[:1] in "\"'":
        return value
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def split_page(path: Path) -> tuple[list[str], list[str]] | None:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines[1:index], lines[index + 1 :]
    return None


def parse_frontmatter(frontmatter: list[str]) -> dict:
    """Return status, date_ingested and superseded_by (list of raw values)."""

    parsed: dict = {
        "status": None,
        "date_ingested": None,
        "superseded_by": [],
        "superseded_by_scalar": False,
    }
    current: str | None = None

    for line in frontmatter:
        match = KEY_LINE.match(line) if not line.startswith((" ", "\t")) else None
        if match:
            current = match["key"]
            value = match["value"]
            if current in ("status", "date_ingested"):
                parsed[current] = strip_quotes(strip_comment(value)) or None
            elif current == "superseded_by" and value:
                if value.startswith("["):
                    inner = value[1:-1] if value.endswith("]") else value[1:]
                    parsed["superseded_by"] = [
                        strip_quotes(item)
                        for item in INLINE_ITEM.findall(inner)
                        if item.strip()
                    ]
                else:
                    parsed["superseded_by"] = [strip_quotes(strip_comment(value))]
                    parsed["superseded_by_scalar"] = True
            continue

        if current == "superseded_by":
            item = LIST_ITEM.match(line)
            if item:
                parsed["superseded_by"].append(strip_quotes(item["value"]))

    return parsed


def stem(target: str) -> str:
    name = target.strip().rsplit("/", 1)[-1]
    return name[:-3] if name.endswith(".md") else name


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def load_pages(root: Path, sources: Path) -> dict[str, dict]:
    pages: dict[str, dict] = {}
    for path in sorted(sources.rglob("*.md")):
        split = split_page(path)
        record = {
            "path": path,
            "page": path.relative_to(root).as_posix(),
            "stem": path.stem,
            "has_frontmatter": split is not None,
            "body": [],
            **(parse_frontmatter(split[0]) if split else {
                "status": None, "date_ingested": None, "superseded_by": [],
                "superseded_by_scalar": False,
            }),
        }
        if split:
            record["body"] = split[1]
        pages[path.stem] = record
    return pages


def other_stems(root: Path, sources: Path) -> set[str]:
    wiki = sources
    while wiki.parent != wiki and wiki.name != "wiki":
        wiki = wiki.parent
    if wiki.name != "wiki":
        wiki = root / "wiki"
    return {
        path.stem
        for path in wiki.rglob("*.md")
        if sources not in path.parents
    }


def successors(page: dict) -> list[str]:
    """Stems of the page's valid superseded_by wikilinks."""

    result = []
    for raw in page["superseded_by"]:
        match = WIKILINK.match(raw)
        if match:
            result.append(stem(match["target"]))
    return result


def walk_chain(start: dict, pages: dict[str, dict]) -> str | None:
    """Follow superseded_by from start. Return 'cycle', 'dangling' or None."""

    outcome: str | None = None

    def visit(page: dict, path: list[str], depth: int) -> None:
        nonlocal outcome
        if outcome == "cycle" or depth > MAX_CHAIN:
            return
        for name in successors(page):
            if name == page["stem"] or name not in pages:
                continue  # self-reference and missing targets are reported elsewhere
            nxt = pages[name]
            if name in path:
                outcome = "cycle"
                return
            if nxt["status"] == "deprecated" or (
                nxt["status"] == "superseded" and not successors(nxt)
            ):
                outcome = outcome or "dangling"
                continue
            visit(nxt, path + [name], depth + 1)

    visit(start, [start["stem"]], 0)
    return outcome


def check_page(page: dict, pages: dict[str, dict], elsewhere: set[str]):
    errors: list[dict] = []
    warnings: list[dict] = []
    if not page["has_frontmatter"]:
        return errors, warnings

    status = page["status"]
    values = page["superseded_by"]
    base = {"page": page["page"]}

    def error(problem: str, **extra) -> None:
        errors.append({**base, "problem": problem, **extra})

    def warn(problem: str, **extra) -> None:
        warnings.append({**base, "problem": problem, **extra})

    if status is not None and status not in VALID_STATUSES:
        error("invalid_status", value=status)
        return errors, warnings

    if status == "superseded" and not values:
        error("superseded_without_successor")
        return errors, warnings
    if status != "superseded" and values:
        error("successor_without_superseded_status")
        return errors, warnings
    if status == "deprecated":
        if not any(DEPRECATED_NOTE.match(line.strip()) for line in page["body"]):
            warn("deprecated_note_missing")
        return errors, warnings
    if not values:
        return errors, warnings

    targets_ok = True
    for raw in values:
        match = WIKILINK.match(raw)
        if match is None:
            error("not_a_wikilink", link=raw)
            targets_ok = False
            continue
        name = stem(match["target"])
        if name == page["stem"]:
            error("self_reference", link=raw)
            targets_ok = False
        elif name in pages:
            continue
        elif name in elsewhere:
            error("target_not_source", link=raw)
            targets_ok = False
        else:
            error("target_missing", link=raw)
            targets_ok = False

    outcome = walk_chain(page, pages)
    if outcome == "cycle":
        error("cycle")
        targets_ok = False
    elif outcome == "dangling":
        error("dangling_successor")
        targets_ok = False

    if not targets_ok:
        return errors, warnings

    if page["superseded_by_scalar"]:
        warn("superseded_by_not_a_list")

    field_stems = set(successors(page))
    quoted: set[str] = set()
    found_quote = False
    for line in page["body"]:
        if BLOCKQUOTE.match(line.strip()):
            found_quote = True
            quoted.update(stem(name) for name in ANY_WIKILINK.findall(line))
    if not found_quote:
        warn("blockquote_missing")
    elif quoted != field_stems:
        warn("blockquote_mismatch", field=sorted(field_stems), blockquote=sorted(quoted))

    mine = parse_date(page["date_ingested"])
    if mine:
        for name in sorted(field_stems):
            theirs = parse_date(pages[name]["date_ingested"])
            if theirs and theirs < mine:
                warn(
                    "successor_ingested_earlier",
                    successor=name,
                    date_ingested=page["date_ingested"],
                    successor_date_ingested=pages[name]["date_ingested"],
                )

    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check status and superseded_by on source pages."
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
        print(f"check_supersession: no such directory: {sources}", file=sys.stderr)
        return 2

    pages = load_pages(root, sources)
    elsewhere = other_stems(root, sources)

    errors: list[dict] = []
    warnings: list[dict] = []
    for page in pages.values():
        page_errors, page_warnings = check_page(page, pages, elsewhere)
        errors.extend(page_errors)
        warnings.extend(page_warnings)

    status = "problems" if errors else "warnings" if warnings else "ok"
    print(
        json.dumps(
            {
                "status": status,
                "pages_checked": len(pages),
                "errors": errors,
                "warnings": warnings,
            },
            indent=2,
        )
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
