import json
import os
import stat
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1] / "refresh_slack.sh"
).resolve()


class RefreshSlackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.raw_slack = self.root / "raw" / "Slack"
        self.raw_slack.mkdir(parents=True)
        self.fake_slackdump = self.root / "fake-slackdump.sh"
        self.calls = self.root / "calls.txt"
        self.fake_slackdump.write_text(
            "#!/usr/bin/env bash\n"
            "set -u\n"
            "printf '%s\\n' \"$*\" >> \"$CALLS_FILE\"\n"
            "printf 'fake slackdump output for %s\\n' \"$*\"\n"
            "if [[ \"${FAIL_RESUME:-0}\" == 1 && \"$1\" == \"resume\" && \"$2\" != \"--dedupe\" ]]; then exit 7; fi\n"
            "if [[ \"${FAIL_DEDUPE:-0}\" == 1 && \"$2\" == \"--dedupe\" ]]; then exit 9; fi\n",
            encoding="utf-8",
        )
        self.fake_slackdump.chmod(
            self.fake_slackdump.stat().st_mode | stat.S_IXUSR
        )

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def run_refresh(self, *archives: Path, **extra_env: str) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env.update(
            {
                "SLACKDUMP_BIN": str(self.fake_slackdump),
                "CALLS_FILE": str(self.calls),
                **extra_env,
            }
        )
        return subprocess.run(
            [str(SCRIPT), *(str(archive) for archive in archives)],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def make_archive(self, name: str) -> Path:
        archive = self.raw_slack / name
        archive.mkdir()
        (archive / "slackdump.sqlite").touch()
        return archive

    def summary_for(self, archive: Path) -> dict:
        return json.loads(
            (
                self.root
                / ".llm-wiki"
                / "slack"
                / archive.name
                / "refresh"
                / "latest.json"
            ).read_text(encoding="utf-8")
        )

    def write_fake_helper(self) -> Path:
        helper = self.root / "fake-send-slack.py"
        helper.write_text(
            "import os, sys\n"
            "open(os.environ['CALLS_FILE'], 'a').write('helper ' + ' '.join(sys.argv[1:]) + '\\n')\n"
            "sys.exit(int(os.environ.get('HELPER_EXIT', '0')))\n",
            encoding="utf-8",
        )
        return helper

    def test_reconciles_send_manifest_after_successful_refresh(self) -> None:
        archive = self.make_archive("slackdump_20260920_101010")
        state = self.root / ".llm-wiki" / "slack"
        state.mkdir(parents=True)
        (state / "send-slack-manifest.jsonl").write_text("{}\n", encoding="utf-8")
        helper = self.write_fake_helper()

        result = self.run_refresh(archive, SEND_SLACK_HELPER=str(helper), HELPER_EXIT="3")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("helper reconcile", self.calls.read_text(encoding="utf-8"))
        self.assertIn("send-slack reconcile failed", result.stderr)

    def test_skips_reconcile_without_manifest_or_after_failure(self) -> None:
        archive = self.make_archive("slackdump_20260920_101010")
        helper = self.write_fake_helper()

        self.run_refresh(archive, SEND_SLACK_HELPER=str(helper))
        state = self.root / ".llm-wiki" / "slack"
        (state / "send-slack-manifest.jsonl").write_text("{}\n", encoding="utf-8")
        self.run_refresh(archive, SEND_SLACK_HELPER=str(helper), FAIL_RESUME="1")

        self.assertNotIn("helper", self.calls.read_text(encoding="utf-8"))

    def test_finds_send_slack_installed_beside_refresh_slack(self) -> None:
        archive = self.make_archive("slackdump_20260920_101010")
        state = self.root / ".llm-wiki" / "slack"
        state.mkdir(parents=True)
        (state / "send-slack-manifest.jsonl").write_text("{}\n", encoding="utf-8")
        skills = self.root / ".claude" / "skills"
        (skills / "refresh-slack").mkdir(parents=True)
        installed = skills / "refresh-slack" / "refresh_slack.sh"
        shutil.copy2(SCRIPT, installed)
        (skills / "send-slack").mkdir()
        helper = self.write_fake_helper()
        shutil.copy2(helper, skills / "send-slack" / "slack_send.py")

        env = os.environ.copy()
        env.pop("SEND_SLACK_HELPER", None)
        env.update({"SLACKDUMP_BIN": str(self.fake_slackdump), "CALLS_FILE": str(self.calls)})
        result = subprocess.run(
            [str(installed), str(archive)], cwd=self.root, env=env,
            text=True, capture_output=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Reconciling send-slack manifest", result.stdout)
        self.assertNotIn("helper is missing", result.stderr)
        self.assertIn("helper reconcile", self.calls.read_text(encoding="utf-8"))

    def test_reports_missing_helper_with_paths_checked(self) -> None:
        archive = self.make_archive("slackdump_20260920_101010")
        state = self.root / ".llm-wiki" / "slack"
        state.mkdir(parents=True)
        (state / "send-slack-manifest.jsonl").write_text("{}\n", encoding="utf-8")
        skills = self.root / ".claude" / "skills" / "refresh-slack"
        skills.mkdir(parents=True)
        installed = skills / "refresh_slack.sh"
        shutil.copy2(SCRIPT, installed)

        env = os.environ.copy()
        env.pop("SEND_SLACK_HELPER", None)
        env.update({"SLACKDUMP_BIN": str(self.fake_slackdump), "CALLS_FILE": str(self.calls)})
        result = subprocess.run(
            [str(installed), str(archive)], cwd=self.root, env=env,
            text=True, capture_output=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("helper is missing", result.stderr)
        self.assertIn("send-slack/slack_send.py", result.stderr)

    def refresh_dir(self, archive: Path) -> Path:
        return self.root / ".llm-wiki" / "slack" / archive.name / "refresh"

    def test_prunes_logs_by_file_name_date_and_status(self) -> None:
        from datetime import datetime, timedelta, timezone

        archive = self.make_archive("retention")
        logs = self.refresh_dir(archive) / "logs"
        logs.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def log(days_ago: int, status: str, offset_minutes: int = 0) -> Path:
            when = now - timedelta(days=days_ago, minutes=offset_minutes)
            stamp = when.strftime("%Y-%m-%dT%H%M%SZ")
            path = logs / f"{stamp}.log"
            path.write_text(f"[x] Refresh status: {status}\n", encoding="utf-8")
            return path  # mtime is now; only the name says how old it is

        old_success = log(10, "success")
        recent_success = log(2, "success")
        old_failure = log(10, "failed", offset_minutes=5)
        ancient_failure = log(40, "failed")
        unknown = logs / "notes.log"
        unknown.write_text("not a refresh log\n", encoding="utf-8")

        result = self.run_refresh(archive)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(old_success.exists())
        self.assertTrue(recent_success.exists())
        self.assertTrue(old_failure.exists())
        self.assertFalse(ancient_failure.exists())
        self.assertTrue(unknown.exists())
        self.assertEqual(len(list(logs.glob("*.log"))), 4)  # 3 kept + this run
        self.assertIn("Pruned 2 old refresh log(s)", result.stdout)

    def test_retention_is_configurable_and_validated(self) -> None:
        archive = self.make_archive("retention-config")
        result = self.run_refresh(archive, REFRESH_LOG_RETENTION_DAYS="seven")
        self.assertEqual(result.returncode, 2)
        self.assertIn("log_retention_days must be a whole number", result.stderr)

        logs = self.refresh_dir(archive) / "logs"
        logs.mkdir(parents=True)
        today = logs / "2000-01-01T000000Z.log"
        today.write_text("[x] Refresh status: failed\n", encoding="utf-8")
        self.run_refresh(archive, REFRESH_FAILED_LOG_RETENTION_DAYS="0")
        self.assertFalse(today.exists())

    def test_recreates_missing_log_directory(self) -> None:
        archive = self.make_archive("no-logs")
        self.run_refresh(archive)
        logs = self.refresh_dir(archive) / "logs"
        for path in logs.iterdir():
            path.unlink()
        logs.rmdir()

        result = self.run_refresh(archive)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list(logs.glob("*.log"))), 1)

    def test_lock_is_released_and_owner_recorded_while_held(self) -> None:
        archive = self.make_archive("lock-owner")
        lock = self.refresh_dir(archive) / ".lock"
        probe = self.root / "probe.sh"
        probe.write_text(
            "#!/usr/bin/env bash\n"
            f"cat '{lock}/owner' >> \"$CALLS_FILE\"\n",
            encoding="utf-8",
        )
        probe.chmod(0o755)

        result = self.run_refresh(archive, SLACKDUMP_BIN=str(probe))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pid=", self.calls.read_text(encoding="utf-8"))
        self.assertFalse(lock.exists())

    def test_stale_lock_with_dead_owner_is_taken_over(self) -> None:
        archive = self.make_archive("stale")
        lock = self.refresh_dir(archive) / ".lock"
        lock.mkdir(parents=True)
        dead = subprocess.Popen(["true"])
        dead.wait()
        (lock / "owner").write_text(f"pid={dead.pid}\nstarted_at=2026-12-10T00:00:00Z\n")

        result = self.run_refresh(archive)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Stale lock removed", result.stderr)
        self.assertIn(f"owner PID {dead.pid}", result.stderr)
        self.assertFalse(lock.exists())

    def test_live_lock_is_respected(self) -> None:
        archive = self.make_archive("live")
        lock = self.refresh_dir(archive) / ".lock"
        lock.mkdir(parents=True)
        (lock / "owner").write_text(f"pid={os.getpid()}\nstarted_at=2026-12-10T00:00:00Z\n")
        os.utime(lock, (0, 0))  # age alone never breaks a lock with a live owner

        result = self.run_refresh(archive)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"already running for {archive} (PID {os.getpid()}", result.stderr)
        self.assertFalse(self.calls.exists())
        self.assertTrue((lock / "owner").exists())

    def test_old_lock_without_owner_is_taken_over(self) -> None:
        archive = self.make_archive("legacy-lock")
        lock = self.refresh_dir(archive) / ".lock"
        lock.mkdir(parents=True)
        os.utime(lock, (0, 0))

        result = self.run_refresh(archive)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no owner record and older than 15 minutes", result.stderr)

    def test_reports_refresh_state_of_deleted_archive(self) -> None:
        archive = self.make_archive("current")
        orphan = self.root / ".llm-wiki" / "slack" / "deleted-archive"
        (orphan / "refresh" / "logs").mkdir(parents=True)
        (orphan / "slack-ingest-manifest.jsonl").write_text("{}\n")

        result = self.run_refresh(archive)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no archive named deleted-archive", result.stdout)
        self.assertNotIn("no archive named current", result.stdout)
        self.assertTrue((orphan / "refresh").exists())  # reported, never deleted

    def test_runs_resume_then_dedupe_and_writes_log_and_summary(self) -> None:
        archive = self.make_archive("project alpha")

        result = self.run_refresh(archive)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fake slackdump output for resume", result.stdout)
        self.assertIn("fake slackdump output for resume --dedupe", result.stdout)
        self.assertEqual(
            self.calls.read_text(encoding="utf-8").splitlines(),
            [f"resume {archive}", f"resume --dedupe {archive}"],
        )
        summary = self.summary_for(archive)
        self.assertEqual(summary["status"], "success")
        self.assertEqual(summary["resume"]["exit_code"], 0)
        self.assertEqual(summary["dedupe"]["exit_code"], 0)
        log_path = Path(summary["log"])
        self.assertTrue(log_path.is_file())
        log = log_path.read_text(encoding="utf-8")
        self.assertIn("fake slackdump output", log)
        self.assertIn("Refresh status: success", log)

    def test_resume_failure_skips_dedupe_and_records_failure(self) -> None:
        archive = self.make_archive("project-alpha")

        result = self.run_refresh(archive, FAIL_RESUME="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            self.calls.read_text(encoding="utf-8").splitlines(),
            [f"resume {archive}"],
        )
        summary = self.summary_for(archive)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["resume"]["exit_code"], 7)
        self.assertEqual(summary["dedupe"]["exit_code"], 1)
        self.assertIn("Skipping dedupe", Path(summary["log"]).read_text())

    def test_discovers_archives_through_linked_slack_root(self):
        archive = self.make_archive("one")
        external = self.root / "external"
        self.raw_slack.rename(external)
        self.raw_slack.symlink_to(external, target_is_directory=True)
        result = self.run_refresh()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.summary_for(archive)["status"], "success")

    def test_discovers_all_archives_when_no_arguments_are_given(self) -> None:
        first = self.make_archive("first")
        second = self.make_archive("second")

        result = self.run_refresh()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / ".llm-wiki" / "slack" / first.name).is_dir())
        self.assertTrue((self.root / ".llm-wiki" / "slack" / second.name).is_dir())
        self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), 4)

    def test_existing_lock_prevents_refresh(self) -> None:
        archive = self.make_archive("locked")
        lock = self.root / ".llm-wiki" / "slack" / archive.name / "refresh" / ".lock"
        lock.mkdir(parents=True)

        result = self.run_refresh(archive)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already running", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_dedupe_failure_is_reported(self) -> None:
        archive = self.make_archive("dedupe-fails")

        result = self.run_refresh(archive, FAIL_DEDUPE="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            self.calls.read_text(encoding="utf-8").splitlines(),
            [f"resume {archive}", f"resume --dedupe {archive}"],
        )
        summary = self.summary_for(archive)
        self.assertEqual(summary["resume"]["exit_code"], 0)
        self.assertEqual(summary["dedupe"]["exit_code"], 9)
        self.assertEqual(summary["status"], "failed")

    def assert_rejected_without_side_effects(self, result: subprocess.CompletedProcess) -> None:
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists(), "Slackdump must not be called")
        state = self.root / ".llm-wiki" / "slack"
        self.assertEqual(list(state.iterdir()) if state.exists() else [], [])

    def test_rejects_dot_as_archive(self) -> None:
        self.make_archive("slackdump_20260920_101010")

        result = self.run_refresh(".")

        self.assert_rejected_without_side_effects(result)
        self.assertIn("not a Slackdump archive (no slackdump.sqlite): .", result.stderr)

    def test_rejects_empty_archive_path(self) -> None:
        result = self.run_refresh("")

        self.assert_rejected_without_side_effects(result)
        self.assertIn("empty archive path", result.stderr)

    def test_channel_folder_with_one_archive_suggests_the_archive(self) -> None:
        channel = self.raw_slack / "general"
        channel.mkdir()
        archive = channel / "slackdump_20261116_135207"
        archive.mkdir()
        (archive / "slackdump.sqlite").touch()

        result = self.run_refresh(Path("raw/Slack/general"))

        self.assert_rejected_without_side_effects(result)
        self.assertIn("no slackdump.sqlite): raw/Slack/general", result.stderr)
        self.assertIn(
            "Did you mean raw/Slack/general/slackdump_20261116_135207?", result.stderr
        )

    def test_folder_without_archive_is_rejected_without_suggestion(self) -> None:
        empty = self.raw_slack / "not-an-archive"
        empty.mkdir()
        (empty / "notes").mkdir()

        result = self.run_refresh(Path("raw/Slack/not-an-archive"))

        self.assert_rejected_without_side_effects(result)
        self.assertIn("no slackdump.sqlite): raw/Slack/not-an-archive", result.stderr)
        self.assertNotIn("Did you mean", result.stderr)


if __name__ == "__main__":
    unittest.main()
