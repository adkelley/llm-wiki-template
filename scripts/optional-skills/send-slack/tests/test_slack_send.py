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


if __name__ == "__main__":
    unittest.main()
