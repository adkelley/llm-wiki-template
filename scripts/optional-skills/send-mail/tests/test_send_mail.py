import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import send_mail


class PrepareTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        state_env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state_env.start()
        self.addCleanup(state_env.stop)
        self.drafts = self.root / "state/llm-wiki/send-mail/drafts"
        body = self.root / "body.txt"
        body.write_text("Café details", encoding="utf-8")
        self.args = [
            "prepare", "--account", "example", "--to", "buyer@example.com",
            "--subject", "Details", "--body-file", str(body),
        ]
        mock_run = patch.object(send_mail.subprocess, "run", autospec=True)
        self.run_command = mock_run.start()
        self.addCleanup(mock_run.stop)

    def test_repeated_flags_and_utf8_body(self):
        floor_plan = self.root / "Floor Plan.pdf"
        photos = self.root / "photos.zip"
        floor_plan.touch()
        photos.touch()
        extra = [
            "--cc", "advisor@example.com", "--cc", "counsel@example.com",
            "--attach", str(floor_plan), "--attach", str(photos),
        ]
        composed = EmailMessage()
        composed["From"] = "sales@example.com"
        composed["To"] = "buyer@example.com"
        composed["Cc"] = "advisor@example.com, counsel@example.com"
        composed["Subject"] = "Details"
        composed.set_content("Café details\n-- \nSales team")
        composed.add_attachment(b"PDF payload", maintype="application", subtype="pdf",
                                filename=floor_plan.name)
        composed.add_attachment(b"ZIP payload", maintype="application", subtype="zip",
                                filename=photos.name)
        self.run_command.return_value.stdout = composed.as_bytes()
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(send_mail.main(self.args + extra), 0)
        *preview, id_line = output.getvalue().rstrip("\n").splitlines()
        self.assertEqual(preview, [
            "From: sales@example.com", "To: buyer@example.com",
            "Cc: advisor@example.com, counsel@example.com", "Subject: Details",
            "Attachments: Floor Plan.pdf, photos.zip", "", "Café details", "-- ",
            "Sales team", "",
        ])
        self.assertRegex(id_line, r"^Draft ID: [0-9a-f]{32}$")
        draft_id = id_line.removeprefix("Draft ID: ")
        saved = self.drafts / draft_id
        message = saved / f"{draft_id}.eml"
        metadata_file = saved / "metadata.json"
        draft = self.run_command.return_value.stdout
        self.assertEqual(message.read_bytes(), draft)
        metadata = json.loads(metadata_file.read_bytes())
        self.assertEqual(metadata["hash"], hashlib.sha256(draft).hexdigest())
        self.assertEqual(metadata["account"], "example")
        self.assertEqual(metadata["status"], "prepared")
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o700)
        for file in (message, metadata_file):
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.run_command.assert_called_once_with(
            ["himalaya", "message", "compose", "--account", "example",
             "--to", "buyer@example.com", "--subject", "Details", *extra],
            input="Café details".encode("utf-8"), capture_output=True, check=True,
        )

    def test_bcc_is_passed_to_compose_and_previewed(self):
        composed = EmailMessage()
        composed["From"] = "sales@example.com"
        composed["To"] = "buyer@example.com"
        composed["Bcc"] = "hidden@example.com"
        composed["Subject"] = "Details"
        composed.set_content("Hello")
        self.run_command.return_value.stdout = composed.as_bytes()
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(send_mail.main(self.args + ["--bcc", "hidden@example.com"]), 0)
        self.assertIn("Bcc: hidden@example.com", output.getvalue().splitlines())
        self.assertEqual(
            self.run_command.call_args.args[0][-2:], ["--bcc", "hidden@example.com"]
        )

    def test_invalid_bcc_stops_before_compose(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            send_mail.main(self.args + ["--bcc", "a@example.com,b@example.com"])
        self.run_command.assert_not_called()

    def test_failed_metadata_write_removes_only_incomplete_draft(self):
        previous = send_mail.save_draft(b"First draft", account="example", path=self.drafts)
        self.run_command.return_value.stdout = b"From: a@example.com\r\nTo: b@example.com\r\n\r\nSecond draft"
        with patch.object(send_mail.json, "dump", side_effect=OSError("disk full")):
            with redirect_stderr(io.StringIO()) as error, redirect_stdout(io.StringIO()) as output:
                self.assertEqual(send_mail.main(self.args), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("disk full", error.getvalue())
        self.assertEqual(list(self.drafts.iterdir()), [self.drafts / previous])
        self.assertEqual((self.drafts / previous / f"{previous}.eml").read_bytes(), b"First draft")

    def test_accepted_send_uses_exact_bytes_once(self):
        draft = b"Subject: Example\r\n\r\nBody\r\n"
        key = send_mail.save_draft(draft, account="example", path=self.drafts)
        with redirect_stdout(io.StringIO()) as output:
            for _ in range(2):
                self.assertEqual(send_mail.main(["send", "--draft", key, "--confirm"]), 0)
        self.run_command.assert_called_once_with(
            ["himalaya", "message", "send", "--account", "example"], input=draft,
            capture_output=True, check=True, timeout=120,
        )
        self.assertIn("already accepted", output.getvalue())
        self.assertFalse((self.drafts / key / f"{key}.eml").exists())

    def test_batch_sends_individual_snapshots(self):
        recipients = ["first@example.com", "second@example.com"]
        for recipient in recipients:
            message = EmailMessage()
            message["From"] = "sender@example.com"
            message["To"] = recipient
            message.set_content("Please see the attachment.")
            message.add_attachment(b"original PDF", maintype="application", subtype="pdf",
                                   filename="Plan.pdf")
            key = send_mail.save_draft(message.as_bytes(), account="example", path=self.drafts)
            with redirect_stdout(io.StringIO()):
                send_mail.send_draft(key)
        self.assertEqual(self.run_command.call_count, 2)
        for call, recipient in zip(self.run_command.call_args_list, recipients):
            delivered = send_mail.BytesParser(policy=send_mail.policy.default).parsebytes(call.kwargs["input"])
            self.assertEqual(str(delivered["To"]), recipient)
            self.assertEqual(next(delivered.iter_attachments()).get_payload(decode=True), b"original PDF")

    def test_concurrent_send_submits_once(self):
        key = send_mail.save_draft(b"reviewed bytes", account="example", path=self.drafts)
        started = threading.Event()
        finish = threading.Event()

        def transport(*args, **kwargs):
            started.set()
            self.assertTrue(finish.wait(5))

        self.run_command.side_effect = transport
        with ThreadPoolExecutor(max_workers=1) as executor, redirect_stdout(io.StringIO()):
            first = executor.submit(send_mail.send_draft, key)
            try:
                self.assertTrue(started.wait(5))
                with self.assertRaisesRegex(send_mail.SendMailError, "in progress"):
                    send_mail.send_draft(key)
            finally:
                finish.set()
            first.result()
        self.run_command.assert_called_once()

    def test_requires_confirmation_before_transport(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            send_mail.main(["send", "--draft", "example"])
        self.assertEqual(error.exception.code, 2)
        self.run_command.assert_not_called()

    def test_missing_executable_allows_retry(self):
        key = send_mail.save_draft(b"message", account="example", path=self.drafts)
        self.run_command.side_effect = FileNotFoundError("himalaya missing")
        with self.assertRaisesRegex(send_mail.SendMailError, "Could not start"):
            send_mail.send_draft(key)
        self.assertFalse((self.drafts / key / "send.claim").exists())

    def test_timeout_blocks_resubmission(self):
        key = send_mail.save_draft(b"message", account="example", path=self.drafts)
        self.run_command.side_effect = subprocess.TimeoutExpired("himalaya", 120)
        with redirect_stderr(io.StringIO()) as error:
            for _ in range(2):
                self.assertEqual(send_mail.main(["send", "--draft", key, "--confirm"]), 1)
        self.assertIn("unknown", error.getvalue())
        self.run_command.assert_called_once()

    def test_tampered_message_is_rejected(self):
        draft = b"message"
        key = send_mail.save_draft(draft, account="example", path=self.drafts)
        (self.drafts / key / f"{key}.eml").write_bytes(draft + b"changed")
        with redirect_stderr(io.StringIO()) as error:
            self.assertNotEqual(send_mail.main(["send", "--draft", key, "--confirm"]), 0)
        self.assertIn("integrity", error.getvalue())
        self.run_command.assert_not_called()

    def test_invalid_id_rejected_before_path_lookup(self):
        with patch.object(send_mail, "drafts_root") as root:
            with self.assertRaisesRegex(send_mail.SendMailError, "Invalid draft ID"):
                send_mail.load_draft("../example")
            root.assert_not_called()

    def test_draft_can_only_be_claimed_once(self):
        draft = b"Subject: Example\r\n\r\nBody\r\n"
        key = send_mail.save_draft(draft, account="example", path=self.drafts)
        directory = self.drafts / key
        send_mail.claim_draft(directory)
        self.assertEqual(stat.S_IMODE((directory / "send.claim").stat().st_mode), 0o600)
        with self.assertRaisesRegex(send_mail.SendMailError, "already started"):
            send_mail.claim_draft(directory)
        self.assertEqual((directory / f"{key}.eml").read_bytes(), draft)

    def test_invalid_draft_metadata(self):
        draft = b"message"
        key = send_mail.save_draft(draft, account="example", path=self.drafts)
        path = self.drafts / key / "metadata.json"
        valid = json.loads(path.read_bytes())
        for metadata, diagnostic in [
            ([], "invalid metadata"),
            ({}, "account"),
            (dict(valid, account="  "), "account"),
            (dict(valid, account=42), "account"),
            (dict(valid, status="sent"), "not ready"),
            (dict(valid, hash=None), "integrity"),
        ]:
            with self.subTest(metadata=metadata):
                path.write_text(json.dumps(metadata), encoding="utf-8")
                with self.assertRaisesRegex(send_mail.SendMailError, diagnostic):
                    send_mail.load_draft(key)

    def test_state_home_fallback(self):
        with patch.object(Path, "home", return_value=self.root):
            for value in (None, "", "relative"):
                with self.subTest(value=value), patch.dict(os.environ):
                    if value is None:
                        os.environ.pop("XDG_STATE_HOME", None)
                    else:
                        os.environ["XDG_STATE_HOME"] = value
                    self.assertEqual(
                        send_mail.drafts_root(), self.root / ".local/state/llm-wiki/send-mail/drafts",
                    )

    def test_optional_lists_default_to_empty(self):
        args = send_mail.build_parser().parse_args(self.args)
        self.assertEqual(args.cc, [])
        self.assertEqual(args.attach, [])

    def test_invalid_cc_stops_before_compose(self):
        for value in ("first@example.com,second@example.com", "a@example.com\nBcc: x@example.com"):
            with self.subTest(value=value), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                send_mail.main(self.args + ["--cc", value])
            self.assertEqual(error.exception.code, 2)
        self.run_command.assert_not_called()

    def test_compose_diagnostics(self):
        cases = [
            (b"unknown account", b"", "unknown account"),
            (b"", b"credential lookup failed", "credential lookup failed"),
            (b"", b"", "status 1"),
        ]
        for stdout, stderr, expected in cases:
            with self.subTest(expected=expected):
                self.run_command.side_effect = subprocess.CalledProcessError(
                    1, ["himalaya"], output=stdout, stderr=stderr,
                )
                with redirect_stderr(io.StringIO()) as diagnostic:
                    self.assertEqual(send_mail.main(self.args), 1)
                self.assertIn(expected, diagnostic.getvalue())


if __name__ == "__main__":
    unittest.main()
