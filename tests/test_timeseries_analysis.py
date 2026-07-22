import sys
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

from analyze_timeseries import analyze_timeseries  # noqa: E402


class TimeseriesAnalysisTests(unittest.TestCase):
    def test_builds_energy_and_cost_profile(self):
        result = analyze_timeseries(
            {
                "tariff_per_kwh": 0.5,
                "period_end": "2026-01-01T03:00:00+08:00",
                "points": [
                    {
                        "timestamp": "2026-01-01T00:00:00+08:00",
                        "load_w": 1000,
                        "pv_w": 0,
                        "grid_import_w": 1000,
                        "grid_export_w": 0,
                    },
                    {
                        "timestamp": "2026-01-01T01:00:00+08:00",
                        "load_w": 2000,
                        "pv_w": 2500,
                        "grid_import_w": 0,
                        "grid_export_w": 500,
                    },
                    {
                        "timestamp": "2026-01-01T02:00:00+08:00",
                        "load_w": 1000,
                        "pv_w": 1000,
                        "grid_import_w": 0,
                        "grid_export_w": 0,
                    },
                ],
            }
        )
        self.assertEqual(result["energy"]["load_kwh"], 4.0)
        self.assertEqual(result["energy"]["pv_kwh"], 3.5)
        self.assertEqual(result["cost"]["grid_import_cost"], 0.5)
        self.assertEqual(result["load_profile"]["peak_w"], 2000.0)
        self.assertAlmostEqual(
            result["performance"]["pv_self_consumption_ratio"], 3 / 3.5, places=6
        )

    def test_reports_gaps_and_partial_tariff(self):
        result = analyze_timeseries(
            {
                "period_end": "2026-01-01T06:00:00Z",
                "points": [
                    {"timestamp": "2026-01-01T00:00:00Z", "load_w": 100},
                    {"timestamp": "2026-01-01T01:00:00Z", "load_w": 100},
                    {
                        "timestamp": "2026-01-01T05:00:00Z",
                        "load_w": 100,
                        "tariff_per_kwh": 1,
                    },
                ]
            }
        )
        warnings = result["data_quality"]["warnings"]
        self.assertIn("measurement_gaps_detected", warnings)
        self.assertIn("cost_is_partial_due_to_missing_tariff_or_import_measurement", warnings)
        self.assertEqual(result["period"]["analyzed_hours"], 2.0)
        self.assertIn("pv_w", result["data_quality"]["missing_channels"])

    def test_rejects_naive_and_duplicate_timestamps(self):
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            analyze_timeseries(
                {
                    "points": [
                        {"timestamp": "2026-01-01T00:00:00", "load_w": 100},
                        {"timestamp": "2026-01-01T01:00:00", "load_w": 100},
                    ]
                }
            )
        with self.assertRaisesRegex(ValueError, "unique"):
            analyze_timeseries(
                {
                    "points": [
                        {"timestamp": "2026-01-01T00:00:00Z", "load_w": 100},
                        {"timestamp": "2026-01-01T00:00:00Z", "load_w": 100},
                    ]
                }
            )

    def test_rejects_non_finite_measurements(self):
        with self.assertRaisesRegex(ValueError, "finite"):
            analyze_timeseries(
                {
                    "points": [
                        {"timestamp": "2026-01-01T00:00:00Z", "load_w": float("nan")},
                        {"timestamp": "2026-01-01T01:00:00Z", "load_w": 100},
                    ]
                }
            )


if __name__ == "__main__":
    unittest.main()
