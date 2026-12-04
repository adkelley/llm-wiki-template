from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "ingest_guard.py"


class VersionHintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "raw" / "Targets").mkdir(parents=True)
        (self.root / ".llm-wiki").mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def write(self, rel: str, content: str) -> None:
        (self.root / "raw" / rel).write_text(content)

    def run_guard(self, *args: str) -> dict:
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            cwd=self.root, text=True, capture_output=True, check=True,
        )
        return json.loads(result.stdout)

    def audit(self) -> dict[str, dict]:
        report = self.run_guard("audit")
        return {Path(f["source_path"]).name: f for f in report["files"]}

    def test_new_file_flags_ingested_earlier_version(self):
        self.write("Targets/Buyer List v0.xlsx", "one")
        self.run_guard("record", "raw/Targets/Buyer List v0.xlsx")
        self.write("Targets/Buyer List v10.xlsx", "two")
        files = self.audit()
        self.assertEqual(files["Buyer List v0.xlsx"]["status"], "known")
        self.assertNotIn("possible_version_of", files["Buyer List v0.xlsx"])
        self.assertEqual(
            files["Buyer List v10.xlsx"]["possible_version_of"],
            ["raw/Targets/Buyer List v0.xlsx"],
        )

    def test_unrelated_file_gets_no_hint(self):
        self.write("Targets/Buyer List v0.xlsx", "one")
        self.run_guard("record", "raw/Targets/Buyer List v0.xlsx")
        self.write("Targets/Forecast.xlsx", "three")
        entry = self.audit()["Forecast.xlsx"]
        self.assertNotIn("possible_version_of", entry)
        self.assertNotIn("version_peers", entry)

    def test_different_extension_is_not_a_version(self):
        self.write("Report v1.pdf", "one")
        self.run_guard("record", "raw/Report v1.pdf")
        self.write("Report v2.xlsx", "two")
        self.assertNotIn("possible_version_of", self.audit()["Report v2.xlsx"])

    def test_new_files_group_as_peers(self):
        self.write("Forecast v4.xlsx", "a")
        self.write("Forecast v5.xlsx", "b")
        files = self.audit()
        self.assertEqual(files["Forecast v4.xlsx"]["version_peers"], ["raw/Forecast v5.xlsx"])
        self.assertEqual(files["Forecast v5.xlsx"]["version_peers"], ["raw/Forecast v4.xlsx"])
        self.assertNotIn("possible_version_of", files["Forecast v4.xlsx"])


class RecordExpectHashTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "raw").mkdir()
        (self.root / ".llm-wiki").mkdir()
        self.file = self.root / "raw" / "Buyer List.txt"
        self.file.write_text("first")

    def guard(self, *args: str) -> tuple[int, dict]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            cwd=self.root, text=True, capture_output=True,
        )
        return result.returncode, json.loads(result.stdout)

    def manifest_lines(self) -> list[str]:
        path = self.root / ".llm-wiki" / "ingest-manifest.jsonl"
        return path.read_text().splitlines() if path.exists() else []

    def checked_hash(self) -> str:
        code, out = self.guard("check", "raw/Buyer List.txt")
        self.assertEqual(code, 0)
        return out["candidate"]["byte_sha256"]

    def test_matching_hash_records(self):
        code, out = self.guard(
            "record", "raw/Buyer List.txt", "--expect-sha256", self.checked_hash()
        )
        self.assertEqual(code, 0)
        self.assertEqual(out["decision"], "ingest")
        self.assertEqual(len(self.manifest_lines()), 1)

    def test_changed_file_is_not_recorded(self):
        expected = self.checked_hash()
        self.file.write_text("edited after check")
        code, out = self.guard(
            "record", "raw/Buyer List.txt", "--expect-sha256", expected
        )
        self.assertEqual(code, 1)
        self.assertEqual(out["status"], "changed_since_check")
        self.assertEqual(out["expected_sha256"], expected)
        self.assertNotEqual(out["actual_sha256"], expected)
        self.assertEqual(self.manifest_lines(), [])

    def test_uppercase_expected_hash_is_accepted(self):
        code, _ = self.guard(
            "record", "raw/Buyer List.txt", "--expect-sha256",
            self.checked_hash().upper(),
        )
        self.assertEqual(code, 0)

    def test_record_without_flag_still_works(self):
        code, _ = self.guard("record", "raw/Buyer List.txt")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.manifest_lines()), 1)


if __name__ == "__main__":
    unittest.main()
