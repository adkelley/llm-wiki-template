"""Setup keeps going when one optional skill's files cannot be read."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.geteuid() == 0, "root can read files without permission")
class UnreadableSkillTest(unittest.TestCase):
    def test_setup_reports_the_skill_and_continues(self):
        for agent in ("codex", "claude"):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                scripts = root / "scripts"
                for directory in (agent, "wiki", "lib"):
                    shutil.copytree(SCRIPTS / directory, scripts / directory)
                sources = scripts / "optional-skills"
                for name in ("alpha", "beta"):
                    (sources / name).mkdir(parents=True)
                    (sources / name / "SKILL.md").write_text(
                        f"---\nname: {name}\ndescription: Fixture {name}\n---\n"
                    )
                unreadable = sources / "alpha" / "data.txt"
                unreadable.write_text("cannot be read")
                unreadable.chmod(0)
                target = root / ("skills" if agent == "codex" else ".claude/skills")

                # Domain: blank. Raw hook: no. Install mode. alpha: yes. beta: yes.
                result = subprocess.run(
                    ["bash", str(scripts / agent / "setup.sh")], cwd=root,
                    input="\nn\ni\ny\ny\n", text=True,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                )

                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("Could not copy every file of alpha", result.stdout)
                self.assertIn("Always Keep on This Device", result.stdout)
                self.assertTrue((target / "beta" / "SKILL.md").is_file(), result.stdout)
                unreadable.chmod(0o644)

    def test_unreadable_skill_md_still_shows_the_skill_name(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            scripts = root / "scripts"
            for directory in ("claude", "wiki", "lib"):
                shutil.copytree(SCRIPTS / directory, scripts / directory)
            skill = scripts / "optional-skills" / "gamma"
            skill.mkdir(parents=True)
            skill_md = skill / "SKILL.md"
            skill_md.write_text("---\nname: gamma\ndescription: Fixture\n---\n")
            skill_md.chmod(0)

            result = subprocess.run(
                ["bash", str(scripts / "claude" / "setup.sh")], cwd=root,
                input="\nn\ni\nn\n", text=True,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            skill_md.chmod(0o644)

            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("Optional skill: gamma", result.stdout)
            self.assertIn("SKILL.md could not be read", result.stdout)


if __name__ == "__main__":
    unittest.main()
