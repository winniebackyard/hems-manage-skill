import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
PLANNING_DIR = SKILL_DIR / "scripts" / "planning"
sys.path.insert(0, str(PLANNING_DIR))

from robust_engine import robust_plan  # noqa: E402
from scenario_builder import (  # noqa: E402
    ForecastScenarioInputError,
    build_robust_request,
)

START = datetime(2026, 1, 8, tzinfo=timezone(timedelta(hours=8)))


def load_forecast():
    points = []
    for hour in range(24):
        base = 3.0 if hour == 18 else 1.0
        points.append(
            {
                "timestamp": (START + timedelta(hours=hour)).isoformat(),
                "p10": round(base * 0.9, 6),
                "p50": base,
                "p90": round(base * 1.1, 6),
            }
        )
    return {
        "status": "ok",
        "schema_version": "hems-forecast-v1",
        "model": "load",
        "forecast_method": "learned_model",
        "model_bundle_sha256": "a" * 64,
        "series_id": "home-001",
        "horizon_hours": 24,
        "units": {"p10_p50_p90": "kW"},
        "warnings": ["load interval is wider than recent validation target"],
        "points": points,
    }


def pv_forecast():
    points = []
    for hour in range(24):
        power = 4000.0 if hour == 12 else 0.0
        points.append(
            {
                "timestamp": (START + timedelta(hours=hour)).isoformat(),
                "pv_power": power,
            }
        )
    return {
        "status": "ok",
        "schema_version": "hems-forecast-v1",
        "model": "pv",
        "forecast_method": "learned_model",
        "model_bundle_sha256": "b" * 64,
        "series_id": "home-001",
        "horizon_hours": 24,
        "units": {"pv_power": "W"},
        "warnings": [],
        "points": points,
    }


def planning_config():
    prices = [0.2] * 24
    for hour in range(17, 22):
        prices[hour] = 1.0
    return {
        "schema_version": "hems-robust-planning-config-v1",
        "planning_context": {
            "start": START.isoformat(),
            "timezone": "Asia/Shanghai",
            "currency": "CNY",
            "interval_minutes": 60,
        },
        "scenario_probabilities": {
            "optimistic": 0.2,
            "expected": 0.5,
            "stress": 0.3,
        },
        "pv_relative_uncertainty": 0.25,
        "import_price_per_kwh": prices,
        "export_price_per_kwh": [0.05] * 24,
        "carbon": {
            "grid_intensity_kg_per_kwh": [0.58] * 24,
            "source": "test-factor",
        },
        "battery": {
            "capacity_kwh": 5,
            "initial_soc_kwh": 1,
            "min_soc_kwh": 0.5,
            "max_soc_kwh": 5,
            "target_final_soc_kwh": 1,
            "max_charge_kw": 2,
            "max_discharge_kw": 2,
            "charge_efficiency": 0.95,
            "discharge_efficiency": 0.95,
        },
        "shiftable_loads": [
            {
                "id": "dishwasher",
                "power_kw": 0.8,
                "duration_hours": 1,
                "baseline_start": 18,
                "earliest_start": 10,
                "latest_end": 15,
            }
        ],
        "constraints": {
            "allow_grid_charging": False,
            "max_grid_import_kw": 3.5,
        },
    }


class ScenarioBuilderTests(unittest.TestCase):
    def test_builds_a_valid_request_with_explicit_unit_conversions(self):
        request = build_robust_request(
            load_forecast(),
            pv_forecast(),
            planning_config(),
        )
        result = robust_plan(request)

        self.assertEqual(request["schema_version"], "hems-robust-planning-v1")
        self.assertEqual([item["id"] for item in request["scenarios"]], [
            "optimistic",
            "expected",
            "stress",
        ])
        self.assertEqual(request["scenarios"][0]["load_kwh"][0], 0.9)
        self.assertEqual(request["scenarios"][0]["pv_kwh"][12], 5.0)
        self.assertEqual(request["scenarios"][1]["pv_kwh"][12], 4.0)
        self.assertEqual(request["scenarios"][2]["pv_kwh"][12], 3.0)
        self.assertIn(
            "load p10 kW converted to hourly kWh",
            request["scenarios"][0]["provenance"]["method"],
        )
        self.assertIn(
            "load: load interval",
            request["scenarios"][0]["provenance"]["warnings"][0],
        )
        self.assertEqual(
            result["robustness_certificate"]["status"],
            "passed_with_evidence_warnings",
        )
        self.assertEqual(
            result["robustness_certificate"]["constraint_status"],
            "passed",
        )

    def test_does_not_mutate_inputs(self):
        load = load_forecast()
        pv = pv_forecast()
        config = planning_config()
        originals = copy.deepcopy((load, pv, config))
        build_robust_request(load, pv, config)
        self.assertEqual((load, pv, config), originals)

    def test_rejects_wrong_units(self):
        load = load_forecast()
        load["units"] = {"p10_p50_p90": "W"}
        with self.assertRaisesRegex(ForecastScenarioInputError, "units"):
            build_robust_request(load, pv_forecast(), planning_config())

    def test_rejects_invalid_quantile_order(self):
        load = load_forecast()
        load["points"][0]["p10"] = 2.0
        with self.assertRaisesRegex(ForecastScenarioInputError, "p10 <= p50 <= p90"):
            build_robust_request(load, pv_forecast(), planning_config())

    def test_rejects_forecast_timestamp_mismatch(self):
        pv = pv_forecast()
        pv["points"][5]["timestamp"] = (
            START + timedelta(hours=6)
        ).isoformat()
        with self.assertRaisesRegex(ForecastScenarioInputError, "timestamps differ"):
            build_robust_request(load_forecast(), pv, planning_config())

    def test_rejects_forecast_that_does_not_start_with_plan(self):
        config = planning_config()
        config["planning_context"]["start"] = (
            START + timedelta(hours=1)
        ).isoformat()
        with self.assertRaisesRegex(
            ForecastScenarioInputError, "does not match planning_context"
        ):
            build_robust_request(load_forecast(), pv_forecast(), config)

    def test_rejects_invalid_model_digest(self):
        load = load_forecast()
        load["model_bundle_sha256"] = "not-a-digest"
        with self.assertRaisesRegex(ForecastScenarioInputError, "64 hexadecimal"):
            build_robust_request(load, pv_forecast(), planning_config())

    def test_rejects_unknown_config_field(self):
        config = planning_config()
        config["timezone"] = "Asia/Shanghai"
        with self.assertRaisesRegex(ForecastScenarioInputError, "unknown field"):
            build_robust_request(load_forecast(), pv_forecast(), config)


class ScenarioBuilderCliTests(unittest.TestCase):
    def test_cli_writes_a_usable_request(self):
        cli = PLANNING_DIR / "build_request.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            load_path = root / "load.json"
            pv_path = root / "pv.json"
            config_path = root / "config.json"
            output_path = root / "request.json"
            load_path.write_text(json.dumps(load_forecast()), encoding="utf-8")
            pv_path.write_text(json.dumps(pv_forecast()), encoding="utf-8")
            config_path.write_text(
                json.dumps(planning_config()),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    str(cli),
                    "--load-forecast",
                    str(load_path),
                    "--pv-forecast",
                    str(pv_path),
                    "--config",
                    str(config_path),
                    "--output",
                    str(output_path),
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            request = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(request["schema_version"], "hems-robust-planning-v1")
        self.assertEqual(robust_plan(request)["status"], "ok")

    def test_cli_returns_structured_error(self):
        cli = PLANNING_DIR / "build_request.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            load_path = root / "load.json"
            pv_path = root / "pv.json"
            config_path = root / "config.json"
            load = load_forecast()
            load["units"] = {"p10_p50_p90": "W"}
            load_path.write_text(json.dumps(load), encoding="utf-8")
            pv_path.write_text(json.dumps(pv_forecast()), encoding="utf-8")
            config_path.write_text(
                json.dumps(planning_config()),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    str(cli),
                    "--load-forecast",
                    str(load_path),
                    "--pv-forecast",
                    str(pv_path),
                    "--config",
                    str(config_path),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertEqual(completed.returncode, 2)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "error")
        self.assertIn("units", result["error"])


if __name__ == "__main__":
    unittest.main()
