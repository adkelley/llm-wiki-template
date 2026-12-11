"""Tests for the ingest-google-drive helper (drive_track.py)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

SKILL = Path(__file__).resolve().parents[1]
SCRIPT = SKILL / "drive_track.py"

HAVE_OPENPYXL = importlib.util.find_spec("openpyxl") is not None

DOC_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-"
SHEET_ID = "1ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210-_"
RW_ID = "1ReadWriteDoc000000000000000000000000000"


class DriveTrackBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wiki = Path(self.temp.name) / "wiki-root"
        (self.wiki / "raw").mkdir(parents=True)
        (self.wiki / "scripts" / "wiki").mkdir(parents=True)
        (self.wiki / "wiki" / "sources").mkdir(parents=True)
        self.base = self.wiki / ".llm-wiki" / "google-drive"
        self.base.mkdir(parents=True)
        self.write_config(f"""
            [[files]]
            id = "https://docs.google.com/document/d/{DOC_ID}/edit?usp=sharing"
            name = "Project brief"

            [[files]]
            id = "{SHEET_ID}"
            name = "Buyer tracker"
            access = "read"
            sheets = ["Buyers"]
            header_row = 2
            key_columns = ["ID"]
            label_columns = ["Company"]
            watch_columns = ["Status", "Owner"]

            [[files]]
            id = "{RW_ID}"
            name = "Shared notes"
            access = "read-write"
        """)

    # helpers -------------------------------------------------------------

    def write_config(self, text: str) -> None:
        (self.base / "config.toml").write_text(textwrap.dedent(text))

    def run_cli(self, *args: str, cwd: Path | None = None) -> tuple[int, dict]:
        command = [sys.executable, str(SCRIPT), *args]
        if cwd is None:
            command[2:2] = ["--wiki", str(self.wiki)]
        proc = subprocess.run(command, capture_output=True, text=True, cwd=cwd)
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            self.fail(f"not JSON: {proc.stdout!r} {proc.stderr!r}")
        return proc.returncode, payload

    def page(self, name: str = "summary-brief") -> str:
        path = self.wiki / "wiki" / "sources" / f"{name}.md"
        path.write_text("---\ntype: source\n---\n")
        return f"wiki/sources/{name}.md"

    def text_file(self, name: str, text: str) -> str:
        path = Path(self.temp.name) / name
        path.write_text(textwrap.dedent(text))
        return str(path)

    def record(self, file_id, modified, page, action="summarized", *content):
        return self.run_cli("record", "--file-id", file_id, "--modified-time", modified,
                            "--page", page, "--action", action, *content)



class DriveTrackTest(DriveTrackBase):
    # list / seen / record --------------------------------------------------

    def test_list_reports_tracked_files(self):
        code, out = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertTrue(out["configured"])
        by_id = {f["id"]: f for f in out["files"]}
        self.assertEqual(by_id[DOC_ID]["access"], "read")  # missing access means read
        self.assertEqual(by_id[RW_ID]["access"], "read-write")
        self.assertIsNone(by_id[SHEET_ID]["last_modified_time"])

    def test_list_without_config_is_not_configured(self):
        (self.base / "config.toml").unlink()
        code, out = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertFalse(out["configured"])
        self.assertEqual(out["files"], [])

    def test_seen_changed_then_unchanged_after_record(self):
        code, out = self.run_cli("seen", "--file-id", DOC_ID, "--modified-time", "T1")
        self.assertEqual(code, 0)
        self.assertTrue(out["changed"])
        self.assertIsNone(out["last_modified_time"])

        text = self.text_file("doc.md", "# Brief\n\nHello.\n")
        code, out = self.record(DOC_ID, "T1", self.page(), "summarized", "--text", text)
        self.assertEqual(code, 0, out)

        _, out = self.run_cli("seen", "--file-id", DOC_ID, "--modified-time", "T1")
        self.assertFalse(out["changed"])
        self.assertEqual(out["last_modified_time"], "T1")
        self.assertEqual(out["page"], "wiki/sources/summary-brief.md")
        _, out = self.run_cli("seen", "--file-id", DOC_ID, "--modified-time", "T2")
        self.assertTrue(out["changed"])

    def test_seen_uses_state_without_cache(self):
        text = self.text_file("doc.md", "Hello.\n")
        self.record(DOC_ID, "T1", self.page(), "summarized", "--text", text)
        for path in (self.base / "cache").iterdir():
            path.unlink()
        _, out = self.run_cli("seen", "--file-id", DOC_ID, "--modified-time", "T1")
        self.assertFalse(out["changed"])

    def test_record_appends_state_and_writes_cache(self):
        page = self.page()
        first = self.text_file("one.md", "One.\n")
        second = self.text_file("two.md", "Two.\n")
        self.record(DOC_ID, "T1", page, "summarized", "--text", first)
        code, out = self.record(DOC_ID, "T2", page, "updated", "--text", second)
        self.assertEqual(code, 0, out)
        lines = (self.base / "state.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        last = json.loads(lines[-1])
        self.assertEqual((last["file_id"], last["modified_time"], last["action"], last["page"]),
                         (DOC_ID, "T2", "updated", page))
        self.assertEqual((self.base / "cache" / f"{DOC_ID}.txt").read_text(), "Two.\n")

    def test_record_requires_written_page(self):
        text = self.text_file("doc.md", "Hello.\n")
        code, out = self.record(DOC_ID, "T1", "wiki/sources/missing.md", "summarized",
                                "--text", text)
        self.assertEqual(code, 1)
        self.assertIn("does not exist", out["error"])
        self.assertFalse((self.base / "state.jsonl").exists())

    def test_record_deprecated_needs_no_content(self):
        page = self.page()
        self.record(DOC_ID, "T1", page, "summarized", "--text", self.text_file("d.md", "x\n"))
        code, out = self.run_cli("record", "--file-id", DOC_ID, "--page", page,
                                 "--action", "deprecated")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["recorded"]["modified_time"], "T1")

    def test_untracked_file_is_an_error(self):
        code, out = self.run_cli("seen", "--file-id", "1NotTracked", "--modified-time", "T")
        self.assertEqual(code, 1)
        self.assertIn("not tracked", out["error"])

    # IDs and URLs ------------------------------------------------------------

    def test_url_or_bare_id_accepted(self):
        page = self.page()
        self.record(DOC_ID, "T1", page, "summarized", "--text", self.text_file("d.md", "x\n"))
        for ref in (DOC_ID,
                    f"https://docs.google.com/document/d/{DOC_ID}/edit#heading=h.1",
                    f"https://docs.google.com/document/u/0/d/{DOC_ID}/edit",
                    f"https://drive.google.com/file/d/{DOC_ID}/view?usp=drive_link",
                    f"https://drive.google.com/open?id={DOC_ID}",
                    f"https://docs.google.com/spreadsheets/d/{DOC_ID}/edit#gid=0",
                    f"https://docs.google.com/presentation/d/{DOC_ID}/edit"):
            code, out = self.run_cli("seen", "--file-id", ref, "--modified-time", "T1")
            self.assertEqual(code, 0, (ref, out))
            self.assertEqual(out["file_id"], DOC_ID)
            self.assertFalse(out["changed"], ref)

    def test_folder_and_foreign_links_rejected(self):
        for ref in ("https://drive.google.com/drive/folders/1Folder123",
                    "https://example.com/d/abc", "Buyer tracker"):
            code, out = self.run_cli("access", "--file-id", ref, "--action", "read")
            self.assertEqual(code, 1, ref)
            self.assertFalse(out["ok"])

    # config validation -------------------------------------------------------

    def test_unknown_access_value_is_an_error(self):
        self.write_config(f'[[files]]\nid = "{DOC_ID}"\naccess = "admin"\n')
        code, out = self.run_cli("list")
        self.assertEqual(code, 1)
        self.assertIn("access", out["error"])

    def test_unknown_key_and_duplicate_are_errors(self):
        self.write_config(f'[[files]]\nid = "{DOC_ID}"\nwatch_column = ["Status"]\n')
        code, out = self.run_cli("list")
        self.assertEqual(code, 1)
        self.assertIn("watch_column", out["error"])
        self.write_config(f'[[files]]\nid = "{DOC_ID}"\n\n[[files]]\n'
                          f'id = "https://drive.google.com/file/d/{DOC_ID}/view"\n')
        code, out = self.run_cli("list")
        self.assertEqual(code, 1)
        self.assertIn("twice", out["error"])

    # access ------------------------------------------------------------------

    def access(self, file_id, action):
        return self.run_cli("access", "--file-id", file_id, "--action", action)

    def test_access_matrix(self):
        cases = [
            (DOC_ID, "read", True),      # access missing -> read
            (DOC_ID, "write", False),
            (SHEET_ID, "read", True),
            (SHEET_ID, "write", False),  # access = "read"
            (RW_ID, "read", True),
            (RW_ID, "write", True),      # access = "read-write"
            ("1UnknownFile", "read", False),
            ("1UnknownFile", "write", False),
        ]
        for action in ("delete", "trash", "share", "move", "rename", "copy", "create",
                       "permissions", "restore"):
            cases.append((RW_ID, action, False))
            cases.append((DOC_ID, action, False))
        for file_id, action, allowed in cases:
            code, out = self.access(file_id, action)
            self.assertEqual(out["allowed"], allowed, (file_id, action, out))
            self.assertEqual(code, 0 if allowed else 3, (file_id, action))
            self.assertTrue(out["reason"])

    def test_access_accepts_url(self):
        code, out = self.access(f"https://docs.google.com/document/d/{RW_ID}/edit", "WRITE")
        self.assertEqual((code, out["allowed"]), (0, True))

    # text compare ------------------------------------------------------------

    def test_text_compare_baseline_without_cache(self):
        text = self.text_file("doc.md", "# Brief\n\nHello.\n")
        code, out = self.run_cli("compare", "--file-id", DOC_ID, "--modified-time", "T1",
                                 "--text", text)
        self.assertEqual(code, 0, out)
        self.assertTrue(out["baseline"])
        self.assertEqual(out["changes"], [])
        self.assertFalse((self.base / "cache").exists())  # compare never saves

    def test_text_compare_sections(self):
        old = self.text_file("old.md", """\
            # Plan

            Launch in March with
            two partners.

            ## Risks

            Supplier delay.

            ## Budget

            Ten thousand.
        """)
        new = self.text_file("new.md", """\
            # Plan

            Launch in   March with two partners.

            ## Risks

            Supplier delay and staffing.

            ## Timeline

            Beta in May.
        """)
        self.record(DOC_ID, "T1", self.page(), "summarized", "--text", old)
        code, out = self.run_cli("compare", "--file-id", DOC_ID, "--modified-time", "T2",
                                 "--text", new)
        self.assertEqual(code, 0, out)
        self.assertFalse(out["baseline"])
        self.assertEqual(out["previous_modified_time"], "T1")
        changes = out["changes"]
        # Re-wrapped paragraph with extra spaces is not a change.
        self.assertFalse(any("Launch" in json.dumps(c) for c in changes), changes)
        changed = [c for c in changes if c["change"] == "changed"]
        self.assertIn({"change": "changed", "section": "Risks", "old": "Supplier delay.",
                       "new": "Supplier delay and staffing."}, changed)
        texts = {(c["change"], c.get("text") or c.get("new")) for c in changes}
        self.assertTrue(any("Timeline" in t for _, t in texts), changes)
        self.assertTrue(any("Budget" in json.dumps(c) for c in changes), changes)
        self.assertGreaterEqual(out["summary"]["changed"], 1)

    def test_text_compare_added_and_removed(self):
        old = self.text_file("old.md", "Alpha.\n\nBeta.\n\nGamma.\n")
        new = self.text_file("new.md", "Alpha.\n\nGamma.\n\nDelta.\n")
        self.record(DOC_ID, "T1", self.page(), "summarized", "--text", old)
        _, out = self.run_cli("compare", "--file-id", DOC_ID, "--modified-time", "T2",
                              "--text", new)
        self.assertIn({"change": "removed", "section": "", "text": "Beta."}, out["changes"])
        self.assertIn({"change": "added", "section": "", "text": "Delta."}, out["changes"])
        self.assertEqual(out["summary"], {"added": 1, "removed": 1, "changed": 0})

    def test_text_compare_whitespace_only_is_unchanged(self):
        old = self.text_file("old.md", "# Title\n\nOne two\nthree.\n")
        new = self.text_file("new.md", "#  Title  \n\n\n  One   two three.  \n\n")
        self.record(DOC_ID, "T1", self.page(), "summarized", "--text", old)
        _, out = self.run_cli("compare", "--file-id", DOC_ID, "--modified-time", "T2",
                              "--text", new)
        self.assertEqual(out["changes"], [])

    def test_finds_wiki_root_from_cwd(self):
        code, out = self.run_cli("list", cwd=self.wiki / "wiki")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out["files"]), 3)


@unittest.skipUnless(HAVE_OPENPYXL, "openpyxl not installed")
class DriveTrackXlsxTest(DriveTrackBase):
    """Spreadsheet compare."""

    def workbook(self, name: str, header: list, rows: list[list]) -> str:
        import openpyxl

        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Buyers"
        sheet.append(["Buyer tracker - updated weekly"])  # title row above the header
        sheet.append(header)
        for row in rows:
            sheet.append(row)
        other = book.create_sheet("Notes")
        other.append(["ignored"])
        path = Path(self.temp.name) / name
        book.save(path)
        return str(path)

    def test_xlsx_baseline_then_changes(self):
        header = ["ID", "Company", "Status", "Owner", "Notes"]
        old = self.workbook("old.xlsx", header, [
            [1, "Acme", "Contacted", "Sam", "first call"],
            [2, "Beta", "New", "Lee", ""],
            [3, "Gamma", "New", "Kim", ""],
        ])
        # Header cells with stray spaces still match; Notes is not watched.
        new = self.workbook("new.xlsx", ["ID ", "Company", " Status", "Owner ", "Notes"], [
            [1, "Acme", "Meeting", "Sam", "second call"],
            [2, "Beta Corp", "New", "Lee", "renamed"],
            [4, "Delta", "New", "Sam", ""],
        ])
        code, out = self.run_cli("compare", "--file-id", SHEET_ID, "--modified-time", "T1",
                                 "--xlsx", old)
        self.assertEqual(code, 0, out)
        self.assertTrue(out["baseline"])
        self.assertEqual(out["rows"], {"Buyers": 3})

        code, out = self.record(SHEET_ID, "T1", self.page("summary-buyer-tracker"),
                                "summarized", "--xlsx", old)
        self.assertEqual(code, 0, out)
        self.assertTrue((self.base / "cache" / f"{SHEET_ID}.json").is_file())

        code, out = self.run_cli("compare", "--file-id", SHEET_ID, "--modified-time", "T2",
                                 "--xlsx", new)
        self.assertEqual(code, 0, out)
        self.assertFalse(out["baseline"])
        changes = out["changes"]
        self.assertIn({"sheet": "Buyers", "row": "Acme", "change": "changed",
                       "column": "Status", "old": "Contacted", "new": "Meeting"}, changes)
        self.assertIn({"sheet": "Buyers", "row": "Delta", "change": "added"}, changes)
        self.assertIn({"sheet": "Buyers", "row": "Gamma", "change": "removed"}, changes)
        # Keyed on ID: a renamed company is the same row, and Notes is not watched.
        self.assertFalse(any(c["row"] in ("Beta", "Beta Corp") for c in changes), changes)
        self.assertFalse(any(c.get("column") == "Notes" for c in changes), changes)
        self.assertEqual(out["summary"], {"added": 1, "removed": 1, "changed": 1})

    def test_xlsx_label_fallback_and_missing_column_warning(self):
        self.write_config(f"""
            [[files]]
            id = "{SHEET_ID}"
            sheets = ["Buyers"]
            header_row = 2
            key_columns = ["Company ID"]
            label_columns = ["Company"]
            watch_columns = ["Status", "Owner", "Region"]
        """)
        header = ["Company", "Status", "Owner"]
        old = self.workbook("old.xlsx", header, [["Acme", "New", "Sam"]])
        new = self.workbook("new.xlsx", header, [["Acme", "New", "Lee"]])
        self.record(SHEET_ID, "T1", self.page(), "summarized", "--xlsx", old)
        _, out = self.run_cli("compare", "--file-id", SHEET_ID, "--modified-time", "T2",
                              "--xlsx", new)
        self.assertEqual(out["changes"], [{"sheet": "Buyers", "row": "Acme", "change": "changed",
                                           "column": "Owner", "old": "Sam", "new": "Lee"}])
        self.assertTrue(any("Region" in w for w in out["warnings"]), out)

    def test_xlsx_accepts_base64_and_json_content(self):
        import base64

        path = Path(self.workbook("saved.xlsx", ["ID", "Company", "Status"], [[1, "Acme", "New"]]))
        encoded = base64.encodebytes(path.read_bytes()).decode()  # wrapped lines
        b64 = Path(self.temp.name) / "download.b64"
        b64.write_text(encoded)
        reply = Path(self.temp.name) / "download.json"
        reply.write_text(json.dumps({"id": SHEET_ID, "content": encoded}))
        for given in (path, b64, reply):
            code, out = self.run_cli("compare", "--file-id", SHEET_ID, "--modified-time", "T1",
                                     "--xlsx", str(given))
            self.assertEqual(code, 0, (given.name, out))
            self.assertEqual(out["rows"], {"Buyers": 1}, given.name)

    def test_xlsx_connector_stub_and_non_workbook_are_explained(self):
        stub = Path(self.temp.name) / "reply.json"
        stub.write_text(json.dumps({"id": SHEET_ID, "content": "(file sent separately)"}))
        code, out = self.run_cli("compare", "--file-id", SHEET_ID, "--modified-time", "T1",
                                 "--xlsx", str(stub))
        self.assertEqual(code, 1, out)
        self.assertIn("connector's reply, not the workbook", out["error"])
        text = Path(self.temp.name) / "notes.txt"
        text.write_text("Status: all good\n")
        code, out = self.run_cli("compare", "--file-id", SHEET_ID, "--modified-time", "T1",
                                 "--xlsx", str(text))
        self.assertEqual(code, 1, out)
        self.assertIn("not an .xlsx workbook", out["error"])

    def test_xlsx_missing_sheet_is_an_error(self):
        self.write_config(f'[[files]]\nid = "{SHEET_ID}"\nsheets = ["Nope"]\n')
        old = self.workbook("old.xlsx", ["ID"], [[1]])
        code, out = self.run_cli("compare", "--file-id", SHEET_ID, "--modified-time", "T1",
                                 "--xlsx", old)
        self.assertEqual(code, 1)
        self.assertIn("Nope", out["error"])


if __name__ == "__main__":
    unittest.main()
