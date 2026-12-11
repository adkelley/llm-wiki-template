import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "slack_send.py"
SPEC = importlib.util.spec_from_file_location("slack_send", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
slack_send = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(slack_send)


class ConfigTests(unittest.TestCase):
    def write_config(self, text: str, mode: int = 0o600) -> Path:
        handle = tempfile.NamedTemporaryFile(mode="w", delete=False)
        handle.write(text)
        handle.close()
        path = Path(handle.name)
        os.chmod(path, mode)
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def test_loads_webhook_config(self):
        path = self.write_config(
            "SLACK_CHANNEL_ID=C1\nSLACK_CHANNEL_NAME=alpha\nSLACK_BOT_NAME=my-bot\n"
            "SLACK_WEBHOOK_URL=https://hooks.slack.com/services/test\n"
        )
        values = slack_send.load_config(path)
        self.assertEqual(values["SLACK_CHANNEL_ID"], "C1")

    def test_rejects_insecure_config(self):
        path = self.write_config(
            "SLACK_CHANNEL_ID=C1\nSLACK_CHANNEL_NAME=alpha\nSLACK_BOT_NAME=my-bot\n"
            "SLACK_WEBHOOK_URL=https://hooks.slack.com/services/test\n",
            0o644,
        )
        with self.assertRaises(slack_send.SendSlackError):
            slack_send.load_config(path)

    def test_rejects_missing_values(self):
        path = self.write_config("SLACK_CHANNEL_ID=C1\n")
        with self.assertRaises(slack_send.SendSlackError):
            slack_send.load_config(path)


class WebhookTests(unittest.TestCase):
    @patch.object(slack_send.subprocess, "run")
    def test_json_encodes_answer_and_calls_curl(self, run):
        slack_send.send_webhook("https://hooks.slack.com/services/test", 'say "hi"\n✓')
        command = run.call_args.args[0]
        payload = json.loads(command[command.index("--data") + 1])
        self.assertEqual(payload["text"], 'say "hi"\n✓')
        self.assertEqual(command[-1], "https://hooks.slack.com/services/test")

    @patch.object(slack_send.subprocess, "run", side_effect=OSError)
    def test_hides_webhook_failure_details(self, _run):
        with self.assertRaisesRegex(slack_send.SendSlackError, "curl is unavailable"):
            slack_send.send_webhook("https://hooks.slack.com/services/test", "hello")

    @patch.object(
        slack_send.subprocess,
        "run",
        side_effect=__import__("subprocess").CalledProcessError(6, "curl"),
    )
    def test_classifies_dns_failure_without_secret(self, _run):
        with self.assertRaisesRegex(slack_send.SendSlackError, "DNS lookup failed"):
            slack_send.send_webhook("https://hooks.slack.com/services/test", "hello")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.manifest = Path(self.temp.name) / "manifest.jsonl"
        self.addCleanup(self.temp.cleanup)

    def test_manifest_records_success_identity(self):
        record = {
            "archive_path": "Slack/archive/slackdump.sqlite",
            "channel_id": "C1",
            "message_ts": "100.001",
            "thread_ts": None,
            "sent_at": "2026-10-07T00:00:00+00:00",
            "answer_sha256": "abc",
        }
        slack_send.append_manifest(record, self.manifest)
        self.assertEqual(json.loads(self.manifest.read_text())["message_ts"], "100.001")

    def test_read_manifest_skips_legacy_and_standalone_records(self):
        raw = Path(self.temp.name) / "raw"
        db = raw / "Slack" / "a" / "slackdump.sqlite"
        db.parent.mkdir(parents=True)
        db.touch()
        lines = [
            {"archive_path": "Slack/a/slackdump.sqlite", "channel_id": "C1", "message_ts": "1.1"},
            {"archive": "raw/Slack/a/x.sqlite", "answer_sha": "x", "channel_id": "C1"},
            {"archive_path": str(db), "channel_id": "C1", "message_ts": None, "command": "post"},
            {"archive_path": str(db), "channel_id": "C1", "message_ts": "2.2"},
        ]
        self.manifest.write_text("\n".join(json.dumps(r) for r in lines) + "\n")
        keys = slack_send.read_manifest(self.manifest, raw)
        resolved = db.resolve().as_posix()
        self.assertEqual(keys, {(resolved, "C1", "1.1"), (resolved, "C1", "2.2")})

    def test_read_manifest_maps_legacy_archive_directory_to_database(self):
        raw = Path(self.temp.name) / "raw"
        db = raw / "Slack" / "a" / "slackdump.sqlite"
        db.parent.mkdir(parents=True)
        db.touch()
        self.manifest.write_text(
            json.dumps({"archive": str(db.parent), "channel_id": "C1", "message_ts": "1.1"})
            + "\n"
            + json.dumps({"archive_path": str(db), "channel_id": "C1", "message_ts": "2.2"})
            + "\n"
        )
        keys = slack_send.read_manifest(self.manifest, raw)
        resolved = db.resolve().as_posix()
        self.assertEqual(keys, {(resolved, "C1", "1.1"), (resolved, "C1", "2.2")})

    def test_read_manifest_reports_line_number_for_missing_archive(self):
        self.manifest.write_text('{"channel_id": "C1", "message_ts": "1.1"}\n')
        with self.assertRaisesRegex(slack_send.SendSlackError, "line 1"):
            slack_send.read_manifest(self.manifest, Path(self.temp.name))

    @patch.object(slack_send, "load_config", return_value={
        "SLACK_CHANNEL_ID": "C1",
        "SLACK_CHANNEL_NAME": "alpha",
        "SLACK_BOT_NAME": "my-bot",
        "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/test",
    })
    @patch.object(slack_send, "discover_database", return_value=Path("archive.sqlite"))
    @patch.object(slack_send, "find_candidates", return_value=[])
    def test_candidates_command_returns_empty_json(self, _find, _discover, _config):
        with patch.object(slack_send, "load_ingest_module", return_value=object()), patch.object(
            slack_send, "validate_channel", return_value=(None, {}, {})
        ):
            self.assertEqual(slack_send.main(["candidates"]), 0)

    def _validate_with_channel(self, channel_id, name, config):
        from types import SimpleNamespace
        from contextlib import nullcontext

        ingest = SimpleNamespace(
            open_database=lambda _p: nullcontext(SimpleNamespace(execute=lambda *_a: [])),
            validate_slackdump_database=lambda _c: None,
            validate_schema=lambda _c: None,
            resolve_archive_channel=lambda _c: SimpleNamespace(channel_id=channel_id, name=name),
            load_user_names=lambda _c: {},
        )
        return slack_send.validate_channel(ingest, Path("x.sqlite"), config)

    def test_validate_channel_ignores_renamed_channel(self):
        config = {"SLACK_CHANNEL_ID": "C1", "SLACK_CHANNEL_NAME": "old"}
        channel, _, _ = self._validate_with_channel("C1", "new", config)
        self.assertEqual(channel.channel_id, "C1")

    def test_validate_channel_rejects_id_mismatch(self):
        config = {"SLACK_CHANNEL_ID": "C1", "SLACK_CHANNEL_NAME": "alpha"}
        with self.assertRaisesRegex(slack_send.SendSlackError, "does not match"):
            self._validate_with_channel("C2", "alpha", config)

    def test_mentions_resolve_only_unambiguous_handles(self):
        aliases = {"example.m": {"U1"}, "sam": {"U2", "U3"}}
        self.assertEqual(
            slack_send.resolve_mentions("@Example.M. email a@b.com or `@code` <@U2>", aliases),
            "<@U1>. email a@b.com or `@code` <@U2>",
        )
        for name in ("@sam", "@missing"):
            with self.assertRaises(slack_send.SendSlackError):
                slack_send.resolve_mentions(name, aliases)

    def test_find_duplicate_top_level_matches_same_channel_text(self):
        lines = [
            {"channel_id": "C1", "thread_ts": "9.9", "answer_sha256": "h"},  # reply
            {"channel_id": "C2", "thread_ts": None, "answer_sha256": "h"},  # other channel
            {"channel_id": "C1", "thread_ts": None, "answer_sha256": "other"},
            {"channel_id": "C1", "answer_sha": "legacy", "sent_at": "t"},  # legacy top-level
        ]
        self.manifest.write_text("\n".join(json.dumps(r) for r in lines) + "\n")
        find = slack_send.find_duplicate_top_level
        self.assertIsNone(find("h", "C1", self.manifest))
        self.assertIsNotNone(find("legacy", "C1", self.manifest))
        record = {"channel_id": "C1", "thread_ts": None, "answer_sha256": "h"}
        slack_send.append_manifest(record, self.manifest)
        self.assertEqual(find("h", "C1", self.manifest), record)
        self.assertIsNone(find("h", "C3", self.manifest))
        self.assertIsNone(find("h", "C1", Path(self.temp.name) / "missing.jsonl"))

    def test_post_requires_exactly_one_target(self):
        parser = slack_send.build_parser()
        for argv in (["post", "--message", "hi"],
                     ["post", "--message-ts", "1.1", "--top-level", "--message", "hi"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(argv)
        args = parser.parse_args(["post", "--top-level", "--label", "x", "--message", "hi"])
        self.assertTrue(args.top_level)
        self.assertIsNone(args.message_ts)

    def test_top_level_requires_label(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = slack_send.main(["post", "--top-level", "--message", "hi", "--confirm"])
        self.assertEqual(code, 1)
        self.assertIn("--label", json.loads(out.getvalue())["error"])

    def test_send_requires_confirmation(self):
        self.assertEqual(
            slack_send.main(["send", "--message-ts", "100.001", "--message", "hello"]),
            1,
        )


class ReconcileTests(unittest.TestCase):
    SENT_AT = "2023-11-14T22:13:21.700000+00:00"
    POST_TS = "1700000000.000100"  # 22:13:20 UTC

    def message(self, ts, text, data=None, thread_ts=None, channel="C1"):
        from types import SimpleNamespace
        return SimpleNamespace(
            channel_id=channel, message_ts=ts, thread_ts=thread_ts, text=text,
            data={"subtype": "bot_message", "bot_id": "B0BOT"} if data is None else data,
        )

    def record(self, text, **extra):
        import hashlib
        return {
            "command": "post", "trigger": "top-level", "label": "weekly status",
            "channel_id": "C1", "message_ts": None, "thread_ts": None,
            "sent_at": self.SENT_AT,
            "answer_sha256": hashlib.sha256(text.encode()).hexdigest(), **extra,
        }

    def test_matches_top_level_post_by_hash_and_time(self):
        text = "Rows & dates <@U1>"
        archived = self.message(self.POST_TS, "Rows &amp; dates <@U1>")
        matches, unmatched = slack_send.reconcile_records([self.record(text)], [archived])
        self.assertEqual(unmatched, [])
        self.assertEqual(matches[0][1].message_ts, self.POST_TS)

    def test_requires_bot_author_hash_thread_and_window(self):
        text = "Update"
        rejects = [
            self.message(self.POST_TS, text, data={"user": "U2"}),       # human
            self.message(self.POST_TS, "Other text"),                     # hash
            self.message(self.POST_TS, text, thread_ts="1699990000.1"),   # threaded
            self.message("1700001000.000001", text),                      # 1000 s later
            self.message(self.POST_TS, text, channel="C2"),               # channel
        ]
        matches, unmatched = slack_send.reconcile_records([self.record(text)], rejects)
        self.assertEqual(matches, [])
        self.assertEqual(len(unmatched), 1)

    def test_already_reconciled_records_and_claimed_posts_are_skipped(self):
        text = "Update"
        first = self.record(text)
        done = {"command": "reconcile", "channel_id": "C1", "sent_at": first["sent_at"],
                "answer_sha256": first["answer_sha256"], "posted_ts": self.POST_TS}
        second = self.record(text, sent_at="2023-11-14T22:13:25+00:00")
        matches, unmatched = slack_send.reconcile_records(
            [first, done, second], [self.message(self.POST_TS, text)]
        )
        self.assertEqual(matches, [])
        self.assertEqual(unmatched, [second])

    def test_threaded_reply_matches_its_thread(self):
        text = "Thanks"
        record = self.record(text, command="send", trigger="reply",
                             message_ts="1699999000.1", thread_ts="1699999000.1")
        archived = self.message(self.POST_TS, text, thread_ts="1699999000.1")
        matches, _ = slack_send.reconcile_records([record], [archived])
        self.assertEqual(len(matches), 1)

    def test_reconcile_record_is_ignored_by_dedupe_and_handled_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.jsonl"
            path.write_text(json.dumps({
                "command": "reconcile", "channel_id": "C1", "answer_sha256": "abc",
                "sent_at": self.SENT_AT, "posted_ts": self.POST_TS,
                "archive_path": "/x/slackdump.sqlite",
            }) + "\n")
            self.assertIsNone(slack_send.find_duplicate_top_level("abc", "C1", path))
            self.assertEqual(slack_send.read_manifest(path), set())

    def make_archive(self, root, name, channel, bot_text, bot_ts):
        import sqlite3
        db = root / "raw" / "Slack" / name / "slackdump.sqlite"
        db.parent.mkdir(parents=True)
        connection = sqlite3.connect(db)
        connection.executescript(
            "CREATE TABLE MESSAGE (ID INTEGER, CHUNK_ID INTEGER, CHANNEL_ID TEXT, TS TEXT,"
            " PARENT_ID INTEGER, THREAD_TS TEXT, IS_PARENT SMALLINT, TXT TEXT, DATA BLOB);"
            "CREATE TABLE CHANNEL (ID TEXT, NAME TEXT);"
            "CREATE TABLE S_USER (ID TEXT, USERNAME TEXT, DATA BLOB);"
            "CREATE TABLE CHUNK (ID INTEGER, SESSION_ID INTEGER, TYPE_ID INTEGER);"
            "CREATE TABLE TYPES (ID INTEGER);"
            "INSERT INTO CHUNK VALUES (1, 1, 0);"
        )
        connection.execute("INSERT INTO CHANNEL VALUES (?, ?)", (channel, channel.lower()))
        connection.execute(
            "INSERT INTO MESSAGE VALUES (1, 1, ?, ?, NULL, NULL, 0, ?, ?)",
            (channel, bot_ts, bot_text,
             json.dumps({"subtype": "bot_message", "bot_id": "B0BOT"})),
        )
        connection.commit()
        connection.close()
        return db

    def test_reconcile_command_scans_archives_for_configured_channel(self):
        text = "Weekly status update"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_archive(root, "other", "C9", text, self.POST_TS)
            db = self.make_archive(root, "project", "C1", text, self.POST_TS)
            written = []
            config = {"SLACK_CHANNEL_ID": "C1", "SLACK_BOT_NAME": "bot",
                      "SLACK_WEBHOOK_URL": "https://hooks.slack.com/x"}
            output = io.StringIO()
            with patch.object(slack_send, "load_config", return_value=config), \
                 patch.object(slack_send, "read_manifest_records",
                              return_value=[self.record(text)]), \
                 patch.object(slack_send, "append_manifest", side_effect=written.append), \
                 contextlib.redirect_stdout(output):
                code = slack_send.main(["reconcile", "--raw-dir", str(root / "raw")])
            result = json.loads(output.getvalue())
        self.assertEqual(code, 0, result)
        self.assertEqual(result["reconciled"][0]["posted_ts"], self.POST_TS)
        self.assertEqual(written[0]["command"], "reconcile")
        self.assertEqual(written[0]["posted_ts"], self.POST_TS)
        self.assertEqual(written[0]["archive_path"], db.resolve().as_posix())
        self.assertNotIn("message_ts", written[0])

    def test_discover_database_picks_the_configured_channels_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_archive(root, "other", "C9", "x", self.POST_TS)
            db = self.make_archive(root, "project", "C1", "x", self.POST_TS)
            ingest = slack_send.load_ingest_module()
            config = {"SLACK_CHANNEL_ID": "C1"}
            found = slack_send.discover_database(ingest, root / "raw", None, config)
            self.assertEqual(found.resolve(), db.resolve())
            explicit = root / "raw" / "Slack" / "other" / "slackdump.sqlite"
            self.assertEqual(
                slack_send.discover_database(ingest, root / "raw", explicit, config),
                explicit,
            )
            with self.assertRaisesRegex(slack_send.SendSlackError, "None of the 2"):
                slack_send.discover_database(
                    ingest, root / "raw", None, {"SLACK_CHANNEL_ID": "C5"}
                )
            self.make_archive(root, "project-copy", "C1", "x", self.POST_TS)
            with self.assertRaisesRegex(slack_send.SendSlackError, "--database"):
                slack_send.discover_database(ingest, root / "raw", None, config)

    def test_reconcile_does_not_require_confirm(self):
        args = slack_send.build_parser().parse_args(["reconcile"])
        self.assertEqual(args.window_seconds, slack_send.RECONCILE_WINDOW_SECONDS)


class DismissAndAnswersTests(unittest.TestCase):
    """End-to-end over a small archive: one channel, a human and the bot."""

    CONFIG = {"SLACK_CHANNEL_ID": "C1", "SLACK_CHANNEL_NAME": "alpha",
              "SLACK_BOT_NAME": "my-bot",
              "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/test"}
    TODAY_TS = "1700000000.000100"     # "@my-bot /today", 2023-11-14 22:13 UTC
    QUESTION_TS = "1700090000.000100"  # "@my-bot where is the plan?", a day later
    PLAIN_TS = "1700095000.000100"     # no mention

    def setUp(self):
        import sqlite3
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / "raw"
        self.db = self.raw / "Slack" / "project" / "slackdump.sqlite"
        self.db.parent.mkdir(parents=True)
        self.manifest = self.root / "manifest.jsonl"
        connection = sqlite3.connect(self.db)
        connection.executescript(
            "CREATE TABLE MESSAGE (ID INTEGER, CHUNK_ID INTEGER, CHANNEL_ID TEXT, TS TEXT,"
            " PARENT_ID INTEGER, THREAD_TS TEXT, IS_PARENT SMALLINT, TXT TEXT, DATA BLOB);"
            "CREATE TABLE CHANNEL (ID TEXT, NAME TEXT);"
            "CREATE TABLE S_USER (ID TEXT, USERNAME TEXT, DATA BLOB);"
            "CREATE TABLE CHUNK (ID INTEGER, SESSION_ID INTEGER, TYPE_ID INTEGER);"
            "CREATE TABLE TYPES (ID INTEGER);"
            "INSERT INTO CHUNK VALUES (1, 1, 0);"
            "INSERT INTO CHANNEL VALUES ('C1', 'alpha');"
        )
        for user_id, name in (("U1", "sam"), ("UBOT", "my-bot")):
            connection.execute("INSERT INTO S_USER VALUES (?, ?, ?)",
                               (user_id, name, json.dumps({"name": name})))
        for row_id, (ts, text) in enumerate((
            (self.TODAY_TS, "<@UBOT> /today"),
            (self.QUESTION_TS, "<@UBOT> where is the plan?"),
            (self.PLAIN_TS, "just a link"),
        ), 1):
            connection.execute(
                "INSERT INTO MESSAGE VALUES (?, 1, 'C1', ?, NULL, NULL, 0, ?, ?)",
                (row_id, ts, text, json.dumps({"user": "U1"})),
            )
        connection.commit()
        connection.close()
        for patcher in (patch.object(slack_send, "load_config", return_value=self.CONFIG),
                        patch.object(slack_send, "MANIFEST_PATH", self.manifest)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = slack_send.main([*argv, "--raw-dir", str(self.raw)])
        return code, json.loads(output.getvalue())

    def candidate_ts(self, *extra):
        code, result = self.run_cli("candidates", *extra)
        self.assertEqual(code, 0, result)
        return [item["message_ts"] for item in result]

    def manifest_records(self):
        return [json.loads(line) for line in self.manifest.read_text().splitlines()]

    def test_dismiss_hides_candidate_and_include_dismissed_flags_it(self):
        self.assertEqual(self.candidate_ts(), [self.TODAY_TS, self.QUESTION_TS])
        with patch.object(slack_send, "send_webhook") as webhook:
            code, result = self.run_cli("dismiss", "--message-ts", self.TODAY_TS,
                                        "--reason", "setup test message")
            webhook.assert_not_called()
        self.assertEqual(code, 0, result)
        self.assertTrue(result["dismissed"])
        record = self.manifest_records()[0]
        self.assertEqual(record["trigger"], "dismissed")
        self.assertEqual(record["command"], "dismiss")
        self.assertEqual(record["reason"], "setup test message")
        self.assertEqual(record["archive_path"], self.db.resolve().as_posix())
        self.assertEqual(self.candidate_ts(), [self.QUESTION_TS])
        code, listed = self.run_cli("candidates", "--include-dismissed")
        flagged = {item["message_ts"]: item for item in listed}
        self.assertTrue(flagged[self.TODAY_TS]["dismissed"])
        self.assertEqual(flagged[self.TODAY_TS]["dismiss_reason"], "setup test message")
        self.assertNotIn("dismissed", flagged[self.QUESTION_TS])

    def test_dismiss_is_append_only_and_repeat_is_a_no_op(self):
        self.manifest.write_text('{"note": "earlier line kept as is"}\n')
        self.run_cli("dismiss", "--message-ts", self.TODAY_TS, "--reason", "no reply needed")
        code, result = self.run_cli("dismiss", "--message-ts", self.TODAY_TS, "--reason", "again")
        self.assertEqual(code, 0, result)
        self.assertTrue(result["already_dismissed"])
        lines = self.manifest.read_text().splitlines()
        self.assertEqual(lines[0], '{"note": "earlier line kept as is"}')
        self.assertEqual(len(lines), 2)

    def test_dismissal_is_not_an_answer(self):
        self.run_cli("dismiss", "--message-ts", self.TODAY_TS, "--reason", "later")
        self.assertEqual(slack_send.read_manifest(raw_dir=self.raw), set())
        with patch.object(slack_send, "send_webhook") as webhook:
            code, result = self.run_cli("send", "--message-ts", self.TODAY_TS,
                                        "--message", "Changed my mind", "--confirm")
        self.assertEqual(code, 0, result)
        webhook.assert_called_once()
        self.assertEqual(self.candidate_ts("--include-dismissed"), [self.QUESTION_TS])

    def test_dismiss_validation_errors(self):
        cases = [
            (("--message-ts", "not-a-ts", "--reason", "x"), "Slack message ts"),
            (("--message-ts", self.TODAY_TS, "--reason", "  "), "--reason"),
            (("--message-ts", self.PLAIN_TS, "--reason", "x"), "not an unanswered bot candidate"),
        ]
        for argv, error in cases:
            code, result = self.run_cli("dismiss", *argv)
            self.assertEqual(code, 1)
            self.assertIn(error, result["error"])
        self.assertFalse(self.manifest.exists())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            slack_send.build_parser().parse_args(["dismiss", "--message-ts", self.TODAY_TS])

    def test_top_level_answers_marks_request_answered(self):
        with patch.object(slack_send, "send_webhook") as webhook:
            code, result = self.run_cli(
                "post", "--top-level", "--answers", self.TODAY_TS,
                "--label", "today for sam, request ts " + self.TODAY_TS,
                "--message", "Briefing...", "--confirm")
        self.assertEqual(code, 0, result)
        self.assertIsNone(webhook.call_args.args[2])  # top-level, not a thread reply
        record = self.manifest_records()[0]
        self.assertEqual(record["message_ts"], self.TODAY_TS)
        self.assertEqual(record["answers"], self.TODAY_TS)
        self.assertIsNone(record["thread_ts"])
        self.assertEqual(record["trigger"], "top-level")
        self.assertEqual(self.candidate_ts("--include-dismissed"), [self.QUESTION_TS])

    def test_answers_validation_errors(self):
        cases = [
            (("--top-level", "--label", "x", "--answers", "yesterday"), "Slack message ts"),
            (("--message-ts", self.QUESTION_TS, "--answers", self.TODAY_TS),
             "only used with --top-level"),
            (("--top-level", "--label", "x", "--answers", self.PLAIN_TS),
             "not an unanswered bot candidate"),
        ]
        with patch.object(slack_send, "send_webhook") as webhook:
            for argv, error in cases:
                code, result = self.run_cli("post", *argv, "--message", "hi", "--confirm")
                self.assertEqual(code, 1)
                self.assertIn(error, result["error"])
            webhook.assert_not_called()
            self.run_cli("post", "--top-level", "--label", "x", "--answers", self.TODAY_TS,
                         "--message", "first", "--confirm")
            code, result = self.run_cli("post", "--top-level", "--label", "x",
                                        "--answers", self.TODAY_TS,
                                        "--message", "second", "--confirm")
        self.assertEqual(code, 1)
        self.assertIn("not an unanswered bot candidate", result["error"])

    def test_candidates_since_filters_older_mentions(self):
        self.assertEqual(self.candidate_ts("--since", "2023-11-15"), [self.QUESTION_TS])
        self.assertEqual(self.candidate_ts("--since", self.TODAY_TS),
                         [self.TODAY_TS, self.QUESTION_TS])
        self.assertEqual(self.candidate_ts("--since", "2023-11-16T00:00:00+00:00"), [])
        code, result = self.run_cli("candidates", "--since", "last week")
        self.assertEqual(code, 1)
        self.assertIn("--since", result["error"])


if __name__ == "__main__":
    unittest.main()
