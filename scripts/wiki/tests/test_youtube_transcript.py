from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import youtube_transcript as yt  # noqa: E402


class HintTests(unittest.TestCase):
    def test_not_available_gets_hint(self):
        message = "ERROR: [youtube] abc: This video is not available"
        self.assertIn("EJS", yt.with_yt_dlp_hint(message))
        self.assertTrue(yt.with_yt_dlp_hint(message).startswith(message))

    def test_challenge_and_po_token_get_hint(self):
        for text in (
            "n challenge solving failed: Some formats may be missing",
            "subtitles require a PO Token which was not provided",
        ):
            self.assertIn("EJS", yt.with_yt_dlp_hint(text))

    def test_unrelated_error_is_unchanged(self):
        message = "ERROR: Unable to download webpage: timed out"
        self.assertEqual(yt.with_yt_dlp_hint(message), message)


class FindVttTests(unittest.TestCase):
    def make(self, names):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name in names:
            (Path(temp.name) / name).write_text("WEBVTT\n")
        return Path(temp.name)

    def test_prefers_exact_language(self):
        directory = self.make(["subs.en-US.vtt", "subs.en-orig.vtt", "subs.en.vtt"])
        self.assertEqual(yt.find_vtt_file(directory, "en").name, "subs.en.vtt")

    def test_falls_back_to_variant(self):
        directory = self.make(["subs.en-US.vtt"])
        self.assertEqual(yt.find_vtt_file(directory, "en").name, "subs.en-US.vtt")

    def test_no_file_raises(self):
        with self.assertRaises(yt.TranscriptError):
            yt.find_vtt_file(self.make([]), "en")


class SubprocessFailureTests(unittest.TestCase):
    def failed(self, stderr):
        return mock.Mock(returncode=1, stderr=stderr, stdout="")

    def test_metadata_failure_includes_hint_and_flags(self):
        err = "ERROR: [youtube] x: This video is not available"
        with mock.patch.object(yt.subprocess, "run", return_value=self.failed(err)) as run:
            with self.assertRaises(yt.TranscriptError) as ctx:
                yt.fetch_metadata("yt-dlp", "https://youtu.be/x")
        self.assertIn("EJS", str(ctx.exception))
        args = run.call_args[0][0]
        self.assertIn("--no-playlist", args)
        self.assertIn("--no-update", args)

    def test_subtitle_failure_includes_hint(self):
        err = "n challenge solving failed"
        with mock.patch.object(yt.subprocess, "run", return_value=self.failed(err)):
            with self.assertRaises(yt.TranscriptError) as ctx:
                yt.download_vtt("yt-dlp", "u", Path("."), "en", "vtt")
        self.assertIn("EJS", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
