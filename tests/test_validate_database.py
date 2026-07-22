import json
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from build_database import build_database  # noqa: E402
from validate_database import validate_database  # noqa: E402


def seed(active_min=50, active_typical=100, active_max=200):
    return {
        "schema_version": 1,
        "sources": [
            {
                "id": "baseline",
                "title": "Baseline",
                "url": "urn:test",
                "kind": "engineering_estimate",
                "license": "test",
            }
        ],
        "appliances": [
            {
                "canonical_name": "fan",
                "name_zh": "风扇",
                "category": "comfort",
                "load_type": "inductive",
                "profiles": [
                    {
                        "mode": "running",
                        "region": "global",
                        "active_power_w": {
                            "min": active_min,
                            "typical": active_typical,
                            "max": active_max,
                        },
                        "reactive_power_var": {"min": 10, "typical": 35, "max": 90},
                        "apparent_power_typical_va": 110,
                        "power_factor": {"min": 0.5, "typical": 0.8, "max": 0.98},
                        "source_id": "baseline",
                        "confidence": "medium",
                    }
                ],
            }
        ],
    }


class ValidateDatabaseTests(unittest.TestCase):
    def _build(self, payload):
        temp_dir = tempfile.TemporaryDirectory()
        root = Path(temp_dir.name)
        seed_path = root / "seed.json"
        database_path = root / "profiles.sqlite"
        seed_path.write_text(json.dumps(payload), encoding="utf-8")
        build_database(seed_path, database_path)
        return temp_dir, database_path

    def test_accepts_valid_database(self):
        temp_dir, database_path = self._build(seed())
        try:
            report = validate_database(database_path)
            self.assertTrue(report["valid"])
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["warnings"], [])
            self.assertEqual(report["counts"]["profiles_with_sample_count"], 0)
            self.assertEqual(report["counts"]["empirical_profiles"], 0)
        finally:
            temp_dir.cleanup()

    def test_warns_when_empirical_profile_has_no_sample_count(self):
        payload = seed()
        payload["sources"][0]["kind"] = "empirical"
        temp_dir, database_path = self._build(payload)
        try:
            report = validate_database(database_path)
            self.assertTrue(report["valid"])
            self.assertEqual(report["counts"]["empirical_profiles"], 1)
            self.assertEqual(
                report["counts"]["empirical_profiles_with_sample_count"], 0
            )
            self.assertEqual(len(report["warnings"]), 1)
            self.assertIn("empirical source has no sample_count", report["warnings"][0])
        finally:
            temp_dir.cleanup()

    def test_rejects_invalid_sample_count(self):
        for sample_count in (0, 1.5):
            with self.subTest(sample_count=sample_count):
                payload = seed()
                payload["appliances"][0]["profiles"][0][
                    "sample_count"
                ] = sample_count
                temp_dir, database_path = self._build(payload)
                try:
                    report = validate_database(database_path)
                    self.assertFalse(report["valid"])
                    self.assertTrue(
                        any(
                            "sample_count must be a positive integer" in error
                            for error in report["errors"]
                        ),
                        report,
                    )
                finally:
                    temp_dir.cleanup()

    def test_reports_inverted_active_power_range(self):
        temp_dir, database_path = self._build(seed(200, 100, 50))
        try:
            report = validate_database(database_path)
            self.assertFalse(report["valid"])
            self.assertTrue(
                any("active power range" in error for error in report["errors"]),
                report,
            )
        finally:
            temp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
