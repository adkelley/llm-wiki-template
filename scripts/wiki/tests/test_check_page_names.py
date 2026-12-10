from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "check_page_names.py"


class CheckPageNamesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "wiki").mkdir()

    def page(self, rel: str, text: str = "Body\n") -> None:
        path = self.root / "wiki" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_check(self) -> tuple[int, dict]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--root", str(self.root)],
            text=True, capture_output=True,
        )
        return result.returncode, json.loads(result.stdout)

    def test_unique_names_pass(self):
        self.page("index.md", "[[budget]] and [[raw/Finance/Budget.xlsx]]")
        self.page("entities/budget.md")
        self.page("concepts/forecast.md")
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["pages_checked"], 3)

    def test_shared_name_is_reported_with_link_count(self):
        self.page("entities/budget.md")
        self.page("concepts/budget.md")
        self.page("index.md", "[[budget]], [[Budget|the budget]], [[concepts/budget.md#Scope]]")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(
            out["problems"],
            [{
                "name": "budget",
                "pages": ["wiki/concepts/budget.md", "wiki/entities/budget.md"],
                "links": 3,
                "problem": "ambiguous_name",
            }],
        )

    def test_names_differing_only_in_case_collide(self):
        self.page("entities/Budget.md")
        self.page("concepts/budget.md")
        _, out = self.run_check()
        self.assertEqual(len(out["problems"]), 1)
        self.assertEqual(out["problems"][0]["links"], 0)

    def test_most_linked_collisions_come_first(self):
        for folder in ("entities", "concepts"):
            self.page(f"{folder}/alpha.md")
            self.page(f"{folder}/beta.md")
        self.page("index.md", "[[beta]] [[beta]] [[alpha]]")
        _, out = self.run_check()
        self.assertEqual([p["name"] for p in out["problems"]], ["beta", "alpha"])

    def test_raw_links_are_not_counted(self):
        self.page("entities/budget.md")
        self.page("concepts/budget.md")
        self.page("sources/a.md", 'source_file: "[[raw/budget.md]]"')
        _, out = self.run_check()
        self.assertEqual(out["problems"][0]["links"], 0)

    def test_missing_wiki_dir_is_an_error(self):
        (self.root / "wiki").rmdir()
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--root", str(self.root)],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
