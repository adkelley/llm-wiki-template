"""Install the mail skill pair in isolated Codex and Claude wikis."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]


class MailSetupTests(unittest.TestCase):
    def test_install_and_prepare(self):
        for agent in ("codex", "claude"):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                for folder in (agent, "wiki", "lib", "optional-skills/ingest-mail", "optional-skills/send-mail"):
                    shutil.copytree(SCRIPTS / folder, root / "scripts" / folder,
                                    ignore=shutil.ignore_patterns("config.toml", "__pycache__"))
                target = root / ("skills" if agent == "codex" else ".claude/skills")
                sender = target / "send-mail/send_mail.py"

                def setup(*answers):
                    result = subprocess.run(
                        ["bash", f"scripts/{agent}/setup.sh"], cwd=root, input="\n".join(answers) + "\n",
                        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True,
                    )
                    return result.stdout

                output = setup("", "n", "i", "n", "y", "n")
                self.assertIn("Skipped send-mail", output)
                self.assertFalse(sender.exists())
                setup("n", "i", "n", "y", "y")
                self.assertTrue((target / "ingest-mail/SKILL.md").is_file())
                subprocess.run([sys.executable, sender, "--help"], capture_output=True, check=True)
                if shutil.which("himalaya"):
                    self.check_local_composition(root, sender)

    def check_local_composition(self, root, sender):
        config = root / "himalaya.toml"
        config.write_text('[accounts.example]\nemail = "sales@example.com"\n'
                          f'[accounts.example.maildir]\nroot = "{root}"\n')
        body = root / "body.txt"
        body.write_text("Hello buyer")
        attachment = root / "Test plan.pdf"
        attachment.write_bytes(b"test document")
        result = subprocess.run(
            [sys.executable, sender, "prepare", "--account", "example", "--to", "buyer@example.com",
             "--cc", "advisor@example.com", "--subject", "Details", "--body-file", body,
             "--attach", attachment, "--json"],
            env=dict(os.environ, HIMALAYA_CONFIG=str(config), XDG_STATE_HOME=str(root / "state")),
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        preview = json.loads(result.stdout)
        self.assertIn("buyer@example.com", preview["to"])
        self.assertIn("advisor@example.com", preview["cc"])
        self.assertEqual(preview["attachments"], [{
            "filename": attachment.name, "size": attachment.stat().st_size,
            "sha256": hashlib.sha256(attachment.read_bytes()).hexdigest(),
        }])


if __name__ == "__main__":
    unittest.main()
