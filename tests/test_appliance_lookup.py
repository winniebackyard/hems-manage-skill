import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from appliance_lookup import lookup_appliance  # noqa: E402
from build_database import build_database  # noqa: E402


class ApplianceLookupTests(unittest.TestCase):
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
                            "aliases": ["fridge", "冷藏柜"],
                            "profiles": [
                                {
                                    "mode": "standby",
                                    "region": "global",
                                    "voltage_v": 230,
                                    "frequency_hz": 50,
                                    "active_power_w": {"min": 1, "typical": 3, "max": 8},
                                    "reactive_power_var": {"min": 0, "typical": 1, "max": 4},
                                    "power_factor": {"min": 0.4, "typical": 0.7, "max": 1.0},
                                    "source_id": "baseline",
                                    "confidence": "low",
                                },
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
                                },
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

    def test_finds_appliance_by_chinese_alias(self):
        result = lookup_appliance(self.connection, "冷藏柜")
        self.assertEqual(result["appliance"]["canonical_name"], "refrigerator")
        self.assertEqual(result["matched_alias"], "冷藏柜")
        self.assertEqual(len(result["profiles"]), 2)

    def test_filters_by_operating_mode(self):
        result = lookup_appliance(
            self.connection,
            "refrigerator",
            mode="compressor_running",
            region="global",
        )
        self.assertEqual([item["mode"] for item in result["profiles"]], ["compressor_running"])
        self.assertEqual(result["profiles"][0]["source"]["id"], "baseline")

    def test_rejects_unknown_appliance(self):
        with self.assertRaisesRegex(LookupError, "unknown appliance"):
            lookup_appliance(self.connection, "teleporter")


if __name__ == "__main__":
    unittest.main()
