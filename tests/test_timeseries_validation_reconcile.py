import sys
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
TIMESERIES_DIR = SKILL_DIR / "scripts" / "timeseries"
sys.path.insert(0, str(TIMESERIES_DIR))

from reconcile import reconcile_timeseries  # noqa: E402


def point(timestamp, pv=0, discharge=0, grid_import=0, load=0, charge=0, export=0):
    return {
        "timestamp": timestamp,
        "pv_w": pv,
        "battery_discharge_w": discharge,
        "grid_import_w": grid_import,
        "load_w": load,
        "battery_charge_w": charge,
        "grid_export_w": export,
    }


class TimeseriesReconciliationTests(unittest.TestCase):
    def test_reconciles_balanced_complete_intervals(self):
        result = reconcile_timeseries(
            {
                "expected_interval_minutes": 60,
                "points": [
                    point("2026-01-01T00:00:00Z", pv=1000, load=800, charge=200),
                    point("2026-01-01T01:00:00Z", grid_import=500, load=500),
                    point("2026-01-01T02:00:00Z"),
                ],
            }
        )

        self.assertEqual(result["period"]["valid_interval_count"], 2)
        self.assertEqual(result["period"]["analyzed_hours"], 2.0)
        self.assertEqual(result["energy"]["pv_kwh"], 1.0)
        self.assertEqual(result["energy"]["load_kwh"], 1.3)
        self.assertEqual(result["balance"]["residual_kwh"], 0.0)
        self.assertEqual(result["confidence"]["level"], "high")

    def test_does_not_integrate_across_gap(self):
        result = reconcile_timeseries(
            {
                "expected_interval_minutes": 60,
                "points": [
                    point("2026-01-01T00:00:00Z", grid_import=1000, load=1000),
                    point("2026-01-01T01:00:00Z", grid_import=900, load=900),
                    point("2026-01-01T05:00:00Z", grid_import=800, load=800),
                    point("2026-01-01T06:00:00Z"),
                ],
            }
        )

        self.assertEqual(result["period"]["valid_interval_count"], 2)
        self.assertEqual(result["period"]["excluded_interval_count"], 1)
        self.assertEqual(result["energy"]["grid_import_kwh"], 1.8)
        self.assertEqual(result["period"]["analyzed_hours"], 2.0)

    def test_excludes_missing_channel_instead_of_assuming_zero(self):
        first = point("2026-01-01T00:00:00Z", grid_import=1000, load=1000)
        first.pop("battery_charge_w")
        result = reconcile_timeseries(
            {"points": [first, point("2026-01-01T01:00:00Z")]}
        )

        self.assertEqual(result["period"]["valid_interval_count"], 0)
        self.assertEqual(result["confidence"]["level"], "insufficient")
        self.assertIn("battery_charge_w", result["suspected_missing_channels"])

    def test_residual_direction_identifies_candidate_demand_channels(self):
        result = reconcile_timeseries(
            {
                "points": [
                    point("2026-01-01T00:00:00Z", pv=1000, load=600),
                    point("2026-01-01T01:00:00Z"),
                ]
            }
        )

        self.assertEqual(result["balance"]["residual_kwh"], 0.4)
        inferred = result["missing_channel_evidence"]["inferred_from_residual_direction"]
        self.assertEqual(inferred, ["load_w", "battery_charge_w", "grid_export_w"])
        self.assertEqual(result["confidence"]["level"], "medium")


if __name__ == "__main__":
    unittest.main()
