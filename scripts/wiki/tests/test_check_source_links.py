from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "check_source_links.py"


class CheckSourceLinksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "raw").mkdir()
        (self.root / "wiki" / "sources").mkdir(parents=True)

    def raw(self, rel: str, content: str = "x") -> None:
        path = self.root / "raw" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def page(self, name: str, frontmatter: str) -> None:
        text = f"---\n{frontmatter}\n---\n\nBody\n"
        (self.root / "wiki" / "sources" / name).write_text(text)

    def run_check(self) -> tuple[int, dict]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--root", str(self.root)],
            text=True, capture_output=True,
        )
        return result.returncode, json.loads(result.stdout)

    def test_resolving_links_pass(self):
        self.raw("Budget.xlsx")
        self.raw("Budget.pdf")
        self.page(
            "a.md",
            'source_file: "[[raw/Budget.xlsx]]"\n'
            "renditions:\n"
            '  - "[[raw/Budget.pdf]]"\n'
            "source_type: report",
        )
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["pages_checked"], 1)

    def test_missing_source_file_is_reported(self):
        self.page("a.md", 'source_file: "[[raw/Finance/Gone.xlsx]]"')
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            out["problems"],
            [{
                "page": "wiki/sources/a.md",
                "field": "source_file",
                "link": "[[raw/Finance/Gone.xlsx]]",
                "problem": "missing_file",
            }],
        )

    def test_only_the_missing_rendition_is_reported(self):
        self.raw("a.md")
        self.page(
            "a.md",
            'source_file: "[[raw/a.md]]"\n'
            "renditions:\n"
            '  - "[[raw/a.pdf]]"\n'
            '  - "[[raw/a.md]]"\n'
            "confidence: high",
        )
        _, out = self.run_check()
        self.assertEqual([p["link"] for p in out["problems"]], ["[[raw/a.pdf]]"])
        self.assertEqual(out["problems"][0]["field"], "renditions")

    def test_inline_renditions_list(self):
        self.page("a.md", 'renditions: ["[[raw/x.pdf]]", "[[raw/y.pptx]]"]')
        _, out = self.run_check()
        renditions = [p for p in out["problems"] if p["field"] == "renditions"]
        self.assertEqual(len(renditions), 2)

    def test_alias_heading_and_missing_extension_resolve(self):
        self.raw("note.md")
        self.page("a.md", 'source_file: "[[raw/note#Intro|Note]]"')
        self.page("b.md", 'source_file: "[[raw/note]]"')
        code, _ = self.run_check()
        self.assertEqual(code, 0)

    def test_symlinked_folder_resolves_and_broken_one_does_not(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "t.md").write_text("x")
        (self.root / "raw" / "Linked").symlink_to(outside)
        (self.root / "raw" / "Broken").symlink_to(self.root / "nowhere")
        self.page("a.md", 'source_file: "[[raw/Linked/t.md]]"')
        self.page("b.md", 'source_file: "[[raw/Broken/t.md]]"')
        _, out = self.run_check()
        self.assertEqual([p["page"] for p in out["problems"]], ["wiki/sources/b.md"])

    def test_plain_path_and_non_raw_link_are_flagged(self):
        self.page("a.md", "source_file: raw/a.md")
        self.page("b.md", 'source_file: "[[wiki/index]]"')
        _, out = self.run_check()
        kinds = {p["page"]: p["problem"] for p in out["problems"]}
        self.assertEqual(kinds["wiki/sources/a.md"], "not_a_wikilink")
        self.assertEqual(kinds["wiki/sources/b.md"], "not_under_raw")

    def test_known_missing_file_is_counted_not_reported(self):
        self.page("a.md", 'source_file: "[[raw/Finance/Gone.xlsx]]"\n'
                          "source_file_missing: 2026-12-04\nstatus: superseded")
        self.page("b.md", 'source_file: "[[raw/Finance/AlsoGone.xlsx]]"')
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(out["known_missing"], 1)
        self.assertEqual(
            [(p["page"], p["problem"]) for p in out["problems"]],
            [("wiki/sources/b.md", "missing_file")],
        )

    def test_only_known_missing_files_pass(self):
        self.page("a.md", 'source_file: "[[raw/Gone.xlsx]]"\n'
                          'source_file_missing: "2026-12-04"')
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["known_missing"], 1)

    def test_flag_on_a_file_that_exists_is_stale(self):
        self.raw("Archive/Budget v53.xlsx")
        self.page("a.md", 'source_file: "[[raw/Archive/Budget v53.xlsx]]"\n'
                          "source_file_missing: 2026-12-04")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(out["known_missing"], 0)
        self.assertEqual(out["problems"][0]["problem"], "missing_flag_stale")

    def test_unparseable_missing_date_is_reported(self):
        self.page("a.md", 'source_file: "[[raw/Gone.xlsx]]"\n'
                          "source_file_missing: last week")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(out["known_missing"], 0)
        self.assertEqual(
            [(p["field"], p["problem"]) for p in out["problems"]],
            [("source_file_missing", "invalid_missing_date")],
        )

    def test_flag_does_not_cover_renditions(self):
        self.page("a.md", 'source_file: "[[raw/Gone.xlsx]]"\n'
                          "source_file_missing: 2026-12-04\n"
                          "renditions:\n  - \"[[raw/Gone.pdf]]\"")
        _, out = self.run_check()
        self.assertEqual(
            [(p["field"], p["problem"]) for p in out["problems"]],
            [("renditions", "missing_file")],
        )

    def test_flag_without_source_file_is_reported(self):
        self.page("a.md", "source_file_missing: 2026-12-04")
        _, out = self.run_check()
        self.assertEqual(out["problems"][0]["problem"], "missing_flag_without_source_file")

    def test_file_names_with_hash_and_brackets_resolve(self):
        self.raw("Notes #3 [draft].pdf")
        self.raw("Q#4 plan.xlsx")
        self.raw("deck [final].pptx")
        self.page("a.md", 'source_file: "[[raw/Notes #3 [draft].pdf]]"\n'
                          'renditions: ["[[raw/deck [final].pptx]]", "[[raw/Q#4 plan.xlsx]]"]')
        self.page("b.md", 'source_file: "[[raw/Q#4 plan.xlsx|Q4 plan]]"\n'
                          "renditions:\n  - \"[[raw/deck [final].pptx]]\"")
        code, out = self.run_check()
        self.assertEqual(out["problems"], [])
        self.assertEqual(code, 0)

    def test_heading_anchor_on_a_name_containing_hash_resolves(self):
        self.raw("F/Plan #2.md")
        self.page("a.md", 'source_file: "[[raw/F/Plan #2.md#Heading]]"')
        self.page("b.md", 'source_file: "[[raw/F/Plan #2#Heading]]"')
        self.page("c.md", 'source_file: "[[raw/F/Plan #3.md#Heading]]"')
        _, out = self.run_check()
        self.assertEqual([p["page"] for p in out["problems"]], ["wiki/sources/c.md"])

    def test_missing_file_with_brackets_reports_full_link(self):
        self.page("a.md", 'source_file: "[[raw/Gone [v2].pdf]]"')
        _, out = self.run_check()
        self.assertEqual(out["problems"][0]["problem"], "missing_file")
        self.assertEqual(out["problems"][0]["link"], "[[raw/Gone [v2].pdf]]")

    def test_drive_source_url_page_passes(self):
        self.page("a.md", 'source_url: "https://docs.google.com/spreadsheets/d/abc123/edit"\n'
                          'drive_file_id: "abc123"\n'
                          "source_modified: 2026-12-11T17:30:00Z\n"
                          "status: active")
        self.page("b.md", "source_url: https://example.com/post # a web page")
        code, out = self.run_check()
        self.assertEqual(out["problems"], [])
        self.assertEqual(code, 0)

    def test_page_with_no_source_is_reported(self):
        self.page("a.md", "type: source\nsource_type: report")
        self.page("b.md", 'source_url: ""\nstatus: active')
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            [(p["page"], p["problem"]) for p in out["problems"]],
            [("wiki/sources/a.md", "no_source"), ("wiki/sources/b.md", "no_source")],
        )

    def test_plain_source_file_is_not_also_no_source(self):
        self.page("a.md", "source_file: raw/a.md")
        _, out = self.run_check()
        self.assertEqual([p["problem"] for p in out["problems"]], ["not_a_wikilink"])

    def test_drive_url_without_file_id_is_reported(self):
        url = "https://drive.google.com/file/d/xyz/view"
        self.page("a.md", f'source_url: "{url}"')
        self.page("b.md", "source_url: https://docs.google.com/document/d/q/edit")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            out["problems"][0],
            {"page": "wiki/sources/a.md", "field": "source_url", "link": url,
             "problem": "missing_drive_file_id"},
        )
        self.assertEqual(
            [p["problem"] for p in out["problems"]],
            ["missing_drive_file_id", "missing_drive_file_id"],
        )

    def test_two_active_pages_for_one_drive_file_are_reported(self):
        url = 'source_url: "https://docs.google.com/document/d/abc/edit"\n'
        self.page("a.md", url + 'drive_file_id: "abc"\nstatus: active')
        self.page("b.md", url + "drive_file_id: abc")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            [(p["page"], p["field"], p["link"], p["problem"]) for p in out["problems"]],
            [("wiki/sources/a.md", "drive_file_id", "abc", "duplicate_active_drive_file"),
             ("wiki/sources/b.md", "drive_file_id", "abc", "duplicate_active_drive_file")],
        )

    def test_superseded_and_deprecated_drive_pages_do_not_count(self):
        url = 'source_url: "https://docs.google.com/document/d/abc/edit"\n'
        self.page("a.md", url + 'drive_file_id: "abc"\nstatus: superseded\n'
                          'superseded_by:\n  - "[[summary-c]]"')
        self.page("b.md", url + 'drive_file_id: "abc"\nstatus: deprecated')
        self.page("c.md", url + 'drive_file_id: "abc"\nstatus: active # current')
        code, out = self.run_check()
        self.assertEqual(out["problems"], [])
        self.assertEqual(code, 0)

    def test_page_without_frontmatter_is_skipped(self):
        (self.root / "wiki" / "sources" / "plain.md").write_text("no frontmatter\n")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["pages_checked"], 1)

    def test_missing_sources_dir_is_an_error(self):
        (self.root / "wiki" / "sources").rmdir()
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--root", str(self.root)],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
