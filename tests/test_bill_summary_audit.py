import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
BILLING_DIR = SKILL_DIR / "scripts" / "billing"
sys.path.insert(0, str(BILLING_DIR))

from audit_bill_summary import (  # noqa: E402
    BillSummaryInputError,
    audit_bill_summary,
)


class BillSummaryAuditTests(unittest.TestCase):
    def _request(self):
        return {
            "currency": "CNY",
            "billing_period": {"start": "2026-06-01", "end": "2026-06-30"},
            "energy_bands": [
                {"name": "peak", "import_kwh": 100, "import_rate_per_kwh": 1.0},
                {
                    "name": "valley",
                    "import_kwh": 200,
                    "import_rate_per_kwh": 0.5,
                    "export_kwh": 20,
                    "export_rate_per_kwh": 0.2,
                },
            ],
            "fixed_charges": [{"name": "service", "amount": 10}],
            "demand_charge": {
                "name": "monthly peak",
                "demand_kw": 5,
                "rate_per_kw": 8,
            },
            "tax_rate": 0.1,
            "declared": {
                "import_kwh": 300,
                "export_kwh": 20,
                "import_charge": 200,
                "export_credit": 4,
                "subtotal": 246,
                "tax": 25,
                "total": 271,
            },
            "meter": {"start_kwh": 1000, "end_kwh": 1300},
        }

    def test_recalculates_and_matches_summary_bill(self):
        result = audit_bill_summary(self._request())

        self.assertEqual(result["audit_status"], "matched")
        self.assertEqual(result["energy"]["import_kwh"], 300)
        self.assertEqual(result["energy"]["meter_usage_kwh"], 300)
        self.assertEqual(result["recalculated"]["import_charge"], 200)
        self.assertEqual(result["recalculated"]["export_credit"], 4)
        self.assertEqual(result["recalculated"]["total"], 271)
        self.assertTrue(
            all(
                check["status"] in {"pass", "not_provided"}
                for check in result["checks"]
            )
        )

    def test_reports_declared_and_meter_mismatches(self):
        request = self._request()
        request["declared"]["total"] = 280
        request["meter"]["end_kwh"] = 1290

        result = audit_bill_summary(request)

        self.assertEqual(result["audit_status"], "mismatch")
        self.assertIn("declared_mismatch:total", result["warnings"])
        self.assertIn("declared_mismatch:meter_usage", result["warnings"])

    def test_reports_partial_rate_coverage(self):
        request = self._request()
        del request["energy_bands"][1]["import_rate_per_kwh"]
        request.pop("declared")
        request.pop("meter")

        result = audit_bill_summary(request)

        self.assertEqual(result["audit_status"], "recalculated_only")
        self.assertAlmostEqual(result["coverage"]["import_energy"], 1 / 3, places=6)
        self.assertIn("unpriced_import_energy", result["warnings"])

    def test_rejects_duplicate_band_names(self):
        request = self._request()
        request["energy_bands"][1]["name"] = "peak"
        with self.assertRaisesRegex(BillSummaryInputError, "必须唯一"):
            audit_bill_summary(request)

    def test_rejects_invalid_period_and_meter(self):
        request = self._request()
        request["billing_period"] = {"start": "2026-07-01", "end": "2026-06-01"}
        with self.assertRaisesRegex(BillSummaryInputError, "不得早于"):
            audit_bill_summary(request)

        request = self._request()
        request["meter"] = {"start_kwh": 1300, "end_kwh": 1000}
        with self.assertRaisesRegex(BillSummaryInputError, "不得小于"):
            audit_bill_summary(request)

    def test_cli_returns_structured_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            path.write_text("{}", encoding="utf-8")
            completed = subprocess.run(
                [
                    sys.executable,
                    str(BILLING_DIR / "audit_bill_summary.py"),
                    "--input",
                    str(path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["status"], "error")


if __name__ == "__main__":
    unittest.main()
