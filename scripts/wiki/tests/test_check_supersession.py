from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "check_supersession.py"


class CheckSupersessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "wiki" / "sources").mkdir(parents=True)

    def source(self, name: str, frontmatter: str = "", body: str = "Body\n") -> None:
        path = self.root / "wiki" / "sources" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntype: source\n{frontmatter}\n---\n\n{body}")

    def other(self, rel: str, frontmatter: str = "type: synthesis") -> None:
        path = self.root / "wiki" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\n{frontmatter}\n---\n\nBody\n")

    def superseded(self, name: str, target: str, body: str | None = None, extra: str = "") -> None:
        if body is None:
            body = f"> Superseded by [[{target}]].\n\nBody\n"
        self.source(
            name,
            f'status: superseded\nsuperseded_by:\n  - "[[{target}]]"\n{extra}',
            body,
        )

    def run_check(self, *extra: str) -> tuple[int, dict]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--root", str(self.root), *extra],
            text=True, capture_output=True,
        )
        return result.returncode, json.loads(result.stdout)

    def codes(self, findings: list[dict]) -> list[tuple[str, str]]:
        return sorted((item["page"].split("/")[-1], item["problem"]) for item in findings)

    # --- clean cases -------------------------------------------------------

    def test_wiki_without_the_fields_is_clean(self):
        self.source("a.md", "status: active")
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["pages_checked"], 2)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["warnings"], [])

    def test_valid_pair_is_clean(self):
        self.superseded("summary-v4.md", "summary-v5")
        self.source("summary-v5.md", "status: active")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "ok")

    def test_chain_ending_at_active_page_is_clean(self):
        self.superseded("a.md", "b")
        self.superseded("b.md", "c")
        self.source("c.md")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)

    def test_status_comment_is_ignored(self):
        self.source("a.md", "status: active  # active | superseded")
        code, out = self.run_check()
        self.assertEqual(code, 0)

    def test_empty_superseded_by_on_active_page_is_clean(self):
        self.source("a.md", "status: active\nsuperseded_by: []")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)

    # --- errors ------------------------------------------------------------

    def test_superseded_without_field(self):
        self.source("a.md", "status: superseded")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(out["status"], "problems")
        self.assertEqual(
            self.codes(out["errors"]), [("a.md", "superseded_without_successor")]
        )

    def test_field_without_superseded_status(self):
        self.source("a.md", 'superseded_by:\n  - "[[b]]"')
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            self.codes(out["errors"]), [("a.md", "successor_without_superseded_status")]
        )

    def test_field_on_explicitly_active_page(self):
        self.source("a.md", 'status: active\nsuperseded_by:\n  - "[[b]]"')
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(
            self.codes(out["errors"]), [("a.md", "successor_without_superseded_status")]
        )

    def test_deprecated_source_with_note_is_clean(self):
        self.source(
            "a.md",
            "status: deprecated  # retired, not replaced",
            "> **Deprecated 2026-10-21.** Created in error.\n\nBody\n",
        )
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["status"], "ok")

    def test_deprecated_source_without_note_warns(self):
        self.source("a.md", "status: deprecated")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "warnings")
        self.assertEqual(self.codes(out["warnings"]), [("a.md", "deprecated_note_missing")])

    def test_deprecated_note_needs_no_link_and_ignores_case(self):
        self.source("a.md", "status: deprecated", "> deprecated: withdrawn by sender\n")
        code, out = self.run_check()
        self.assertEqual(out["warnings"], [])

    def test_unrelated_blockquote_does_not_satisfy_deprecated_note(self):
        self.source("a.md", "status: deprecated", "> Some quoted passage.\n")
        code, out = self.run_check()
        self.assertEqual(self.codes(out["warnings"]), [("a.md", "deprecated_note_missing")])

    def test_deprecated_source_cannot_have_a_successor(self):
        self.source("a.md", 'status: deprecated\nsuperseded_by:\n  - "[[b]]"')
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            self.codes(out["errors"]), [("a.md", "successor_without_superseded_status")]
        )

    def test_chain_ending_at_deprecated_page_is_dangling(self):
        self.superseded("a.md", "b")
        self.source("b.md", "status: deprecated")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(out["errors"]), [("a.md", "dangling_successor")])

    def test_invalid_status_value(self):
        self.source("a.md", "status: retired")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(out["errors"]), [("a.md", "invalid_status")])
        self.assertEqual(out["errors"][0]["value"], "retired")

    def test_target_not_a_wikilink(self):
        self.source("a.md", 'status: superseded\nsuperseded_by:\n  - "summary-b"')
        code, out = self.run_check()
        self.assertEqual(self.codes(out["errors"]), [("a.md", "not_a_wikilink")])
        self.assertEqual(out["errors"][0]["link"], "summary-b")

    def test_target_missing(self):
        self.superseded("a.md", "summary-gone")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(out["errors"]), [("a.md", "target_missing")])
        self.assertEqual(out["errors"][0]["link"], "[[summary-gone]]")

    def test_target_exists_but_is_not_a_source_page(self):
        self.other("syntheses/synthesis-forecast.md")
        self.superseded("a.md", "synthesis-forecast")
        code, out = self.run_check()
        self.assertEqual(self.codes(out["errors"]), [("a.md", "target_not_source")])

    def test_self_reference(self):
        self.superseded("a.md", "a")
        code, out = self.run_check()
        self.assertEqual(self.codes(out["errors"]), [("a.md", "self_reference")])

    def test_cycle_is_reported_on_each_member(self):
        self.superseded("a.md", "b")
        self.superseded("b.md", "a")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            self.codes(out["errors"]), [("a.md", "cycle"), ("b.md", "cycle")]
        )

    def test_page_leading_into_a_cycle_is_reported(self):
        self.superseded("a.md", "b")
        self.superseded("b.md", "c")
        self.superseded("c.md", "b")
        code, out = self.run_check()
        self.assertEqual(
            self.codes(out["errors"]),
            [("a.md", "cycle"), ("b.md", "cycle"), ("c.md", "cycle")],
        )

    def test_dangling_successor(self):
        self.superseded("a.md", "b")
        self.source("b.md", "status: superseded")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            self.codes(out["errors"]),
            [
                ("a.md", "dangling_successor"),
                ("b.md", "superseded_without_successor"),
            ],
        )

    def test_nested_source_folder_resolves(self):
        self.superseded("a.md", "b")
        self.source("2026/b.md")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)

    def test_path_and_alias_wikilinks_resolve(self):
        self.source(
            "a.md",
            'status: superseded\nsuperseded_by:\n  - "[[wiki/sources/b.md|the new one]]"',
            "> Superseded by [[b]].\n",
        )
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)

    def test_inline_list_is_clean(self):
        self.source("a.md", 'status: superseded\nsuperseded_by: ["[[b]]"]', "> Superseded by [[b]].\n")
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["status"], "ok")

    def test_scalar_superseded_by_warns_but_still_resolves(self):
        self.source("c.md", 'status: superseded\nsuperseded_by: "[[b]]"', "> Superseded by [[b]].\n")
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["errors"], [])
        self.assertEqual(self.codes(out["warnings"]), [("c.md", "superseded_by_not_a_list")])

    def test_scalar_to_missing_target_is_an_error_without_scalar_warning(self):
        self.source("c.md", 'status: superseded\nsuperseded_by: "[[gone]]"', "> Superseded by [[gone]].\n")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(out["errors"]), [("c.md", "target_missing")])
        self.assertEqual(out["warnings"], [])

    def test_multiple_successors_are_each_checked(self):
        self.source(
            "a.md",
            'status: superseded\nsuperseded_by:\n  - "[[b]]"\n  - "[[gone]]"',
            "> Superseded by [[b]] and [[gone]].\n",
        )
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(self.codes(out["errors"]), [("a.md", "target_missing")])

    # --- warnings ----------------------------------------------------------

    def test_missing_blockquote_warns(self):
        self.superseded("a.md", "b", body="Body only\n")
        self.source("b.md")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "warnings")
        self.assertEqual(self.codes(out["warnings"]), [("a.md", "blockquote_missing")])
        self.assertEqual(out["errors"], [])

    def test_blockquote_pointing_elsewhere_warns(self):
        self.superseded("a.md", "b", body="> Superseded by [[c]].\n")
        self.source("b.md")
        self.source("c.md")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(self.codes(out["warnings"]), [("a.md", "blockquote_mismatch")])

    def test_successor_ingested_before_predecessor_warns(self):
        self.superseded("a.md", "b", extra="date_ingested: 2026-12-03\n")
        self.source("b.md", "date_ingested: 2026-11-01")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(
            self.codes(out["warnings"]), [("a.md", "successor_ingested_earlier")]
        )

    def test_missing_or_unparseable_dates_do_not_warn(self):
        self.superseded("a.md", "b", extra="date_ingested: sometime\n")
        self.source("b.md", "date_ingested: 2026-11-01")
        code, out = self.run_check()
        self.assertEqual(out["warnings"], [])

    def test_errors_take_precedence_in_status_and_exit_code(self):
        self.superseded("a.md", "gone")
        self.superseded("c.md", "d", body="Body only\n")
        self.source("d.md")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(out["status"], "problems")
        self.assertEqual(len(out["errors"]), 1)
        self.assertEqual(len(out["warnings"]), 1)

    # --- behavior ----------------------------------------------------------

    def test_check_does_not_modify_files(self):
        self.superseded("a.md", "gone")
        before = (self.root / "wiki" / "sources" / "a.md").read_text()
        self.run_check()
        self.assertEqual((self.root / "wiki" / "sources" / "a.md").read_text(), before)

    def test_page_without_frontmatter_is_skipped(self):
        (self.root / "wiki" / "sources" / "plain.md").write_text("No frontmatter\n")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["pages_checked"], 1)

    def test_missing_sources_directory_exits_2(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--root", str(self.root / "nowhere")],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("no such directory", result.stderr)


if __name__ == "__main__":
    unittest.main()
