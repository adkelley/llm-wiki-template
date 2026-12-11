"""Setup's .gitignore, untracking, permission and channel-config steps, in throwaway wikis."""
import json
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
LIB = SCRIPTS / "lib"
PROMPT = r'''
yes_no_prompt() { local r; printf '%s (y/N): ' "$1"; read -r r || return 1; [[ "$r" =~ ^(y|Y|yes)$ ]]; }
'''
GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com"]


def git(root, *args):
    return subprocess.run(GIT + list(args), cwd=root, check=True, capture_output=True, text=True).stdout


def write(root, relative, text):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def is_ignored(root, relative):
    return subprocess.run(["git", "check-ignore", "-q", relative], cwd=root).returncode == 0


class GitignoreLibTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        git(self.root, "init", "-q")

    def bash(self, body, answers=""):
        script = PROMPT + f'repo_root="{self.root}"\nsource "{LIB}/gitignore.sh"\nsource "{LIB}/channel-config.sh"\n' + body
        result = subprocess.run(["bash", "-c", script], input=answers, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout + result.stderr

    def sweep(self, answers=""):
        return self.bash("ensure_ingest_sweep_gitignore\noffer_untrack_ignored .llm-wiki/ingest-sweep\n", answers)

    def test_sweep_state_is_ignored_and_rules_toml_is_not(self):
        self.sweep()
        self.sweep()
        text = (self.root / ".gitignore").read_text()
        self.assertEqual(text.count(".llm-wiki/ingest-sweep/*\n"), 1)
        self.assertEqual(text.count("!.llm-wiki/ingest-sweep/rules.toml\n"), 1)
        self.assertNotIn(".llm-wiki/ingest-sweep/\n", text)
        self.assertTrue(is_ignored(self.root, ".llm-wiki/ingest-sweep/ledger.jsonl"))
        self.assertTrue(is_ignored(self.root, ".llm-wiki/ingest-sweep/sub/watch.json"))
        self.assertFalse(is_ignored(self.root, ".llm-wiki/ingest-sweep/rules.toml"))

    def test_old_directory_line_is_rewritten_and_tracked_state_untracked(self):
        gitignore = write(self.root, ".gitignore", "node_modules\n\n# old\n.llm-wiki/ingest-sweep/\n")
        gitignore.chmod(0o644)
        write(self.root, ".llm-wiki/ingest-sweep/rules.toml", "[mail]\n")
        write(self.root, ".llm-wiki/ingest-sweep/ledger.jsonl", "{}\n")
        git(self.root, "add", "-f", ".gitignore", ".llm-wiki")
        git(self.root, "commit", "-qm", "state")

        output = self.sweep("y\n")

        lines = gitignore.read_text().splitlines()
        self.assertIn("node_modules", lines)
        self.assertNotIn(".llm-wiki/ingest-sweep/", lines)
        self.assertLess(lines.index(".llm-wiki/ingest-sweep/*"), lines.index("!.llm-wiki/ingest-sweep/rules.toml"))
        self.assertEqual(stat.S_IMODE(gitignore.stat().st_mode), 0o644)
        self.assertIn(".llm-wiki/ingest-sweep/ledger.jsonl", output)
        self.assertNotIn("rules.toml\n", output.split("Untrack them now?")[0].split("match .gitignore")[1])
        tracked = git(self.root, "ls-files").splitlines()
        self.assertIn(".llm-wiki/ingest-sweep/rules.toml", tracked)
        self.assertNotIn(".llm-wiki/ingest-sweep/ledger.jsonl", tracked)
        self.assertTrue((self.root / ".llm-wiki/ingest-sweep/ledger.jsonl").is_file())
        self.assertIn("Commit this together with the .gitignore change", output)

    def test_declining_keeps_files_tracked(self):
        write(self.root, ".llm-wiki/ingest-sweep/ledger.jsonl", "{}\n")
        git(self.root, "add", ".llm-wiki")
        git(self.root, "commit", "-qm", "state")
        output = self.sweep("n\n")
        self.assertIn("Left them tracked", output)
        self.assertIn(".llm-wiki/ingest-sweep/ledger.jsonl", git(self.root, "ls-files"))

    def test_nothing_tracked_means_no_prompt(self):
        self.assertNotIn("(y/N)", self.sweep())

    def test_executable_gitignore_is_reported_not_changed(self):
        gitignore = write(self.root, ".gitignore", "node_modules\n")
        gitignore.chmod(0o755)
        output = self.sweep()
        self.assertIn("chmod 644 .gitignore", output)
        self.assertEqual(stat.S_IMODE(gitignore.stat().st_mode), 0o755)

    def drive(self, answers=""):
        return self.bash(f'source "{LIB}/google-drive.sh"\ninitialize_google_drive_state\n', answers)

    def test_drive_cache_is_ignored_and_config_and_state_are_not(self):
        self.drive()
        self.drive()
        self.assertTrue((self.root / ".llm-wiki/google-drive").is_dir())
        text = (self.root / ".gitignore").read_text()
        self.assertEqual(text.count(".llm-wiki/google-drive/cache/\n"), 1)
        self.assertTrue(is_ignored(self.root, ".llm-wiki/google-drive/cache/abc.txt"))
        self.assertTrue(is_ignored(self.root, ".llm-wiki/google-drive/cache/abc.json"))
        self.assertFalse(is_ignored(self.root, ".llm-wiki/google-drive/config.toml"))
        self.assertFalse(is_ignored(self.root, ".llm-wiki/google-drive/state.jsonl"))

    def test_tracked_drive_cache_is_offered_for_untracking(self):
        write(self.root, ".llm-wiki/google-drive/cache/abc.txt", "drive text\n")
        write(self.root, ".llm-wiki/google-drive/state.jsonl", "{}\n")
        git(self.root, "add", ".llm-wiki")
        git(self.root, "commit", "-qm", "state")
        self.drive("y\n")
        tracked = git(self.root, "ls-files").splitlines()
        self.assertNotIn(".llm-wiki/google-drive/cache/abc.txt", tracked)
        self.assertIn(".llm-wiki/google-drive/state.jsonl", tracked)

    def test_drive_without_tracked_files_is_listed_as_not_configured(self):
        skills = self.root / "skills"
        write(skills, "ingest-google-drive/SKILL.md", "drive")
        output = self.bash(f'report_unconfigured_channels "{skills}"')
        self.assertIn("skills/ingest-google-drive: no tracked Drive files", output)
        self.assertIn("/ingest-google-drive add <link>", output)

        config = write(self.root, ".llm-wiki/google-drive/config.toml", "# [[files]]\n")
        output = self.bash(f'report_unconfigured_channels "{skills}"')
        self.assertIn("lists no [[files]]; add one with /ingest-google-drive add <link>", output)

        config.write_text('[[files]]\nid = "abc"\nname = "Tracker"\n')
        self.assertEqual(self.bash(f'report_unconfigured_channels "{skills}"'), "")

    def test_unconfigured_channels_are_listed(self):
        skills = self.root / "skills"
        for name in ("ingest-just-record", "ingest-apple-notes", "ingest-mail", "ingest-sweep", "today"):
            write(skills, f"{name}/SKILL.md", name)
        shutil.copy(SCRIPTS / "optional-skills/ingest-just-record/config.md", skills / "ingest-just-record")
        write(skills, "ingest-mail/config.toml", 'wiki = "real-wiki"\n')
        output = self.bash(f'report_unconfigured_channels "{skills}"')
        self.assertIn("skills/ingest-just-record: config.md still has template placeholders", output)
        self.assertIn("skills/ingest-apple-notes: no config.toml", output)
        self.assertNotIn("ingest-mail", output)
        self.assertNotIn("today", output)
        self.assertIn('add the\nchannel to "disabled"', output)

        write(skills, "ingest-just-record/config.md", 'justpressrecord_dir: "/Users/me/rec"\nspeaker_name: "Me"\n')
        write(skills, "ingest-apple-notes/config.toml", "lookback_days = 7\n")
        self.assertEqual(self.bash(f'report_unconfigured_channels "{skills}"'), "")


class SlackSetupGitTest(unittest.TestCase):
    """Run the real setup scripts in a temp wiki that committed Slack state."""

    def make_wiki(self, temp, agent):
        root = Path(temp)
        git(root, "init", "-q")
        scripts = root / "scripts"
        for directory in (agent, "wiki", "lib"):
            shutil.copytree(SCRIPTS / directory, scripts / directory)
        for name in ("ingest-slack", "send-slack"):
            shutil.copytree(SCRIPTS / "optional-skills" / name, scripts / "optional-skills" / name,
                            ignore=shutil.ignore_patterns("__pycache__"))
        gitignore = write(root, ".gitignore", "node_modules\n")
        gitignore.chmod(0o644)
        write(root, ".llm-wiki/slack/archive/refresh/latest.json", "{}\n")
        write(root, ".llm-wiki/slack/archive/rules.jsonl", "{}\n")
        write(root, ".llm-wiki/slack/send-slack.env", "SLACK_WEBHOOK_URL=https://hooks.example.invalid/x\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "wiki")
        return root

    def run_setup(self, root, agent, *answers):
        result = subprocess.run(
            ["bash", f"scripts/{agent}/setup.sh"], cwd=root, input="\n".join(answers) + "\n",
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def test_untrack_and_permission_offers(self):
        for agent in ("claude", "codex"):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as temp:
                root = self.make_wiki(temp, agent)
                settings = root / ".claude/settings.json"
                if agent == "claude":
                    write(root, ".claude/settings.json",
                          json.dumps({"model": "keep", "permissions": {"deny": ["Bash(rm *)"]}}))

                # Domain, raw hook, install mode, Slack bundle, untrack: yes,
                # send-slack, permission rules: yes.
                output = self.run_setup(root, agent, "", "n", "i", "y", "y", "y", "y")

                self.assertIn("Regenerate the webhook", output)
                tracked = git(root, "ls-files").splitlines()
                self.assertIn(".llm-wiki/slack/archive/rules.jsonl", tracked)
                self.assertNotIn(".llm-wiki/slack/archive/refresh/latest.json", tracked)
                self.assertNotIn(".llm-wiki/slack/send-slack.env", tracked)
                self.assertTrue((root / ".llm-wiki/slack/send-slack.env").is_file())
                self.assertEqual(stat.S_IMODE((root / ".gitignore").stat().st_mode), 0o644)

                if agent == "claude":
                    data = json.loads(settings.read_text())
                    self.assertEqual(data["model"], "keep")
                    self.assertEqual(data["permissions"]["deny"], ["Bash(rm *)"])
                    self.assertEqual(data["permissions"]["allow"], [
                        "Bash(python3 .claude/skills/send-slack/slack_send.py send *)",
                        "Bash(python3 .claude/skills/send-slack/slack_send.py post *)",
                    ])
                    # Raw hook, update mode, bundle: no, send-slack: yes.
                    output = self.run_setup(root, agent, "n", "u", "n", "y")
                    self.assertIn("Preserved existing send-slack permission rules", output)
                    self.assertEqual(json.loads(settings.read_text())["permissions"]["allow"],
                                     data["permissions"]["allow"])
                else:
                    rules = (root / ".codex/rules/send-slack.rules").read_text()
                    self.assertIn('"skills/send-slack/slack_send.py", ["send", "post"]', rules)
                    self.assertFalse(settings.exists())

    def test_invalid_settings_json_is_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_wiki(temp, "claude")
            settings = write(root, ".claude/settings.json", "{not json")
            # Domain, raw hook, install mode, bundle, untrack: no, send-slack.
            output = self.run_setup(root, "claude", "", "n", "i", "y", "n", "y")
            self.assertIn("is not valid JSON", output)
            self.assertIn("slack_send.py post *", output)
            self.assertEqual(settings.read_text(), "{not json")

    def test_declined_permission_is_not_written(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_wiki(temp, "claude")
            output = self.run_setup(root, "claude", "", "n", "i", "y", "n", "y", "n")
            self.assertIn("Skipped the send-slack permission rules", output)
            self.assertFalse((root / ".claude/settings.json").exists())


DRIVE_DENY = [
    "mcp__claude_ai_Google_Drive__trash_file",
    "mcp__claude_ai_Google_Drive__share_file",
    "mcp__claude_ai_Google_Drive__copy_file",
    "mcp__claude_ai_Google_Drive__create_file",
    "mcp__claude_ai_Google_Drive__request_access",
]


class GoogleDriveSetupTest(unittest.TestCase):
    """Run the real setup scripts in a temp wiki with a stub ingest-google-drive skill."""

    def make_wiki(self, temp, agent):
        root = Path(temp)
        git(root, "init", "-q")
        scripts = root / "scripts"
        for directory in (agent, "wiki", "lib"):
            shutil.copytree(SCRIPTS / directory, scripts / directory)
        write(scripts, "optional-skills/ingest-google-drive/SKILL.md",
              "---\nname: ingest-google-drive\ndescription: Track Google Drive files.\n---\n")
        write(root, ".gitignore", "node_modules\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "wiki")
        return root

    def run_setup(self, root, agent, *answers):
        result = subprocess.run(
            ["bash", f"scripts/{agent}/setup.sh"], cwd=root, input="\n".join(answers) + "\n",
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def test_claude_deny_rules_merge_into_existing_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_wiki(temp, "claude")
            settings = write(root, ".claude/settings.json", json.dumps(
                {"model": "keep", "permissions": {"allow": ["Bash(ls)"], "deny": ["Bash(rm *)"]}}))
            # Domain, raw hook, install mode, install skill, deny rules: default yes.
            output = self.run_setup(root, "claude", "", "n", "i", "y", "")
            data = json.loads(settings.read_text())
            self.assertEqual(data["model"], "keep")
            self.assertEqual(data["permissions"]["allow"], ["Bash(ls)"])
            self.assertEqual(data["permissions"]["deny"], ["Bash(rm *)"] + DRIVE_DENY)
            self.assertIn("apply to the whole project", output)
            self.assertIn('remove the lines from "permissions.deny"', output)
            self.assertIn("Settings > Connectors > Google Drive > Connect", output)
            self.assertIn("ingest-google-drive: no tracked Drive files", output)
            self.assertTrue(is_ignored(root, ".llm-wiki/google-drive/cache/x.txt"))
            self.assertFalse(is_ignored(root, ".llm-wiki/google-drive/config.toml"))

            # Raw hook, update mode, update skill: no deny prompt the second time.
            output = self.run_setup(root, "claude", "n", "u", "y")
            self.assertIn("Preserved existing Google Drive deny rules", output)
            self.assertNotIn("Add these deny rules", output)
            self.assertEqual(json.loads(settings.read_text()), data)

    def test_claude_deny_rules_in_local_settings_are_not_offered_again(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_wiki(temp, "claude")
            write(root, ".claude/settings.local.json", json.dumps({"permissions": {"deny": DRIVE_DENY}}))
            output = self.run_setup(root, "claude", "", "n", "i", "y")
            self.assertIn("Preserved existing Google Drive deny rules", output)
            self.assertFalse((root / ".claude/settings.json").exists())

    def test_claude_declined_deny_rules_are_not_written(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_wiki(temp, "claude")
            output = self.run_setup(root, "claude", "", "n", "i", "y", "n")
            self.assertIn("Skipped the Google Drive deny rules.", output)
            self.assertFalse((root / ".claude/settings.json").exists())

    def test_claude_invalid_settings_json_is_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_wiki(temp, "claude")
            settings = write(root, ".claude/settings.json", "{not json")
            output = self.run_setup(root, "claude", "", "n", "i", "y")
            self.assertIn("Skipped the Google Drive deny rules: .claude/settings.json is not valid JSON", output)
            self.assertIn('"mcp__claude_ai_Google_Drive__request_access"', output)
            self.assertEqual(settings.read_text(), "{not json")

    def test_codex_prints_connect_and_tool_notes_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_wiki(temp, "codex")
            output = self.run_setup(root, "codex", "", "n", "i", "y")
            self.assertIn("run /plugins, install the Google Drive plugin", output)
            self.assertIn("codex mcp add", output)
            self.assertIn("disabled_tools", output)
            self.assertTrue(is_ignored(root, ".llm-wiki/google-drive/cache/x.txt"))
            self.assertFalse((root / ".codex").exists())
            self.assertFalse((root / ".claude").exists())


if __name__ == "__main__":
    unittest.main()
