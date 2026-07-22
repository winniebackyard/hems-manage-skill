import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from analyze_power_flow import analyze_power_flow  # noqa: E402
from build_database import build_database  # noqa: E402
from calculate_energy import calculate_energy  # noqa: E402
from compare_measurement import compare_measurement  # noqa: E402


class EnergyScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        seed_path = root / "seed.json"
        self.database_path = root / "profiles.sqlite"
        seed_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "sources": [
                        {
                            "id": "baseline",
                            "title": "Baseline",
                            "url": "https://example.com",
                            "kind": "engineering_estimate",
                            "license": "CC-BY-4.0",
                        }
                    ],
                    "appliances": [
                        {
                            "canonical_name": "refrigerator",
                            "name_zh": "冰箱",
                            "category": "cold_appliances",
                            "load_type": "nonlinear_inductive",
                            "aliases": ["fridge"],
                            "profiles": [
                                {
                                    "mode": "compressor_running",
                                    "region": "global",
                                    "voltage_v": 230,
                                    "frequency_hz": 50,
                                    "active_power_w": {"min": 70, "typical": 140, "max": 260},
                                    "reactive_power_var": {"min": 20, "typical": 75, "max": 180},
                                    "apparent_power_typical_va": 180,
                                    "power_factor": {"min": 0.55, "typical": 0.78, "max": 0.95},
                                    "source_id": "baseline",
                                    "confidence": "medium",
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        build_database(seed_path, self.database_path)
        self.connection = sqlite3.connect(self.database_path)
        self.connection.row_factory = sqlite3.Row

    def tearDown(self):
        self.connection.close()
        self.temp_dir.cleanup()

    def test_compares_measurement_with_reference_range(self):
        result = compare_measurement(
            self.connection,
            "冰箱",
            active_power_w=180,
            reactive_power_var=90,
            mode="compressor_running",
        )
        self.assertEqual(result["assessment"], "within_reference_range")
        self.assertEqual(result["active_power"]["classification"], "within_range")
        self.assertAlmostEqual(result["derived"]["apparent_power_va"], 201.25, places=2)

    def test_classifies_high_active_power(self):
        result = compare_measurement(
            self.connection,
            "fridge",
            active_power_w=500,
            mode="compressor_running",
        )
        self.assertEqual(result["assessment"], "outside_reference_range")
        self.assertEqual(result["active_power"]["classification"], "above_range")

    def test_rejects_negative_measurement(self):
        with self.assertRaisesRegex(ValueError, "non-negative"):
            compare_measurement(self.connection, "fridge", active_power_w=-1)

    def test_calculates_energy_and_cost(self):
        result = calculate_energy(
            power_w=1200,
            hours_per_day=2.5,
            days=30,
            tariff_per_kwh=0.6,
        )
        self.assertEqual(result["energy_kwh"], 90.0)
        self.assertEqual(result["cost"], 54.0)

    def test_calculates_emissions_with_caller_supplied_factor(self):
        result = calculate_energy(
            power_w=1000,
            hours_per_day=2,
            days=10,
            carbon_kg_per_kwh=0.5,
        )
        self.assertEqual(result["energy_kwh"], 20.0)
        self.assertEqual(result["estimated_emissions_kg_co2e"], 10.0)

    def test_analyzes_balanced_power_flow(self):
        result = analyze_power_flow(
            pv_w=3000,
            load_w=2500,
            battery_charge_w=500,
        )
        self.assertEqual(result["balance_status"], "balanced")
        self.assertEqual(result["self_consumption_ratio"], 1.0)

    def test_detects_power_flow_residual(self):
        result = analyze_power_flow(pv_w=1000, load_w=2000)
        self.assertEqual(result["balance_status"], "unbalanced")
        self.assertEqual(result["residual_w"], -1000.0)


if __name__ == "__main__":
    unittest.main()
