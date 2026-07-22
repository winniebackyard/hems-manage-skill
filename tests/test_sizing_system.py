import io
import json
import subprocess
import sys
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SIZING_DIR = SKILL_DIR / "scripts" / "sizing"
sys.path.insert(0, str(SIZING_DIR))

from system_sizing import SizingInputError, calculate_system_size, main  # noqa: E402


class SystemSizingTests(unittest.TestCase):
    def test_calculates_normal_pv_battery_and_inverter_case(self):
        result = calculate_system_size(
            {
                "daily_energy_kwh": 30,
                "peak_load_kw": 6,
                "peak_sun_hours": 5,
                "system_loss_fraction": 0.2,
                "target_pv_coverage_fraction": 1.0,
                "battery_backup_hours": 4,
                "battery_depth_of_discharge_fraction": 0.8,
                "battery_efficiency_fraction": 0.9,
            }
        )

        self.assertEqual(result["recommendations"]["pv_capacity_kwp"], 7.5)
        self.assertEqual(
            result["recommendations"]["battery_usable_capacity_kwh"], 26.67
        )
        self.assertEqual(
            result["recommendations"]["battery_nominal_capacity_kwh"], 33.34
        )
        self.assertEqual(
            result["recommendations"]["inverter_minimum_continuous_power_kw"], 6.0
        )
        self.assertIn("not an engineering design", result["disclaimer"])
        self.assertEqual(result["schema_version"], "hems-sizing-result-v1")

    def test_zero_backup_hours_returns_no_battery(self):
        result = calculate_system_size(
            {"daily_energy_kwh": 12, "peak_load_kw": 3, "peak_sun_hours": 4}
        )

        self.assertEqual(result["recommendations"]["battery_usable_capacity_kwh"], 0.0)
        self.assertEqual(result["recommendations"]["battery_nominal_capacity_kwh"], 0.0)
        self.assertTrue(any("disabled" in warning for warning in result["warnings"]))

    def test_rejects_invalid_parameters(self):
        invalid_requests = (
            {"daily_energy_kwh": 0, "peak_load_kw": 3, "peak_sun_hours": 4},
            {
                "daily_energy_kwh": 12,
                "peak_load_kw": 3,
                "peak_sun_hours": 4,
                "system_loss_fraction": 1,
            },
            {
                "daily_energy_kwh": 12,
                "peak_load_kw": 3,
                "peak_sun_hours": 4,
                "battery_depth_of_discharge_fraction": -0.1,
            },
        )
        for request in invalid_requests:
            with self.subTest(request=request), self.assertRaises(SizingInputError):
                calculate_system_size(request)

    def test_cli_reads_stdin_and_emits_json_error(self):
        stdout = io.StringIO()
        original_stdout = sys.stdout
        try:
            sys.stdout = stdout
            exit_code = main([], stdin=io.StringIO('{"daily_energy_kwh": -1}'))
        finally:
            sys.stdout = original_stdout

        payload = json.loads(stdout.getvalue())
        self.assertEqual(exit_code, 2)
        self.assertEqual(payload["status"], "error")

    def test_cli_executes_with_json_file(self):
        command = [sys.executable, str(SIZING_DIR / "system_sizing.py")]
        request = json.dumps(
            {"daily_energy_kwh": 12, "peak_load_kw": 3, "peak_sun_hours": 4}
        )
        completed = subprocess.run(
            command,
            input=request,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "ok")

    def test_rejects_unknown_schema_version(self):
        with self.assertRaisesRegex(SizingInputError, "schema_version"):
            calculate_system_size(
                {
                    "schema_version": "hems-sizing-v2",
                    "daily_energy_kwh": 12,
                    "peak_load_kw": 3,
                    "peak_sun_hours": 4,
                }
            )


if __name__ == "__main__":
    unittest.main()
