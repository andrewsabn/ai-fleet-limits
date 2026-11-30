import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AT = "2030-01-07T10:00:00Z"


class CLITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = str(Path(directory.name) / "test.sqlite3")

    def cli(self, *args, payload=None):
        return subprocess.run(
            [sys.executable, "-m", "fleet_limits", "--db", self.db, "--at", AT, *args],
            cwd=ROOT, input=payload, capture_output=True, text=True, check=False,
        )

    def test_capture_to_plan_and_pick_in_both_languages(self):
        body = (ROOT / "tests/fixtures/claude.json").read_text()
        capture = self.cli("--capture", "claude", payload=body)
        self.assertEqual(capture.returncode, 0, capture.stderr)
        result = self.cli("--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("claude 7d remaining=22.0%", result.stdout)
        self.assertIn("выключен", self.cli("--plan", "--lang", "ru").stdout)
        selection = self.cli("--pick", "kimi", "claude", "--cost", "2")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertEqual(selection.stdout.split()[0], "claude")

    def test_import_rejects_entire_batch_and_redacts_invalid_input(self):
        good = json.dumps({"provider": "claude", "observed_at": AT,
                           "windows": {"7d": {"remaining": 10}}})
        result = self.cli("--import", "-", payload=good + "\nCANARY\n")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("CANARY", result.stderr)
        self.assertNotIn("remaining=", self.cli("--plan").stdout)

    def test_no_eligible_worker_has_distinct_status(self):
        result = self.cli("--pick", "claude")
        self.assertEqual(result.returncode, 1)

    def test_example_history_drives_all_requested_reports(self):
        result = self.cli("--import", "examples/week.jsonl")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("spend", self.cli("--plan").stdout)
        self.assertIn("wasted", self.cli("--wasted").stdout)
        alerts = self.cli("--alerts")
        self.assertIn("ALERT", alerts.stdout)
        self.assertIn("WASTED", alerts.stdout)
        self.assertNotIn("WASTED", self.cli("--alerts").stdout)
        role = self.cli("--pick", "executor", "--cost", "2").stdout.splitlines()
        self.assertEqual(role[0], "executor effort=high controller=controller")
        self.assertEqual(role[1].split()[0], "codex")
        early = self.cli("--alerts", "--at", "2030-01-06T12:00:00Z").stdout
        self.assertIn("SIGNAL | gemini 7d forecast=39.0%", early)
        self.assertNotIn("ALERT", early)
