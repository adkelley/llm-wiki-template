from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scan_mail.py"
SKILL_DIR = SCRIPT_PATH.parent
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))

import himalaya_client  # noqa: E402
import models  # noqa: E402
import parsers  # noqa: E402
import state  # noqa: E402
import mail_move  # noqa: E402
import raw_export  # noqa: E402
import thread_context  # noqa: E402

SPEC = importlib.util.spec_from_file_location("scan_mail", SCRIPT_PATH)
assert SPEC is not None, "Failed to load scan_mail module"
assert SPEC.loader is not None, "Failed to load scan_mail module"

scan_mail = importlib.util.module_from_spec(SPEC)
sys.modules["scan_mail"] = scan_mail
SPEC.loader.exec_module(scan_mail)


class ScanMailTests(unittest.TestCase):
    def test_parse_account_names(self):
        output = json.dumps(
            {"accounts": [
                {"name": "personal", "backend": "IMAP, SMTP", "default": True},
                {"name": "work", "backend": "IMAP", "default": False},
            ]}
        )

        self.assertEqual(parsers.parse_account_names(output), ["personal", "work"])

    def test_parse_folder_names(self) -> None:
        output = json.dumps(
            {"mailboxes": [
                {"name": "INBOX", "desc": ""},
                {"name": "Sent Items", "desc": ""},
            ]}
        )

        self.assertEqual(parsers.parse_folder_names(output), ["INBOX", "Sent Items"])

    def test_parse_message(self) -> None:
        message = parsers.parse_message(
            "From: A <a@example.com>\nSubject: Test\n\nBody",
            account="personal",
            folder="INBOX",
            message_id="143950",
        )

        self.assertEqual(message.account, "personal")
        self.assertEqual(message.folder, "INBOX")
        self.assertEqual(message.id, "143950")
        self.assertIn("Subject: Test", message.text)

    def test_parse_envelopes(self) -> None:
        output = json.dumps(
            {"queued": 0, "envelopes": [
                {
                    "id": "123",
                    "flags": [
                        {"raw": "\\Seen", "iana": "seen"},
                        "flagged",
                    ],
                    "subject": "Project update",
                    "from": [{"name": "Sender Example", "email": "sender@example.com"}],
                    "to": [{
                        "name": "Recipient Example",
                        "email": "recipient@example.com",
                    }],
                    "date": "2026-05-07T20:05:12Z",
                    "has-attachment": None,
                }
            ]}
        )

        envelopes = parsers.parse_envelopes(
            output,
            account="personal",
            folder="INBOX",
        )

        self.assertEqual(len(envelopes), 1)

        envelope = envelopes[0]
        self.assertEqual(envelope.account, "personal")
        self.assertEqual(envelope.folder, "INBOX")
        self.assertEqual(envelope.id, "123")
        self.assertEqual(envelope.subject, "Project update")
        self.assertEqual(envelope.flags, ["seen", "flagged"])

        self.assertIsNotNone(envelope.from_addr)
        assert envelope.from_addr is not None
        self.assertEqual(envelope.from_addr.name, "Sender Example")
        self.assertEqual(envelope.from_addr.addr, "sender@example.com")

        self.assertEqual(len(envelope.to_addrs), 1)
        self.assertEqual(envelope.to_addrs[0].name, "Recipient Example")
        self.assertEqual(envelope.to_addrs[0].addr, "recipient@example.com")

        self.assertEqual(envelope.date, "2026-05-07T20:05:12Z")
        self.assertFalse(envelope.has_attachment)

    def test_filter_new_envelopes_removes_evaluated_message(self) -> None:
        envelope = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        record = scan_mail.StateRecord(
            account="personal",
            folder="INBOX",
            envelope_id="123",
            decision="no",
            evaluated_at="2026-05-07T20:10:00Z",
        )

        self.assertEqual(scan_mail.filter_new_envelopes([envelope], [record]), [])

    def test_filter_new_envelopes_keeps_unevaluated_message(self) -> None:
        envelope = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        record = scan_mail.StateRecord(
            account="personal",
            folder="INBOX",
            envelope_id="999",
            decision="no",
            evaluated_at="2026-05-07T20:10:00Z",
        )

        self.assertEqual(
            scan_mail.filter_new_envelopes([envelope], [record]), [envelope]
        )

    def test_normalized_thread_subject_removes_reply_and_forward_prefixes(self) -> None:
        self.assertEqual(
            thread_context.normalized_thread_subject("Re: Project update"),
            "project update",
        )
        self.assertEqual(
            thread_context.normalized_thread_subject("Fwd: Re: Project update"),
            "project update",
        )
        self.assertEqual(
            thread_context.normalized_thread_subject(" FW:  FWD: Project update "),
            "project update",
        )

    def test_normalized_thread_subject_handles_empty_subjects(self) -> None:
        self.assertEqual(thread_context.normalized_thread_subject(None), "")
        self.assertEqual(thread_context.normalized_thread_subject(""), "")
        self.assertEqual(thread_context.normalized_thread_subject("   "), "")

    def test_same_thread_subject_matches_normalized_subjects(self) -> None:
        original = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        reply = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="456",
            flags=[],
            subject="Re: Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T21:05:12Z",
            has_attachment=False,
        )

        self.assertTrue(thread_context.same_thread_subject(original, reply))

    def test_same_thread_subject_rejects_unrelated_or_empty_subjects(self) -> None:
        first = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        unrelated = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="456",
            flags=[],
            subject="Different topic",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T21:05:12Z",
            has_attachment=False,
        )
        empty = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="789",
            flags=[],
            subject="",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T22:05:12Z",
            has_attachment=False,
        )

        self.assertFalse(thread_context.same_thread_subject(first, unrelated))
        self.assertFalse(thread_context.same_thread_subject(empty, empty))

    def test_thread_context_for_envelope_filters_self_unrelated_and_limit(self) -> None:
        target = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="target",
            flags=[],
            subject="Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        same_id = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="target",
            flags=[],
            subject="Re: Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:10:12Z",
            has_attachment=False,
        )
        first_reply = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="reply-1",
            flags=[],
            subject="Re: Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:15:12Z",
            has_attachment=False,
        )
        unrelated = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="unrelated",
            flags=[],
            subject="Different topic",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:20:12Z",
            has_attachment=False,
        )
        second_reply = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="reply-2",
            flags=[],
            subject="Fwd: Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:25:12Z",
            has_attachment=False,
        )

        context = scan_mail.thread_context_for_envelope(
            target,
            [target, same_id, first_reply, unrelated, second_reply],
            limit=1,
        )

        self.assertEqual([envelope.id for envelope in context], ["reply-1"])

    def test_load_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        'raw_output_dir = "raw/"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                        'wiki = "example-wiki"',
                    ]
                ),
                encoding="utf-8",
            )

            config = scan_mail.load_config(skill_dir)

        self.assertEqual(config.lookback_days, 14)
        self.assertEqual(config.raw_output_dir, "raw/")
        self.assertEqual(config.accounts, ["personal"])
        self.assertEqual(config.folders, ["INBOX"])
        self.assertEqual(config.max_messages_per_folder, 5)
        self.assertEqual(config.max_thread_context_messages, 3)
        self.assertEqual(config.wiki, "example-wiki")

    def test_load_config_rejects_empty_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        'raw_output_dir = "raw/"',
                        "accounts = []",
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )

            with self.assertRaises(scan_mail.ConfigError):
                scan_mail.load_config(skill_dir)

    def test_raw_thread_context_text_returns_none_captured_when_empty(self) -> None:
        self.assertEqual(raw_export.raw_thread_context_text([]), "None captured")

    def test_raw_thread_context_text_formats_all_context_envelopes(self) -> None:
        first = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=models.Address(name="Sender One", addr="one@example.com"),
            to_addrs=[models.Address(name="Recipient", addr="to@example.com")],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        second = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="456",
            flags=[],
            subject="Re: Project update",
            from_addr=models.Address(name="Sender Two", addr="two@example.com"),
            to_addrs=[],
            date="2026-05-07T21:05:12Z",
            has_attachment=False,
        )

        text = raw_export.raw_thread_context_text([first, second])

        self.assertIn("- Envelope ID: 123", text)
        self.assertIn("  Subject: Project update", text)
        self.assertIn("  From: Sender One <one@example.com>", text)
        self.assertIn("  To: Recipient <to@example.com>", text)
        self.assertIn("- Envelope ID: 456", text)
        self.assertIn("  Subject: Re: Project update", text)
        self.assertIn("  From: Sender Two <two@example.com>", text)

    def test_write_raw_candidate(self) -> None:
        config = scan_mail.MailConfig(
            lookback_days=14,
            raw_output_dir="raw/",
            accounts=["personal"],
            folders=["INBOX"],
            max_messages_per_folder=5,
            max_thread_context_messages=3,
            wiki="example-wiki",
        )
        envelope = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=models.Address(
                name="Sender Example",
                addr="sender@example.com",
            ),
            to_addrs=[
                models.Address(
                    name="Recipient Example",
                    addr="recipient@example.com",
                )
            ],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        message = models.Message(
            account="personal",
            folder="INBOX",
            id="123",
            text="From: Sender Example <sender@example.com>\n\nBody text",
        )
        candidate = models.Candidate(
            envelope=envelope,
            message=message,
            message_error=None,
            thread_context=[],
        )

        with tempfile.TemporaryDirectory() as tmp:
            result = raw_export.write_raw_candidate(config, candidate, Path(tmp))
            output_path = Path(result.path)

            self.assertTrue(output_path.exists())
            self.assertEqual(output_path.parent.name, "raw")
            self.assertTrue(
                output_path.name.startswith("2026-05-07-email-project-update-")
            )

            content = output_path.read_text(encoding="utf-8")

        self.assertIn("Subject: Project update", content)
        self.assertIn("Envelope ID: 123", content)
        self.assertIn("Source: Himalaya", content)
        self.assertIn("From: Sender Example <sender@example.com>", content)
        self.assertIn("To: Recipient Example <recipient@example.com>", content)
        self.assertIn("Body text", content)
        self.assertIn("None captured", content)

    def test_export_approved_writes_only_yes_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / "skill"
            skill_dir.mkdir()
            raw_dir = Path(tmp) / "raw"
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        f'raw_output_dir = "{raw_dir}"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )
            (skill_dir / "last_scan.txt").write_text(
                "2026-05-07T12:00:00Z\n",
                encoding="utf-8",
            )
            decisions_path = Path(tmp) / "decisions.json"
            decisions_path.write_text(
                json.dumps(
                    [
                        {
                            "account": "personal",
                            "folder": "INBOX",
                            "envelope_id": "123",
                            "decision": "yes",
                        },
                        {
                            "account": "personal",
                            "folder": "INBOX",
                            "envelope_id": "456",
                            "decision": "no",
                        },
                    ]
                ),
                encoding="utf-8",
            )
            envelope = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="123",
                flags=[],
                subject="Project update",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:05:12Z",
                has_attachment=False,
            )
            message = models.Message(
                account="personal",
                folder="INBOX",
                id="123",
                text="Approved body",
            )

            with (
                mock.patch.object(
                    scan_mail, "himalaya_envelope_list", return_value=[envelope]
                ) as envelope_list,
                mock.patch.object(
                    scan_mail, "himalaya_message_read", return_value=message
                ) as read_message,
                mock.patch.object(
                    scan_mail,
                    "datetime",
                    wraps=scan_mail.datetime,
                ) as datetime_mock,
            ):
                datetime_mock.now.return_value = datetime(
                    2026,
                    5,
                    8,
                    12,
                    0,
                    0,
                    tzinfo=UTC,
                )
                results = scan_mail.export_approved(skill_dir, decisions_path)

            self.assertEqual(len(results), 1)
            envelope_list.assert_called_once()
            args, kwargs = envelope_list.call_args
            self.assertEqual(args[1:], ("personal", "INBOX"))
            self.assertEqual(kwargs["window_days"], 3)
            self.assertEqual(kwargs["page_size"], 20)
            read_message.assert_called_once_with("personal", "INBOX", "123")
            output_path = Path(results[0].path)
            self.assertTrue(output_path.exists())
            self.assertEqual(output_path.parent, raw_dir)
            self.assertIn("Approved body", output_path.read_text(encoding="utf-8"))

    def test_export_approved_writes_thread_context_to_raw_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / "skill"
            skill_dir.mkdir()
            raw_dir = Path(tmp) / "raw"
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        f'raw_output_dir = "{raw_dir}"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )
            (skill_dir / "last_scan.txt").write_text(
                "2026-05-07T12:00:00Z\n",
                encoding="utf-8",
            )
            decisions_path = Path(tmp) / "decisions.json"
            decisions_path.write_text(
                json.dumps(
                    [
                        {
                            "account": "personal",
                            "folder": "INBOX",
                            "envelope_id": "123",
                            "decision": "yes",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            approved = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="123",
                flags=[],
                subject="Project update",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:05:12Z",
                has_attachment=False,
            )
            related = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="456",
                flags=[],
                subject="Re: Project update",
                from_addr=models.Address(
                    name="Related Sender",
                    addr="related@example.com",
                ),
                to_addrs=[],
                date="2026-05-07T21:05:12Z",
                has_attachment=False,
            )
            unrelated = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="789",
                flags=[],
                subject="Different topic",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T22:05:12Z",
                has_attachment=False,
            )
            message = models.Message(
                account="personal",
                folder="INBOX",
                id="123",
                text="Approved body",
            )

            with (
                mock.patch.object(
                    scan_mail,
                    "himalaya_envelope_list",
                    return_value=[approved, related, unrelated],
                ),
                mock.patch.object(
                    scan_mail,
                    "himalaya_message_read",
                    return_value=message,
                ),
            ):
                results = scan_mail.export_approved(skill_dir, decisions_path)

            content = Path(results[0].path).read_text(encoding="utf-8")

        self.assertIn("Thread context used for evaluation:", content)
        self.assertIn("- Envelope ID: 456", content)
        self.assertIn("  Subject: Re: Project update", content)
        self.assertIn("  From: Related Sender <related@example.com>", content)
        self.assertNotIn("- Envelope ID: 789", content)

    def test_export_approved_finds_envelope_only_available_in_windowed_lookup(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / "skill"
            skill_dir.mkdir()
            raw_dir = Path(tmp) / "raw"
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        f'raw_output_dir = "{raw_dir}"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )
            (skill_dir / "last_scan.txt").write_text(
                "2026-05-07T12:00:00Z\n",
                encoding="utf-8",
            )
            decisions_path = Path(tmp) / "decisions.json"
            decisions_path.write_text(
                json.dumps(
                    [
                        {
                            "account": "personal",
                            "folder": "INBOX",
                            "envelope_id": "approved-old",
                            "decision": "yes",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            newer = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="newer",
                flags=[],
                subject="Newer message",
                from_addr=None,
                to_addrs=[],
                date="2026-05-08T20:05:12Z",
                has_attachment=False,
            )
            approved_old = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="approved-old",
                flags=[],
                subject="Project update",
                from_addr=None,
                to_addrs=[],
                date="2026-04-24T20:05:12Z",
                has_attachment=False,
            )
            message = models.Message(
                account="personal",
                folder="INBOX",
                id="approved-old",
                text="Approved old body",
            )

            def list_envelopes(
                config,
                account,
                folder,
                window_days=None,
                page_size=None,
            ):
                if window_days is None:
                    return [newer]
                return [newer, approved_old]

            with (
                mock.patch.object(
                    scan_mail,
                    "himalaya_envelope_list",
                    side_effect=list_envelopes,
                ) as envelope_list,
                mock.patch.object(
                    scan_mail,
                    "himalaya_message_read",
                    return_value=message,
                ),
                mock.patch.object(
                    scan_mail,
                    "datetime",
                    wraps=scan_mail.datetime,
                ) as datetime_mock,
            ):
                datetime_mock.now.return_value = datetime(
                    2026,
                    5,
                    8,
                    12,
                    0,
                    0,
                    tzinfo=UTC,
                )
                results = scan_mail.export_approved(skill_dir, decisions_path)

            content = Path(results[0].path).read_text(encoding="utf-8")

        self.assertIn("Envelope ID: approved-old", content)
        self.assertIn("Approved old body", content)
        _args, kwargs = envelope_list.call_args
        self.assertEqual(kwargs["window_days"], 3)
        self.assertEqual(kwargs["page_size"], 20)

    def test_export_approved_command_outputs_export_summary(self) -> None:
        output = io.StringIO()
        with mock.patch.object(
            scan_mail,
            "export_approved",
            return_value=[models.RawWriteResult(path="/tmp/raw/email.md")],
        ) as export_approved:
            with redirect_stdout(output):
                exit_code = scan_mail.main(
                    [
                        "export-approved",
                        "--skill-dir",
                        "/tmp/example-skill",
                        "--decisions",
                        "/tmp/decisions.json",
                    ]
                )

        self.assertEqual(exit_code, 0)
        export_approved.assert_called_once_with(
            skill_dir=Path("/tmp/example-skill"),
            decisions_path=Path("/tmp/decisions.json"),
        )
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "exported": 1,
                "ok": True,
                "raw_files": ["/tmp/raw/email.md"],
            },
        )

    def test_scan_candidates_reports_candidates_and_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        'raw_output_dir = "raw/"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )
            (skill_dir / "state.jsonl").write_text(
                json.dumps(
                    {
                        "account": "personal",
                        "folder": "INBOX",
                        "envelope_id": "already-seen",
                        "decision": "no",
                        "evaluated_at": "2026-05-07T20:10:00Z",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            seen_envelope = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="already-seen",
                flags=[],
                subject="Already seen",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:05:12Z",
                has_attachment=False,
            )
            new_envelope = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="new-message",
                flags=[],
                subject="New message",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:06:12Z",
                has_attachment=False,
            )

            with mock.patch.object(
                scan_mail,
                "himalaya_envelope_list",
                return_value=[seen_envelope, new_envelope],
            ):
                result = scan_mail.scan_candidates(skill_dir)

        self.assertEqual(result.candidate_count, 1)
        self.assertEqual(result.candidates[0].envelope.id, "new-message")

        self.assertEqual(result.excluded_count, 1)
        self.assertEqual(result.excluded[0].envelope_id, "already-seen")
        self.assertEqual(
            result.excluded[0].reason,
            "already evaluated in state.jsonl",
        )

    def test_scan_candidates_captures_message_read_errors_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        'raw_output_dir = "raw/"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )
            first = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="first",
                flags=[],
                subject="First message",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:05:12Z",
                has_attachment=False,
            )
            second = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="second",
                flags=[],
                subject="Second message",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:06:12Z",
                has_attachment=False,
            )

            def read_message(
                account: str,
                folder: str,
                message_id: str,
            ):
                if message_id == "first":
                    raise scan_mail.CommandError(
                        "Command failed: himalaya message read first\n"
                        "unexpected NO response: Service temporarily unavailable"
                    )
                return models.Message(
                    account=account,
                    folder=folder,
                    id=message_id,
                    text="Second body",
                )

            with (
                mock.patch.object(
                    scan_mail,
                    "himalaya_envelope_list",
                    return_value=[first, second],
                ),
                mock.patch.object(
                    scan_mail,
                    "himalaya_message_read",
                    side_effect=read_message,
                ),
            ):
                result = scan_mail.scan_candidates(skill_dir, include_messages=True)

        self.assertEqual(result.candidate_count, 2)
        self.assertIsNone(result.candidates[0].message)
        self.assertIsNotNone(result.candidates[0].message_error)
        assert result.candidates[0].message_error is not None
        self.assertIn(
            "Service temporarily unavailable",
            result.candidates[0].message_error,
        )
        self.assertEqual(result.candidates[1].message.body_text, "Second body")
        self.assertIsNone(result.candidates[1].message.text)
        self.assertIsNone(result.candidates[1].message_error)

    def test_scan_candidates_reports_scan_window_days(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        'raw_output_dir = "raw/"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )
            (skill_dir / "last_scan.txt").write_text(
                "2026-05-07T12:00:00Z\n",
                encoding="utf-8",
            )

            with (
                mock.patch.object(scan_mail, "himalaya_envelope_list", return_value=[]),
                mock.patch.object(
                    scan_mail, "datetime", wraps=scan_mail.datetime
                ) as datetime_mock,
            ):
                datetime_mock.now.return_value = datetime(
                    2026,
                    5,
                    8,
                    12,
                    0,
                    0,
                    tzinfo=UTC,
                )
                result = scan_mail.scan_candidates(skill_dir)

        self.assertEqual(result.last_scan, "2026-05-07T12:00:00Z")
        self.assertEqual(result.scan_window_days, 3)

    def test_scan_candidates_passes_scan_window_to_envelope_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        'raw_output_dir = "raw/"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 3",
                    ]
                ),
                encoding="utf-8",
            )
            (skill_dir / "last_scan.txt").write_text(
                "2026-05-07T12:00:00Z\n",
                encoding="utf-8",
            )

            with (
                mock.patch.object(
                    scan_mail,
                    "himalaya_envelope_list",
                    return_value=[],
                ) as envelope_list,
                mock.patch.object(
                    scan_mail,
                    "datetime",
                    wraps=scan_mail.datetime,
                ) as datetime_mock,
            ):
                datetime_mock.now.return_value = datetime(
                    2026,
                    5,
                    8,
                    12,
                    0,
                    0,
                    tzinfo=UTC,
                )
                scan_mail.scan_candidates(skill_dir)

        args, _kwargs = envelope_list.call_args
        self.assertEqual(args[1:], ("personal", "INBOX", 3))

    def test_scan_candidates_includes_thread_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "config.toml").write_text(
                "\n".join(
                    [
                        "lookback_days = 14",
                        'raw_output_dir = "raw/"',
                        'accounts = ["personal"]',
                        'folders = ["INBOX"]',
                        "max_messages_per_folder = 5",
                        "max_thread_context_messages = 1",
                    ]
                ),
                encoding="utf-8",
            )
            target = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="target",
                flags=[],
                subject="Project update",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:05:12Z",
                has_attachment=False,
            )
            related = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="related",
                flags=[],
                subject="Re: Project update",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:10:12Z",
                has_attachment=False,
            )
            unrelated = scan_mail.Envelope(
                account="personal",
                folder="INBOX",
                id="unrelated",
                flags=[],
                subject="Different topic",
                from_addr=None,
                to_addrs=[],
                date="2026-05-07T20:15:12Z",
                has_attachment=False,
            )

            with mock.patch.object(
                scan_mail,
                "himalaya_envelope_list",
                return_value=[target, related, unrelated],
            ):
                result = scan_mail.scan_candidates(skill_dir, limit=1)

        self.assertEqual(result.candidate_count, 1)
        self.assertEqual(result.candidates[0].envelope.id, "target")
        self.assertEqual(
            [envelope.id for envelope in result.candidates[0].thread_context],
            ["related"],
        )

    def test_envelope_list_query_without_scan_window_is_empty(self) -> None:
        self.assertEqual(himalaya_client.envelope_list_query(), [])

    def test_envelope_list_query_with_scan_window_filters_and_sorts(self) -> None:
        with mock.patch.object(
            himalaya_client,
            "scan_window_after_date",
            return_value="2026-05-05",
        ):
            self.assertEqual(
                himalaya_client.envelope_list_query(3),
                ["after", "2026-05-05", "order", "by", "date", "desc"],
            )

    def test_himalaya_envelope_list_accepts_page_size_override(self) -> None:
        config = scan_mail.MailConfig(
            lookback_days=14,
            raw_output_dir="raw/",
            accounts=["personal"],
            folders=["INBOX"],
            max_messages_per_folder=5,
            max_thread_context_messages=3,
            wiki="example-wiki",
        )

        with mock.patch.object(
            himalaya_client,
            "run_command",
            return_value=json.dumps({"queued": 0, "envelopes": []}),
        ) as run:
            envelopes = scan_mail.himalaya_envelope_list(
                config,
                "personal",
                "INBOX",
                window_days=3,
                page_size=20,
            )

        self.assertEqual(envelopes, [])
        self.assertEqual(
            run.call_args.args[0],
            [
                "himalaya",
                "envelope",
                "search",
                "--account",
                "personal",
                "--mailbox",
                "INBOX",
                "--page-size",
                "20",
                "--json",
                "after",
                himalaya_client.scan_window_after_date(3),
                "order",
                "by",
                "date",
                "desc",
            ],
        )

    def test_himalaya_envelope_list_without_window_uses_list(self) -> None:
        config = scan_mail.MailConfig(
            lookback_days=14,
            raw_output_dir="raw/",
            accounts=["personal"],
            folders=["INBOX"],
            max_messages_per_folder=5,
            max_thread_context_messages=3,
            wiki="example-wiki",
        )

        with mock.patch.object(
            himalaya_client,
            "run_command",
            return_value=json.dumps({"queued": 0, "envelopes": []}),
        ) as run:
            envelopes = scan_mail.himalaya_envelope_list(
                config,
                "personal",
                "INBOX",
            )

        self.assertEqual(envelopes, [])
        self.assertEqual(
            run.call_args.args[0],
            [
                "himalaya",
                "envelope",
                "list",
                "--account",
                "personal",
                "--mailbox",
                "INBOX",
                "--page-size",
                "5",
                "--json",
            ],
        )

    def test_himalaya_message_read_uses_raw_mailbox(self) -> None:
        with mock.patch.object(
            himalaya_client,
            "run_command",
            return_value="From: sender@example.com\n\nBody",
        ) as run:
            message = himalaya_client.himalaya_message_read(
                "personal",
                "INBOX",
                "123",
            )

        self.assertEqual(message.text, "From: sender@example.com\n\nBody")
        self.assertEqual(
            run.call_args.args[0],
            [
                "himalaya",
                "message",
                "read",
                "--account",
                "personal",
                "--mailbox",
                "INBOX",
                "--raw",
                "123",
            ],
        )

    def test_decision_template_from_candidates_defaults_to_ambiguous(self) -> None:
        envelope = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        candidate = scan_mail.Candidate(
            envelope=envelope,
            message=None,
            message_error=None,
            thread_context=[],
        )

        decisions = scan_mail.decision_template_from_candidates([candidate])

        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0].account, "personal")
        self.assertEqual(decisions[0].folder, "INBOX")
        self.assertEqual(decisions[0].envelope_id, "123")
        self.assertEqual(decisions[0].decision, "ambiguous")

    def test_decisions_template_command_outputs_decision_array(self) -> None:
        envelope = scan_mail.Envelope(
            account="personal",
            folder="INBOX",
            id="123",
            flags=[],
            subject="Project update",
            from_addr=None,
            to_addrs=[],
            date="2026-05-07T20:05:12Z",
            has_attachment=False,
        )
        result = scan_mail.ScanResult(
            ok=True,
            accounts=["personal"],
            folders=["INBOX"],
            candidate_count=1,
            candidates=[
                scan_mail.Candidate(
                    envelope=envelope,
                    message=None,
                    message_error=None,
                    thread_context=[],
                )
            ],
            excluded_count=0,
            excluded=[],
            scan_window_days=14,
            last_scan=None,
        )

        output = io.StringIO()
        with mock.patch.object(scan_mail, "scan_candidates", return_value=result):
            with redirect_stdout(output):
                exit_code = scan_mail.main(
                    [
                        "decisions-template",
                        "--skill-dir",
                        "/tmp/example-skill",
                        "--limit",
                        "1",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            [
                {
                    "account": "personal",
                    "decision": "ambiguous",
                    "envelope_id": "123",
                    "folder": "INBOX",
                }
            ],
        )

    def test_scan_window_days_without_last_scan_uses_lookback(self) -> None:
        self.assertEqual(
            scan_mail.scan_window_days(
                lookback_days=14,
                last_scan=None,
                now=datetime(2026, 5, 8, tzinfo=UTC),
            ),
            14,
        )

    def test_scan_window_days_with_invalid_last_scan_uses_lookback(self) -> None:
        self.assertEqual(
            scan_mail.scan_window_days(
                lookback_days=14,
                last_scan="not-a-timestamp",
                now=datetime(2026, 5, 8, tzinfo=UTC),
            ),
            14,
        )

    def test_scan_window_days_with_future_last_scan_uses_lookback(self) -> None:
        self.assertEqual(
            scan_mail.scan_window_days(
                lookback_days=14,
                last_scan="2026-05-09T00:00:00Z",
                now=datetime(2026, 5, 8, tzinfo=UTC),
            ),
            14,
        )

    def test_scan_window_days_with_recent_last_scan_uses_small_window(self) -> None:
        self.assertEqual(
            scan_mail.scan_window_days(
                lookback_days=14,
                last_scan="2026-05-07T12:00:00Z",
                now=datetime(2026, 5, 8, 12, 0, 0, tzinfo=UTC),
            ),
            3,
        )

    def test_scan_window_days_caps_old_last_scan_at_lookback(self) -> None:
        self.assertEqual(
            scan_mail.scan_window_days(
                lookback_days=14,
                last_scan="2026-04-01T00:00:00Z",
                now=datetime(2026, 5, 8, tzinfo=UTC),
            ),
            14,
        )


class MoveApprovedTests(unittest.TestCase):
    RAW = "Message-ID: <abc@x>\nSubject: Okta   decline\n\nBody"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.skill = Path(self.temp.name)
        (self.skill / "config.toml").write_text(
            "\n".join(
                [
                    "lookback_days = 14",
                    'raw_output_dir = "raw/"',
                    'accounts = ["personal"]',
                    'folders = ["INBOX", "proj"]',
                    "max_messages_per_folder = 5",
                    "max_thread_context_messages = 3",
                    'project_folder = "proj"',
                ]
            )
        )
        self.decisions = self.skill / "decisions.json"
        self.decisions.write_text(
            json.dumps(
                [
                    {"account": "personal", "folder": "INBOX", "envelope_id": "52614", "decision": "yes"},
                    {"account": "personal", "folder": "INBOX", "envelope_id": "7", "decision": "no"},
                    {"account": "personal", "folder": "proj", "envelope_id": "9", "decision": "yes"},
                ]
            )
        )

    def tearDown(self):
        self.temp.cleanup()

    def envelope(self, eid, subject="Okta decline"):
        return models.Envelope(
            account="personal", folder="proj", id=eid, flags=[], subject=subject,
            from_addr=None, to_addrs=[], date=None, has_attachment=False,
        )

    def patches(self, folders=("INBOX", "proj"), envelopes=()):
        return (
            mock.patch.object(mail_move, "himalaya_folder_list", return_value=list(folders)),
            mock.patch.object(mail_move, "himalaya_message_move"),
            mock.patch.object(
                mail_move, "himalaya_message_read",
                side_effect=lambda a, f, i: models.Message(a, f, i, self.RAW),
            ),
            mock.patch.object(mail_move, "himalaya_envelope_list", return_value=list(envelopes)),
        )

    def run_move(self, confirm, **kw):
        folders, move, read, env = self.patches(**kw)
        with folders, move as move_mock, read, env:
            result = mail_move.move_approved(self.skill, self.decisions, None, confirm)
        return result, move_mock

    def test_dry_run_moves_nothing(self):
        result, move = self.run_move(False)
        move.assert_not_called()
        self.assertTrue(result["dry_run"])
        self.assertEqual([p["envelope_id"] for p in result["planned"]], ["52614"])
        self.assertEqual(result["skipped"][0]["reason"], "already in destination folder")
        self.assertFalse((self.skill / "state.jsonl").exists())

    def test_confirmed_move_records_new_id_in_state(self):
        result, move = self.run_move(True, envelopes=[self.envelope("32")])
        move.assert_called_once_with("personal", "INBOX", "proj", "52614")
        self.assertEqual(result["moved"][0]["new_envelope_id"], "32")
        record = json.loads((self.skill / "state.jsonl").read_text().strip())
        self.assertEqual(record["folder"], "proj")
        self.assertEqual(record["envelope_id"], "32")
        self.assertEqual(record["moved_from"], "INBOX:52614")

    def test_missing_destination_folder_stops_before_moving(self):
        folders, move, read, env = self.patches(folders=("INBOX",))
        with folders, move as move_mock, read, env:
            with self.assertRaisesRegex(scan_mail.ConfigError, "does not exist"):
                mail_move.move_approved(self.skill, self.decisions, None, True)
        move_mock.assert_not_called()

    def test_unconfirmable_new_id_is_reported_not_guessed(self):
        result, _ = self.run_move(True, envelopes=[self.envelope("1", "Other subject")])
        self.assertIsNone(result["moved"][0]["new_envelope_id"])
        self.assertFalse(result["moved"][0]["state_recorded"])
        self.assertFalse((self.skill / "state.jsonl").exists())

    def test_destination_required(self):
        (self.skill / "config.toml").write_text(
            (self.skill / "config.toml").read_text().replace('project_folder = "proj"', "")
        )
        with self.assertRaisesRegex(scan_mail.ConfigError, "No destination"):
            mail_move.move_approved(self.skill, self.decisions, None, True)

    def test_state_without_moved_from_stays_unchanged(self):
        state.append_state_records(
            self.skill, [models.StateRecord("a", "INBOX", "1", "no", "t")]
        )
        self.assertNotIn("moved_from", (self.skill / "state.jsonl").read_text())


class MessageIdDedupeTests(unittest.TestCase):
    """A move changes the envelope ID but not the Message-ID header."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.skill = Path(self.temp.name)
        (self.skill / "config.toml").write_text(
            "\n".join(
                [
                    "lookback_days = 14",
                    'raw_output_dir = "raw/"',
                    'accounts = ["personal"]',
                    'folders = ["INBOX", "proj"]',
                    "max_messages_per_folder = 5",
                    "max_thread_context_messages = 3",
                ]
            )
        )

    def tearDown(self):
        self.temp.cleanup()

    def envelope(self, folder, eid, subject="Re: Opportunity"):
        return models.Envelope(
            account="personal", folder=folder, id=eid, flags=[], subject=subject,
            from_addr=None, to_addrs=[], date=None, has_attachment=False,
        )

    def write_state(self, *records):
        state.append_state_records(self.skill, list(records))

    def scan(self, envelopes_by_folder, raw_by_key, include_messages=False):
        def list_envelopes(config, account, folder, window_days=None, page_size=None):
            return envelopes_by_folder.get(folder, [])

        def read(account, folder, message_id):
            return models.Message(account, folder, message_id, raw_by_key[(folder, message_id)])

        with (
            mock.patch.object(scan_mail, "himalaya_envelope_list", side_effect=list_envelopes),
            mock.patch.object(scan_mail, "himalaya_message_read", side_effect=read) as read_mock,
        ):
            result = scan_mail.scan_candidates(self.skill, include_messages=include_messages)
        return result, read_mock

    def test_parse_message_id_normalizes_and_handles_absence(self):
        self.assertEqual(parsers.parse_message_id("Message-ID: <a@x>\nSubject: s\n\nb"), "<a@x>")
        self.assertEqual(
            parsers.parse_message_id("Message-ID:\n <a@x>\nSubject: s\n\nb"), "<a@x>"
        )
        self.assertIsNone(parsers.parse_message_id("Subject: s\n\nb"))

    def test_state_record_round_trips_message_id(self):
        self.write_state(models.StateRecord("personal", "INBOX", "1", "yes", "t", message_id="<a@x>"))
        self.write_state(models.StateRecord("personal", "INBOX", "2", "no", "t"))
        loaded = state.load_state(self.skill)
        self.assertEqual(loaded[0].message_id, "<a@x>")
        self.assertIsNone(loaded[1].message_id)
        self.assertNotIn("message_id", (self.skill / "state.jsonl").read_text().splitlines()[1])

    def test_rejects_non_string_message_id(self):
        (self.skill / "state.jsonl").write_text(
            json.dumps({"account": "a", "folder": "f", "envelope_id": "1", "decision": "no",
                        "evaluated_at": "t", "message_id": 5}) + "\n"
        )
        with self.assertRaisesRegex(scan_mail.StateError, "message_id"):
            state.load_state(self.skill)

    def test_moved_message_is_excluded_by_message_id(self):
        self.write_state(models.StateRecord("personal", "INBOX", "52614", "yes", "t", message_id="<okta@x>"))
        result, _ = self.scan(
            {"proj": [self.envelope("proj", "32")]},
            {("proj", "32"): "Message-ID: <okta@x>\nSubject: Re: Opportunity\n\nBody"},
        )
        self.assertEqual(result.candidate_count, 0)
        self.assertEqual(result.excluded_count, 1)
        self.assertEqual(result.excluded[0].envelope_id, "32")
        self.assertIn("INBOX:52614", result.excluded[0].reason)
        self.assertIn("moved", result.excluded[0].reason)

    def test_different_message_id_stays_a_candidate(self):
        self.write_state(models.StateRecord("personal", "INBOX", "1", "yes", "t", message_id="<okta@x>"))
        result, _ = self.scan(
            {"proj": [self.envelope("proj", "32")]},
            {("proj", "32"): "Message-ID: <other@x>\nSubject: Re: Opportunity\n\nBody"},
        )
        self.assertEqual(result.candidate_count, 1)
        self.assertIsNone(result.candidates[0].message)

    def test_dedupe_read_is_not_attached_unless_messages_requested(self):
        self.write_state(models.StateRecord("personal", "INBOX", "1", "yes", "t", message_id="<okta@x>"))
        env = {"proj": [self.envelope("proj", "32")]}
        raw = {("proj", "32"): "Message-ID: <other@x>\n\nBody"}
        without, _ = self.scan(env, raw)
        with_messages, _ = self.scan(env, raw, include_messages=True)
        self.assertIsNone(without.candidates[0].message)
        self.assertIsNotNone(with_messages.candidates[0].message)

    def test_no_message_reads_when_state_has_no_message_ids(self):
        self.write_state(models.StateRecord("personal", "INBOX", "1", "no", "t"))
        result, read_mock = self.scan(
            {"proj": [self.envelope("proj", "32")]}, {("proj", "32"): "Subject: s\n\nBody"}
        )
        read_mock.assert_not_called()
        self.assertEqual(result.candidate_count, 1)

    def test_unreadable_message_stays_a_candidate(self):
        self.write_state(models.StateRecord("personal", "INBOX", "1", "yes", "t", message_id="<okta@x>"))
        with (
            mock.patch.object(scan_mail, "himalaya_envelope_list",
                              side_effect=lambda *a, **k: [self.envelope("proj", "32")] if a[2] == "proj" else []),
            mock.patch.object(scan_mail, "himalaya_message_read",
                              side_effect=scan_mail.CommandError("boom")),
        ):
            result = scan_mail.scan_candidates(self.skill)
        self.assertEqual(result.candidate_count, 1)

    def test_same_message_id_in_another_account_is_not_a_duplicate(self):
        self.write_state(models.StateRecord("other", "INBOX", "1", "yes", "t", message_id="<okta@x>"))
        result, _ = self.scan(
            {"proj": [self.envelope("proj", "32")]},
            {("proj", "32"): "Message-ID: <okta@x>\n\nBody"},
        )
        self.assertEqual(result.candidate_count, 1)

    def test_finalize_records_message_ids_and_reports_missing(self):
        decisions = self.skill / "decisions.json"
        decisions.write_text(json.dumps([
            {"account": "personal", "folder": "INBOX", "envelope_id": "1", "decision": "yes"},
            {"account": "personal", "folder": "INBOX", "envelope_id": "2", "decision": "no"},
            {"account": "personal", "folder": "INBOX", "envelope_id": "3", "decision": "no"},
        ]))

        def read(account, folder, message_id):
            if message_id == "3":
                raise scan_mail.CommandError("gone")
            text = "Message-ID: <m1@x>\n\nB" if message_id == "1" else "Subject: no id\n\nB"
            return models.Message(account, folder, message_id, text)

        out = io.StringIO()
        with mock.patch.object(scan_mail, "himalaya_message_read", side_effect=read), redirect_stdout(out):
            code = scan_mail.main(["finalize", "--skill-dir", str(self.skill), "--decisions", str(decisions)])
        self.assertEqual(code, 0)
        records = state.load_state(self.skill)
        self.assertEqual([r.message_id for r in records], ["<m1@x>", None, None])
        self.assertEqual(
            json.loads(out.getvalue())["message_id_missing"],
            ["personal/INBOX:2", "personal/INBOX:3"],
        )

    def test_skill_move_records_message_id(self):
        (self.skill / "config.toml").write_text(
            (self.skill / "config.toml").read_text() + '\nproject_folder = "proj"\n'
        )
        decisions = self.skill / "decisions.json"
        decisions.write_text(json.dumps(
            [{"account": "personal", "folder": "INBOX", "envelope_id": "52614", "decision": "yes"}]
        ))
        raw = "Message-ID: <okta@x>\nSubject: Okta decline\n\nBody"
        with (
            mock.patch.object(mail_move, "himalaya_folder_list", return_value=["INBOX", "proj"]),
            mock.patch.object(mail_move, "himalaya_message_move"),
            mock.patch.object(mail_move, "himalaya_message_read",
                              side_effect=lambda a, f, i: models.Message(a, f, i, raw)),
            mock.patch.object(mail_move, "himalaya_envelope_list",
                              return_value=[self.envelope("proj", "32", "Okta decline")]),
        ):
            mail_move.move_approved(self.skill, decisions, None, True)
        record = state.load_state(self.skill)[0]
        self.assertEqual(record.message_id, "<okta@x>")
        self.assertEqual(record.moved_from, "INBOX:52614")


class RawExportBodyTests(unittest.TestCase):
    MULTIPART = (
        "Received: from mx.example.com by host; spam-score=0\r\n"
        "From: A <a@example.com>\r\n"
        "Subject: FINAL letter\r\n"
        "MIME-Version: 1.0\r\n"
        'Content-Type: multipart/mixed; boundary="outer"\r\n'
        "\r\n"
        "--outer\r\n"
        'Content-Type: multipart/alternative; boundary="inner"\r\n'
        "\r\n"
        "--inner\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        "Please see the attached.\r\n"
        "--inner\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        "\r\n"
        "<html><body><p>HTML ONLY MARKER</p></body></html>\r\n"
        "--inner--\r\n"
        "--outer\r\n"
        'Content-Type: application/pdf; name="FINAL.pdf"\r\n'
        'Content-Disposition: attachment; filename="FINAL.pdf"\r\n'
        "Content-Transfer-Encoding: base64\r\n"
        "\r\n"
        "QkFTRTY0REFUQQ==\r\n"
        "--outer--\r\n"
    )

    def candidate(self, text: str) -> models.Candidate:
        envelope = models.Envelope(
            account="personal", folder="INBOX", id="1", flags=[],
            subject="FINAL letter", from_addr=None, to_addrs=[],
            date="2026-05-07T20:05:12Z", has_attachment=True,
        )
        return models.Candidate(
            envelope=envelope,
            message=models.Message("personal", "INBOX", "1", text),
            message_error=None,
            thread_context=[],
        )

    def test_multipart_keeps_only_plain_text_and_lists_attachments(self) -> None:
        content = raw_export.raw_message_text(self.candidate(self.MULTIPART))

        self.assertIn("Please see the attached.", content)
        self.assertIn("Attachments not included: FINAL.pdf (", content)
        self.assertNotIn("HTML ONLY MARKER", content)
        self.assertNotIn("QkFTRTY0", content)
        self.assertNotIn("spam-score", content)
        self.assertNotIn("\r", content)

    def test_html_only_message_body_is_converted_to_text(self) -> None:
        html_only = (
            "From: A <a@example.com>\r\nMIME-Version: 1.0\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
            "<html><head><style>p { color: red; }</style></head><body>"
            "<p>Hi team,</p><p>See the <a href=3D\"https://example.com/ts\">term=\r\n"
            " sheet</a> &amp; notes.<br>Thanks&nbsp;all</p>"
            "<ul><li>One</li><li>Two</li></ul><script>track()</script>"
            "</body></html>\r\n"
        )
        content = raw_export.raw_message_text(self.candidate(html_only))

        self.assertIn(
            "Hi team,\n\nSee the term sheet (https://example.com/ts) & notes.\n"
            "Thanks all\n\n- One\n- Two",
            content,
        )
        self.assertNotIn("<p>", content)
        self.assertNotIn("color: red", content)
        self.assertNotIn("track()", content)
        self.assertNotIn("no readable", content)
        self.assertIn("Body source: text/html\n", content)
        self.assertIn(raw_export.HTML_MARKER + "\n\nHi team,", content)

    def test_plain_text_body_is_not_marked_as_converted(self) -> None:
        message = (
            "From: A <a@example.com>\r\nMIME-Version: 1.0\r\n"
            'Content-Type: multipart/alternative; boundary="b"\r\n\r\n'
            "--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nPLAIN BODY\r\n"
            "--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            "<div>HTML BODY</div>\r\n--b--\r\n"
        )
        content = raw_export.raw_message_text(self.candidate(message))

        self.assertIn("Body source: text/plain\n", content)
        self.assertIn("PLAIN BODY", content)
        self.assertNotIn("HTML BODY", content)
        self.assertNotIn(raw_export.HTML_MARKER, content)

    def test_html_body_with_inline_image_lists_the_image(self) -> None:
        message = (
            "From: A <a@example.com>\r\nMIME-Version: 1.0\r\n"
            'Content-Type: multipart/related; boundary="r"\r\n\r\n'
            "--r\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            '<p>Chart below.</p><img src="cid:chart1"><p>Thanks</p>\r\n'
            "--r\r\nContent-Type: image/png\r\nContent-ID: <chart1>\r\n"
            "Content-Transfer-Encoding: base64\r\n\r\n"
            "iVBORw0KGgoAAAANSUhEUg==\r\n"
            "--r\r\nContent-Type: image/jpeg; name=\"logo.jpg\"\r\n"
            'Content-Disposition: inline; filename="logo.jpg"\r\n'
            "Content-ID: <logo>\r\nContent-Transfer-Encoding: base64\r\n\r\n"
            "/9j/4AAQSkZJRg==\r\n--r--\r\n"
        )
        content = raw_export.raw_message_text(self.candidate(message))

        self.assertIn("Body source: text/html\n", content)
        self.assertIn("Chart below.\n\nThanks", content)
        self.assertIn(
            "Attachments not included: image/png (16 B); logo.jpg (10 B)", content
        )
        self.assertNotIn("iVBORw0KGgo", content)
        self.assertNotIn("/9j/4AAQ", content)
        self.assertNotIn("cid:", content)

    def test_empty_plain_part_falls_back_to_html(self) -> None:
        message = (
            "From: A <a@example.com>\r\nMIME-Version: 1.0\r\n"
            'Content-Type: multipart/alternative; boundary="b"\r\n\r\n'
            "--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n\r\n"
            "--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            "<div>HTML BODY MARKER</div>\r\n--b--\r\n"
        )
        content = raw_export.raw_message_text(self.candidate(message))

        self.assertIn("HTML BODY MARKER", content)

    def test_message_without_text_body_is_reported(self) -> None:
        message = (
            "From: A <a@example.com>\r\nMIME-Version: 1.0\r\n"
            "Content-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n\r\n"
            "iVBORw0KGgo=\r\n"
        )
        content = raw_export.raw_message_text(self.candidate(message))

        self.assertIn("no readable text/plain or text/html body", content)
        self.assertIn("Body source: none\n", content)
        self.assertNotIn("iVBORw0KGgo", content)

    def test_normalized_thread_subject_strips_gateway_tags(self) -> None:
        self.assertEqual(
            thread_context.normalized_thread_subject("Re: [EXT] FINAL Engagement Letter"),
            thread_context.normalized_thread_subject("FINAL Engagement Letter"),
        )
        self.assertEqual(
            thread_context.normalized_thread_subject("[EXT] Re: [SPAM] Hello"),
            "hello",
        )
        self.assertEqual(
            thread_context.normalized_thread_subject("Q3 [draft] plan"),
            "q3 [draft] plan",
        )


class OpenAmbiguousTests(unittest.TestCase):
    def record(self, envelope_id, decision, at, message_id=None, folder="INBOX"):
        return models.StateRecord(
            account="personal", folder=folder, envelope_id=envelope_id,
            decision=decision, evaluated_at=at, message_id=message_id,
        )

    def envelope(self, envelope_id, subject="Subject", date="2026-11-23T10:00:00Z"):
        return models.Envelope(
            account="personal", folder="INBOX", id=envelope_id, flags=[],
            subject=subject, from_addr=models.Address(name="Sender", addr="s@x.com"),
            to_addrs=[], date=date, has_attachment=False,
        )

    def skill_dir(self, tmp, records, last_scan="2026-12-10T12:00:00Z"):
        skill_dir = Path(tmp) / "skill"
        skill_dir.mkdir()
        (skill_dir / "config.toml").write_text(
            "\n".join([
                "lookback_days = 30",
                f'raw_output_dir = "{Path(tmp) / "raw"}"',
                'accounts = ["personal"]',
                'folders = ["INBOX"]',
                "max_messages_per_folder = 5",
                "max_thread_context_messages = 3",
            ]),
            encoding="utf-8",
        )
        state.append_state_records(skill_dir, records)
        (skill_dir / "last_scan.txt").write_text(last_scan + "\n", encoding="utf-8")
        return skill_dir

    def test_latest_decision_wins_and_moved_copy_settles(self) -> None:
        records = [
            self.record("1", "ambiguous", "2026-11-23T10:00:00Z"),
            self.record("2", "ambiguous", "2026-11-23T10:00:00Z", message_id="<b@x>"),
            self.record("3", "ambiguous", "2026-11-23T10:00:00Z", message_id="<c@x>"),
            self.record("1", "no", "2026-11-24T10:00:00Z"),
            # message 2 was moved and decided under its new envelope ID
            self.record("70", "yes", "2026-11-25T10:00:00Z", message_id="<b@x>",
                        folder="Project"),
            # a "no" that came before the ambiguous record does not settle it
            self.record("4", "no", "2026-11-20T10:00:00Z", message_id="<d@x>"),
            self.record("5", "ambiguous", "2026-11-26T10:00:00Z", message_id="<d@x>"),
        ]

        open_ids = [r.envelope_id for r in state.open_ambiguous_records(records)]

        self.assertEqual(open_ids, ["3", "5"])

    def test_scan_still_excludes_open_ambiguous_messages(self) -> None:
        records = [self.record("3", "ambiguous", "2026-11-23T10:00:00Z")]
        envelopes = [self.envelope("3"), self.envelope("9")]
        self.assertEqual(
            [e.id for e in state.filter_new_envelopes(envelopes, records)], ["9"]
        )

    def test_open_command_lists_items_with_envelope_details_and_age(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = self.skill_dir(tmp, [
                self.record("3", "ambiguous", "2026-11-23T10:00:00Z", message_id="<c@x>"),
                self.record("8", "ambiguous", "2026-12-02T10:00:00Z"),
            ])
            with mock.patch.object(
                scan_mail, "himalaya_envelope_list",
                return_value=[self.envelope("3", subject="Quarterly update")],
            ) as envelope_list:
                result = scan_mail.open_ambiguous_items(
                    skill_dir, now=datetime(2026, 12, 10, 12, tzinfo=UTC)
                )

        self.assertEqual(result["open_count"], 2)
        first, second = result["open"]
        self.assertEqual(first["envelope_id"], "3")
        self.assertEqual(first["age_days"], 17)
        self.assertEqual(first["subject"], "Quarterly update")
        self.assertEqual(first["from_addr"]["addr"], "s@x.com")
        self.assertTrue(first["envelope_found"])
        self.assertEqual(second["envelope_id"], "8")
        self.assertFalse(second["envelope_found"])
        envelope_list.assert_called_once()  # one listing per folder
        self.assertEqual(envelope_list.call_args.kwargs["window_days"], 30)

    def test_open_command_reports_lookup_errors_without_failing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = self.skill_dir(tmp, [
                self.record("3", "ambiguous", "2026-11-23T10:00:00Z"),
            ])
            with mock.patch.object(
                scan_mail, "himalaya_envelope_list",
                side_effect=scan_mail.CommandError("folder unavailable"),
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    code = scan_mail.main(["open", "--skill-dir", str(skill_dir)])

        self.assertEqual(code, 0)
        item = json.loads(output.getvalue())["open"][0]
        self.assertFalse(item["envelope_found"])
        self.assertIn("folder unavailable", item["lookup_error"])

    def test_export_widens_to_lookback_for_a_late_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = self.skill_dir(tmp, [])
            decisions = Path(tmp) / "decisions.json"
            decisions.write_text(json.dumps([{
                "account": "personal", "folder": "INBOX",
                "envelope_id": "3", "decision": "yes",
            }]), encoding="utf-8")
            old = self.envelope("3", subject="Resolved late")
            recent = self.envelope("9", date="2026-12-10T09:00:00Z")

            def list_envelopes(config, account, folder, window_days=None, page_size=None):
                return [recent, old] if window_days == 30 else [recent]

            with (
                mock.patch.object(scan_mail, "himalaya_envelope_list",
                                  side_effect=list_envelopes),
                mock.patch.object(scan_mail, "himalaya_message_read",
                                  return_value=models.Message("personal", "INBOX", "3",
                                                              "Subject: x\n\nLate body")),
            ):
                results = scan_mail.export_approved(skill_dir, decisions)
            content = Path(results[0].path).read_text(encoding="utf-8")

        self.assertIn("Late body", content)

    def test_export_explains_a_message_outside_the_lookback_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = self.skill_dir(tmp, [])
            decisions = Path(tmp) / "decisions.json"
            decisions.write_text(json.dumps([{
                "account": "personal", "folder": "INBOX",
                "envelope_id": "gone", "decision": "yes",
            }]), encoding="utf-8")
            with mock.patch.object(scan_mail, "himalaya_envelope_list", return_value=[]):
                with self.assertRaises(scan_mail.RawWriteError) as raised:
                    scan_mail.export_approved(skill_dir, decisions)

        self.assertIn("30-day lookback window", str(raised.exception))



class ScanMessagePreviewTests(unittest.TestCase):
    """scan --include-messages returns decoded headers and body, not raw source."""

    ROUTING = (
        "Received: from mx.example.com by host; spam-score=0\r\n"
        "DKIM-Signature: v=1; a=rsa-sha256; d=example.com; b=SIGNATURE\r\n"
        "X-MS-Exchange-Organization-Noise: routing\r\n"
    )
    HEADERS = (
        "From: =?utf-8?q?Ren=C3=A9e_Sender?= <sender@example.com>\r\n"
        "To: Reader <reader@example.com>\r\n"
        "Cc: Copy <copy@example.com>\r\n"
        "Date: Fri, 11 Dec 2026 09:00:00 +0000\r\n"
        "Subject: =?utf-8?b?UXVhcnRlcmx5IHVwZGF0ZSDigJQgZHJhZnQ=?=\r\n"
        "Message-ID: <abc123@example.com>\r\n"
        "MIME-Version: 1.0\r\n"
    )
    QUOTED_PRINTABLE = (
        ROUTING + HEADERS
        + "Content-Type: text/plain; charset=utf-8\r\n"
        "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
        "Caf=C3=A9 meeting moved to Tuesday. The new budget is =E2=82=AC40k and=\r\n"
        " this line was soft-wrapped.\r\n"
    )
    BASE64 = (
        HEADERS
        + 'Content-Type: multipart/mixed; boundary="outer"\r\n\r\n'
        "--outer\r\n"
        'Content-Type: multipart/alternative; boundary="inner"\r\n\r\n'
        "--inner\r\n"
        "Content-Type: text/plain; charset=iso-8859-1\r\n"
        "Content-Transfer-Encoding: base64\r\n\r\n"
        "TGEgcul1bmlvbiBlc3QgY29uZmlybellLg==\r\n"
        "--inner\r\n"
        "Content-Type: text/html; charset=utf-8\r\n\r\n"
        "<p>HTML ALTERNATIVE</p>\r\n"
        "--inner--\r\n"
        "--outer\r\n"
        'Content-Type: application/pdf; name="Term Sheet.pdf"\r\n'
        'Content-Disposition: attachment; filename="Term Sheet.pdf"\r\n'
        "Content-Transfer-Encoding: base64\r\n\r\n"
        "QkFTRTY0REFUQQ==\r\n"
        "--outer--\r\n"
    )
    HTML_ONLY = (
        HEADERS
        + "Content-Type: text/html; charset=utf-8\r\n"
        "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
        "<html><head><style>p { color: red; }</style></head><body>"
        "<p>Hi team,</p><p>See the <a href=3D\"https://example.com/ts\">term=\r\n"
        " sheet</a> &amp; notes.</p></body></html>\r\n"
    )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.skill = Path(self.temp.name)
        self.write_config()

    def tearDown(self):
        self.temp.cleanup()

    def write_config(self, extra: str = "") -> None:
        (self.skill / "config.toml").write_text(
            "\n".join(
                [
                    "lookback_days = 14",
                    'raw_output_dir = "raw/"',
                    'accounts = ["personal"]',
                    'folders = ["INBOX"]',
                    "max_messages_per_folder = 5",
                    "max_thread_context_messages = 3",
                    extra,
                ]
            )
        )

    def envelope(self, eid: str) -> models.Envelope:
        return models.Envelope(
            account="personal", folder="INBOX", id=eid, flags=[], subject=f"m{eid}",
            from_addr=None, to_addrs=[], date=None, has_attachment=False,
        )

    def run_scan(self, raw_by_id: dict[str, str], *flags: str) -> dict:
        envelopes = [self.envelope(eid) for eid in raw_by_id]

        def read(account, folder, message_id):
            return models.Message(account, folder, message_id, raw_by_id[message_id])

        out = io.StringIO()
        with (
            mock.patch.object(scan_mail, "himalaya_envelope_list", return_value=envelopes),
            mock.patch.object(scan_mail, "himalaya_message_read", side_effect=read),
            redirect_stdout(out),
        ):
            code = scan_mail.main(["scan", "--skill-dir", str(self.skill), *flags])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        return {c["envelope"]["id"]: c["message"] for c in data["candidates"]}

    def test_quoted_printable_plain_text_is_decoded(self):
        message = self.run_scan({"1": self.QUOTED_PRINTABLE}, "--include-messages")["1"]

        self.assertEqual(
            message["body_text"],
            "Café meeting moved to Tuesday. The new budget is €40k and this line "
            "was soft-wrapped.",
        )
        self.assertEqual(message["body_source"], "text/plain")
        self.assertFalse(message["body_truncated"])
        self.assertIsNone(message["body_note"])
        self.assertEqual(
            message["headers"],
            {
                "From": "Renée Sender <sender@example.com>",
                "To": "Reader <reader@example.com>",
                "Cc": "Copy <copy@example.com>",
                "Date": "Fri, 11 Dec 2026 09:00:00 +0000",
                "Subject": "Quarterly update — draft",
                "Message-ID": "<abc123@example.com>",
            },
        )
        self.assertNotIn("text", message)
        self.assertNotIn("spam-score", json.dumps(message))
        self.assertNotIn("DKIM", json.dumps(message))

    def test_base64_multipart_prefers_plain_part_and_lists_attachments(self):
        message = self.run_scan({"1": self.BASE64}, "--include-messages")["1"]

        self.assertEqual(message["body_text"], "La réunion est confirmée.")
        self.assertEqual(message["body_source"], "text/plain")
        self.assertEqual(message["attachments"], [{"name": "Term Sheet.pdf", "size": 10}])
        self.assertNotIn("QkFTRTY0", json.dumps(message))

    def test_html_only_message_uses_export_rendering(self):
        message = self.run_scan({"1": self.HTML_ONLY}, "--include-messages")["1"]

        self.assertEqual(message["body_source"], "text/html")
        expected, _, _ = raw_export.extract_body_text(self.HTML_ONLY)
        self.assertEqual(message["body_text"], expected)
        self.assertIn("Hi team,", message["body_text"])
        self.assertIn("term sheet (https://example.com/ts) & notes.", message["body_text"])
        self.assertNotIn("color: red", message["body_text"])
        self.assertNotIn("<p>", message["body_text"])

    def test_body_is_trimmed_to_preview_chars(self):
        self.write_config("[scan]\npreview_chars = 20")
        raw = self.HEADERS + "Content-Type: text/plain\r\n\r\n" + "x" * 50 + "\r\n"
        message = self.run_scan({"1": raw}, "--include-messages")["1"]

        self.assertTrue(message["body_truncated"])
        self.assertEqual(message["body_chars"], 50)
        self.assertTrue(message["body_text"].startswith("x" * 20 + "\n\n[Truncated:"))
        self.assertNotIn("x" * 21, message["body_text"])
        self.assertIn("20 of 50 characters", message["body_text"])

    def test_preview_chars_defaults_to_4000(self):
        self.assertEqual(scan_mail.load_config(self.skill).preview_chars, 4000)
        raw = self.HEADERS + "Content-Type: text/plain\r\n\r\n" + "y" * 4000 + "\r\n"
        message = self.run_scan({"1": raw}, "--include-messages")["1"]
        self.assertFalse(message["body_truncated"])
        self.assertEqual(len(message["body_text"]), 4000)

    def test_invalid_preview_chars_is_a_config_error(self):
        self.write_config("[scan]\npreview_chars = 0")
        with self.assertRaisesRegex(scan_mail.ConfigError, "preview_chars"):
            scan_mail.load_config(self.skill)

    def test_include_raw_adds_raw_source(self):
        without = self.run_scan({"1": self.QUOTED_PRINTABLE}, "--include-messages")["1"]
        with_raw = self.run_scan(
            {"1": self.QUOTED_PRINTABLE}, "--include-messages", "--include-raw"
        )["1"]
        raw_only = self.run_scan({"1": self.QUOTED_PRINTABLE}, "--include-raw")["1"]

        self.assertNotIn("text", without)
        self.assertEqual(with_raw["text"], self.QUOTED_PRINTABLE)
        self.assertIn("body_text", with_raw)
        self.assertEqual(raw_only["text"], self.QUOTED_PRINTABLE)

    def test_scan_without_include_messages_has_no_message(self):
        messages = self.run_scan({"1": self.QUOTED_PRINTABLE})
        self.assertIsNone(messages["1"])

    def test_bad_part_falls_back_to_empty_body_with_note(self):
        with mock.patch.object(
            raw_export, "part_text", side_effect=ValueError("broken part")
        ):
            message = self.run_scan({"1": self.QUOTED_PRINTABLE}, "--include-messages")["1"]

        self.assertEqual(message["body_text"], "")
        self.assertEqual(message["body_source"], "none")
        self.assertIn("broken part", message["body_note"])
        self.assertEqual(message["headers"]["Message-ID"], "<abc123@example.com>")

    def test_undecodable_message_never_crashes_the_scan(self):
        with mock.patch.object(
            raw_export, "extract_body_parts", side_effect=RuntimeError("parser exploded")
        ):
            message = self.run_scan({"1": self.QUOTED_PRINTABLE}, "--include-messages")["1"]

        self.assertEqual(message["body_text"], "")
        self.assertIn("parser exploded", message["body_note"])

    def test_unknown_charset_still_decodes(self):
        raw = (
            self.HEADERS
            + "Content-Type: text/plain; charset=x-unknown-charset\r\n"
            "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
            "Plain words=20here\r\n"
        )
        message = self.run_scan({"1": raw}, "--include-messages")["1"]
        self.assertEqual(message["body_text"], "Plain words here")

    def test_export_still_uses_the_raw_source(self):
        candidate = models.Candidate(
            envelope=self.envelope("1"),
            message=models.Message("personal", "INBOX", "1", self.QUOTED_PRINTABLE),
            message_error=None,
            thread_context=[],
        )
        content = raw_export.raw_message_text(candidate)
        self.assertIn("Café meeting moved to Tuesday.", content)


if __name__ == "__main__":
    unittest.main()
