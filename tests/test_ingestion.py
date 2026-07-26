import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
INGESTION_DIR = SKILL_DIR / "scripts" / "ingestion"
sys.path.insert(0, str(INGESTION_DIR))

from normalize import (  # noqa: E402
    IngestionError,
    normalize_csv,
    normalize_home_assistant,
)
from timeseries.reconcile import reconcile_timeseries  # noqa: E402


def capabilities():
    return {
        "pv": "installed",
        "battery": "absent",
        "grid_export": "not_applicable",
    }


class IngestionTests(unittest.TestCase):
    def test_csv_converts_units_localizes_time_and_preserves_evidence(self):
        mapping = {
            "schema_version": "hems-ingestion-mapping-v1",
            "source_type": "csv",
            "source_id": "main-meter-export",
            "timestamp": {
                "field": "time",
                "format": "iso8601",
                "timezone": "Asia/Shanghai",
            },
            "channels": {
                "load_w": {"source": "load_kw", "unit": "kW"},
                "pv_w": {"source": "pv_w", "unit": "W"},
                "grid_import_w": {"source": "import_w", "unit": "W"},
            },
            "site_capabilities": capabilities(),
            "expected_interval_minutes": 60,
            "final_interval_minutes": 60,
        }
        csv_text = (
            "time,load_kw,pv_w,import_w\n"
            "2026-01-01T00:00:00,1.2,0,1200\n"
            "2026-01-01T01:00:00,0.8,300,500\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meter.csv"
            path.write_text(csv_text, encoding="utf-8")
            result = normalize_csv(path, mapping)

        self.assertEqual(result["points"][0]["load_w"], 1200.0)
        self.assertTrue(result["points"][0]["timestamp"].endswith("+08:00"))
        self.assertEqual(result["period_end"], "2026-01-01T02:00:00+08:00")
        self.assertTrue(
            result["provenance"]["validation_summary"]["workflow_readiness"]
            ["reconciliation"]["ready"]
        )
        conversion = next(
            item
            for item in result["provenance"]["transformations"]
            if item["target"] == "load_w"
        )
        self.assertEqual(conversion["scale"], 1000.0)

    def test_csv_rejects_ambiguous_dst_and_unknown_mapping_fields(self):
        mapping = {
            "source_type": "csv",
            "source_id": "dst-test",
            "timestamp": {
                "field": "time",
                "format": "iso8601",
                "timezone": "America/New_York",
            },
            "channels": {"load_w": {"source": "load", "unit": "W"}},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meter.csv"
            path.write_text(
                "time,load\n2026-11-01T01:30:00,100\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(IngestionError, "ambiguous"):
                normalize_csv(path, mapping)

            mapping["typo"] = True
            with self.assertRaisesRegex(IngestionError, "unknown field"):
                normalize_csv(path, mapping)

    def test_home_assistant_resamples_previous_states_with_max_age(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "home-assistant-local",
            "channels": {
                "load_w": {"source": "sensor.home_load", "unit": "W"},
                "pv_w": {"source": "sensor.pv_power", "unit": "kW"},
                "grid_import_w": {"source": "sensor.grid_import", "unit": "W"},
            },
            "site_capabilities": capabilities(),
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T01:30:00Z",
                "interval_minutes": 30,
                "max_age_minutes": 30,
            },
        }

        def states(entity_id, unit, values):
            result = []
            for index, value in enumerate(values):
                state = {
                    "state": str(value),
                    "last_changed": f"2026-01-01T0{index // 2}:{(index % 2) * 30:02d}:00Z",
                }
                if index == 0:
                    state["entity_id"] = entity_id
                    state["attributes"] = {"unit_of_measurement": unit}
                result.append(state)
            return result

        payload = [
            states("sensor.home_load", "W", [1000, 900, 800]),
            states("sensor.pv_power", "kW", [0, 0.2, 0.4]),
            states("sensor.grid_import", "W", [1000, 700, 400]),
        ]
        result = normalize_home_assistant(payload, mapping)
        reconciliation = reconcile_timeseries(result)

        self.assertEqual(len(result["points"]), 3)
        self.assertEqual(result["points"][1]["pv_w"], 200.0)
        self.assertEqual(result["period_end"], "2026-01-01T01:30:00+00:00")
        self.assertEqual(result["provenance"]["record_counts"], {"input": 9, "output": 3})
        self.assertTrue(
            result["provenance"]["validation_summary"]["workflow_readiness"]
            ["analysis"]["ready"]
        )
        self.assertEqual(reconciliation["period"]["analyzed_hours"], 1.5)
        self.assertEqual(reconciliation["balance"]["residual_kwh"], 0.0)

    def test_home_assistant_preserves_stale_and_unavailable_as_missing(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "stale-test",
            "channels": {"load_w": {"source": "sensor.load", "unit": "W"}},
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T02:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 30,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.load",
                    "state": "unavailable",
                    "last_changed": "2026-01-01T00:00:00Z",
                    "attributes": {"unit_of_measurement": "W"},
                }
            ]
        ]
        result = normalize_home_assistant(payload, mapping)

        self.assertIsNone(result["points"][0]["load_w"])
        self.assertIsNone(result["points"][1]["load_w"])
        self.assertIn("stale_states_were_not_carried_forward", result["provenance"]["warnings"])
        self.assertFalse(result["provenance"]["validation_summary"]["valid"])

    def test_home_assistant_rejects_observed_unit_mismatch(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "unit-test",
            "channels": {"load_w": {"source": "sensor.load", "unit": "W"}},
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T01:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 60,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.load",
                    "state": "1",
                    "last_changed": "2026-01-01T00:00:00Z",
                    "attributes": {"unit_of_measurement": "kW"},
                }
            ]
        ]
        with self.assertRaisesRegex(IngestionError, "do not match"):
            normalize_home_assistant(payload, mapping)

    def test_home_assistant_rejects_accumulating_energy_sensor(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "energy-total-test",
            "channels": {"load_w": {"source": "sensor.energy", "unit": "W"}},
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T01:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 60,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.energy",
                    "state": "10",
                    "last_changed": "2026-01-01T00:00:00Z",
                    "attributes": {
                        "unit_of_measurement": "W",
                        "state_class": "total_increasing",
                    },
                }
            ]
        ]
        with self.assertRaisesRegex(IngestionError, "accumulating sensor"):
            normalize_home_assistant(payload, mapping)

    def test_home_assistant_converts_cumulative_energy_to_interval_power(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "energy-meter-test",
            "channels": {
                "load_w": {
                    "source": "sensor.house_energy",
                    "unit": "kWh",
                    "measurement": "cumulative_energy",
                }
            },
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T02:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 60,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.house_energy",
                    "state": "100",
                    "last_changed": "2026-01-01T00:00:00Z",
                    "attributes": {
                        "device_class": "energy",
                        "state_class": "total_increasing",
                        "unit_of_measurement": "kWh",
                    },
                },
                {
                    "state": "100.75",
                    "last_changed": "2026-01-01T01:00:00Z",
                },
                {
                    "state": "101.25",
                    "last_changed": "2026-01-01T02:00:00Z",
                },
            ]
        ]

        result = normalize_home_assistant(payload, mapping)

        self.assertEqual(
            [point["load_w"] for point in result["points"]],
            [750.0, 500.0],
        )
        self.assertEqual(
            result["provenance"]["quality"]["energy_reset_by_channel"],
            {"load_w": 0},
        )
        self.assertEqual(
            result["provenance"]["transformations"][0]["operation"],
            "interval_delta_to_average_power",
        )

    def test_home_assistant_does_not_invent_energy_across_meter_reset(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "energy-reset-test",
            "channels": {
                "load_w": {
                    "source": "sensor.house_energy",
                    "unit": "kWh",
                    "measurement": "cumulative_energy",
                }
            },
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T02:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 60,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.house_energy",
                    "state": "100",
                    "last_changed": "2026-01-01T00:00:00Z",
                    "attributes": {
                        "device_class": "energy",
                        "state_class": "total_increasing",
                        "unit_of_measurement": "kWh",
                    },
                },
                {
                    "state": "100.5",
                    "last_changed": "2026-01-01T01:00:00Z",
                },
                {
                    "state": "0.2",
                    "last_changed": "2026-01-01T01:30:00Z",
                },
                {
                    "state": "0.4",
                    "last_changed": "2026-01-01T02:00:00Z",
                },
            ]
        ]

        result = normalize_home_assistant(payload, mapping)

        self.assertEqual(result["points"][0]["load_w"], 500.0)
        self.assertIsNone(result["points"][1]["load_w"])
        self.assertEqual(
            result["provenance"]["quality"]["energy_reset_by_channel"],
            {"load_w": 1},
        )
        self.assertIn(
            "cumulative_energy_resets_were_preserved_as_missing",
            result["provenance"]["warnings"],
        )

    def test_cumulative_energy_does_not_assign_multi_interval_change(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "energy-low-frequency-test",
            "channels": {
                "load_w": {
                    "source": "sensor.house_energy",
                    "unit": "kWh",
                    "measurement": "cumulative_energy",
                }
            },
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T02:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 120,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.house_energy",
                    "state": "100",
                    "last_changed": "2025-12-31T23:30:00Z",
                    "attributes": {
                        "device_class": "energy",
                        "state_class": "total_increasing",
                        "unit_of_measurement": "kWh",
                    },
                },
                {
                    "state": "101",
                    "last_changed": "2026-01-01T01:30:00Z",
                },
            ]
        ]

        result = normalize_home_assistant(payload, mapping)

        self.assertEqual(result["points"][0]["load_w"], 0.0)
        self.assertIsNone(result["points"][1]["load_w"])
        self.assertEqual(
            result["provenance"]["quality"][
                "ambiguous_energy_timing_by_channel"
            ],
            {"load_w": 1},
        )
        self.assertIn(
            "cumulative_energy_changes_spanning_multiple_intervals_"
            "were_preserved_as_missing",
            result["provenance"]["warnings"],
        )

    def test_cumulative_energy_requires_home_assistant_energy_semantics(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "energy-semantics-test",
            "channels": {
                "load_w": {
                    "source": "sensor.house_energy",
                    "unit": "kWh",
                    "measurement": "cumulative_energy",
                }
            },
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T01:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 60,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.house_energy",
                    "state": "100",
                    "last_changed": "2026-01-01T00:00:00Z",
                    "attributes": {
                        "device_class": "power",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                    },
                },
                {
                    "state": "101",
                    "last_changed": "2026-01-01T01:00:00Z",
                },
            ]
        ]

        with self.assertRaisesRegex(IngestionError, "state_class"):
            normalize_home_assistant(payload, mapping)

    def test_cumulative_energy_requires_observed_unit_metadata(self):
        mapping = {
            "source_type": "home_assistant_history",
            "source_id": "energy-unit-test",
            "channels": {
                "load_w": {
                    "source": "sensor.house_energy",
                    "unit": "kWh",
                    "measurement": "cumulative_energy",
                }
            },
            "resample": {
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-01T01:00:00Z",
                "interval_minutes": 60,
                "max_age_minutes": 60,
            },
        }
        payload = [
            [
                {
                    "entity_id": "sensor.house_energy",
                    "state": "100",
                    "last_changed": "2026-01-01T00:00:00Z",
                    "attributes": {
                        "device_class": "energy",
                        "state_class": "total_increasing",
                    },
                },
                {
                    "state": "101",
                    "last_changed": "2026-01-01T01:00:00Z",
                },
            ]
        ]

        with self.assertRaisesRegex(IngestionError, "observed unit"):
            normalize_home_assistant(payload, mapping)

    def test_cli_emits_normalized_timeseries(self):
        mapping = {
            "source_type": "csv",
            "source_id": "cli-test",
            "timestamp": {"field": "time", "format": "iso8601"},
            "channels": {"load_w": {"source": "load", "unit": "W"}},
            "final_interval_minutes": 60,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "meter.csv"
            source.write_text(
                "time,load\n2026-01-01T00:00:00Z,100\n", encoding="utf-8"
            )
            mapping_path = root / "mapping.json"
            mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
            completed = subprocess.run(
                [
                    sys.executable,
                    str(INGESTION_DIR / "normalize.py"),
                    "--input",
                    str(source),
                    "--mapping",
                    str(mapping_path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["schema_version"], "hems-timeseries-v1")


if __name__ == "__main__":
    unittest.main()
