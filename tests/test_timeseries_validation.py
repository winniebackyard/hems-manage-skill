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

        coverage = result["field_coverage"]["pv_w"]
        self.assertEqual(coverage["present"], 0)
        self.assertEqual(coverage["zero"], 1)
        self.assertEqual(coverage["missing"], 1)
        self.assertEqual(coverage["invalid"], 1)
        self.assertEqual(coverage["not_applicable"], 0)
        self.assertEqual(coverage["coverage_ratio"], 0.333333)
        self.assertEqual(coverage["measured_ratio"], 0.333333)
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

    def test_one_point_requires_explicit_period_end(self):
        point = complete_point("2026-01-01T00:00:00Z")

        without_end = validate_timeseries({"points": [point]})
        with_end = validate_timeseries(
            {"points": [point], "period_end": "2026-01-01T01:00:00Z"}
        )

        self.assertTrue(without_end["structurally_valid"])
        self.assertFalse(without_end["valid"])
        self.assertIn("insufficient_interval_data", without_end["issues"])
        self.assertTrue(with_end["workflow_readiness"]["analysis"]["ready"])

    def test_topology_marks_absent_channels_not_applicable(self):
        result = validate_timeseries(
            {
                "site_capabilities": {
                    "pv": "absent",
                    "battery": "absent",
                    "grid_export": "not_applicable",
                },
                "points": [
                    {"timestamp": "2026-01-01T00:00:00Z", "load_w": 500, "grid_import_w": 500},
                    {"timestamp": "2026-01-01T01:00:00Z", "load_w": 400, "grid_import_w": 400},
                ],
            }
        )

        self.assertTrue(result["valid"])
        self.assertEqual(result["field_coverage"]["battery_charge_w"]["not_applicable"], 2)
        self.assertTrue(result["workflow_readiness"]["reconciliation"]["ready"])

    def test_rejects_unknown_fields_and_honors_flow_deadband(self):
        with self.assertRaisesRegex(ValueError, "unknown field"):
            validate_timeseries({"points": [complete_point("2026-01-01T00:00:00Z")], "typo": 1})

        result = validate_timeseries(
            {
                "flow_deadband_w": 5,
                "points": [
                    complete_point(
                        "2026-01-01T00:00:00Z", grid_import_w=3, grid_export_w=2
                    ),
                    complete_point("2026-01-01T01:00:00Z"),
                ],
            }
        )
        self.assertEqual(result["sign_conflicts"], [])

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
