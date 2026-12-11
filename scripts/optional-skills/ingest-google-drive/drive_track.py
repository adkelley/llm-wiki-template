#!/usr/bin/env python3
"""Track Google Drive files as live wiki sources.

The agent reads each file through its own Google Drive connector; this helper
never talks to Drive. It keeps the list of tracked files, remembers which
Drive version each wiki summary reflects, diffs a new read against the last
one, and answers whether an action on a file is permitted.

  drive_track.py list
  drive_track.py seen    --file-id ID --modified-time T
  drive_track.py compare --file-id ID --modified-time T (--text PATH | --xlsx PATH)
  drive_track.py record  --file-id ID --modified-time T --page wiki/sources/x.md
                         --action ACTION [--text PATH | --xlsx PATH]
  drive_track.py access  --file-id ID --action ACTION

Paths are relative to the wiki root (found from the current directory, or
given with --wiki):

  .llm-wiki/google-drive/config.toml     tracked files ([[files]]), committed
  .llm-wiki/google-drive/state.jsonl     append-only record of summaries, committed
  .llm-wiki/google-drive/cache/          last read of each file, gitignored

--file-id takes a bare Drive file ID or any Drive, Docs, Sheets or Slides
link. Every command prints JSON. Exit status: 0 ok (or allowed), 1 error,
3 denied (access only).

Run `record` only after the wiki pages are written: until then `seen` keeps
reporting the change, so a failed pass is retried next time.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import difflib
import io
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

SKILL_DIR = Path(__file__).resolve().parent
STATE_DIR = Path(".llm-wiki") / "google-drive"

ACCESS_LEVELS = ("read", "read-write")
RECORD_ACTIONS = ("summarized", "updated", "superseded", "deprecated", "wrote")
FILE_KEYS = {"id", "name", "access", "sheets", "header_row", "key_columns",
             "label_columns", "watch_columns"}
LIST_KEYS = ("sheets", "key_columns", "label_columns", "watch_columns")

EXIT_OK, EXIT_ERROR, EXIT_DENIED = 0, 1, 3


class TrackError(Exception):
    """A problem reported to the agent as {"ok": false, "error": ...}."""


def emit(payload: dict) -> None:
    print(json.dumps(payload, indent=1, ensure_ascii=False))


# --- wiki root and paths ----------------------------------------------------

def find_wiki_root(start: Path) -> Path | None:
    for candidate in (start, *start.parents):
        if (candidate / "raw").is_dir() and (candidate / "scripts" / "wiki").is_dir():
            return candidate
    return None


class Paths:
    def __init__(self, wiki: Path):
        self.wiki = wiki
        self.base = wiki / STATE_DIR
        self.config = self.base / "config.toml"
        self.state = self.base / "state.jsonl"
        self.cache = self.base / "cache"

    def cache_file(self, file_id: str, kind: str) -> Path:
        return self.cache / f"{file_id}.{'txt' if kind == 'text' else 'json'}"


# --- file IDs ---------------------------------------------------------------

ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def normalize_id(value: str) -> str:
    """Return the Drive file ID in a bare ID or a Drive/Docs/Sheets/Slides link."""
    text = (value or "").strip()
    if not text:
        raise TrackError("empty Drive file ID")
    if ID_RE.fullmatch(text):
        return text
    url = urlparse(text if "://" in text else "https://" + text)
    host = (url.hostname or "").lower()
    if not (host == "google.com" or host.endswith(".google.com")):
        raise TrackError(f"not a Drive file ID or Google link: {value!r}")
    if "/folders/" in url.path:
        raise TrackError(f"{value!r} is a folder; track the files in it one by one")
    if re.search(r"/d/e/", url.path):
        raise TrackError(f"{value!r} is a published (/d/e/) link; use the file's edit link")
    match = re.search(r"/d/([A-Za-z0-9_-]+)", url.path)
    if match:
        return match.group(1)
    ids = parse_qs(url.query).get("id")
    if ids and ID_RE.fullmatch(ids[0]):
        return ids[0]
    raise TrackError(f"no Drive file ID found in {value!r}")


# --- config -----------------------------------------------------------------

def load_config(paths: Paths) -> list[dict]:
    """Return the validated [[files]] entries, IDs normalized. Missing file: []."""
    if not paths.config.is_file():
        return []
    if tomllib is None:
        raise TrackError("reading config.toml needs Python 3.11 or newer")
    try:
        with paths.config.open("rb") as handle:
            config = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise TrackError(f"{paths.config}: {exc}") from exc
    files = config.get("files", [])
    if not isinstance(files, list):
        raise TrackError(f"{paths.config}: use [[files]] blocks, one per tracked file")
    entries, seen = [], set()
    for number, raw in enumerate(files, 1):
        where = f"{paths.config}: [[files]] #{number}"
        if not isinstance(raw, dict):
            raise TrackError(f"{where} is not a table")
        unknown = sorted(set(raw) - FILE_KEYS)
        if unknown:
            raise TrackError(f"{where}: unknown key(s) {', '.join(unknown)}")
        if not isinstance(raw.get("id"), str):
            raise TrackError(f"{where}: id (file ID or link) is required")
        entry = dict(raw)
        try:
            entry["id"] = normalize_id(raw["id"])
        except TrackError as exc:
            raise TrackError(f"{where}: {exc}") from exc
        if entry["id"] in seen:
            raise TrackError(f"{where}: file {entry['id']} is listed twice")
        seen.add(entry["id"])
        access = entry.setdefault("access", "read")
        if access not in ACCESS_LEVELS:
            raise TrackError(f"{where}: access must be \"read\" or \"read-write\", not {access!r}")
        if "name" in entry and not isinstance(entry["name"], str):
            raise TrackError(f"{where}: name must be a string")
        for key in LIST_KEYS:
            value = entry.get(key)
            if value is not None and not (isinstance(value, list)
                                          and all(isinstance(v, str) for v in value)):
                raise TrackError(f"{where}: {key} must be a list of strings")
        header = entry.get("header_row", 1)
        if not isinstance(header, int) or isinstance(header, bool) or header < 1:
            raise TrackError(f"{where}: header_row must be a whole number, 1 or more")
        entries.append(entry)
    return entries


def find_entry(entries: list[dict], file_id: str) -> dict | None:
    return next((e for e in entries if e["id"] == file_id), None)


def tracked_entry(paths: Paths, file_id: str) -> dict:
    entry = find_entry(load_config(paths), file_id)
    if entry is None:
        raise TrackError(f"file {file_id} is not tracked in {paths.config}; add it first")
    return entry


# --- state ------------------------------------------------------------------

def read_state(paths: Paths) -> list[dict]:
    if not paths.state.is_file():
        return []
    records = []
    for number, line in enumerate(paths.state.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TrackError(f"{paths.state} line {number} is not JSON: {exc}") from exc
        if isinstance(record, dict) and record.get("file_id"):
            records.append(record)
    return records


def last_record(records: list[dict], file_id: str) -> dict | None:
    return next((r for r in reversed(records) if r.get("file_id") == file_id), None)


def cache_index(paths: Paths) -> dict:
    try:
        return json.loads((paths.cache / "index.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


# --- text diff --------------------------------------------------------------

HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")


def sections(text: str) -> list[dict]:
    """Split text on Markdown headings, then blank-line paragraphs.

    Each heading and each paragraph is one unit; whitespace inside a unit is
    collapsed, so re-wrapping or extra spaces are not changes.
    """
    units, heading, block = [], "", []

    def flush():
        if block:
            body = " ".join(" ".join(block).split())
            if body:
                units.append({"section": heading, "text": body})
            block.clear()

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = HEADING_RE.match(line)
        if match:
            flush()
            heading = " ".join(match.group(2).split())
            units.append({"section": heading, "text": f"{match.group(1)} {heading}"})
        elif line.strip():
            block.append(line)
        else:
            flush()
    flush()
    return units


def compare_text(old: str, new: str) -> list[dict]:
    before, after = sections(old), sections(new)
    matcher = difflib.SequenceMatcher(
        a=[u["text"] for u in before], b=[u["text"] for u in after], autojunk=False)
    changes = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        olds, news = before[i1:i2], after[j1:j2]
        paired = min(len(olds), len(news)) if tag == "replace" else 0
        for o, n in zip(olds[:paired], news[:paired]):
            changes.append({"change": "changed", "section": n["section"],
                            "old": o["text"], "new": n["text"]})
        for o in olds[paired:]:
            changes.append({"change": "removed", "section": o["section"], "text": o["text"]})
        for n in news[paired:]:
            changes.append({"change": "added", "section": n["section"], "text": n["text"]})
    return changes


# --- table diff -------------------------------------------------------------

def clean(value) -> str:
    """Cell value as comparable text: dates ISO, whole floats as ints, spaces collapsed."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).split())


def header_key(value) -> str:
    return clean(value).casefold()


ZIP_MAGIC = b"PK\x03\x04"  # an .xlsx is a zip archive


def workbook_bytes(path: Path) -> bytes:
    """The .xlsx bytes behind --xlsx, whatever form the connector gave.

    Drive connectors differ: one saves the binary workbook to disk and returns
    its path, another returns the content as base64, sometimes inside a JSON
    object. Accept the workbook itself, a file of base64 text, or a JSON file
    whose "content" is base64. A JSON stub saying the file was sent separately
    is not the workbook; say where to look instead.
    """
    data = path.read_bytes()
    if data.startswith(ZIP_MAGIC):
        return data
    text = data.decode("utf-8", errors="replace").strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        content = payload.get("content") if isinstance(payload, dict) else None
        if not isinstance(content, str) or "sent separately" in content:
            raise TrackError(
                f"{path} is the connector's reply, not the workbook. The binary was "
                "saved to a separate file (the download result names its path); "
                "pass that file to --xlsx")
        text = content.strip()
    try:
        decoded = base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        decoded = b""
    if decoded.startswith(ZIP_MAGIC):
        return decoded
    raise TrackError(
        f"{path} is not an .xlsx workbook (nor base64 of one); export the file as "
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def read_rows(xlsx: Path, entry: dict) -> tuple[dict, list[str]]:
    """Read the configured sheets into {sheet: {row key: {label, column: value}}}."""
    try:
        import openpyxl  # only --xlsx needs it
    except ModuleNotFoundError as exc:
        raise TrackError("--xlsx needs openpyxl: python3 -m pip install openpyxl") from exc
    data = workbook_bytes(xlsx)
    try:
        book = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as exc:  # openpyxl raises several types for bad files
        raise TrackError(f"cannot read {xlsx} as .xlsx: {exc}") from exc
    header_row = entry.get("header_row", 1)
    keys = entry.get("key_columns", [])
    labels = entry.get("label_columns", [])
    watch = entry.get("watch_columns")
    warnings, sheets = [], {}
    try:
        names = entry.get("sheets") or list(book.sheetnames)
        for name in names:
            if name not in book.sheetnames:
                raise TrackError(f"sheet {name!r} not found (sheets: {', '.join(book.sheetnames)})")
            rows = book[name].iter_rows(min_row=header_row, values_only=True)
            header = [clean(cell) for cell in next(rows, [])]
            index = {}
            for i, title in enumerate(header):
                if title:
                    index.setdefault(title.casefold(), (i, title))

            def column(title):
                found = index.get(header_key(title))
                return found[0] if found else None

            key_col = next((column(k) for k in keys if column(k) is not None), None)
            label_col = next((column(k) for k in labels if column(k) is not None), None)
            if keys and key_col is None:
                warnings.append(f"{name}: no key column found ({', '.join(keys)}); using labels")
            if labels and label_col is None:
                warnings.append(f"{name}: no label column found ({', '.join(labels)})")
            if watch is None:
                cols = [(title, i) for i, title in sorted(index.values())]
            else:
                cols = []
                for title in watch:
                    i = column(title)
                    if i is None:
                        warnings.append(f"{name}: watched column {title!r} not found")
                    else:
                        cols.append((clean(title), i))
            if key_col is None and label_col is None:
                # Fall back to the first column so rows still have an identity.
                key_col = label_col = 0
            table = {}
            for row in rows:
                def cell(i):
                    return clean(row[i]) if i is not None and i < len(row) else ""
                label = cell(label_col)
                key = cell(key_col) or label
                if not key:
                    continue
                if key in table:
                    warnings.append(f"{name}: duplicate row key {key!r}; the last one is kept")
                table[key] = {"label": label or key, **{title: cell(i) for title, i in cols}}
            sheets[name] = table
    finally:
        book.close()
    return sheets, warnings


def compare_tables(old: dict, new: dict) -> list[dict]:
    changes = []
    for sheet, rows in new.items():
        before = old.get(sheet, {})
        for key, row in rows.items():
            if key not in before:
                changes.append({"sheet": sheet, "row": row["label"], "change": "added"})
                continue
            for column, value in row.items():
                # Compare only columns watched in both reads, so adding a
                # column to watch_columns does not report every row.
                if column == "label" or column not in before[key]:
                    continue
                if before[key][column] != value:
                    changes.append({"sheet": sheet, "row": row["label"], "change": "changed",
                                    "column": column, "old": before[key][column], "new": value})
        for key, row in before.items():
            if key not in rows:
                changes.append({"sheet": sheet, "row": row["label"], "change": "removed"})
    return changes


# --- content loading --------------------------------------------------------

def read_content(args, entry: dict) -> tuple[str, object, list[str]]:
    """Return (kind, content, warnings) from --text or --xlsx."""
    if args.text is not None and args.xlsx is not None:
        raise TrackError("give --text or --xlsx, not both")
    if args.text is not None:
        if not args.text.is_file():
            raise TrackError(f"--text file not found: {args.text}")
        return "text", args.text.read_text(encoding="utf-8", errors="replace"), []
    if args.xlsx is not None:
        if not args.xlsx.is_file():
            raise TrackError(f"--xlsx file not found: {args.xlsx}")
        sheets, warnings = read_rows(args.xlsx, entry)
        return "xlsx", sheets, warnings
    raise TrackError("give --text PATH or --xlsx PATH")


def load_cache(paths: Paths, file_id: str, kind: str):
    path = paths.cache_file(file_id, kind)
    if not path.is_file():
        return None
    try:
        if kind == "text":
            return path.read_text(encoding="utf-8")
        return json.loads(path.read_text(encoding="utf-8")).get("sheets", {})
    except (OSError, json.JSONDecodeError):
        return None


def save_cache(paths: Paths, file_id: str, kind: str, content, modified_time: str) -> Path:
    path = paths.cache_file(file_id, kind)
    if kind == "text":
        write_atomic(path, content)
    else:
        write_atomic(path, json.dumps({"modified_time": modified_time, "sheets": content},
                                      indent=1, ensure_ascii=False) + "\n")
    other = paths.cache_file(file_id, "xlsx" if kind == "text" else "text")
    if other.exists():
        other.unlink()
    index = cache_index(paths)
    index[file_id] = {"kind": kind, "modified_time": modified_time}
    write_atomic(paths.cache / "index.json", json.dumps(index, indent=1, sort_keys=True) + "\n")
    return path


# --- commands ---------------------------------------------------------------

def cmd_list(paths: Paths, args) -> int:
    entries = load_config(paths)
    records = read_state(paths)
    files = []
    for entry in entries:
        last = last_record(records, entry["id"]) or {}
        files.append({
            "id": entry["id"], "name": entry.get("name", entry["id"]),
            "access": entry["access"],
            "last_modified_time": last.get("modified_time"),
            "page": last.get("page"), "last_action": last.get("action"),
            "recorded_at": last.get("recorded_at"),
        })
    emit({"ok": True, "configured": bool(entries), "config": str(paths.config),
          "files": files})
    return EXIT_OK


def cmd_seen(paths: Paths, args) -> int:
    entry = tracked_entry(paths, args.file_id)
    last = last_record(read_state(paths), args.file_id) or {}
    emit({"ok": True, "file_id": args.file_id, "name": entry.get("name", args.file_id),
          "changed": last.get("modified_time") != args.modified_time,
          "last_modified_time": last.get("modified_time"),
          "last_action": last.get("action"), "page": last.get("page")})
    return EXIT_OK


def cmd_compare(paths: Paths, args) -> int:
    entry = tracked_entry(paths, args.file_id)
    kind, content, warnings = read_content(args, entry)
    previous = load_cache(paths, args.file_id, kind)
    baseline = previous is None
    if baseline:
        changes = []
    elif kind == "text":
        changes = compare_text(previous, content)
    else:
        changes = compare_tables(previous, content)
    cached = cache_index(paths).get(args.file_id, {})
    last = last_record(read_state(paths), args.file_id) or {}
    result = {
        "ok": True, "file_id": args.file_id, "name": entry.get("name", args.file_id),
        "kind": kind, "baseline": baseline,
        "previous_modified_time": None if baseline else cached.get("modified_time"),
        "modified_time": args.modified_time,
        "page": last.get("page"),
        "summary": {c: sum(1 for x in changes if x["change"] == c)
                    for c in ("added", "removed", "changed")},
        "changes": changes,
    }
    if kind == "text":
        result["sections"] = len(sections(content))
    else:
        result["rows"] = {sheet: len(rows) for sheet, rows in content.items()}
    if warnings:
        result["warnings"] = warnings
    if baseline:
        result["note"] = ("no earlier read on this machine: compare the content with the "
                          "existing summary page instead")
    emit(result)
    return EXIT_OK


def wiki_page(paths: Paths, page: str) -> str:
    candidate = Path(page)
    if candidate.is_absolute():
        try:
            candidate = candidate.resolve().relative_to(paths.wiki.resolve())
        except ValueError as exc:
            raise TrackError(f"--page {page} is outside the wiki") from exc
    relative = candidate.as_posix()
    if ".." in candidate.parts or not relative.startswith("wiki/") or not relative.endswith(".md"):
        raise TrackError(f"--page must be a wiki page such as wiki/sources/summary-x.md, not {page}")
    if not (paths.wiki / candidate).is_file():
        raise TrackError(f"{relative} does not exist; write the wiki page before recording")
    return relative


def cmd_record(paths: Paths, args) -> int:
    entry = tracked_entry(paths, args.file_id)
    page = wiki_page(paths, args.page)
    records = read_state(paths)
    modified = args.modified_time or (last_record(records, args.file_id) or {}).get("modified_time")
    if not modified:
        raise TrackError("--modified-time is required")
    kind = content = None
    warnings = []
    if args.text is not None or args.xlsx is not None:
        kind, content, warnings = read_content(args, entry)
    elif args.action not in ("deprecated",):
        raise TrackError(f"--action {args.action} needs --text or --xlsx (the content summarized)")
    record = {
        "file_id": args.file_id, "name": entry.get("name", args.file_id),
        "modified_time": modified, "page": page, "action": args.action,
        "recorded_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()
                       .replace("+00:00", "Z"),
    }
    if kind:
        record["kind"] = kind
    paths.state.parent.mkdir(parents=True, exist_ok=True)
    with paths.state.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    cache = save_cache(paths, args.file_id, kind, content, modified) if kind else None
    result = {"ok": True, "recorded": record,
              "cache": str(cache.relative_to(paths.wiki)) if cache else None}
    if warnings:
        result["warnings"] = warnings
    emit(result)
    return EXIT_OK


def decide_access(entry: dict | None, file_id: str, action: str) -> tuple[bool, str]:
    action = action.strip().lower()
    if entry is None:
        return False, f"file {file_id} is not tracked; add it to the config first"
    access = entry.get("access", "read")
    if action == "read":
        return True, f"tracked file (access = \"{access}\")"
    if action == "write":
        if access == "read-write":
            return True, "access = \"read-write\": content edits allowed with the user's approval"
        return False, (f"access = \"{access}\": the file is read-only for this skill; "
                       "the user can change it with /ingest-google-drive access <link> read-write")
    return False, (f"\"{action}\" is never allowed: this skill only reads files and, for "
                   "read-write files, edits their content (no delete, trash, share, "
                   "permission, move, rename, copy or create)")


def cmd_access(paths: Paths, args) -> int:
    entry = find_entry(load_config(paths), args.file_id)
    allowed, reason = decide_access(entry, args.file_id, args.action)
    emit({"ok": True, "file_id": args.file_id, "action": args.action.strip().lower(),
          "access": entry.get("access") if entry else None,
          "allowed": allowed, "reason": reason})
    return EXIT_OK if allowed else EXIT_DENIED


COMMANDS = {"list": cmd_list, "seen": cmd_seen, "compare": cmd_compare,
            "record": cmd_record, "access": cmd_access}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--wiki", type=Path, help="wiki root (default: found from here)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, help_text):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--wiki", type=Path, default=argparse.SUPPRESS,
                             help="wiki root (default: found from here)")
        return command

    add("list", "tracked files with access and last recorded version")
    seen = add("seen", "has the file changed since its last recorded summary?")
    compare = add("compare", "diff a new read against the last recorded read")
    record = add("record", "record a written summary and cache this read")
    access = add("access", "is an action on this file allowed?")
    for command in (seen, compare, record, access):
        command.add_argument("--file-id", required=True, help="Drive file ID or link")
    for command in (seen, compare):
        command.add_argument("--modified-time", required=True, help="the file's Drive modifiedTime")
    record.add_argument("--modified-time", help="the file's Drive modifiedTime "
                        "(optional only for --action deprecated)")
    for command in (compare, record):
        command.add_argument("--text", type=Path, help="file content as text or Markdown")
        command.add_argument("--xlsx", type=Path,
                             help="spreadsheet as .xlsx: the saved workbook, or base64 of it")
    record.add_argument("--page", required=True, help="the summary page, e.g. wiki/sources/x.md")
    record.add_argument("--action", required=True, choices=RECORD_ACTIONS)
    access.add_argument("--action", required=True,
                        help="read or write; anything else (delete, share, ...) is denied")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if getattr(args, "file_id", None) is not None:
            args.file_id = normalize_id(args.file_id)
        wiki = args.wiki.resolve() if args.wiki else (
            find_wiki_root(Path.cwd()) or find_wiki_root(SKILL_DIR))
        if wiki is None or not wiki.is_dir():
            raise TrackError("wiki root not found (a folder with raw/ and scripts/wiki/); "
                             "run from the wiki or pass --wiki")
        return COMMANDS[args.command](Paths(wiki), args)
    except TrackError as exc:
        emit({"ok": False, "error": str(exc)})
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
