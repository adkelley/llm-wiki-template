from __future__ import annotations

import importlib.util
import argparse
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "slack_ingest.py"
SPEC = importlib.util.spec_from_file_location("slack_ingest", SCRIPT_PATH)
assert SPEC is not None
assert SPEC.loader is not None

slack_ingest = importlib.util.module_from_spec(SPEC)
sys.modules["slack_ingest"] = slack_ingest
SPEC.loader.exec_module(slack_ingest)


class SlackIngestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.raw_dir = Path(self.temporary_directory.name) / "raw"
        self.slack_dir = self.raw_dir / "Slack"

    def create_database(
        self,
        *,
        name: str = "slackdump_20260912_110311",
        include_uploads: bool = True,
        include_duplicate: bool = False,
        include_malformed_data: bool = False,
    ) -> Path:
        archive_root = self.slack_dir / "project-alpha" / name
        archive_root.mkdir(parents=True)
        if include_uploads:
            (archive_root / "__uploads").mkdir()

        database_path = archive_root / "slackdump.sqlite"
        connection = sqlite3.connect(database_path)
        connection.executescript(
            """
            CREATE TABLE MESSAGE (
                ID INTEGER,
                CHUNK_ID INTEGER,
                CHANNEL_ID TEXT,
                TS TEXT,
                PARENT_ID INTEGER,
                THREAD_TS TEXT,
                IS_PARENT SMALLINT,
                TXT TEXT,
                DATA BLOB
            );
            CREATE TABLE CHANNEL (
                ID TEXT,
                NAME TEXT
            );
            CREATE TABLE S_USER (
                ID TEXT,
                USERNAME TEXT,
                DATA BLOB
            );
            CREATE TABLE CHUNK (
                ID INTEGER,
                SESSION_ID INTEGER,
                TYPE_ID INTEGER
            );
            CREATE TABLE TYPES (
                ID INTEGER
            );
            """
        )
        connection.executemany(
            "INSERT INTO CHANNEL (ID, NAME) VALUES (?, ?)",
            [("C1", "alpha"), ("C2", "beta")],
        )
        connection.executemany(
            "INSERT INTO CHUNK (ID, SESSION_ID, TYPE_ID) VALUES (?, ?, ?)",
            [
                (1, 1, 0),
                (2, 2, 0),
                (3, 2, 1),
            ],
        )
        connection.executemany(
            "INSERT INTO S_USER (ID, USERNAME, DATA) VALUES (?, ?, ?)",
            [
                ("U1", "example.m", '{"name":"example.m","real_name":"Example Member"}'),
                (
                    "U2",
                    "example.reviewer",
                    '{"name":"example.reviewer","profile":{"display_name":"Example Reviewer"}}',
                ),
                ("U3", "username-only", ""),
                ("U4", "malformed", "not-json"),
            ],
        )
        messages = [
            (1, 1, "C1", "100.001", 1, "100.001", True, "parent", '{"user":"U1"}'),
            (2, 1, "C1", "100.002", 1, "100.001", False, "reply", '{"user":"U2"}'),
            (3, 1, "C2", "101.001", None, None, False, "standalone", '{"user":"U1"}'),
        ]
        if include_duplicate:
            messages.append(
                (4, 2, "C1", "100.001", 1, "100.001", True, "parent", '{"user":"U1"}')
            )
        if include_malformed_data:
            messages.extend(
                [
                    (5, 1, "C1", "100.003", None, None, False, "empty", ""),
                    (6, 1, "C1", "100.004", None, None, False, "malformed", "not-json"),
                ]
            )

        connection.executemany(
            """
            INSERT INTO MESSAGE
                (ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, THREAD_TS,
                 IS_PARENT, TXT, DATA)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            messages,
        )
        connection.commit()
        connection.close()
        return database_path

    def add_message(
        self,
        database_path: Path,
        *,
        message_id: int,
        chunk_id: int,
        channel_id: str,
        message_ts: str,
        text: str,
        user_id: str = "U1",
        thread_ts: str | None = None,
        parent_id: int | None = None,
        is_parent: bool = False,
    ) -> None:
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                """
                INSERT INTO MESSAGE
                    (ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, THREAD_TS,
                     IS_PARENT, TXT, DATA)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    chunk_id,
                    channel_id,
                    message_ts,
                    parent_id,
                    thread_ts,
                    is_parent,
                    text,
                    json.dumps({"user": user_id, "text": text}),
                ),
            )

    def write_manifest(
        self,
        records: list[dict[str, str]],
    ) -> Path:
        manifest_path = (
            Path(self.temporary_directory.name) / "slack-ingest-manifest.jsonl"
        )
        manifest_path.write_text(
            "".join(json.dumps(record) + "\n" for record in records),
            encoding="utf-8",
        )
        return manifest_path

    def record_args(
        self,
        database_path: Path,
        source_path: Path,
        *,
        channel_id: str = "C1",
        message_ts: str = "100.001",
    ) -> argparse.Namespace:
        return argparse.Namespace(
            database=database_path,
            channel_id=channel_id,
            message_ts=message_ts,
            source_path=source_path,
            raw_dir=Path("raw"),
        )

    def test_find_slackdump_databases_finds_nested_archives(self) -> None:
        first = self.create_database()
        second = self.create_database(name="slackdump_20260913_110311")

        found = slack_ingest.find_slackdump_databases(self.raw_dir)

        self.assertEqual(found, sorted([first, second]))

    def test_find_slackdump_databases_ignores_other_files(self) -> None:
        self.slack_dir.mkdir(parents=True)
        (self.slack_dir / "not-a-database.txt").write_text("ignore")

        self.assertEqual(
            slack_ingest.find_slackdump_databases(self.raw_dir),
            [],
        )

    def test_open_database_is_read_only(self) -> None:
        database_path = self.create_database()

        with slack_ingest.open_database(database_path) as connection:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("CREATE TABLE should_fail (ID INTEGER)")

    def test_open_database_reads_wal_database_without_sidecars(self) -> None:
        database_path = self.create_database()

        with sqlite3.connect(database_path) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "INSERT INTO MESSAGE "
                "(ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, THREAD_TS, "
                "IS_PARENT, TXT, DATA) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (4, 1, "C1", "100.003", None, None, False, "wal", "{}"),
            )
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        for suffix in ("-wal", "-shm"):
            database_path.with_name(database_path.name + suffix).unlink(
                missing_ok=True
            )

        with slack_ingest.open_database(database_path) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM MESSAGE").fetchone()[0],
                4,
            )
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("CREATE TABLE should_fail (ID INTEGER)")

        self.assertFalse(
            database_path.with_name(database_path.name + "-shm").exists()
        )

    def test_open_database_rejects_pending_wal_after_readonly_failure(self) -> None:
        database_path = self.create_database()

        with sqlite3.connect(database_path) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "INSERT INTO MESSAGE "
                "(ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, THREAD_TS, "
                "IS_PARENT, TXT, DATA) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (4, 1, "C1", "100.003", None, None, False, "wal", "{}"),
            )
            connection.commit()

        wal_path = database_path.with_name(database_path.name + "-wal")
        self.assertTrue(wal_path.exists())
        self.assertGreater(wal_path.stat().st_size, 0)

        with patch.object(
            slack_ingest.sqlite3,
            "connect",
            side_effect=sqlite3.OperationalError("unable to open database file"),
        ):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "uncheckpointed WAL changes"
            ):
                slack_ingest.open_database(database_path)

    def test_open_database_requires_regular_file(self) -> None:
        missing_path = self.slack_dir / "missing.sqlite"

        with self.assertRaises(FileNotFoundError):
            slack_ingest.open_database(missing_path)

    def test_validate_slackdump_database_rejects_missing_table(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE MESSAGE (ID INTEGER)")
        self.addCleanup(connection.close)

        with self.assertRaises(slack_ingest.InvalidSlackdumpDatabaseError):
            slack_ingest.validate_slackdump_database(connection)

    def test_validate_schema_rejects_missing_column(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE CHANNEL (ID TEXT)")
        self.addCleanup(connection.close)

        with self.assertRaises(slack_ingest.InvalidSlackdumpDatabaseError):
            slack_ingest.validate_schema(connection)

    def test_inspect_archive_returns_counts_and_metadata(self) -> None:
        database_path = self.create_database()
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO CHANNEL (ID, NAME) VALUES (?, ?)",
                ("C1", "alpha"),
            )

        inspection = slack_ingest.inspect_archive(database_path)

        self.assertEqual(inspection.database_path, database_path)
        self.assertEqual(inspection.archive_root, database_path.parent)
        self.assertTrue(inspection.has_uploads)
        self.assertEqual(
            inspection.channels,
            [
                {"id": "C1", "name": "alpha"},
                {"id": "C2", "name": "beta"},
            ],
        )
        self.assertEqual(inspection.message_count, 3)
        self.assertEqual(inspection.thread_parent_count, 1)
        self.assertEqual(inspection.reply_count, 1)

    def test_inspect_archive_reports_missing_uploads(self) -> None:
        database_path = self.create_database(include_uploads=False)

        inspection = slack_ingest.inspect_archive(database_path)

        self.assertFalse(inspection.has_uploads)

    def test_fetch_messages_returns_message_records(self) -> None:
        database_path = self.create_database()

        messages = slack_ingest.fetch_messages(database_path)

        self.assertEqual(len(messages), 3)
        self.assertEqual(messages[0].channel_id, "C1")
        self.assertEqual(messages[0].message_ts, "100.001")
        self.assertEqual(messages[0].thread_ts, "100.001")
        self.assertTrue(messages[0].is_parent)
        self.assertEqual(messages[0].text, "parent")
        self.assertEqual(messages[0].data, {"user": "U1"})

    def test_fetch_messages_filters_by_channel(self) -> None:
        database_path = self.create_database()

        messages = slack_ingest.fetch_messages(database_path, channel_id="C2")

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].channel_id, "C2")
        self.assertEqual(messages[0].text, "standalone")

    def test_fetch_messages_exposes_duplicate_rows_for_later_deduplication(
        self,
    ) -> None:
        database_path = self.create_database(include_duplicate=True)

        messages = slack_ingest.fetch_messages(database_path)

        matching = [message for message in messages if message.message_ts == "100.001"]
        self.assertEqual(len(matching), 2)
        self.assertEqual(
            {(message.channel_id, message.message_ts) for message in matching},
            {("C1", "100.001")},
        )

    def test_fetch_messages_handles_empty_and_malformed_data(self) -> None:
        database_path = self.create_database(include_malformed_data=True)

        messages = slack_ingest.fetch_messages(database_path)

        by_text = {message.text: message for message in messages}
        self.assertEqual(by_text["empty"].data, {})
        self.assertEqual(by_text["malformed"].data, {})

    def test_add_message_simulates_archive_update(self) -> None:
        database_path = self.create_database()

        before = slack_ingest.fetch_canonical_messages(database_path)
        self.add_message(
            database_path,
            message_id=9,
            chunk_id=1,
            channel_id="C1",
            message_ts="100.003",
            text="new message",
        )

        after = slack_ingest.fetch_canonical_messages(database_path)

        self.assertEqual(len(after), len(before) + 1)
        self.assertIn(
            "new message",
            {message.text for message in after},
        )

    def test_message_key_includes_archive_and_message_identity(self) -> None:
        first_database = self.create_database(name="slackdump_20260912_110311")
        second_database = self.create_database(name="slackdump_20260913_110311")

        first_message = slack_ingest.fetch_canonical_messages(first_database)[0]
        second_message = slack_ingest.fetch_canonical_messages(second_database)[0]

        self.assertNotEqual(
            slack_ingest.message_key(first_message, self.raw_dir),
            slack_ingest.message_key(second_message, self.raw_dir),
        )
        self.assertEqual(
            slack_ingest.message_key(first_message, self.raw_dir)[1:],
            ("C1", "100.001"),
        )

    def test_archive_identity_uses_path_relative_to_raw_directory(self) -> None:
        database_path = self.create_database()

        identity = slack_ingest.archive_identity(database_path, self.raw_dir)

        self.assertEqual(
            identity,
            "Slack/project-alpha/slackdump_20260912_110311/slackdump.sqlite",
        )

    def test_archive_identity_falls_back_for_database_outside_raw_directory(
        self,
    ) -> None:
        database_path = Path(self.temporary_directory.name) / "external.sqlite"
        database_path.touch()

        identity = slack_ingest.archive_identity(database_path, self.raw_dir)

        self.assertEqual(identity, str(database_path.resolve()))

    def test_message_payload_hash_is_stable_for_json_key_order(self) -> None:
        database_path = self.create_database()
        message = slack_ingest.fetch_canonical_messages(database_path)[0]
        reordered = slack_ingest.SlackMessage(
            archive_path=message.archive_path,
            chunk_id=message.chunk_id,
            session_id=message.session_id,
            chunk_type_id=message.chunk_type_id,
            channel_id=message.channel_id,
            message_ts=message.message_ts,
            thread_ts=message.thread_ts,
            parent_id=message.parent_id,
            is_parent=message.is_parent,
            text=message.text,
            data={"user": "U1"},
        )

        self.assertEqual(
            slack_ingest.message_payload_hash(message),
            slack_ingest.message_payload_hash(reordered),
        )

    def test_serialize_message_for_ingestion_matches_manifest_contract(self) -> None:
        database_path = self.create_database()
        message = slack_ingest.fetch_canonical_messages(database_path)[0]
        channel = slack_ingest.SlackChannel("C1", "alpha")
        ingested_at = datetime(2026, 9, 16, 19, 45, 0, 123456, timezone.utc)
        source_path = Path("wiki/sources/slack-C1-100.001.md")

        record = slack_ingest.serialize_message_for_ingestion(
            message,
            channel,
            source_path,
            ingested_at,
            self.raw_dir,
        )

        self.assertEqual(
            record,
            {
                "archive_path": (
                    "Slack/project-alpha/slackdump_20260912_110311/slackdump.sqlite"
                ),
                "channel_id": "C1",
                "message_ts": "100.001",
                "payload_sha256": slack_ingest.message_payload_hash(message),
                "source_path": "wiki/sources/slack-C1-100.001.md",
                "ingested_at": "2026-09-16T19:45:00.123456Z",
            },
        )

    def test_load_ingested_message_keys_reads_simulated_manifest(self) -> None:
        database_path = self.create_database()
        message = slack_ingest.fetch_canonical_messages(database_path)[0]
        archive_path, channel_id, message_ts = slack_ingest.message_key(
            message, self.raw_dir
        )
        manifest_path = self.write_manifest(
            [
                {
                    "archive_path": archive_path,
                    "channel_id": channel_id,
                    "message_ts": message_ts,
                    "source_path": "wiki/sources/slack-C1-100.001.md",
                }
            ]
        )

        keys = slack_ingest.load_ingested_message_keys(manifest_path)

        self.assertEqual(
            keys,
            {(archive_path, channel_id, message_ts)},
        )

    def test_manifest_filters_processed_messages_after_archive_update(self) -> None:
        database_path = self.create_database()
        initial_messages = slack_ingest.fetch_canonical_messages(database_path)
        processed_message = initial_messages[0]
        processed_key = slack_ingest.message_key(
            processed_message,
            self.raw_dir,
        )
        manifest_path = self.write_manifest(
            [
                {
                    "archive_path": processed_key[0],
                    "channel_id": processed_key[1],
                    "message_ts": processed_key[2],
                }
            ]
        )

        self.add_message(
            database_path,
            message_id=9,
            chunk_id=1,
            channel_id="C1",
            message_ts="100.003",
            text="new message after resume",
        )
        updated_messages = slack_ingest.fetch_canonical_messages(database_path)
        ingested_keys = slack_ingest.load_ingested_message_keys(manifest_path)
        new_messages = [
            message
            for message in updated_messages
            if slack_ingest.message_key(message, self.raw_dir) not in ingested_keys
        ]

        self.assertEqual(len(new_messages), len(updated_messages) - 1)
        self.assertIn(
            "new message after resume",
            {message.text for message in new_messages},
        )

    def test_load_ingested_message_keys_accepts_legacy_archive_directory(self) -> None:
        database_path = self.create_database()
        message = slack_ingest.fetch_canonical_messages(database_path)[0]
        archive_path, channel_id, message_ts = slack_ingest.message_key(
            message, self.raw_dir
        )
        manifest_path = self.write_manifest(
            [
                {
                    "archive": str(database_path.parent),
                    "channel_id": channel_id,
                    "message_ts": message_ts,
                }
            ]
        )

        keys = slack_ingest.load_ingested_message_keys(manifest_path, self.raw_dir)

        self.assertEqual(keys, {(archive_path, channel_id, message_ts)})

    def test_load_ingested_message_keys_names_line_for_incomplete_record(self) -> None:
        manifest_path = self.write_manifest(
            [{"archive_path": "a", "channel_id": "C1", "message_ts": "1.1"}, {"channel_id": "C1"}]
        )

        with self.assertRaisesRegex(RuntimeError, "line 2"):
            slack_ingest.load_ingested_message_keys(manifest_path)

    def test_load_ingested_message_keys_returns_empty_for_missing_manifest(
        self,
    ) -> None:
        manifest_path = Path(self.temporary_directory.name) / "missing.jsonl"

        self.assertEqual(
            slack_ingest.load_ingested_message_keys(manifest_path),
            set(),
        )

    def test_record_command_writes_repository_slack_manifest(self) -> None:
        database_path = self.create_database()
        source_path = (
            Path(self.temporary_directory.name)
            / "wiki"
            / "sources"
            / "slack-C1-100.001.md"
        )
        source_path.parent.mkdir(parents=True)
        source_path.write_text("# Slack message\n", encoding="utf-8")

        original_directory = Path.cwd()
        os.chdir(self.temporary_directory.name)
        self.addCleanup(lambda: os.chdir(original_directory))

        result = slack_ingest.record_command(
            self.record_args(database_path, Path("wiki/sources/slack-C1-100.001.md"))
        )

        manifest_path = (
            Path(".llm-wiki") / "slack" / database_path.parent.name
            / "slack-ingest-manifest.jsonl"
        )
        self.assertEqual(result, 0)
        self.assertTrue(manifest_path.is_file())
        record = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(record["archive_path"], slack_ingest.archive_identity(database_path, Path("raw")))
        self.assertEqual(record["channel_id"], "C1")
        self.assertEqual(record["message_ts"], "100.001")
        self.assertEqual(record["source_path"], "wiki/sources/slack-C1-100.001.md")
        self.assertEqual(record["payload_sha256"], slack_ingest.message_payload_hash(
            slack_ingest.fetch_canonical_messages(database_path, "C1")[0]
        ))
        self.assertTrue(record["ingested_at"].endswith("Z"))

    def run_skip(self, database_path: Path, *extra: str) -> tuple[int, list[dict]]:
        original_directory = Path.cwd()
        os.chdir(self.temporary_directory.name)
        self.addCleanup(lambda: os.chdir(original_directory))
        args = slack_ingest.build_parser().parse_args(
            ["skip", "--database", str(database_path), "--channel-id", "C1",
             "--reason", "bot chatter", "--permanent", *extra]
        )
        with redirect_stdout(io.StringIO()):
            result = slack_ingest.skip_command(args)
        path = (
            Path(".llm-wiki") / "slack" / database_path.parent.name
            / "decisions.jsonl"
        )
        records = [json.loads(line) for line in path.read_text().splitlines()]
        return result, records

    def test_skip_command_records_message_decision(self) -> None:
        database_path = self.create_database()
        result, records = self.run_skip(database_path, "--message-ts", "100.002")
        self.assertEqual(result, 0)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["decision"], "skip")
        self.assertEqual(records[0]["scope"], "message")
        self.assertEqual(records[0]["message_ts"], "100.002")
        self.assertEqual(records[0]["reason"], "bot chatter")
        self.assertIn("decided_at", records[0])
        self.assertEqual(
            slack_ingest.load_skipped_message_keys(database_path, Path("raw")),
            {(slack_ingest.archive_identity(database_path, Path("raw")), "C1", "100.002")},
        )

    def test_skip_command_expands_thread_and_is_idempotent(self) -> None:
        database_path = self.create_database()
        _, records = self.run_skip(database_path, "--thread-ts", "100.001")
        self.assertEqual({r["message_ts"] for r in records}, {"100.001", "100.002"})
        _, records = self.run_skip(database_path, "--thread-ts", "100.001")
        self.assertEqual(len(records), 2)

    def test_skip_command_rejects_unknown_message(self) -> None:
        database_path = self.create_database()
        with self.assertRaises(ValueError):
            self.run_skip(database_path, "--message-ts", "999.999")

    def test_skip_requires_permanent_flag(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            slack_ingest.build_parser().parse_args(
                ["skip", "--database", "x", "--channel-id", "C1",
                 "--message-ts", "1.1", "--reason", "r"]
            )

    def test_record_command_is_idempotent_for_same_message(self) -> None:
        database_path = self.create_database()
        source_path = (
            Path(self.temporary_directory.name)
            / "wiki"
            / "sources"
            / "slack-C1-100.001.md"
        )
        source_path.parent.mkdir(parents=True)
        source_path.write_text("# Slack message\n", encoding="utf-8")

        original_directory = Path.cwd()
        os.chdir(self.temporary_directory.name)
        self.addCleanup(lambda: os.chdir(original_directory))
        args = self.record_args(database_path, Path("wiki/sources/slack-C1-100.001.md"))

        slack_ingest.record_command(args)
        slack_ingest.record_command(args)

        manifest_path = (
            Path(".llm-wiki") / "slack" / database_path.parent.name
            / "slack-ingest-manifest.jsonl"
        )
        records = [
            line
            for line in manifest_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(records), 1)

    def test_record_command_rejects_missing_message(self) -> None:
        database_path = self.create_database()
        source_path = (
            Path(self.temporary_directory.name)
            / "wiki"
            / "sources"
            / "missing.md"
        )
        source_path.parent.mkdir(parents=True)
        source_path.write_text("# Missing\n", encoding="utf-8")

        original_directory = Path.cwd()
        os.chdir(self.temporary_directory.name)
        self.addCleanup(lambda: os.chdir(original_directory))

        with self.assertRaisesRegex(ValueError, "Message not found"):
            slack_ingest.record_command(
                self.record_args(
                    database_path,
                    Path("wiki/sources/missing.md"),
                    message_ts="999.999",
                )
            )

    def test_record_command_rejects_source_outside_wiki_sources(self) -> None:
        database_path = self.create_database()
        source_path = Path(self.temporary_directory.name) / "outside.md"
        source_path.write_text("# Outside\n", encoding="utf-8")

        original_directory = Path.cwd()
        os.chdir(self.temporary_directory.name)
        self.addCleanup(lambda: os.chdir(original_directory))

        with self.assertRaisesRegex(ValueError, "under wiki/sources"):
            slack_ingest.record_command(
                self.record_args(database_path, Path("outside.md"))
            )

    def test_find_uningested_messages_returns_all_with_missing_manifest(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)

        found = slack_ingest.find_uningested_messages(
            messages,
            set(),
            self.raw_dir,
        )

        self.assertEqual(found, messages)

    def test_find_uningested_messages_excludes_recorded_parent(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)
        parent = next(message for message in messages if message.is_parent)
        ingested_keys = {slack_ingest.message_key(parent, self.raw_dir)}

        found = slack_ingest.find_uningested_messages(
            messages,
            ingested_keys,
            self.raw_dir,
        )

        self.assertNotIn(parent, found)
        self.assertEqual(len(found), len(messages) - 1)

    def test_find_uningested_messages_does_not_cross_archive_boundaries(self) -> None:
        first_database = self.create_database(name="slackdump_20260912_110311")
        second_database = self.create_database(name="slackdump_20260913_110311")
        first_messages = slack_ingest.fetch_canonical_messages(first_database)
        second_messages = slack_ingest.fetch_canonical_messages(second_database)
        ingested_keys = {slack_ingest.message_key(second_messages[0], self.raw_dir)}

        found = slack_ingest.find_uningested_messages(
            first_messages,
            ingested_keys,
            self.raw_dir,
        )

        self.assertEqual(found, first_messages)

    def test_find_uningested_messages_returns_empty_when_all_recorded(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)
        ingested_keys = {
            slack_ingest.message_key(message, self.raw_dir) for message in messages
        }

        found = slack_ingest.find_uningested_messages(
            messages,
            ingested_keys,
            self.raw_dir,
        )

        self.assertEqual(found, [])

    def test_fetch_canonical_messages_keeps_latest_duplicate(self) -> None:
        database_path = self.create_database(include_duplicate=True)

        messages = slack_ingest.fetch_canonical_messages(database_path)

        matching = [message for message in messages if message.message_ts == "100.001"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0].chunk_id, 2)
        self.assertEqual(matching[0].session_id, 2)

    def test_fetch_canonical_messages_groups_thread_broadcast_duplicates(self) -> None:
        database_path = self.create_database()
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO CHUNK (ID, SESSION_ID, TYPE_ID) VALUES (?, ?, ?)",
                (4, 2, 1),
            )
            connection.execute(
                """
                INSERT INTO MESSAGE
                    (ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, THREAD_TS,
                     IS_PARENT, TXT, DATA)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    7,
                    4,
                    "C1",
                    "100.002",
                    1,
                    "100.001",
                    False,
                    "reply",
                    '{"user":"U2","subtype":"thread_broadcast"}',
                ),
            )

        messages = slack_ingest.fetch_canonical_messages(database_path)

        matching = [message for message in messages if message.message_ts == "100.002"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0].data["subtype"], "thread_broadcast")

    def test_fetch_canonical_messages_filters_by_channel(self) -> None:
        database_path = self.create_database()

        messages = slack_ingest.fetch_canonical_messages(
            database_path,
            channel_id="C2",
        )

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].channel_id, "C2")

    def test_fetch_canonical_messages_preserves_provenance(self) -> None:
        database_path = self.create_database()

        messages = slack_ingest.fetch_canonical_messages(database_path)

        parent = next(
            message for message in messages if message.message_ts == "100.001"
        )
        self.assertEqual(parent.chunk_id, 1)
        self.assertEqual(parent.session_id, 1)
        self.assertEqual(parent.chunk_type_id, 0)

    def test_resolve_author_prefers_profile_display_name(self) -> None:
        database_path = self.create_database()

        with slack_ingest.open_database(database_path) as connection:
            name = slack_ingest.resolve_author_name(connection, "U2")

        self.assertEqual(name, "Example Reviewer")

    def test_resolve_author_falls_back_to_real_name(self) -> None:
        database_path = self.create_database()

        with slack_ingest.open_database(database_path) as connection:
            name = slack_ingest.resolve_author_name(connection, "U1")

        self.assertEqual(name, "Example Member")

    def test_resolve_author_falls_back_to_username(self) -> None:
        database_path = self.create_database()

        with slack_ingest.open_database(database_path) as connection:
            name = slack_ingest.resolve_author_name(connection, "U3")

        self.assertEqual(name, "username-only")

    def test_resolve_author_falls_back_to_id_for_unknown_or_malformed_users(
        self,
    ) -> None:
        database_path = self.create_database()

        with slack_ingest.open_database(database_path) as connection:
            self.assertEqual(
                slack_ingest.resolve_author_name(connection, "UNKNOWN"),
                "UNKNOWN",
            )
            self.assertEqual(
                slack_ingest.resolve_author_name(connection, "U4"),
                "malformed",
            )
            self.assertEqual(
                slack_ingest.resolve_author_name(connection, None),
                "<unknown>",
            )

    def test_format_message_preview_includes_resolved_author_and_thread_status(
        self,
    ) -> None:
        database_path = self.create_database()
        message = slack_ingest.fetch_messages(database_path)[1]

        formatted = slack_ingest.format_message_preview(message, "Example Reviewer")

        self.assertEqual(
            formatted,
            "[1970-01-01T00:01:40.002000Z] reply to "
            "1970-01-01T00:01:40.001000Z | Example Reviewer\n  reply",
        )

    def test_group_messages_combines_thread_parent_and_replies(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)

        groups = slack_ingest.group_messages(messages)

        threaded_group = next(group for group in groups if group.thread_ts == "100.001")
        self.assertEqual(
            [message.message_ts for message in threaded_group.messages],
            ["100.001", "100.002"],
        )

    def test_group_messages_keeps_standalone_message_as_its_own_group(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)

        groups = slack_ingest.group_messages(messages)

        standalone_group = next(group for group in groups if group.thread_ts is None)
        self.assertEqual(len(standalone_group.messages), 1)
        self.assertEqual(standalone_group.messages[0].message_ts, "101.001")

    def test_group_messages_orders_groups_and_messages_by_timestamp(self) -> None:
        database_path = self.create_database()
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                """
                INSERT INTO MESSAGE
                    (ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, THREAD_TS,
                     IS_PARENT, TXT, DATA)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    8,
                    1,
                    "C2",
                    "101.000",
                    None,
                    None,
                    False,
                    "earlier standalone",
                    '{"user":"U1"}',
                ),
            )

        messages = slack_ingest.fetch_canonical_messages(database_path)
        groups = slack_ingest.group_messages(messages)

        self.assertEqual(
            [group.messages[0].message_ts for group in groups],
            ["100.001", "101.000", "101.001"],
        )

    def test_parser_requires_inspect_command(self) -> None:
        parser = slack_ingest.build_parser()

        args = parser.parse_args(["inspect", "--raw-dir", "custom-raw"])

        self.assertEqual(args.command, "inspect")
        self.assertEqual(args.raw_dir, Path("custom-raw"))
        self.assertIsNone(args.database)

    def test_threads_command_prints_numbered_thread_groups(self) -> None:
        database_path = self.create_database()
        parser = slack_ingest.build_parser()
        args = parser.parse_args(["threads", "--database", str(database_path)])
        output = io.StringIO()

        with redirect_stdout(output):
            result = slack_ingest.threads_command(args)

        self.assertEqual(result, 0)
        rendered = output.getvalue()
        self.assertIn("Database: slackdump.sqlite", rendered)
        self.assertIn("Thread groups: 2", rendered)
        self.assertRegex(
            rendered,
            r"1\. .*C1.*1970-01-01T00:01:40\.001000Z.*2 messages.*Example Member",
        )
        self.assertIn("parent | Example Member", rendered)
        self.assertRegex(
            rendered,
            r"2\. .*C2.*1970-01-01T00:01:41\.001000Z.*1 message.*Example Member.*",
        )
        self.assertIn("standalone | Example Member", rendered)

    def test_threads_command_does_not_prompt_with_no_prompt(self) -> None:
        database_path = self.create_database()
        args = slack_ingest.build_parser().parse_args(
            ["threads", "--no-prompt", "--database", str(database_path)]
        )
        with patch("builtins.input", side_effect=AssertionError("prompted")):
            with patch.object(sys.stdin, "isatty", return_value=True):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(slack_ingest.threads_command(args), 0)

    def test_threads_command_does_not_prompt_without_tty(self) -> None:
        database_path = self.create_database()
        args = slack_ingest.build_parser().parse_args(
            ["threads", "--database", str(database_path)]
        )
        with patch("builtins.input", side_effect=AssertionError("prompted")):
            with patch.object(sys.stdin, "isatty", return_value=False):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(slack_ingest.threads_command(args), 0)

    def test_messages_json_includes_resolved_metadata(self) -> None:
        database_path = self.create_database()
        args = slack_ingest.build_parser().parse_args(
            ["messages", "--format", "json", "--database", str(database_path)]
        )
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(slack_ingest.messages_command(args), 0)
        payload = json.loads(output.getvalue())
        messages = payload["archives"][0]["messages"]
        first = next(m for m in messages if m["message_ts"] == "100.001")
        for key in ("author", "user_id", "thread_ts", "text", "text_resolved",
                    "mentions", "files", "attachments", "payload_sha256"):
            self.assertIn(key, first)
        self.assertEqual(first["user_id"], "U1")
        self.assertEqual(first["text"], "parent")

    def test_json_reports_local_upload_and_unescapes_title(self) -> None:
        database_path = self.create_database()
        upload = database_path.parent / "__uploads" / "F1"
        upload.mkdir(parents=True)
        (upload / "a.md").write_text("x")
        message = slack_ingest.SlackMessage(
            archive_path=database_path, chunk_id=1, session_id=1,
            chunk_type_id=1, channel_id="C1", message_ts="100.001",
            thread_ts=None, parent_id=None, is_parent=False, text="hi",
            data={"user": "U9", "files": [
                {"id": "F1", "name": "a.md", "title": "Ian &amp; George.md"},
                {"id": "F2", "name": "b.md"},
            ]},
        )
        result = slack_ingest.message_to_json(message, {"U1": "Ann"}, self.raw_dir)
        self.assertFalse(result["author_resolved"])
        self.assertEqual(result["files"][0]["title"], "Ian & George.md")
        self.assertEqual(result["files"][0]["local_path"], "__uploads/F1/a.md")
        self.assertIsNone(result["files"][1]["local_path"])
        message = slack_ingest.SlackMessage(**{**message.__dict__, "data": {"user": "U1"}})
        self.assertTrue(
            slack_ingest.message_to_json(message, {"U1": "Ann"}, self.raw_dir)["author_resolved"]
        )

    def test_threads_json_is_machine_readable_and_never_prompts(self) -> None:
        database_path = self.create_database()
        args = slack_ingest.build_parser().parse_args(
            ["threads", "--format", "json", "--database", str(database_path)]
        )
        output = io.StringIO()
        with patch("builtins.input", side_effect=AssertionError("prompted")):
            with patch.object(sys.stdin, "isatty", return_value=True):
                with redirect_stdout(output):
                    self.assertEqual(slack_ingest.threads_command(args), 0)
        groups = json.loads(output.getvalue())["archives"][0]["thread_groups"]
        self.assertEqual(len(groups), 2)
        self.assertEqual([m["message_ts"] for m in groups[0]["messages"]],
                         ["100.001", "100.002"])

    def test_full_flag_does_not_truncate_long_messages(self) -> None:
        message = slack_ingest.SlackMessage(
            archive_path=Path("a.sqlite"), chunk_id=1, session_id=1,
            chunk_type_id=1, channel_id="C1", message_ts="100.001",
            thread_ts=None, parent_id=None, is_parent=False,
            text="word " * 100, data={},
        )
        short = slack_ingest.format_message_preview(message, "A")
        full = slack_ingest.format_message_preview(message, "A", None, None)
        self.assertTrue(short.endswith("..."))
        self.assertNotIn("...", full)
        self.assertGreater(len(full), len(short))

    def test_threads_command_filters_thread_groups_by_channel(self) -> None:
        database_path = self.create_database()
        parser = slack_ingest.build_parser()
        args = parser.parse_args(
            [
                "threads",
                "--database",
                str(database_path),
                "--channel-id",
                "C1",
            ]
        )
        output = io.StringIO()

        with redirect_stdout(output):
            result = slack_ingest.threads_command(args)

        self.assertEqual(result, 0)
        rendered = output.getvalue()
        self.assertIn("Thread groups: 1", rendered)
        self.assertIn("C1", rendered)
        self.assertNotIn("C2", rendered)

    def test_record_parser_requires_all_arguments(self) -> None:
        parser = slack_ingest.build_parser()

        with self.assertRaises(SystemExit):
            parser.parse_args(["record"])


    def test_record_parser_accepts_all_required_arguments(self) -> None:
        parser = slack_ingest.build_parser()

        args = parser.parse_args(
            [
                "record",
                "--database",
                "raw/Slack/archive/slackdump.sqlite",
                "--channel-id",
                "C123",
                "--message-ts",
                "1767225600.000100",
                "--source-path",
                "wiki/sources/slack-C123-1767225600.000100.md",
            ]
        )

        self.assertEqual(args.command, "record")
        self.assertEqual(args.channel_id, "C123")
        self.assertEqual(args.message_ts, "1767225600.000100")
        self.assertEqual(
            args.source_path,
            Path("wiki/sources/slack-C123-1767225600.000100.md"),
        )


class SlackDecisionTests(SlackIngestTests):
    def test_skipped_thread_with_new_reply_returns_full_reactivated_thread(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)
        threaded = [message for message in messages if message.thread_ts == "100.001"]
        skipped = {slack_ingest.message_key(threaded[0], self.raw_dir)}

        groups = slack_ingest.find_reactivated_thread_groups(
            messages, set(), skipped, self.raw_dir
        )

        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0].reactivated)
        self.assertEqual(groups[0].messages, threaded)

    def test_skipped_thread_without_new_reply_stays_hidden(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)
        threaded = [message for message in messages if message.thread_ts == "100.001"]
        skipped = {slack_ingest.message_key(message, self.raw_dir) for message in threaded}

        groups = slack_ingest.find_reactivated_thread_groups(
            messages, set(), skipped, self.raw_dir
        )

        self.assertEqual(groups, [])

    def test_ingested_thread_with_new_reply_returns_full_reactivated_thread(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)
        threaded = [message for message in messages if message.thread_ts == "100.001"]
        ingested = {slack_ingest.message_key(threaded[0], self.raw_dir)}

        groups = slack_ingest.find_reactivated_thread_groups(
            messages, ingested, set(), self.raw_dir
        )

        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0].reactivated)
        self.assertEqual(groups[0].messages, threaded)

    def test_message_decision_excludes_only_that_message(self) -> None:
        database_path = self.create_database()
        messages = slack_ingest.fetch_canonical_messages(database_path)
        skipped = {slack_ingest.message_key(messages[0], self.raw_dir)}
        remaining = slack_ingest.find_uningested_messages(
            messages, set(), self.raw_dir, skipped
        )
        self.assertNotIn(messages[0], remaining)
        self.assertEqual(len(remaining), len(messages) - 1)

    def test_subtype_rule_excludes_matching_messages(self) -> None:
        database_path = self.create_database(include_malformed_data=True)
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "UPDATE MESSAGE SET DATA = ? WHERE TS = ?",
                (json.dumps({"subtype": "channel_join", "user": "U1"}), "100.003"),
            )
            connection.commit()
        messages = slack_ingest.fetch_canonical_messages(database_path)
        remaining = slack_ingest.find_uningested_messages(
            messages, set(), self.raw_dir,
            rules=[{"scope": "subtype", "subtype": "channel_join", "decision": "skip"}],
        )
        self.assertNotIn("100.003", {m.message_ts for m in remaining})

    def test_subtype_rule_can_be_scoped_to_channel(self) -> None:
        message = slack_ingest.fetch_canonical_messages(self.create_database())[0]
        self.assertFalse(slack_ingest.message_matches_rules(message, [{
            "scope": "subtype", "subtype": "channel_join", "channel_id": "C2",
            "decision": "skip",
        }]))


class SlackBotReplyContextTests(SlackIngestTests):
    BOT_TS = "1700000000.000100"
    REPLY_TS = "1700000366.000200"  # 6 minutes after the bot post

    def insert(self, database_path: Path, message_id: int, ts: str, text: str,
               data: dict, thread_ts: str | None = None) -> None:
        connection = sqlite3.connect(database_path)
        try:
            with connection:
                connection.execute(
                    "INSERT INTO MESSAGE (ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, "
                    "THREAD_TS, IS_PARENT, TXT, DATA) VALUES (?, 1, 'C1', ?, NULL, ?, 0, ?, ?)",
                    (message_id, ts, thread_ts, text, json.dumps(data)),
                )
        finally:
            connection.close()

    def bot_post(self, database_path: Path, ts: str = BOT_TS, text: str = "") -> None:
        self.insert(
            database_path, 50, ts,
            text or "The weekly status page is missing two owners.",
            {"subtype": "bot_message", "bot_id": "B0BOT", "username": "wiki-bot"},
        )

    def write_bot_rule(self, database_path: Path) -> None:
        state_dir = Path(".llm-wiki") / "slack" / database_path.parent.name
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "rules.jsonl").write_text(
            json.dumps({"scope": "subtype", "subtype": "bot_message", "decision": "skip"})
            + "\n",
            encoding="utf-8",
        )

    def run_threads(self, database_path: Path, *extra: str) -> tuple[list[dict], str]:
        original_directory = Path.cwd()
        os.chdir(self.temporary_directory.name)
        self.addCleanup(lambda: os.chdir(original_directory))
        self.write_bot_rule(database_path)
        results = []
        for fmt in ("json", "text"):
            args = slack_ingest.build_parser().parse_args(
                ["threads", "--no-prompt", "--format", fmt, "--database",
                 str(database_path), "--channel-id", "C1",
                 "--raw-dir", str(self.raw_dir), *extra]
            )
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(slack_ingest.threads_command(args), 0)
            results.append(output.getvalue())
        return json.loads(results[0])["archives"][0]["thread_groups"], results[1]

    def group_for(self, groups: list[dict], ts: str) -> dict:
        return next(g for g in groups if g["messages"][0]["message_ts"] == ts)

    def test_skipped_bot_post_is_context_and_likely_reply_target(self) -> None:
        database_path = self.create_database()
        self.bot_post(database_path)
        self.insert(database_path, 51, self.REPLY_TS,
                    "my laptop was offline; catching up now", {"user": "U2"})

        groups, text = self.run_threads(database_path)

        candidate_ts = [m["message_ts"] for g in groups for m in g["messages"]]
        self.assertNotIn(self.BOT_TS, candidate_ts)
        reply = self.group_for(groups, self.REPLY_TS)
        self.assertEqual([c["message_ts"] for c in reply["context"]], [self.BOT_TS])
        self.assertEqual(reply["context"][0]["context_state"], "skipped")
        self.assertEqual(reply["context"][0]["skipped_reason"], "rule: subtype=bot_message")
        self.assertEqual(reply["context"][0]["bot_id"], "B0BOT")
        self.assertEqual(reply["likely_reply_to"]["message_ts"], self.BOT_TS)
        self.assertIn("posted 6 min after the bot post", reply["likely_reply_to"]["reasons"])
        self.assertIn(f"LIKELY REPLY TO: ts={self.BOT_TS}", text)
        self.assertIn("bot post, skipped (rule: subtype=bot_message)", text)

    def test_context_respects_window_and_limit_flag(self) -> None:
        database_path = self.create_database()
        self.bot_post(database_path, ts="1699992800.000001")  # >2 h earlier
        self.insert(database_path, 51, self.REPLY_TS, "unrelated", {"user": "U2"})

        groups, _ = self.run_threads(database_path)
        reply = self.group_for(groups, self.REPLY_TS)
        self.assertEqual(reply["context"], [])
        self.assertIsNone(reply["likely_reply_to"])

    def test_mention_links_reply_outside_time_window(self) -> None:
        database_path = self.create_database()
        self.bot_post(database_path, ts="1699992800.000001",
                      text="<@U2> has the reviewer seen the draft?")
        self.insert(database_path, 51, self.REPLY_TS,
                    "I will ask them this afternoon", {"user": "U2"})

        groups, _ = self.run_threads(database_path, "--context-messages", "0")
        reply = self.group_for(groups, self.REPLY_TS)
        self.assertEqual(reply["context"], [])
        self.assertEqual(reply["likely_reply_to"]["message_ts"], "1699992800.000001")
        self.assertEqual(reply["likely_reply_to"]["reasons"],
                         ["author was @-mentioned in the bot post"])

    def test_thread_reply_groups_get_no_channel_context(self) -> None:
        database_path = self.create_database()
        self.bot_post(database_path)
        self.insert(database_path, 51, self.REPLY_TS, "in-thread answer",
                    {"user": "U2"}, thread_ts=self.BOT_TS)

        groups, _ = self.run_threads(database_path)
        reply = self.group_for(groups, self.REPLY_TS)
        self.assertEqual(reply["context"], [])
        self.assertIsNone(reply["likely_reply_to"])

    def test_bot_candidate_is_not_flagged_as_reply_to_another_bot(self) -> None:
        database_path = self.create_database()
        self.bot_post(database_path)
        messages = slack_ingest.fetch_canonical_messages(database_path, "C1")
        bot = next(m for m in messages if m.message_ts == self.BOT_TS)
        later_bot = slack_ingest.SlackMessage(**{**bot.__dict__, "message_ts": self.REPLY_TS})
        self.assertIsNone(slack_ingest.find_likely_reply(later_bot, [bot]))


class SlackArchiveTestCase(unittest.TestCase):
    """Temporary archive helpers without re-running SlackIngestTests' tests."""

    setUp = SlackIngestTests.setUp
    create_database = SlackIngestTests.create_database

    def enter_temporary_directory(self) -> None:
        original_directory = Path.cwd()
        os.chdir(self.temporary_directory.name)
        self.addCleanup(lambda: os.chdir(original_directory))


class SlackRepointTests(SlackArchiveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enter_temporary_directory()
        self.database_path = self.create_database()
        sources = Path("wiki") / "sources"
        sources.mkdir(parents=True)
        for name in ("first.md", "second.md", "combined.md"):
            (sources / name).write_text("# Page\n", encoding="utf-8")
        self.manifest_path = (
            Path(".llm-wiki") / "slack" / self.database_path.parent.name
            / "slack-ingest-manifest.jsonl"
        )

    def run_cli(self, *argv: str) -> int:
        args = slack_ingest.build_parser().parse_args(list(argv))
        command = {"record": slack_ingest.record_command,
                   "repoint": slack_ingest.repoint_command}[args.command]
        with redirect_stdout(io.StringIO()):
            return command(args)

    def record(self, ts: str, source: str) -> int:
        return self.run_cli(
            "record", "--database", str(self.database_path), "--channel-id", "C1",
            "--message-ts", ts, "--source-path", f"wiki/sources/{source}",
        )

    def repoint(self, ts: str, source: str, *extra: str) -> int:
        return self.run_cli(
            "repoint", "--database", str(self.database_path),
            "--message-ts", ts, "--source-path", f"wiki/sources/{source}", *extra,
        )

    def manifest(self) -> list[dict]:
        return [json.loads(line) for line in self.manifest_path.read_text().splitlines()]

    def test_repoint_appends_superseding_record(self) -> None:
        self.record("100.001", "first.md")
        self.record("100.002", "second.md")

        self.assertEqual(self.repoint("100.002", "combined.md"), 0)

        records = self.manifest()
        self.assertEqual(len(records), 3)  # append-only: earlier lines kept
        self.assertEqual(records[1]["source_path"], "wiki/sources/second.md")
        latest = records[2]
        self.assertEqual(latest["message_ts"], "100.002")
        self.assertEqual(latest["channel_id"], "C1")
        self.assertEqual(latest["source_path"], "wiki/sources/combined.md")
        self.assertEqual(latest["supersedes_source_path"], "wiki/sources/second.md")
        self.assertEqual(latest["payload_sha256"], records[1]["payload_sha256"])
        self.assertEqual(latest["ingested_at"], records[1]["ingested_at"])
        self.assertTrue(latest["repointed_at"].endswith("Z"))

    def test_record_honours_latest_record_after_repoint(self) -> None:
        self.record("100.002", "second.md")
        self.repoint("100.002", "combined.md")

        self.assertEqual(self.record("100.002", "combined.md"), 0)
        self.assertEqual(len(self.manifest()), 2)
        with self.assertRaisesRegex(ValueError, "different source page"):
            self.record("100.002", "second.md")

    def test_record_conflict_suggests_repoint(self) -> None:
        self.record("100.002", "second.md")
        with self.assertRaisesRegex(ValueError, "repoint --message-ts 100.002"):
            self.record("100.002", "combined.md")

    def test_repoint_is_idempotent(self) -> None:
        self.record("100.002", "second.md")
        self.repoint("100.002", "combined.md")
        self.assertEqual(self.repoint("100.002", "combined.md"), 0)
        self.assertEqual(len(self.manifest()), 2)

    def test_repointed_message_stays_ingested(self) -> None:
        self.record("100.001", "first.md")
        self.record("100.002", "second.md")
        self.repoint("100.002", "combined.md")
        keys = slack_ingest.load_ingested_message_keys(self.manifest_path, Path("raw"))
        archive = slack_ingest.archive_identity(self.database_path, Path("raw"))
        self.assertEqual(
            keys, {(archive, "C1", "100.001"), (archive, "C1", "100.002")}
        )

    def test_repoint_rejects_unrecorded_message(self) -> None:
        self.record("100.001", "first.md")
        with self.assertRaisesRegex(ValueError, "not recorded"):
            self.repoint("100.002", "combined.md")
        with self.assertRaisesRegex(ValueError, "not recorded"):
            self.repoint("100.002", "combined.md", "--channel-id", "C1")

    def test_repoint_rejects_page_outside_wiki_sources(self) -> None:
        self.record("100.002", "second.md")
        Path("outside.md").write_text("# Outside\n", encoding="utf-8")
        args = slack_ingest.build_parser().parse_args(
            ["repoint", "--database", str(self.database_path),
             "--message-ts", "100.002", "--source-path", "outside.md"]
        )
        with self.assertRaisesRegex(ValueError, "under wiki/sources"):
            slack_ingest.repoint_command(args)


class SlackSharedMessageTests(SlackArchiveTestCase):
    SHARE_TS = "1765500000.000100"
    ORIGINAL_TS = "1765395540.123400"

    def add_share(self, database_path: Path, attachment: dict, text: str = "") -> None:
        connection = sqlite3.connect(database_path)
        try:
            with connection:
                connection.execute(
                    "INSERT INTO MESSAGE (ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, "
                    "THREAD_TS, IS_PARENT, TXT, DATA) VALUES (60, 1, 'C1', ?, NULL, "
                    "NULL, 0, ?, ?)",
                    (self.SHARE_TS, text,
                     json.dumps({"user": "U1", "text": text, "attachments": [attachment]})),
                )
        finally:
            connection.close()

    def threads_json(self, database_path: Path) -> list[dict]:
        args = slack_ingest.build_parser().parse_args(
            ["threads", "--no-prompt", "--format", "json", "--database",
             str(database_path), "--channel-id", "C1", "--raw-dir", str(self.raw_dir)]
        )
        output = io.StringIO()
        self.enter_temporary_directory()
        with redirect_stdout(output):
            slack_ingest.threads_command(args)
        groups = json.loads(output.getvalue())["archives"][0]["thread_groups"]
        return [m for g in groups for m in g["messages"]]

    def test_shared_message_content_is_exposed(self) -> None:
        database_path = self.create_database()
        self.add_share(database_path, {
            "is_share": True,
            "is_msg_unfurl": True,
            "author_id": "U2",
            "author_name": "reviewer",
            "ts": self.ORIGINAL_TS,
            "channel_id": "C9",
            "channel_name": "planning",
            "text": "Draft is ready for <@U1> to review",
            "fallback": "[December 10th, 2026 7:39 PM] reviewer: Draft is ready",
            "from_url": "https://example.slack.com/archives/C9/p1765395540123400",
        })

        share = next(m for m in self.threads_json(database_path)
                     if m["message_ts"] == self.SHARE_TS)

        self.assertEqual(share["text"], "")
        self.assertEqual(share["author"], "Example Member")  # the sharer
        self.assertEqual(len(share["shared"]), 1)
        shared = share["shared"][0]
        self.assertEqual(shared["author"], "Example Reviewer")  # original poster
        self.assertEqual(shared["author_id"], "U2")
        self.assertEqual(shared["time"], slack_ingest.format_slack_timestamp(self.ORIGINAL_TS))
        self.assertEqual(shared["channel_name"], "planning")
        self.assertEqual(
            shared["source_url"],
            "https://example.slack.com/archives/C9/p1765395540123400",
        )
        self.assertEqual(shared["text_resolved"], "Draft is ready for @Example Member to review")
        self.assertTrue(share["text_resolved"].startswith("[shared from Example Reviewer, "))
        self.assertIn("Draft is ready for @Example Member to review", share["text_resolved"])

    def test_fallback_only_share_is_parsed(self) -> None:
        database_path = self.create_database()
        self.add_share(database_path, {
            "fallback": "[December 10th, 2026 7:39 PM] someuser: Ship notes are posted",
            "from_url": "https://example.slack.com/archives/C9/p1765395540123400",
        })

        share = next(m for m in self.threads_json(database_path)
                     if m["message_ts"] == self.SHARE_TS)

        shared = share["shared"][0]
        self.assertEqual(shared["author"], "someuser")
        self.assertEqual(shared["time"], "December 10th, 2026 7:39 PM")
        self.assertEqual(shared["text"], "Ship notes are posted")
        self.assertEqual(
            share["text_resolved"],
            "[shared from someuser, December 10th, 2026 7:39 PM, "
            "https://example.slack.com/archives/C9/p1765395540123400]\n"
            "Ship notes are posted",
        )

    def test_comment_and_share_are_both_kept(self) -> None:
        database_path = self.create_database()
        self.add_share(database_path, {
            "is_share": True, "author_name": "someuser", "text": "original words",
        }, text="worth reading")

        share = next(m for m in self.threads_json(database_path)
                     if m["message_ts"] == self.SHARE_TS)
        self.assertEqual(
            share["text_resolved"], "worth reading\n\n[shared from someuser]\noriginal words"
        )

    def test_link_unfurl_is_not_a_share(self) -> None:
        database_path = self.create_database()
        self.add_share(database_path, {
            "title": "Example page", "fallback": "Example page",
            "from_url": "https://example.com/page", "service_name": "Example",
        }, text="https://example.com/page")

        share = next(m for m in self.threads_json(database_path)
                     if m["message_ts"] == self.SHARE_TS)
        self.assertEqual(share["shared"], [])
        self.assertEqual(share["text_resolved"], "https://example.com/page")

    def test_text_preview_shows_shared_content(self) -> None:
        database_path = self.create_database()
        self.add_share(database_path, {"is_share": True, "author_name": "someuser",
                                       "text": "original words"})
        message = next(m for m in slack_ingest.fetch_canonical_messages(database_path, "C1")
                       if m.message_ts == self.SHARE_TS)
        preview = slack_ingest.format_message_preview(message, "Example Member", {})
        self.assertIn("[shared from someuser] original words", preview)
        self.assertNotIn("<no text>", preview)


class SlackBotRuleTests(SlackArchiveTestCase):
    BOT_ID = "B0WEBHOOK"
    PARENT_TS = "1765400000.000100"

    def setUp(self) -> None:
        super().setUp()
        self.enter_temporary_directory()
        self.database_path = self.create_database()
        self.state_dir = Path(".llm-wiki") / "slack" / self.database_path.parent.name
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "rules.jsonl").write_text(json.dumps({
            "scope": "bot", "bot_id": self.BOT_ID, "channel_id": "C1",
            "decision": "skip", "reason": "webhook posts",
        }) + "\n", encoding="utf-8")

    def insert(self, message_id: int, ts: str, text: str, data: dict,
               thread_ts: str | None = None, is_parent: bool = False) -> None:
        connection = sqlite3.connect(self.database_path)
        try:
            with connection:
                connection.execute(
                    "INSERT INTO MESSAGE (ID, CHUNK_ID, CHANNEL_ID, TS, PARENT_ID, "
                    "THREAD_TS, IS_PARENT, TXT, DATA) VALUES (?, 1, 'C1', ?, NULL, ?, ?, ?, ?)",
                    (message_id, ts, thread_ts, is_parent, text, json.dumps(data)),
                )
        finally:
            connection.close()

    def webhook_data(self, **extra) -> dict:
        # Webhook posts have no user, subtype bot_message, and a bot_id.
        return {"subtype": "bot_message", "bot_id": self.BOT_ID,
                "username": "wiki-bot", "user": None, **extra}

    def record_ingested(self, ts: str) -> None:
        archive = slack_ingest.archive_identity(self.database_path, Path("raw"))
        with (self.state_dir / "slack-ingest-manifest.jsonl").open("a") as handle:
            handle.write(json.dumps({
                "archive_path": archive, "channel_id": "C1", "message_ts": ts,
                "payload_sha256": "x", "source_path": "wiki/sources/x.md",
                "ingested_at": "2026-12-10T00:00:00Z",
            }) + "\n")

    def threads(self) -> tuple[list[dict], str]:
        args = slack_ingest.build_parser().parse_args(
            ["threads", "--no-prompt", "--format", "json", "--database",
             str(self.database_path), "--channel-id", "C1"]
        )
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            slack_ingest.threads_command(args)
        return json.loads(output.getvalue())["archives"][0]["thread_groups"], errors.getvalue()

    def candidate_ts(self, groups: list[dict]) -> set[str]:
        return {m["message_ts"] for g in groups for m in g["messages"]}

    def test_bot_rule_skips_top_level_webhook_post_without_user(self) -> None:
        self.insert(70, "1765400100.000100", "ingest update", self.webhook_data())
        groups, _ = self.threads()
        self.assertNotIn("1765400100.000100", self.candidate_ts(groups))

    def test_bot_rule_matches_bot_profile_id(self) -> None:
        self.insert(70, "1765400100.000100", "repost",
                    {"subtype": "bot_message", "bot_profile": {"id": self.BOT_ID}})
        groups, _ = self.threads()
        self.assertNotIn("1765400100.000100", self.candidate_ts(groups))

    def test_bot_reply_does_not_reopen_ingested_thread(self) -> None:
        self.insert(70, self.PARENT_TS, "question", {"user": "U1"},
                    thread_ts=self.PARENT_TS, is_parent=True)
        self.record_ingested(self.PARENT_TS)
        self.insert(71, "1765400200.000100", "bot answer",
                    self.webhook_data(thread_ts=self.PARENT_TS),
                    thread_ts=self.PARENT_TS)

        groups, _ = self.threads()

        self.assertFalse(any(g["reactivated"] for g in groups))
        self.assertNotIn("1765400200.000100", self.candidate_ts(groups))
        self.assertNotIn(self.PARENT_TS, self.candidate_ts(groups))

    def test_human_reply_reopens_thread_and_bot_reply_is_marked_skipped(self) -> None:
        self.insert(70, self.PARENT_TS, "question", {"user": "U1"},
                    thread_ts=self.PARENT_TS, is_parent=True)
        self.record_ingested(self.PARENT_TS)
        self.insert(71, "1765400200.000100", "bot answer",
                    self.webhook_data(thread_ts=self.PARENT_TS),
                    thread_ts=self.PARENT_TS)
        self.insert(72, "1765400300.000100", "thanks", {"user": "U2"},
                    thread_ts=self.PARENT_TS)

        groups, _ = self.threads()

        group = next(g for g in groups if g["thread_ts"] == self.PARENT_TS)
        self.assertTrue(group["reactivated"])
        states = {m["message_ts"]: (m["state"], m["skipped_reason"]) for m in group["messages"]}
        self.assertEqual(states[self.PARENT_TS], ("ingested", None))
        self.assertEqual(states["1765400200.000100"], ("skipped", f"rule: bot={self.BOT_ID}"))
        self.assertEqual(states["1765400300.000100"], ("candidate", None))

    def test_bot_rule_respects_channel_scope(self) -> None:
        message = slack_ingest.SlackMessage(
            archive_path=self.database_path, chunk_id=1, session_id=1,
            chunk_type_id=0, channel_id="C2", message_ts="1.1", thread_ts=None,
            parent_id=None, is_parent=False, text="", data=self.webhook_data(),
        )
        rules = slack_ingest.load_manifest_records(self.state_dir / "rules.jsonl")
        self.assertFalse(slack_ingest.message_matches_rules(message, rules))

    def test_user_rule_without_user_id_no_longer_matches_userless_bot_posts(self) -> None:
        message = slack_ingest.SlackMessage(
            archive_path=self.database_path, chunk_id=1, session_id=1,
            chunk_type_id=0, channel_id="C1", message_ts="1.1", thread_ts=None,
            parent_id=None, is_parent=False, text="", data=self.webhook_data(),
        )
        self.assertFalse(slack_ingest.message_matches_rules(
            message, [{"scope": "user", "decision": "skip"}]
        ))

    def test_unusable_rule_is_reported_on_stderr(self) -> None:
        (self.state_dir / "rules.jsonl").write_text(json.dumps({
            "scope": "app", "app_id": "A1", "decision": "skip",
        }) + "\n", encoding="utf-8")
        _, errors = self.threads()
        self.assertIn("ignoring rule", errors)
        self.assertIn('"scope": "app"', errors)


if __name__ == "__main__":
    unittest.main()
