import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts" / "analyze_power_quality.py"
sys.path.insert(0, str(SKILL_DIR / "scripts"))

from analyze_power_quality import analyze_power_quality  # noqa: E402


class PowerQualityTests(unittest.TestCase):
    def test_single_phase_reports_voltage_pf_and_frequency_alerts(self):
        result = analyze_power_quality(
            {
                "voltage": 205,
                "current": 5,
                "active_power": 800,
                "pf": 0.8,
                "frequency": 49.4,
                "nominal_voltage": 230,
                "nominal_frequency": 50,
            }
        )

        self.assertEqual(result["phase_count"], 1)
        self.assertEqual(result["voltage"]["phases"][0]["status"], "undervoltage")
        self.assertEqual(result["power_factor"]["phases"][0]["status"], "low")
        self.assertEqual(result["frequency"]["status"], "alert")
        self.assertEqual(result["three_phase_unbalance"]["voltage"]["status"], "not_applicable")
        self.assertEqual(result["evidence"]["tier"], 1)
        self.assertIn("measurement_analysis_only_not_fault_diagnosis", result["safety_warnings"])

    def test_three_phase_calculates_voltage_and_current_unbalance(self):
        result = analyze_power_quality(
            {
                "voltage": [230, 230, 200],
                "current": [10, 10, 20],
                "active_power": [2070, 2070, 3600],
                "pf": [0.9, 0.9, 0.9],
                "frequency": 50,
            }
        )

        self.assertAlmostEqual(
            result["three_phase_unbalance"]["voltage"]["rate_pct"], 9.090909, places=6
        )
        self.assertEqual(result["three_phase_unbalance"]["voltage"]["status"], "alert")
        self.assertEqual(result["three_phase_unbalance"]["current"]["rate_pct"], 50.0)
        self.assertEqual(result["three_phase_unbalance"]["current"]["status"], "alert")
        self.assertIn("voltage_unbalance", [item["code"] for item in result["alerts"]])

    def test_derives_pf_and_honors_custom_thresholds(self):
        result = analyze_power_quality(
            {
                "voltage": [230, 230, 230],
                "current": [10, 10, 10],
                "active_power": [1840, 2070, 2185],
                "thresholds": {"low_pf": 0.85, "voltage_unbalance_pct": 1},
            }
        )

        phases = result["power_factor"]["phases"]
        self.assertEqual([row["value"] for row in phases], [0.8, 0.9, 0.95])
        self.assertEqual([row["status"] for row in phases], ["low", "normal", "normal"])
        self.assertTrue(all(row["source"].startswith("derived_") for row in phases))

    def test_rejects_invalid_or_inconsistent_measurements(self):
        with self.assertRaisesRegex(ValueError, "phase count"):
            analyze_power_quality({"voltage": [230, 230, 230], "current": 10})
        with self.assertRaisesRegex(ValueError, "between -1 and 1"):
            analyze_power_quality({"voltage": 230, "pf": 1.1})
        with self.assertRaisesRegex(ValueError, "unknown thresholds"):
            analyze_power_quality({"voltage": 230, "thresholds": {"mystery": 1}})
        with self.assertRaisesRegex(ValueError, "finite"):
            analyze_power_quality({"voltage": float("nan")})
        with self.assertRaisesRegex(ValueError, "non-zero active_power"):
            analyze_power_quality({"voltage": 230, "current": 0, "active_power": 1})

    def test_zero_three_phase_current_has_zero_unbalance(self):
        result = analyze_power_quality(
            {"voltage": [230, 230, 230], "current": [0, 0, 0], "active_power": [0, 0, 0]}
        )

        self.assertEqual(result["three_phase_unbalance"]["current"]["rate_pct"], 0.0)
        self.assertEqual(result["three_phase_unbalance"]["current"]["status"], "normal")
        self.assertTrue(
            all(row["status"] == "unavailable" for row in result["power_factor"]["phases"])
        )

    def test_cli_supports_json_and_direct_measurements(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            request_path = Path(temp_dir) / "request.json"
            request_path.write_text(
                json.dumps({"voltage": [230, 231, 229], "current": [3, 3, 3], "frequency": 50}),
                encoding="utf-8",
            )
            from_json = subprocess.run(
                [sys.executable, str(SCRIPT), "--input", str(request_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            direct = subprocess.run(
                [sys.executable, str(SCRIPT), "--voltage", "230", "--pf", "0.95", "--frequency", "50"],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(from_json.returncode, 0, from_json.stderr)
        self.assertEqual(json.loads(from_json.stdout)["phase_count"], 3)
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertEqual(json.loads(direct.stdout)["power_factor"]["phases"][0]["value"], 0.95)


if __name__ == "__main__":
    unittest.main()
