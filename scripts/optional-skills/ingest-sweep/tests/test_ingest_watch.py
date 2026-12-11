"""Tests for the ingest-sweep background watcher (ingest_watch.py)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

SKILL = Path(__file__).resolve().parents[1]
# scripts/ holding wiki/ingest_guard.py: two levels up in the template
# (scripts/optional-skills/ingest-sweep), or the wiki's own scripts/ when run
# from an installed copy (.claude/skills/ingest-sweep or skills/ingest-sweep).
SCRIPTS = next(
    (parent if parent.name == "scripts" else parent / "scripts")
    for parent in SKILL.parents
    if (parent / "wiki" / "ingest_guard.py").is_file() and parent.name == "scripts"
    or (parent / "scripts" / "wiki" / "ingest_guard.py").is_file()
)

MAIL_STUB = textwrap.dedent('''\
    import json, pathlib, sys
    fixture = pathlib.Path(__file__).with_name("scan.json")
    if not fixture.exists():
        sys.exit(3)
    print(fixture.read_text())
''')
THREADS_STUB = textwrap.dedent('''\
    import json, pathlib, sys
    fixture = pathlib.Path(__file__).with_name("threads.json")
    print(fixture.read_text() if fixture.exists() else json.dumps({"archives": []}))
''')
REFRESH_STUB = textwrap.dedent('''\
    #!/usr/bin/env bash
    mode="$(cat "$(dirname "$0")/mode" 2>/dev/null)"
    case "$mode" in
      busy) echo "another refresh is already running" >&2; exit 1 ;;
      fail) echo "slackdump failed" >&2; exit 2 ;;
    esac
    echo "$1" >> "$(dirname "$0")/calls"
''')


def envelope(ident: str, sender: str, subject: str) -> dict:
    return {"envelope": {"account": "work", "folder": "INBOX", "id": ident,
                         "subject": subject, "from_addr": {"name": None, "addr": sender}}}


class IngestWatchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wiki = Path(self.temp.name) / "wiki"
        (self.wiki / "raw").mkdir(parents=True)
        shutil.copytree(SCRIPTS / "wiki", self.wiki / "scripts" / "wiki",
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.skills = self.wiki / ".claude" / "skills"
        self.sweep = self.skills / "ingest-sweep"
        self.sweep.mkdir(parents=True)
        shutil.copy(SKILL / "ingest_watch.py", self.sweep)
        self.state = self.wiki / ".llm-wiki" / "ingest-sweep"

    # --- fixtures ----------------------------------------------------------
    def add_mail(self, candidates, ok=True):
        mail = self.skills / "ingest-mail"
        mail.mkdir(exist_ok=True)
        (mail / "scan_mail.py").write_text(MAIL_STUB)
        (mail / "config.toml").write_text("")
        (mail / "scan.json").write_text(json.dumps({"ok": ok, "candidates": candidates}))

    def add_slack(self, messages, mode=""):
        archive = self.wiki / "raw" / "Slack" / "export_1"
        archive.mkdir(parents=True, exist_ok=True)
        (archive / "slackdump.sqlite").write_text("")
        ingest = self.skills / "ingest-slack"
        refresh = self.skills / "refresh-slack"
        ingest.mkdir(exist_ok=True)
        refresh.mkdir(exist_ok=True)
        (ingest / "slack_ingest.py").write_text(THREADS_STUB)
        (refresh / "refresh_slack.sh").write_text(REFRESH_STUB)
        (refresh / "mode").write_text(mode)
        groups = [{"messages": [{"channel_id": "C1", "message_ts": ts}]} for ts in messages]
        (ingest / "threads.json").write_text(
            json.dumps({"archives": [{"thread_groups": groups}]})
        )

    def write_config(self, text):
        (self.sweep / "config.toml").write_text(textwrap.dedent(text))

    def watch(self, *extra):
        result = subprocess.run(
            [sys.executable, str(self.sweep / "ingest_watch.py"), "--once",
             "--wiki", str(self.wiki), *extra],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    # --- tests -------------------------------------------------------------
    def test_quiet_when_nothing_is_new(self):
        self.add_mail([])
        self.add_slack([])
        self.assertEqual(self.watch(), "")
        self.assertTrue((self.state / "watch.json").is_file())

    def test_new_raw_file_is_announced_once(self):
        (self.wiki / "raw" / "notes").mkdir()
        (self.wiki / "raw" / "notes" / "memo.md").write_text("hello")
        first = self.watch()
        self.assertEqual(len(first.splitlines()), 1)
        self.assertIn("new raw=1", first)
        self.assertIn("run /ingest-sweep", first)
        self.assertEqual(self.watch(), "")  # same set: not announced again

    def test_a_restarted_watcher_does_not_repeat_itself(self):
        (self.wiki / "raw" / "a.md").write_text("a")
        self.watch()
        # a new process (as after a monitor restart) reads the saved state
        self.assertEqual(self.watch(), "")
        (self.wiki / "raw" / "b.md").write_text("b")
        self.assertEqual(self.watch(), "")  # full check not due yet
        self.assertIn("new raw=2", self.watch("--full"))

    def test_slack_and_assets_folders_are_not_raw_items(self):
        (self.wiki / "raw" / "assets").mkdir()
        (self.wiki / "raw" / "assets" / "logo.png").write_text("png")
        self.add_slack([])
        self.assertEqual(self.watch(), "")

    def test_mail_noise_from_the_sweep_config_does_not_wake(self):
        self.write_config('''
            [mail]
            noise_senders = ["*@news.example.com"]
            noise_subjects = ["Weekly digest*"]
            other_projects = ["Other Project"]
        ''')
        self.add_mail([
            envelope("1", "Updates@News.Example.com", "Big sale"),
            envelope("2", "someone@example.com", "Weekly digest #4"),
            envelope("3", "someone@example.com", "Re: Other Project budget"),
        ])
        self.assertEqual(self.watch(), "")
        self.add_mail([envelope("4", "client@example.com", "Signed contract")])
        self.assertIn("mail=1", self.watch("--full"))

    def test_mail_is_skipped_without_its_config(self):
        self.add_mail([envelope("1", "client@example.com", "Hi")])
        (self.skills / "ingest-mail" / "config.toml").unlink()
        self.assertEqual(self.watch(), "")

    def test_new_slack_messages_wake_a_slack_only_pass_once(self):
        self.add_slack(["1.0", "2.0"])
        out = self.watch()
        self.assertEqual(out.count("\n"), 1)
        self.assertIn("new slack=2 - run /ingest-sweep only slack", out)
        calls = (self.skills / "refresh-slack" / "calls").read_text().split()
        self.assertEqual(calls, ["raw/Slack/export_1"])
        self.assertEqual(self.watch(), "")
        self.add_slack(["1.0", "2.0", "3.0"])
        self.assertIn("new slack=1 - run /ingest-sweep only slack", self.watch())

    def test_slack_is_checked_every_tick_but_raw_waits_for_its_cycle(self):
        self.add_slack([])
        self.watch("--interval", "30m")  # first tick runs the full check
        (self.wiki / "raw" / "later.md").write_text("later")
        self.add_slack(["5.0"])
        out = self.watch("--interval", "30m")
        self.assertIn("new slack=1", out)
        self.assertNotIn("raw=", out)
        self.assertEqual(len((self.skills / "refresh-slack" / "calls").read_text().split()), 2)

    def test_full_check_runs_when_due_after_a_restart(self):
        self.watch("--interval", "30m")
        (self.wiki / "raw" / "later.md").write_text("later")
        self.assertEqual(self.watch("--interval", "30m"), "")
        state = json.loads((self.state / "watch.json").read_text())
        state["full"]["checked_epoch"] -= 31 * 60  # as if 31 minutes had passed
        (self.state / "watch.json").write_text(json.dumps(state))
        self.assertIn("new raw=1", self.watch("--interval", "30m"))

    def test_slack_items_still_pending_are_not_repeated_by_a_full_check(self):
        self.add_slack(["1.0"])
        self.watch()
        out = self.watch("--full")
        self.assertNotIn("slack", out)

    def test_watcher_refreshes_keep_logs_for_one_day(self):
        self.add_slack([])
        refresh = self.skills / "refresh-slack" / "refresh_slack.sh"
        refresh.write_text(REFRESH_STUB.replace(
            'echo "$1" >> "$(dirname "$0")/calls"',
            'echo "$REFRESH_LOG_RETENTION_DAYS" >> "$(dirname "$0")/calls"'))
        self.watch()
        self.assertEqual((self.skills / "refresh-slack" / "calls").read_text().split(), ["1"])

    def test_slack_check_interval_comes_from_config(self):
        self.write_config('[slack]\ncheck_interval = "1s"\n')
        self.add_slack([])
        self.assertIn("check_interval ignored", self.watch())

    def test_a_concurrent_refresh_is_not_an_error(self):
        self.add_slack(["1.0"], mode="busy")
        self.assertEqual(self.watch(), "")

    def test_a_failed_check_is_reported_once(self):
        self.add_slack([], mode="fail")
        out = self.watch()
        self.assertIn("ERRORS: slack-refresh:export_1 (exit 2)", out)
        self.assertEqual(self.watch(), "")

    def test_failed_mail_scan_is_an_error_not_silence(self):
        self.add_mail([])
        (self.skills / "ingest-mail" / "scan.json").unlink()
        self.assertIn("mail-scan (exit 3)", self.watch())

    def test_stands_aside_while_a_sweep_holds_the_lock(self):
        (self.wiki / "raw" / "a.md").write_text("a")
        self.state.mkdir(parents=True)
        (self.state / "sweep.lock").write_text("{}")
        self.assertEqual(self.watch(), "")
        self.assertFalse((self.state / "watch.json").exists())

    def test_a_stale_lock_is_reported_and_checks_continue(self):
        (self.wiki / "raw" / "a.md").write_text("a")
        self.state.mkdir(parents=True)
        lock = self.state / "sweep.lock"
        lock.write_text("{}")
        old = time.time() - 31 * 60
        os.utime(lock, (old, old))
        out = self.watch()
        self.assertIn("new raw=1", out)
        self.assertIn("stale sweep lock", out)

    def test_disabled_channels_and_only_are_respected(self):
        (self.wiki / "raw" / "a.md").write_text("a")
        self.add_slack(["1.0"])
        self.write_config('disabled = ["raw"]\n')
        out = self.watch()
        self.assertIn("slack=1", out)
        self.assertNotIn("raw=", out)
        self.assertEqual(self.watch("--only", "raw", "--full"), "")

    def test_only_candidate_messages_count_as_new_slack(self):
        self.add_slack([])
        messages = [
            {"channel_id": "C1", "message_ts": "1.0", "state": "ingested"},
            {"channel_id": "C1", "message_ts": "2.0", "state": "skipped"},
            {"channel_id": "C1", "message_ts": "3.0", "state": "candidate"},
            {"channel_id": "C1", "message_ts": "4.0"},  # older output: no state
        ]
        (self.skills / "ingest-slack" / "threads.json").write_text(json.dumps(
            {"archives": [{"thread_groups": [{"messages": messages}]}]}))
        self.assertIn("new slack=2 - run /ingest-sweep only slack", self.watch())

    # --- nested Slack archives ---------------------------------------------
    def test_nested_slack_archive_is_found_and_recorded(self):
        self.add_slack(["1.0"])
        flat = self.wiki / "raw" / "Slack" / "export_1"
        nested = self.wiki / "raw" / "Slack" / "channel" / "slackdump_20260101_000000"
        nested.parent.mkdir(parents=True)
        flat.rename(nested)
        out = self.watch()
        self.assertIn("new slack=1", out)
        calls = (self.skills / "refresh-slack" / "calls").read_text().split()
        self.assertEqual(calls, ["raw/Slack/channel/slackdump_20260101_000000"])
        state = json.loads((self.state / "watch.json").read_text())
        self.assertEqual(state["slack"]["archives"],
                         ["raw/Slack/channel/slackdump_20260101_000000"])

    def test_symlinked_slack_folder_is_followed(self):
        self.add_slack(["1.0"])
        outside = Path(self.temp.name) / "slack-elsewhere"
        (self.wiki / "raw" / "Slack").rename(outside)
        (self.wiki / "raw" / "Slack").symlink_to(outside, target_is_directory=True)
        self.assertIn("new slack=1", self.watch())
        calls = (self.skills / "refresh-slack" / "calls").read_text().split()
        self.assertEqual(calls, ["raw/Slack/export_1"])

    def test_slack_files_without_an_archive_are_an_error(self):
        self.add_slack([])
        archive = self.wiki / "raw" / "Slack" / "export_1"
        (archive / "slackdump.sqlite").unlink()
        (archive / "notes.txt").write_text("not an archive")
        out = self.watch()
        self.assertIn("ERRORS: slack: no slackdump.sqlite found under raw/Slack", out)
        self.assertEqual(self.watch(), "")  # reported once

    def test_an_empty_slack_folder_is_quiet(self):
        self.add_slack([])
        shutil.rmtree(self.wiki / "raw" / "Slack")
        (self.wiki / "raw" / "Slack").mkdir()
        self.assertEqual(self.watch(), "")

    # --- rules.toml --------------------------------------------------------
    def write_rules(self, text):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "rules.toml").write_text(textwrap.dedent(text))

    def test_rules_toml_lists_merge_with_config(self):
        self.write_config('''
            [mail]
            noise_senders = ["*@news.example.com"]
        ''')
        self.write_rules('''
            [mail]
            noise_senders = ["daily@digest.example.org"]
            noise_subjects = ["Weekly digest*"]
            other_projects = ["Other Project"]
            [raw]
            noise_globs = ["**/*.bak"]
        ''')
        self.add_mail([
            envelope("1", "updates@news.example.com", "Big sale"),
            envelope("2", "daily@digest.example.org", "Today"),
            envelope("3", "someone@example.com", "Weekly digest #4"),
            envelope("4", "someone@example.com", "Re: Other Project budget"),
        ])
        (self.wiki / "raw" / "old.bak").write_text("backup")
        self.assertEqual(self.watch(), "")
        self.add_mail([envelope("5", "client@example.com", "Signed contract")])
        out = self.watch("--full")
        self.assertIn("raw=0 mail=1", out)

    def test_rules_toml_alone_is_enough(self):
        self.write_rules('[mail]\nnoise_senders = ["*@news.example.com"]\n')
        self.add_mail([envelope("1", "updates@news.example.com", "Big sale")])
        self.assertEqual(self.watch(), "")

    def test_settings_in_rules_toml_are_ignored_and_reported(self):
        self.write_rules('disabled = ["raw"]\n[slack]\nauto_reply = true\n')
        (self.wiki / "raw" / "a.md").write_text("a")
        out = self.watch()
        self.assertIn("new raw=1", out)
        self.assertIn("rules.toml: ignored disabled, slack.auto_reply", out)

    def test_unreadable_rules_toml_is_reported(self):
        self.write_rules("[mail\n")
        self.assertIn("rules.toml unreadable", self.watch())

    # --- Google Drive (ingest-google-drive) -----------------------------------
    DRIVE_FILES = '''\
        [[files]]
        id = "FILE1"
        name = "Example tracker"
        access = "read"
        '''

    def add_drive(self, files=DRIVE_FILES, helper=True):
        if helper:
            drive = self.skills / "ingest-google-drive"
            drive.mkdir(exist_ok=True)
            (drive / "drive_track.py").write_text("")
        config = self.wiki / ".llm-wiki" / "google-drive" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(textwrap.dedent(files))

    def test_drive_is_due_once_per_full_cycle(self):
        self.add_drive()
        out = self.watch("--interval", "30m")
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("due drive=1 - run /ingest-sweep only drive", out)
        self.assertEqual(self.watch("--interval", "30m"), "")  # not due again yet
        self.assertIn("due drive=1", self.watch("--interval", "30m", "--full"))

    def test_a_full_pass_line_covers_drive(self):
        self.add_drive()
        (self.wiki / "raw" / "a.md").write_text("a")
        out = self.watch()
        self.assertIn("new raw=1 - run /ingest-sweep", out)
        self.assertNotIn("drive", out)
        # once raw/ has been announced, the next cycle names Drive again
        self.assertIn("due drive=1", self.watch("--full"))

    def test_drive_needs_the_skill_and_tracked_files(self):
        self.add_drive(helper=False)
        self.assertEqual(self.watch("--full"), "")
        self.add_drive(files="# no files yet\n")
        self.assertEqual(self.watch("--full"), "")
        self.add_drive(files='[[files]]\nname = "no id"\n')
        self.assertEqual(self.watch("--full"), "")
        self.add_drive(files=self.DRIVE_FILES + '[[files]]\nid = "FILE2"\n')
        self.assertIn("due drive=2", self.watch("--full"))

    def test_drive_can_be_disabled_or_left_out(self):
        self.add_drive()
        self.write_config('disabled = ["drive"]\n')
        self.assertEqual(self.watch("--full"), "")
        self.write_config("")
        self.assertEqual(self.watch("--only", "raw", "--full"), "")
        self.assertIn("due drive=1", self.watch("--only", "drive", "--full"))

    def test_unreadable_drive_config_is_reported(self):
        self.add_drive(files="[[files]\n")
        self.assertIn("google-drive config.toml unreadable", self.watch())

    # --- single instance ---------------------------------------------------
    def start_watcher(self):
        process = subprocess.Popen(
            [sys.executable, str(self.sweep / "ingest_watch.py"),
             "--wiki", str(self.wiki), "--interval", "60m"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())
        pid_file = self.state / "watch.pid"
        deadline = time.time() + 30
        while time.time() < deadline:
            if pid_file.is_file() and pid_file.read_text().strip() == str(process.pid):
                return process
            time.sleep(0.05)
        self.fail("watcher did not write watch.pid")

    def test_a_second_watcher_refuses_to_start(self):
        first = self.start_watcher()
        result = subprocess.run(
            [sys.executable, str(self.sweep / "ingest_watch.py"), "--wiki", str(self.wiki)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"watcher already running (pid {first.pid})", result.stdout)
        first.terminate()
        first.wait(timeout=30)
        self.assertFalse((self.state / "watch.pid").exists())

    def test_a_stale_pid_file_is_replaced(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        self.state.mkdir(parents=True)
        (self.state / "watch.pid").write_text(f"{dead.pid}\n")
        watcher = self.start_watcher()
        watcher.terminate()
        watcher.wait(timeout=30)
        self.assertFalse((self.state / "watch.pid").exists())

    def test_once_does_not_take_the_pid_file(self):
        self.watch()
        self.assertFalse((self.state / "watch.pid").exists())

    def test_missing_wiki_is_reported_and_exits(self):
        result = subprocess.run(
            [sys.executable, str(self.sweep / "ingest_watch.py"), "--once",
             "--wiki", self.temp.name],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("wiki root not found", result.stdout)

    def test_interval_must_be_at_least_a_minute(self):
        result = subprocess.run(
            [sys.executable, str(self.sweep / "ingest_watch.py"), "--interval", "30s"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("at least 1 minute", result.stderr)


if __name__ == "__main__":
    unittest.main()
