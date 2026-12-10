"""Exercise the Briefings settings that setup asks for and keeps."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
LIB = SCRIPTS / "lib" / "briefings.sh"
TEMPLATES = {"claude": "CLAUDE.md", "codex": "AGENT.md"}

# The same prompts the setup scripts define, reading answers from stdin.
PROMPTS = r'''
yes_no_prompt() { local r; printf '%s (y/N): ' "$1"; read -r r || return 1; [[ "$r" =~ ^(y|Y|yes)$ ]]; }
yes_no_default_yes_prompt() { local r; printf '%s (Y/n): ' "$1"; read -r r || return 1; [[ ! "$r" =~ ^(n|N|no)$ ]]; }
'''


def lines(path: Path) -> list[str]:
    text = path.read_text()
    section = text.split("## Briefings\n", 1)[1].split("\n## ", 1)[0]
    return [line for line in section.splitlines() if line.startswith("- ")]


class BriefingsLibTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "CLAUDE.md"
        shutil.copy(SCRIPTS / "claude" / "CLAUDE.md", self.file)
        self.skills = self.root / "skills"

    def install(self, *names):
        for name in names:
            (self.skills / name).mkdir(parents=True, exist_ok=True)
            (self.skills / name / "SKILL.md").write_text(name)

    def bash(self, body, answers=""):
        script = PROMPTS + f'source "{LIB}"\n' + body
        result = subprocess.run(
            ["bash", "-c", script], input=answers, text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def configure(self, answers=""):
        return self.bash(f'configure_briefings "{self.file}" "{self.skills}"', answers)

    def test_template_starts_with_both_settings_off(self):
        out = self.bash(
            f'read_briefing_value "{self.file}" "$briefing_run_label"; '
            f'read_briefing_value "{self.file}" "$briefing_signoff_label"'
        )
        self.assertEqual(out.split(), ["none", "none"])

    def test_without_today_nothing_is_asked(self):
        self.install("ingest-sweep")
        before = self.file.read_text()
        out = self.configure()
        self.assertEqual(out, "")
        self.assertEqual(self.file.read_text(), before)

    def test_asks_for_both_when_today_and_sweep_are_installed(self):
        self.install("today", "ingest-sweep")
        out = self.configure("— wiki-bot\ny\n")
        self.assertIn("Slack sign-off for /today", out)
        self.assertIn("Run /ingest-sweep once before each /today briefing?", out)
        self.assertEqual(
            lines(self.file),
            [
                "- Before a briefing, run: /ingest-sweep <!-- for example: /ingest-sweep -->",
                "- Slack sign-off: — wiki-bot <!-- for example: — wiki-bot; also used to sign sweep replies -->",
            ],
        )

    def test_without_sweep_only_the_sign_off_is_asked(self):
        self.install("today")
        out = self.configure("— wiki-bot\n")
        self.assertNotIn("ingest-sweep", out.split("Briefings settings")[0])
        self.assertTrue(lines(self.file)[0].startswith("- Before a briefing, run: none"))

    def test_blank_answers_leave_settings_off(self):
        self.install("today", "ingest-sweep")
        before = self.file.read_text()
        self.configure("\n\n")
        self.assertEqual(self.file.read_text(), before)

    def test_no_input_leaves_settings_off(self):
        self.install("today", "ingest-sweep")
        before = self.file.read_text()
        self.configure("")
        self.assertEqual(self.file.read_text(), before)

    def test_settings_already_set_are_not_asked_again(self):
        self.install("today", "ingest-sweep")
        self.configure("— wiki-bot\ny\n")
        out = self.configure("")
        self.assertNotIn("Slack sign-off for", out)
        self.assertNotIn("(y/N)", out)
        self.assertIn("Slack sign-off: — wiki-bot", out)

    def test_restore_copies_old_values_into_a_new_template(self):
        out = self.bash(
            f'restore_briefings "{self.file}" "/ingest-sweep" "— wiki-bot" CLAUDE.md', "\n"
        )
        self.assertIn("Copy these Briefings settings into the new CLAUDE.md?", out)
        self.assertEqual(
            [line.split(" <!--")[0] for line in lines(self.file)],
            ["- Before a briefing, run: /ingest-sweep", "- Slack sign-off: — wiki-bot"],
        )

    def test_restore_can_be_declined_and_skips_unset_values(self):
        before = self.file.read_text()
        self.bash(f'restore_briefings "{self.file}" "/ingest-sweep" "none" CLAUDE.md', "n\n")
        self.assertEqual(self.file.read_text(), before)
        out = self.bash(f'restore_briefings "{self.file}" "none" "" CLAUDE.md', "")
        self.assertEqual(out, "")


class ManagedTemplateUpdateTest(unittest.TestCase):
    """A template update through the real setup keeps the Briefings values."""

    def test_update_keeps_briefings(self):
        for agent, name in TEMPLATES.items():
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                for directory in (agent, "wiki", "lib"):
                    shutil.copytree(SCRIPTS / directory, root / "scripts" / directory)
                target = root / name
                template = root / "scripts" / agent / name
                shutil.copy(template, target)
                text = target.read_text()
                text = text.replace("- Slack sign-off: none", "- Slack sign-off: — wiki-bot")
                text = text.replace("- Before a briefing, run: none", "- Before a briefing, run: /ingest-sweep")
                target.write_text(text + "\nA local note.\n")

                setup = root / "scripts" / agent / "setup.sh"
                loader = (
                    "awk 'NR==FNR{if(/^if \\[\\[ \"\\$\\{BASH_SOURCE\\[0\\]\\}\"/)l=FNR; next} FNR<l' "
                    f'"{setup}" "{setup}"'
                )
                script = (
                    f"source <({loader})\nset +e\nrepo_root={root}\n"
                    f'install_managed_template "{template}" "{target}" {name}\n'
                )
                # Replace the edited file: yes. Domain: blank. Briefings: keep.
                result = subprocess.run(
                    ["bash", "-c", script], cwd=root, input="y\n\n\n",
                    text=True, capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Copy these Briefings settings", result.stdout)
                self.assertNotIn("A local note.", target.read_text())
                self.assertEqual(
                    [line.split(" <!--")[0] for line in lines(target)],
                    ["- Before a briefing, run: /ingest-sweep", "- Slack sign-off: — wiki-bot"],
                )
                self.assertTrue(list(root.glob(f"{name}.backup-*")))


if __name__ == "__main__":
    unittest.main()
