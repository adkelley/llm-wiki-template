"""Exercise the interactive Slack installer paths in throwaway wikis."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
ARCHIVE = ("ingest-slack", "refresh-slack", "slackdump", "slackdump-source", "slackdump-sqlite3")


class SlackSetupTest(unittest.TestCase):
    def test_interactive_setup(self):
        for agent in ("codex", "claude"):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                scripts = root / "scripts"
                for directory in (agent, "wiki", "lib"):
                    shutil.copytree(SCRIPTS / directory, scripts / directory)
                sources = scripts / "optional-skills"
                for name in ("ingest-slack", "send-slack"):
                    shutil.copytree(SCRIPTS / "optional-skills" / name, sources / name)
                # A third skill sorts between the pair in the ordinary glob.
                other = sources / "middle"
                other.mkdir()
                (other / "SKILL.md").write_text("---\nname: middle\ndescription: Fixture\n---\n")
                target = root / ("skills" if agent == "codex" else ".claude/skills")
                sender = target / "send-slack/SKILL.md"
                env_file = root / ".llm-wiki/slack/send-slack.env"

                def run(*answers):
                    result = subprocess.run(
                        ["bash", str(scripts / agent / "setup.sh")], cwd=root,
                        input="\n".join(answers) + "\n", text=True,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout)
                    return result.stdout

                output = run("", "n", "i", "n", "y", "n", "n")
                self.assertLess(output.index("Directories: send-slack"), output.index("Directories: middle"))
                self.assertIn("Missing Slack archive skills", output)
                self.assertFalse(sender.exists())
                self.assertFalse(env_file.exists())

                gitignore = root / ".gitignore"
                gitignore.write_text("node_modules")  # no trailing newline
                run("n", "i", "y", "n", "n")
                for name in ARCHIVE:
                    self.assertTrue((target / name / "SKILL.md").is_file(), name)
                self.assertFalse(sender.exists())
                ignored = gitignore.read_text().splitlines()
                self.assertIn("node_modules", ignored)
                self.assertIn(".llm-wiki/slack/*/refresh/", ignored)
                self.assertIn(".llm-wiki/slack/send-slack.env", ignored)
                ignore_check = subprocess.run(
                    ["git", "check-ignore", "-q", ".llm-wiki/slack/archive/refresh/latest.json"],
                    cwd=root,
                )
                self.assertEqual(ignore_check.returncode, 0)
                tracked_check = subprocess.run(
                    ["git", "check-ignore", "-q", ".llm-wiki/slack/archive/rules.jsonl"],
                    cwd=root,
                )
                self.assertEqual(tracked_check.returncode, 1)

                output = run("n", "i", "y", "n")
                self.assertNotIn("Missing Slack archive skills", output)
                self.assertTrue(sender.exists())
                env_file.write_text("preserve webhook settings\n")
                config = target / "ingest-slack/config.md"
                config.write_text("preserve archive settings\n")

                missing = target / "refresh-slack/SKILL.md"
                missing.unlink()
                sender.write_text("previous sender version\n")
                run("n", "u", "n", "y", "n")
                self.assertEqual(sender.read_text(), "previous sender version\n")
                template = sources / "ingest-slack/refresh-slack/SKILL.md"
                template.rename(template.with_suffix(".disabled"))
                output = run("n", "u", "n", "y", "y")
                self.assertIn("Skipped send-slack", output)
                self.assertEqual(sender.read_text(), "previous sender version\n")

                template.with_suffix(".disabled").rename(template)
                output = run("n", "u", "n", "y", "y")
                self.assertIn("Missing Slack archive skills: refresh-slack\n", output)
                self.assertTrue(missing.is_file())
                self.assertEqual(sender.read_bytes(), (sources / "send-slack/SKILL.md").read_bytes())
                self.assertEqual(env_file.read_text(), "preserve webhook settings\n")
                self.assertEqual(config.read_text(), "preserve archive settings\n")
                self.assertEqual(gitignore.read_text().count(".llm-wiki/slack/*/refresh/"), 1)

    def run_removal(self, target, answers):
        script = (
            'yes_no_prompt() { local r; printf "%s (y/N): " "$1"; read -r r; [ "$r" = y ]; }\n'
            f'source "{SCRIPTS}/lib/slack-skills.sh"\n'
            'remove_nested_slack_copies "$1"\n'
        )
        result = subprocess.run(
            ["bash", "-c", script, "bash", str(target)],
            input=answers, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_outdated_nested_copies_are_removed_with_one_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            for name in ARCHIVE:
                if name == "slackdump-source":
                    continue  # no current copy: its nested copy must be kept
                (target / name).mkdir()
                (target / name / "SKILL.md").write_text(name)
            for child in ("refresh-slack", "slackdump", "slackdump-source"):
                (target / "ingest-slack" / child).mkdir(parents=True)

            output = self.run_removal(target, "y\n")

            self.assertEqual(output.count("(y/N)"), 1)
            self.assertIn("Remove the 2 outdated nested copies?", output)
            self.assertIn("slackdump-source (kept: no current copy is installed)", output)
            self.assertFalse((target / "ingest-slack" / "refresh-slack").exists())
            self.assertFalse((target / "ingest-slack" / "slackdump").exists())
            self.assertTrue((target / "ingest-slack" / "slackdump-source").exists())
            self.assertTrue((target / "refresh-slack" / "SKILL.md").is_file())

    def test_declining_keeps_every_nested_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            for name in ARCHIVE:
                (target / name).mkdir()
                (target / name / "SKILL.md").write_text(name)
            (target / "ingest-slack" / "refresh-slack").mkdir()

            output = self.run_removal(target, "n\n")

            self.assertIn("Kept them", output)
            self.assertTrue((target / "ingest-slack" / "refresh-slack").exists())

    def test_no_nested_copies_prints_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            (target / "ingest-slack").mkdir()
            self.assertEqual(self.run_removal(target, ""), "")

if __name__ == "__main__":
    unittest.main()
