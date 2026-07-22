import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts" / "analytics" / "compare_periods.py"
sys.path.insert(0, str(SKILL_DIR / "scripts" / "analytics"))

from compare_periods import compare_periods  # noqa: E402


def period(start, loads, *, days=None, tariff=0.5):
    origin = datetime.fromisoformat(start)
    result = {
        "tariff_per_kwh": tariff,
        "points": [
            {
                "timestamp": (origin + timedelta(hours=index)).isoformat(),
                "load_w": load,
                "grid_import_w": load,
            }
            for index, load in enumerate(loads)
        ],
    }
    if days is not None:
        result["days"] = days
    return result


class PeriodComparisonTests(unittest.TestCase):
    def test_normalizes_energy_and_cost_by_days(self):
        result = compare_periods({
            "baseline": period("2026-01-01T00:00:00Z", [1000, 1000], days=1),
            "comparison": period("2026-02-01T00:00:00Z", [2000, 2000], days=2),
        })

        load = result["changes"]["energy"]["load_kwh_per_day"]
        self.assertEqual(load["baseline"], 2)
        self.assertEqual(load["comparison"], 2)
        self.assertEqual(load["percent_change"], 0)
        self.assertEqual(result["changes"]["grid_import_cost_per_day"]["absolute_change"], 0)

    def test_can_compare_unnormalized_totals(self):
        result = compare_periods({
            "baseline": period("2026-01-01T00:00:00Z", [1000, 1000]),
            "comparison": period("2026-02-01T00:00:00Z", [2000, 2000]),
            "normalize_by_days": False,
        })

        load = result["changes"]["energy"]["load_kwh"]
        self.assertEqual(load["absolute_change"], 2)
        self.assertFalse(load["normalized_by_days"])

    def test_reports_peak_base_and_cost_changes(self):
        result = compare_periods({
            "baseline": period("2026-01-01T00:00:00Z", [100, 200, 300], days=1),
            "comparison": period("2026-02-01T00:00:00Z", [200, 400, 600], days=1),
        })

        self.assertEqual(result["changes"]["peak_load_w"]["absolute_change"], 300)
        self.assertEqual(result["changes"]["base_load_p10_w"]["percent_change"], 100)
        self.assertEqual(result["changes"]["grid_import_cost_per_day"]["percent_change"], 100)

    def test_evidence_reports_gaps_coverage_and_day_source(self):
        baseline = period("2026-01-01T00:00:00Z", [100, 100, 100])
        baseline["points"][2]["timestamp"] = "2026-01-01T05:00:00+00:00"
        baseline["points"][1].pop("grid_import_w")
        baseline["points"][1]["tariff_per_kwh"] = None
        baseline.pop("tariff_per_kwh")
        result = compare_periods({"baseline": baseline, "comparison": period("2026-02-01T00:00:00Z", [100, 100])})

        evidence = result["evidence"]["baseline"]
        self.assertEqual(evidence["gap_count"], 1)
        self.assertLess(evidence["channel_coverage_ratio"]["grid_import_w"], 1)
        self.assertEqual(evidence["normalization_days_source"], "analyzed_hours_divided_by_24")

    def test_zero_baseline_has_null_percent_change(self):
        result = compare_periods({
            "baseline": period("2026-01-01T00:00:00Z", [0, 0], days=1),
            "comparison": period("2026-02-01T00:00:00Z", [100, 100], days=1),
        })

        self.assertIsNone(result["changes"]["energy"]["load_kwh_per_day"]["percent_change"])
        self.assertIsNone(result["changes"]["peak_load_w"]["percent_change"])

    def test_cli_returns_structured_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            request = Path(temp_dir) / "invalid.json"
            request.write_text(json.dumps({"baseline": {}, "comparison": {}}), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--input", str(request)],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(completed.returncode, 1)
        self.assertEqual(json.loads(completed.stdout)["status"], "error")


if __name__ == "__main__":
    unittest.main()
