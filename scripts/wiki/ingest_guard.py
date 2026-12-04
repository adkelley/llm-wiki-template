#!/usr/bin/env python3
"""Guard LLM Wiki raw ingests against duplicate or unwanted source files.

The manifest is JSON Lines at `.llm-wiki/ingest-manifest.jsonl`: one JSON
object per ingest decision. The guard starts with deterministic hashes: a
byte SHA-256 for every file, plus a normalized text SHA-256 for plain-text
files. Each record carries a `decision` of "ingest" or "skip"; when a file's
hash matches more than one record, the most recently appended record wins,
so a user can change their mind later and the newer decision governs.

Path-based exclusions live separately in `.llm-wiki/raw-ignore.txt`: one
fnmatch-style glob pattern per line, matched against each file's path
relative to `raw/`. Ignored paths are excluded before hashing, so an entire
folder (such as a financial statements archive) can be excluded without
scanning or recording every file inside it individually.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

CHUNK_SIZE = 1024 * 1024
MANIFEST_PATH = Path(".llm-wiki") / "ingest-manifest.jsonl"
IGNORE_PATH = Path(".llm-wiki") / "raw-ignore.txt"
RAW_DIR = Path("raw")
IGNORED_RAW_FILES = {".gitkeep", ".DS_Store"}
PLAIN_TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".jsonl", ".html", ".htm"}


def display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def is_plain_text_file(path: Path) -> bool:
    return path.suffix.lower() in PLAIN_TEXT_SUFFIXES


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.casefold()
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def text_sha256_file(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    return sha256_text(normalize_text(text))


def should_ignore_raw_file(path: Path) -> bool:
    return path.name in IGNORED_RAW_FILES


def iter_files(root: Path) -> Iterator[Path]:
    """Walk root and yield every file, following symlinked directories.

    Uses os.walk(followlinks=True) rather than Path.rglob(), since Python
    3.13 changed rglob's recursive "**" matching to skip symlinked
    directories by default. raw/ commonly holds symlinks to sibling folders
    (for example raw/Research -> ../../Research), so those directories must
    still be traversed. A visited-realpath set guards against symlink
    cycles, which followlinks=True does not protect against on its own.
    """

    if not root.exists():
        return

    paths = []
    visited_dirs = {os.path.realpath(root)}

    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames[:] = [
            name
            for name in dirnames
            if os.path.realpath(os.path.join(dirpath, name)) not in visited_dirs
        ]
        for name in dirnames:
            visited_dirs.add(os.path.realpath(os.path.join(dirpath, name)))

        paths.extend(Path(dirpath) / filename for filename in filenames)

    for path in sorted(paths):
        if path.is_file() and not should_ignore_raw_file(path):
            yield path


def read_ignore_patterns(path: Path) -> list[str]:
    if not path.exists():
        return []

    patterns = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("/"):
            line = line + "*"
        patterns.append(line)

    return patterns


def relative_to_raw(path: Path, raw_dir: Path) -> str:
    """Compute path's location relative to raw_dir without resolving symlinks.

    raw/ may contain symlinked directories pointing outside the wiki tree
    (for example raw/Research -> ../../Research). Path.resolve() follows
    those symlinks, which can walk the result out from under raw_dir
    entirely and break relative_to(). os.path.relpath works lexically on
    the path strings instead, so a file's logical location under raw/ is
    preserved regardless of what a symlinked ancestor directory points to.
    """

    rel = os.path.relpath(path, raw_dir)
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        raise ValueError(f"{path} is not in the subpath of {raw_dir}")
    return Path(rel).as_posix()


def try_relative_to_raw(path: Path, raw_dir: Path) -> str | None:
    try:
        return relative_to_raw(path, raw_dir)
    except ValueError:
        return None


def matches_ignore_patterns(rel_path: str, patterns: list[str]) -> str | None:
    for pattern in patterns:
        if fnmatch.fnmatch(rel_path, pattern):
            return pattern

    return None


VERSION_TOKENS = re.compile(
    r"(?:[\s_.-]+(?:v|ver|version|rev)[\s_.-]*\d+(?:\.\d+)*"
    r"|[\s_.-]+\d{4}-?\d{2}-?\d{2}"
    r"|[\s_.-]+(?:final|draft|copy|new|old)"
    r"|\s*\(\d+\))",
    re.IGNORECASE,
)


def version_stem(path_text: str) -> tuple[str, str]:
    """Return (suffix, stem) with version-like tokens removed from the name.

    "AEYRiX Buyer List v10.xlsx" and "aeyrix-buyer-list_v0.xlsx" share a stem,
    so a later save can be recognized as a probable new version. This is a
    heuristic hint only; it never decides whether a file is a duplicate.
    """

    name = Path(path_text)
    stem = name.stem
    previous = None
    while previous != stem:
        previous = stem
        stem = VERSION_TOKENS.sub("", stem)
    return name.suffix.casefold(), re.sub(r"[^a-z0-9]+", "", stem.casefold())


def add_version_hints(files: list[dict], records: list[dict]) -> None:
    """Annotate `new` entries that look like versions of other files.

    `possible_version_of` lists previously ingested sources with the same
    version-stripped name and extension. `version_peers` lists other new files
    in this scan that share it. Both are heuristics layered on the
    deterministic hash check.
    """

    ingested: dict[tuple[str, str], list[str]] = {}
    for record in records:
        source_path = record.get("source_path")
        if not source_path or record.get("decision", "ingest") == "skip":
            continue
        key = version_stem(source_path)
        if key[1] and source_path not in ingested.setdefault(key, []):
            ingested[key].append(source_path)

    new_by_key: dict[tuple[str, str], list[str]] = {}
    for entry in files:
        if entry["status"] == "new":
            new_by_key.setdefault(version_stem(entry["source_path"]), []).append(
                entry["source_path"]
            )

    for entry in files:
        if entry["status"] != "new":
            continue
        key = version_stem(entry["source_path"])
        if not key[1]:
            continue
        earlier = ingested.get(key, [])
        if earlier:
            entry["possible_version_of"] = earlier
        peers = [p for p in new_by_key.get(key, []) if p != entry["source_path"]]
        if peers:
            entry["version_peers"] = peers


def audit_command(args: argparse.Namespace) -> int:
    records = read_jsonl(args.manifest)
    ignore_patterns = read_ignore_patterns(args.ignore_file)

    known_count = 0
    new_count = 0
    skipped_count = 0
    ignored_count = 0
    files = []

    for path in iter_files(args.raw_dir):
        rel_path = relative_to_raw(path, args.raw_dir)
        matched_pattern = matches_ignore_patterns(rel_path, ignore_patterns)

        if matched_pattern is not None:
            ignored_count += 1
            files.append(
                {
                    "status": "ignored_by_path",
                    "source_path": display_path(path),
                    "matched_pattern": matched_pattern,
                }
            )
            continue

        candidate = build_file_record(path)
        duplicate = find_duplicate(records, candidate)

        file_result = {
            "source_path": candidate["source_path"],
            "byte_sha256": candidate["byte_sha256"],
            "size_bytes": candidate["size_bytes"],
        }

        if "text_sha256" in candidate:
            file_result["text_sha256"] = candidate["text_sha256"]

        if duplicate is not None:
            kind, match = duplicate
            decision = match.get("decision", "ingest")
            file_result["duplicate_kind"] = kind

            if decision == "skip":
                status = "skipped"
                skipped_count += 1
                if "reason" in match:
                    file_result["reason"] = match["reason"]
                file_result["skipped_at"] = match.get("skipped_at")
            else:
                status = "known"
                known_count += 1
        else:
            status = "new"
            new_count += 1

        file_result["status"] = status
        files.append(file_result)

    add_version_hints(files, records)

    print_json(
        {
            "raw_dir": args.raw_dir.as_posix(),
            "known_count": known_count,
            "new_count": new_count,
            "skipped_count": skipped_count,
            "ignored_count": ignored_count,
            "file_count": known_count + new_count + skipped_count + ignored_count,
            "files": files,
        }
    )
    return 0


def index_existing_command(args: argparse.Namespace) -> int:
    records = read_jsonl(args.manifest)
    ignore_patterns = read_ignore_patterns(args.ignore_file)
    written = []
    skipped = []
    ignored = []

    for path in iter_files(args.raw_dir):
        rel_path = relative_to_raw(path, args.raw_dir)
        matched_pattern = matches_ignore_patterns(rel_path, ignore_patterns)

        if matched_pattern is not None:
            ignored.append(
                {
                    "source_path": display_path(path),
                    "matched_pattern": matched_pattern,
                }
            )
            continue

        candidate = build_file_record(path)
        duplicate = find_duplicate(records, candidate)

        if duplicate is not None:
            kind, match = duplicate
            skipped.append(
                {
                    "duplicate_kind": kind,
                    "match": match,
                    "candidate": candidate,
                }
            )
            continue

        candidate["decision"] = "ingest"
        candidate["ingested_at"] = utc_now_iso()
        append_jsonl(args.manifest, candidate)

        records.append(candidate)
        written.append(candidate)

    print_json(
        {
            "status": "indexed",
            "raw_dir": args.raw_dir.as_posix(),
            "written_count": len(written),
            "skipped_count": len(skipped),
            "ignored_count": len(ignored),
            "written": written,
            "skipped": skipped,
            "ignored": ignored,
        }
    )

    return 0


def print_json(value: dict) -> None:
    print(json.dumps(value, sort_keys=True))


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []

    records = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue

            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise SystemExit(
                    f"ingest_guard: invalid JSON in {path} "
                    f"on line {line_number}: {error.msg}"
                ) from error

    return records


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)

    return digest.hexdigest()


def build_file_record(path: Path) -> dict:
    record = {
        "schema_version": 1,
        "source_path": display_path(path),
        "size_bytes": path.stat().st_size,
        "byte_sha256": sha256_file(path),
    }

    if is_plain_text_file(path):
        record["text_sha256"] = text_sha256_file(path)

    return record


def require_file(path: Path) -> Path:
    if not path.exists():
        raise SystemExit(f"ingest_guard: file does not exist: {path}")

    if not path.is_file():
        raise SystemExit(f"ingest_guard: path is not a file: {path}")

    return path


def hash_command(args: argparse.Namespace) -> int:
    path = require_file(args.path)

    record = build_file_record(path)
    print_json(record)
    return 0


def find_matching_byte_hash(records: list[dict], byte_sha256: str) -> dict | None:
    for record in reversed(records):
        if record.get("byte_sha256") == byte_sha256:
            return record

    return None


def find_matching_text_hash(records: list[dict], text_sha256: str) -> dict | None:
    for record in reversed(records):
        if record.get("text_sha256") == text_sha256:
            return record

    return None


def duplicate_result(kind: str, match: dict, candidate: dict) -> dict:
    return {
        "status": "duplicate",
        "duplicate_kind": kind,
        "match": match,
        "candidate": candidate,
    }


def find_duplicate(records: list[dict], candidate: dict) -> tuple[str, dict] | None:
    """Return the most recently recorded decision matching this candidate.

    Records are matched newest-first so that a later decision (for example,
    ingesting a file that was previously marked skip, or vice versa)
    overrides an earlier one for the same content hash.
    """

    match = find_matching_byte_hash(records, candidate["byte_sha256"])

    if match is not None:
        return ("byte", match)

    if "text_sha256" in candidate:
        match = find_matching_text_hash(records, candidate["text_sha256"])
        if match is not None:
            return ("text", match)

    return None


def record_command(args: argparse.Namespace) -> int:
    path = require_file(args.path)
    candidate = build_file_record(path)
    records = read_jsonl(args.manifest)

    expected = args.expect_sha256
    if expected is not None and candidate["byte_sha256"] != expected.strip().lower():
        # The file changed after `check`, for example because it is open in an
        # editor or a synced folder. Recording now would store a hash for
        # content the wiki page was not built from.
        print_json(
            {
                "status": "changed_since_check",
                "source_path": candidate["source_path"],
                "expected_sha256": expected.strip().lower(),
                "actual_sha256": candidate["byte_sha256"],
                "message": (
                    "File changed since it was checked; nothing was recorded. "
                    "Re-read the file, update the wiki page if needed, then "
                    "run check again before recording."
                ),
            }
        )
        return 1

    duplicate = find_duplicate(records, candidate)
    if duplicate is not None:
        kind, match = duplicate
        decision = match.get("decision", "ingest")
        if decision == "ingest":
            result = duplicate_result(kind, match, candidate)
            result["decision"] = decision
            print_json(result)
            return 1
        # decision == "skip": an explicit record call overrides a prior
        # skip decision, since the user is now choosing to ingest it.

    candidate["decision"] = "ingest"
    candidate["ingested_at"] = utc_now_iso()

    append_jsonl(args.manifest, candidate)
    print_json(candidate)
    return 0


def check_command(args: argparse.Namespace) -> int:
    path = require_file(args.path)

    ignore_patterns = read_ignore_patterns(args.ignore_file)
    rel_path = try_relative_to_raw(path, args.raw_dir)
    if rel_path is not None:
        matched_pattern = matches_ignore_patterns(rel_path, ignore_patterns)
        if matched_pattern is not None:
            print_json(
                {
                    "status": "ignored_by_path",
                    "source_path": display_path(path),
                    "matched_pattern": matched_pattern,
                }
            )
            return 1

    candidate = build_file_record(path)
    records = read_jsonl(args.manifest)

    duplicate = find_duplicate(records, candidate)
    if duplicate is not None:
        kind, match = duplicate
        decision = match.get("decision", "ingest")
        result = duplicate_result(kind, match, candidate)
        result["status"] = "skip" if decision == "skip" else "duplicate"
        result["decision"] = decision
        print_json(result)
        return 1

    print_json(
        {
            "status": "new",
            "candidate": candidate,
        },
    )
    return 0


def skip_command(args: argparse.Namespace) -> int:
    path = require_file(args.path)
    candidate = build_file_record(path)

    candidate["decision"] = "skip"
    candidate["skipped_at"] = utc_now_iso()
    if args.reason:
        candidate["reason"] = args.reason

    append_jsonl(args.manifest, candidate)
    print_json(candidate)
    return 0


def ignore_path_command(args: argparse.Namespace) -> int:
    pattern = args.pattern.strip()
    if not pattern:
        raise SystemExit("ingest_guard: ignore pattern must not be empty")

    normalized = pattern + "*" if pattern.endswith("/") else pattern
    existing = read_ignore_patterns(args.ignore_file)

    if normalized in existing:
        print_json(
            {
                "status": "exists",
                "pattern": normalized,
                "ignore_file": args.ignore_file.as_posix(),
            }
        )
        return 0

    args.ignore_file.parent.mkdir(parents=True, exist_ok=True)
    with args.ignore_file.open("a", encoding="utf-8") as handle:
        handle.write(pattern + "\n")

    print_json(
        {
            "status": "added",
            "pattern": normalized,
            "ignore_file": args.ignore_file.as_posix(),
        }
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ingest_guard",
        description="Guard LLM Wiki raw ingests against duplicate or unwanted source files",
    )

    parser.add_argument(
        "--manifest",
        type=Path,
        default=MANIFEST_PATH,
        help="path to the manifest JSONL file",
    )
    parser.add_argument(
        "--raw-dir", type=Path, default=RAW_DIR, help="raw directory to inspect"
    )
    parser.add_argument(
        "--ignore-file",
        type=Path,
        default=IGNORE_PATH,
        dest="ignore_file",
        help="path to the raw/ path-ignore list",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    hash_parser = subparsers.add_parser(
        "hash", help="compute the SHA-256 hash of a file"
    )
    hash_parser.add_argument(
        "path", type=Path, help="file to hash, such as raw/README.md"
    )
    hash_parser.set_defaults(func=hash_command)

    record_parser = subparsers.add_parser(
        "record", help="append a successful ingest record to the manifest"
    )
    record_parser.add_argument(
        "path", type=Path, help="file to record, such as raw/README.md"
    )
    record_parser.add_argument(
        "--expect-sha256",
        metavar="HASH",
        help=(
            "byte_sha256 reported by `check`; refuse to record if the file "
            "no longer matches it"
        ),
    )
    record_parser.set_defaults(func=record_command)

    check_parser = subparsers.add_parser(
        "check", help="check a file against the manifest and ignore list"
    )
    check_parser.add_argument(
        "path", type=Path, help="file to check, such as raw/README.md"
    )
    check_parser.set_defaults(func=check_command)

    skip_parser = subparsers.add_parser(
        "skip", help="mark one file as do-not-ingest in the manifest"
    )
    skip_parser.add_argument(
        "path",
        type=Path,
        help="file to mark as skipped, such as raw/quarterly-notes.pdf",
    )
    skip_parser.add_argument(
        "--reason",
        type=str,
        default=None,
        help="optional human-readable reason for skipping",
    )
    skip_parser.set_defaults(func=skip_command)

    ignore_path_parser = subparsers.add_parser(
        "ignore-path",
        help="add a path pattern to the raw/ ignore list, such as a whole folder",
    )
    ignore_path_parser.add_argument(
        "pattern",
        type=str,
        help="fnmatch-style glob relative to raw/, such as Financials/Archive/",
    )
    ignore_path_parser.set_defaults(func=ignore_path_command)

    audit_parser = subparsers.add_parser(
        "audit", help="inspect raw/ against the manifest and ignore list without writing"
    )
    audit_parser.set_defaults(func=audit_command)

    index_existing_parser = subparsers.add_parser(
        "index-existing", help="backfill the manifest with existing files in raw/"
    )
    index_existing_parser.set_defaults(func=index_existing_command)

    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
