import json
import subprocess
import sys
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
CLI = SKILL_DIR / "scripts" / "optimization" / "optimize.py"


class OptimizationCliTests(unittest.TestCase):
    def _payload(self):
        return {
            "load_kwh": [1.0] * 24,
            "pv_kwh": [0.0] * 24,
            "import_price_per_kwh": [0.5] * 24,
            "constraints": {"allow_grid_charging": False},
        }

    def test_reads_stdin_and_writes_json(self):
        completed = subprocess.run(
            [sys.executable, str(CLI), "--input", "-"],
            input=json.dumps(self._payload()),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["hourly"]), 24)

    def test_invalid_request_is_json_error(self):
        payload = self._payload()
        payload["load_kwh"] = [1.0] * 23
        completed = subprocess.run(
            [sys.executable, str(CLI), "--input", "-"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 2)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "error")
        self.assertIn("24", result["error"])


if __name__ == "__main__":
    unittest.main()
