import json
import subprocess
import sys
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
CLI = SKILL_DIR / "scripts" / "billing" / "calculate_bill.py"


class BillingCliTests(unittest.TestCase):
    def test_reads_stdin_and_emits_json(self):
        payload = {
            "currency": "USD",
            "points": [{"timestamp": "2026-07-01T00:00:00Z", "import_kwh": 2}],
            "tariff": {"import_rate_per_kwh": 0.25},
        }
        completed = subprocess.run(
            [sys.executable, str(CLI), "--input", "-"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["total"], 0.5)

    def test_invalid_input_is_json_error(self):
        completed = subprocess.run(
            [sys.executable, str(CLI), "--input", "-"],
            input=(
                '{"currency":"USD","points":[{"timestamp":'
                '"2026-07-01T00:00:00Z","import_kwh":NaN}],"tariff":{}}'
            ),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 2)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "error")
        self.assertIn("finite number", result["error"])


if __name__ == "__main__":
    unittest.main()
