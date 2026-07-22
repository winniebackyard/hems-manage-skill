import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
TIMESERIES_DIR = SKILL_DIR / "scripts" / "timeseries"
sys.path.insert(0, str(TIMESERIES_DIR))

from validate import validate_timeseries  # noqa: E402


def complete_point(timestamp, **overrides):
    point = {
        "timestamp": timestamp,
        "pv_w": 0,
        "battery_discharge_w": 0,
        "grid_import_w": 0,
        "load_w": 0,
        "battery_charge_w": 0,
        "grid_export_w": 0,
    }
    point.update(overrides)
    return point


class TimeseriesValidationTests(unittest.TestCase):
    def test_distinguishes_missing_zero_and_invalid_values(self):
        points = [
            complete_point("2026-01-01T00:00:00Z"),
            complete_point("2026-01-01T01:00:00Z", pv_w=None),
            complete_point("2026-01-01T02:00:00Z", pv_w="bad"),
        ]
        points[0].pop("grid_export_w")

        result = validate_timeseries({"points": points})

        self.assertEqual(
            result["field_coverage"]["pv_w"],
            {
                "present": 0,
                "zero": 1,
                "missing": 1,
                "invalid": 1,
                "coverage_ratio": 0.333333,
            },
        )
        self.assertEqual(result["field_coverage"]["grid_export_w"]["missing"], 1)
        self.assertIn("missing_values", result["issues"])
        self.assertIn("invalid_values", result["issues"])

    def test_reports_sorting_duplicates_cadence_and_gap(self):
        result = validate_timeseries(
            {
                "expected_interval_minutes": 60,
                "points": [
                    complete_point("2026-01-01T02:00:00Z"),
                    complete_point("2026-01-01T00:00:00Z"),
                    complete_point("2026-01-01T00:00:00Z"),
                    complete_point("2026-01-01T00:30:00Z"),
                    complete_point("2026-01-01T01:00:00Z"),
                    complete_point("2026-01-01T05:00:00Z"),
                ],
            }
        )

        self.assertFalse(result["is_sorted"])
        self.assertEqual(result["duplicate_timestamps"], ["2026-01-01T00:00:00+00:00"])
        self.assertEqual(result["interval_quality"]["gap_count"], 1)
        statuses = {item["cadence_status"] for item in result["intervals"]}
        self.assertIn("duplicate_endpoint", statuses)
        self.assertIn("irregular", statuses)
        self.assertIn("gap", statuses)

    def test_reports_negative_and_simultaneous_opposing_flows(self):
        result = validate_timeseries(
            {
                "points": [
                    complete_point(
                        "2026-01-01T00:00:00Z",
                        pv_w=-1,
                        grid_import_w=100,
                        grid_export_w=20,
                        battery_charge_w=30,
                        battery_discharge_w=10,
                    ),
                    complete_point("2026-01-01T01:00:00Z"),
                ]
            }
        )

        conflict_types = [item["type"] for item in result["sign_conflicts"]]
        self.assertEqual(conflict_types.count("negative_directional_value"), 1)
        self.assertEqual(conflict_types.count("simultaneous_opposing_flows"), 2)
        self.assertEqual(result["interval_quality"]["valid_reconciliation_count"], 0)

    def test_cli_returns_json_error_for_naive_timestamp(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "input.json"
            input_path.write_text(
                json.dumps({"points": [complete_point("2026-01-01T00:00:00")]}),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [sys.executable, str(TIMESERIES_DIR / "validate.py"), "--input", str(input_path)],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(completed.returncode, 1)
        self.assertEqual(json.loads(completed.stdout)["status"], "error")


if __name__ == "__main__":
    unittest.main()
