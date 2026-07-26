import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))
sys.path.insert(0, str(SKILL_DIR / "scripts" / "billing"))
sys.path.insert(0, str(SKILL_DIR / "scripts" / "forecasting"))
sys.path.insert(0, str(SKILL_DIR / "scripts" / "optimization"))
sys.path.insert(0, str(SKILL_DIR / "scripts" / "planning"))
sys.path.insert(0, str(SKILL_DIR / "scripts" / "sizing"))
sys.path.insert(0, str(SKILL_DIR / "scripts" / "timeseries"))

from analyze_timeseries import analyze_timeseries  # noqa: E402
from audit_bill_summary import audit_bill_summary  # noqa: E402
from forecast_input import load_forecast_request  # noqa: E402
from generate_examples import generate_examples  # noqa: E402
from optimization_engine import optimize_household_energy  # noqa: E402
from robust_engine import robust_plan  # noqa: E402
from system_sizing import calculate_system_size  # noqa: E402
from validate import validate_timeseries  # noqa: E402


class ExampleGenerationTests(unittest.TestCase):
    def test_generates_all_examples_deterministically(self):
        expected = [
            "appliance.json",
            "bill-summary.json",
            "forecast.json",
            "ingestion-mapping.json",
            "optimization.json",
            "robust-planning.json",
            "robust-planning-config.json",
            "sizing.json",
            "timeseries.json",
        ]
        with (
            tempfile.TemporaryDirectory() as first,
            tempfile.TemporaryDirectory() as second,
        ):
            first_paths = generate_examples(first)
            generate_examples(second)
            self.assertEqual([path.name for path in first_paths], expected)
            for name in expected:
                self.assertEqual(
                    (Path(first) / name).read_bytes(),
                    (Path(second) / name).read_bytes(),
                )

    def test_existing_workflow_examples_satisfy_runtime_contracts(self):
        with tempfile.TemporaryDirectory() as directory:
            generate_examples(directory)
            root = Path(directory)
            timeseries = json.loads(
                (root / "timeseries.json").read_text(encoding="utf-8")
            )
            bill_summary = json.loads(
                (root / "bill-summary.json").read_text(encoding="utf-8")
            )
            analysis = analyze_timeseries(timeseries)
            validation = validate_timeseries(timeseries)
            bill_audit = audit_bill_summary(bill_summary)
            forecast = load_forecast_request(root / "forecast.json")

        self.assertEqual(analysis["period"]["sample_count"], 24)
        self.assertTrue(validation["valid"], validation)
        self.assertTrue(
            all(
                coverage["coverage_ratio"] == 1.0
                for coverage in validation["field_coverage"].values()
            )
        )
        self.assertEqual(bill_audit["audit_status"], "matched")
        self.assertEqual(bill_audit["recalculated"]["total"], 271)
        self.assertEqual(len(forecast.history), 168)
        self.assertEqual(len(forecast.future), 24)
        self.assertEqual(
            forecast.future[0].timestamp - forecast.history[-1].timestamp,
            timedelta(hours=1),
        )

    def test_optimization_and_sizing_examples_satisfy_runtime_contracts(self):
        with tempfile.TemporaryDirectory() as directory:
            generate_examples(directory)
            root = Path(directory)
            optimization = json.loads(
                (root / "optimization.json").read_text(encoding="utf-8")
            )
            robust = json.loads(
                (root / "robust-planning.json").read_text(encoding="utf-8")
            )
            sizing = json.loads(
                (root / "sizing.json").read_text(encoding="utf-8")
            )
            optimization_result = optimize_household_energy(optimization)
            robust_result = robust_plan(robust)
            sizing_result = calculate_system_size(sizing)

        self.assertEqual(optimization_result["status"], "ok")
        self.assertEqual(optimization_result["horizon_hours"], 24)
        self.assertEqual(len(optimization_result["hourly"]), 24)
        self.assertEqual(robust_result["status"], "ok")
        self.assertEqual(
            robust_result["robustness_certificate"]["status"], "passed"
        )
        self.assertEqual(sizing_result["status"], "ok")
        self.assertEqual(
            sizing_result["estimate_type"], "preliminary_system_sizing"
        )


if __name__ == "__main__":
    unittest.main()
