"""Exercise scheduled jobs with local fixtures and a simulated clock."""

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

import daily


class DailyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "results" / ".daily.sqlite3"
        self.times = daily.parse_times(daily.DEFAULT_TIMES)

    def test_five_jobs_with_restart_and_missed_slot(self):
        (self.root / "main.py").write_text(
            "import os, sys\n"
            "assert sys.stdin.read() == ''\n"
            "with open('renders', 'a') as output:\n"
            "    output.write(os.environ['RVM_SINGLE_RENDER'])\n"
        )
        with patch.object(daily, "ROOT", self.root), redirect_stdout(io.StringIO()):
            for _ in range(2):
                with daily.schedule_db(self.db) as db:
                    for hour in range(24):
                        daily.render_due(db, datetime(2026, 1, 1, hour), self.times)
                        daily.render_due(db, datetime(2026, 1, 1, hour, 0, 50), self.times)
            self.assertEqual((self.root / "renders").read_text(), "11111")
            with daily.schedule_db(self.db) as db:
                daily.render_due(db, datetime(2026, 1, 2, 9, 1), self.times)
                daily.render_due(db, datetime(2026, 1, 2, 12), self.times)
            self.assertEqual((self.root / "renders").read_text(), "111111")

    def test_concurrent_scheduler_is_rejected(self):
        with daily.schedule_db(self.db):
            with self.assertRaisesRegex(SystemExit, "another copy"):
                with daily.schedule_db(self.db):
                    self.fail("A second scheduler acquired the lock")

    def test_dst_transitions(self):
        local = ZoneInfo("America/Chicago")
        with daily.schedule_db(self.db) as db, patch.object(daily, "run_job") as run:
            for hour in (7, 8):
                spring = datetime(2026, 3, 8, hour, 30, tzinfo=timezone.utc).astimezone(local)
                daily.render_due(db, spring, ["02:30"])
            run.assert_not_called()
            for hour in (6, 7):
                fall = datetime(2026, 11, 1, hour, 30, tzinfo=timezone.utc).astimezone(local)
                daily.render_due(db, fall, ["01:30"])
            run.assert_called_once_with("main.py", timeout=3600)

    def test_pending_between_slots(self):
        with daily.schedule_db(self.db) as db, patch.object(daily, "datetime") as clock, \
                patch.object(daily, "run_job") as run, patch.object(daily, "time") as timer:
            clock.now.return_value = datetime(2026, 1, 1, 8, 30)
            timer.monotonic.side_effect = [0, 0, 299, 300, 300]
            timer.sleep.side_effect = [None, None, KeyboardInterrupt]
            with self.assertRaises(KeyboardInterrupt):
                daily.run_schedule(db, self.times, None, "both")
            self.assertEqual(run.call_args_list, [
                call("autopublish.py", "--to", "both", "pending", timeout=240)
            ] * 2)

    def test_timed_out_job_keeps_claim(self):
        with daily.schedule_db(self.db) as db, patch.object(subprocess, "run") as run, \
                redirect_stderr(io.StringIO()):
            run.side_effect = subprocess.TimeoutExpired("main.py", 3600)
            for _ in range(2):
                daily.render_due(db, datetime(2026, 1, 1, 9), self.times)
            run.assert_called_once()

    def test_cli_dry_run_and_disabled_uploads(self):
        output = io.StringIO()
        modules = {"dotenv": Mock(), "autopublish": Mock(enabled_targets=lambda: ())}
        with patch.dict(sys.modules, modules), patch.object(daily, "ROOT", self.root), \
                redirect_stdout(output), redirect_stderr(io.StringIO()):
            daily.main(["--dry-run", "--timezone", "UTC", "--times", "18:30,09:00"])
            self.assertIn("(UTC): 09:00, 18:30", output.getvalue())
            modules["dotenv"].load_dotenv.assert_not_called()
            for args in ([], ["--times", "09:00,9:00"], ["--times", "24:00"], ["--timezone", "/"]):
                with self.assertRaises(SystemExit):
                    daily.main(args)
            self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
