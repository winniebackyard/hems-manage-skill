import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from build_database import build_database  # noqa: E402


class BuildDatabaseTests(unittest.TestCase):
    def test_builds_normalized_catalog(self):
        seed = {
            "schema_version": 1,
            "sources": [
                {
                    "id": "source-1",
                    "title": "Measured source",
                    "url": "https://example.com/data",
                    "kind": "empirical",
                    "license": "CC-BY-4.0",
                }
            ],
            "appliances": [
                {
                    "canonical_name": "refrigerator",
                    "name_zh": "冰箱",
                    "category": "cold_appliances",
                    "load_type": "nonlinear_inductive",
                    "aliases": ["fridge", "冰箱"],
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
                            "source_id": "source-1",
                            "sample_count": 10,
                            "confidence": "medium",
                        }
                    ],
                }
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            seed_path = root / "seed.json"
            database_path = root / "profiles.sqlite"
            seed_path.write_text(json.dumps(seed), encoding="utf-8")

            summary = build_database(seed_path, database_path)

            self.assertEqual(summary["appliances"], 1)
            self.assertEqual(summary["aliases"], 3)
            self.assertEqual(summary["profiles"], 1)
            connection = sqlite3.connect(database_path)
            try:
                row = connection.execute(
                    "SELECT canonical_name, name_zh FROM appliance_types"
                ).fetchone()
                self.assertEqual(row, ("refrigerator", "冰箱"))
                source = connection.execute("SELECT title FROM sources").fetchone()
                self.assertEqual(source, ("Measured source",))
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
