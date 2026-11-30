"""Run the acceptance assertions against temporary altered copies."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTATIONS = (
    ("target max 2 -> 25", "fleet.json", '"target_max": 2', '"target_max": 25',
     "test_plan_targets_two_percent_and_covers_advice"),
    ("pace window 6h -> 24h", "fleet.json", '"pace_hours": 6', '"pace_hours": 24',
     "test_pace_uses_configured_six_hour_window"),
    ("sliding shift -> reset", "fleet_limits/policy.py", "previous_at < old <= observed_at < new",
     "new > old", "test_sliding_shift_is_not_reset"),
    ("no 36h signal tier", "fleet.json", '{"hours": 36, "leftover": 15}, ', "",
     "test_early_signals_start_loading_before_the_alert_horizon"),
)


def main():
    failed = False
    for label, filename, original, replacement, test in MUTATIONS:
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory)
            for name in ("fleet_limits", "tests"):
                shutil.copytree(ROOT / name, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copyfile(ROOT / "fleet.json", copy / "fleet.json")
            target = copy / filename
            body = target.read_text(encoding="utf-8")
            if body.count(original) != 1:
                raise ValueError(f"mutation requires exactly one match: {label}")
            target.write_text(body.replace(original, replacement, 1), encoding="utf-8")
            environment = dict(os.environ, PYTHONPATH=".", PYTHONDONTWRITEBYTECODE="1")
            result = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests",
                 "-p", "test_policy.py", "-k", test],
                cwd=copy, capture_output=True, text=True, env=environment, check=False,
            )
            killed = (result.returncode == 1 and f"FAIL: {test}" in result.stderr
                      and "AssertionError" in result.stderr and "Ran 1 test" in result.stderr)
            print(f"{'KILLED' if killed else 'NOT KILLED'} | {label} | {test}")
            failed |= not killed
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
