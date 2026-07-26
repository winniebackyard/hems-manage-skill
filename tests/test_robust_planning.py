import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
PLANNING_DIR = SKILL_DIR / "scripts" / "planning"
sys.path.insert(0, str(PLANNING_DIR))

from robust_engine import RobustPlanningInputError, robust_plan


def request_payload():
    base_load = [1.0] * 24
    base_load[18] = 3.0
    base_pv = [0.0] * 24
    base_pv[12] = 4.0
    prices = [0.2] * 24
    for hour in range(17, 22):
        prices[hour] = 1.0
    scenarios = []
    for identifier, probability, load_scale, pv_scale in (
        ("optimistic", 0.2, 0.9, 1.2),
        ("expected", 0.5, 1.0, 1.0),
        ("stress", 0.3, 1.1, 0.7),
    ):
        scenarios.append(
            {
                "id": identifier,
                "probability": probability,
                "provenance": {
                    "source": "unit-test fixture",
                    "method": "scaled deterministic profile",
                },
                "load_kwh": [
                    round(value * load_scale, 4) for value in base_load
                ],
                "pv_kwh": [
                    round(value * pv_scale, 4) for value in base_pv
                ],
            }
        )
    return {
        "schema_version": "hems-robust-planning-v1",
        "planning_context": {
            "start": "2026-01-01T00:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "currency": "CNY",
            "interval_minutes": 60,
        },
        "scenarios": scenarios,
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


class RobustPlanningTests(unittest.TestCase):
    def test_builds_one_policy_and_certifies_all_scenarios(self):
        result = robust_plan(request_payload())

        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            result["schema_version"], "hems-robust-planning-result-v1"
        )
        self.assertEqual(result["scenario_count"], 3)
        self.assertEqual(result["robustness_certificate"]["status"], "passed")
        self.assertTrue(
            result["robustness_certificate"]["peak_limit_satisfied_all"]
        )
        self.assertTrue(
            result["robustness_certificate"][
                "grid_power_limits_satisfied_all"
            ]
        )
        self.assertIsNone(
            result["robustness_certificate"][
                "export_limit_satisfied_all"
            ]
        )
        self.assertTrue(
            result["robustness_certificate"]["target_final_soc_satisfied_all"]
        )
        self.assertEqual(
            len(result["shared_policy"]["hourly"]),
            24,
        )
        self.assertEqual(len(result["scenario_results"]), 3)
        self.assertEqual(
            result["scenario_results"][0]["provenance"]["source"],
            "unit-test fixture",
        )
        self.assertGreater(
            result["portfolio_summary"]["expected_cost_savings"],
            0,
        )
        self.assertIsNotNone(
            result["portfolio_summary"]["expected_policy_carbon_kg"]
        )
        self.assertEqual(
            result["battery_context"],
            {
                "capacity_kwh": 5.0,
                "min_soc_kwh": 0.5,
                "max_soc_kwh": 5.0,
            },
        )
        self.assertTrue(
            result["plan_identity"]["plan_id"].startswith("sha256:")
        )
        self.assertTrue(
            result["plan_identity"]["constraint_set_id"].startswith(
                "sha256:"
            )
        )

    def test_envelope_uses_hourly_maximum_load_and_minimum_pv(self):
        payload = request_payload()
        result = robust_plan(payload)

        self.assertEqual(result["envelope"]["load_upper_kwh"][0], 1.1)
        self.assertEqual(result["envelope"]["pv_lower_kwh"][12], 2.8)
        trace = result["envelope"]["decision_trace"][12]
        self.assertEqual(trace["load_contributors"], ["stress"])
        self.assertEqual(trace["pv_contributors"], ["stress"])

    def test_is_deterministic(self):
        payload = request_payload()
        self.assertEqual(robust_plan(payload), robust_plan(payload))

    def test_requires_probabilities_to_sum_to_one(self):
        payload = request_payload()
        payload["scenarios"][0]["probability"] = 0.3
        with self.assertRaisesRegex(
            RobustPlanningInputError, "probabilities must sum"
        ):
            robust_plan(payload)

    def test_requires_scenario_provenance(self):
        payload = request_payload()
        payload["scenarios"][0].pop("provenance")
        with self.assertRaisesRegex(
            RobustPlanningInputError, "missing required field: provenance"
        ):
            robust_plan(payload)

        payload = request_payload()
        payload["scenarios"][0]["provenance"]["source"] = ""
        with self.assertRaisesRegex(
            RobustPlanningInputError, "provenance.source"
        ):
            robust_plan(payload)

    def test_rejects_unknown_fields(self):
        payload = request_payload()
        payload["objective"] = "cost"
        with self.assertRaisesRegex(RobustPlanningInputError, "unknown field"):
            robust_plan(payload)

        payload = request_payload()
        payload["scenarios"][0]["label"] = "best"
        with self.assertRaisesRegex(RobustPlanningInputError, "unknown field"):
            robust_plan(payload)

    def test_requires_at_least_two_scenarios(self):
        payload = request_payload()
        payload["scenarios"] = [payload["scenarios"][0]]
        payload["scenarios"][0]["probability"] = 1.0
        with self.assertRaisesRegex(RobustPlanningInputError, "at least two"):
            robust_plan(payload)

    def test_rejects_timezone_offset_mismatch(self):
        payload = request_payload()
        payload["planning_context"]["start"] = "2026-01-01T00:00:00+00:00"
        with self.assertRaisesRegex(RobustPlanningInputError, "offset does not match"):
            robust_plan(payload)

    def test_requires_a_carbon_source(self):
        payload = request_payload()
        payload["carbon"]["source"] = ""
        with self.assertRaisesRegex(RobustPlanningInputError, "carbon.source"):
            robust_plan(payload)

    def test_carbon_is_optional_and_null_when_absent(self):
        payload = request_payload()
        payload.pop("carbon")
        result = robust_plan(payload)

        self.assertIsNone(result["carbon_source"])
        self.assertIsNone(
            result["portfolio_summary"]["expected_policy_carbon_kg"]
        )

    def test_surfaces_scenario_evidence_warnings_in_certificate(self):
        payload = request_payload()
        payload["scenarios"][1]["provenance"]["warnings"] = [
            "forecast scale guard activated"
        ]
        result = robust_plan(payload)

        certificate = result["robustness_certificate"]
        self.assertEqual(
            certificate["status"], "passed_with_evidence_warnings"
        )
        self.assertEqual(certificate["constraint_status"], "passed")
        self.assertTrue(certificate["evidence_warnings_present"])
        self.assertIn(
            "expected: forecast scale guard activated",
            certificate["evidence_warnings"],
        )
        self.assertTrue(
            any("Scenario evidence warning" in item for item in result["warnings"])
        )

    def test_flags_an_infeasible_shared_peak_limit(self):
        payload = request_payload()
        payload["battery"] = None
        payload["shiftable_loads"] = []
        payload["constraints"]["max_grid_import_kw"] = 0.5
        result = robust_plan(payload)

        self.assertEqual(result["robustness_certificate"]["status"], "failed")
        self.assertFalse(
            result["robustness_certificate"]["peak_limit_satisfied_all"]
        )
        self.assertTrue(any("does not satisfy" in item for item in result["warnings"]))

    def test_certificate_uses_unrounded_internal_power(self):
        payload = request_payload()
        payload["battery"] = None
        payload["shiftable_loads"] = []
        payload["constraints"]["max_grid_import_kw"] = 1.2345676
        for scenario in payload["scenarios"]:
            scenario["load_kwh"] = [1.2345676] * 24
            scenario["pv_kwh"] = [0.0] * 24

        result = robust_plan(payload)

        self.assertEqual(
            result["scenario_results"][0]["hourly"][0][
                "grid_import_kwh"
            ],
            1.234568,
        )
        self.assertEqual(
            result["robustness_certificate"]["constraint_status"],
            "passed",
        )
        self.assertTrue(
            result["robustness_certificate"][
                "import_limit_satisfied_all"
            ]
        )

    def test_certifies_hourly_export_limit_with_conditional_absorption(self):
        payload = request_payload()
        export_limits = [10.0] * 24
        export_limits[12] = 2.0
        payload["constraints"]["max_grid_export_kw_by_hour"] = export_limits

        result = robust_plan(payload)

        certificate = result["robustness_certificate"]
        self.assertTrue(certificate["export_limit_satisfied_all"])
        self.assertTrue(certificate["grid_power_limits_satisfied_all"])
        for scenario in result["scenario_results"]:
            self.assertLessEqual(
                scenario["hourly"][12]["grid_export_kwh"],
                2.0,
            )

    def test_fails_export_certificate_when_no_physical_sink_exists(self):
        payload = request_payload()
        payload["battery"] = None
        payload["shiftable_loads"] = []
        payload["constraints"]["max_grid_export_kw"] = 0.1

        result = robust_plan(payload)

        certificate = result["robustness_certificate"]
        self.assertEqual(certificate["status"], "failed")
        self.assertFalse(certificate["export_limit_satisfied_all"])
        self.assertFalse(certificate["grid_power_limits_satisfied_all"])
        self.assertGreater(
            result["portfolio_summary"][
                "maximum_export_limit_violation_kw"
            ],
            0,
        )

    def test_rejects_scenario_that_cannot_contain_shiftable_baseline(self):
        payload = request_payload()
        payload["scenarios"][0]["load_kwh"][18] = 0.1
        with self.assertRaisesRegex(
            RobustPlanningInputError, "shiftable baseline load exceeds"
        ):
            robust_plan(payload)

    def test_does_not_mutate_input(self):
        payload = request_payload()
        original = copy.deepcopy(payload)
        robust_plan(payload)
        self.assertEqual(payload, original)


class RobustPlanningCliTests(unittest.TestCase):
    def test_cli_reads_stdin(self):
        cli = PLANNING_DIR / "robust_plan.py"
        completed = subprocess.run(
            [sys.executable, str(cli), "--input", "-"],
            input=json.dumps(request_payload()),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            result["robustness_certificate"]["scope"],
            "declared_scenarios_only",
        )

    def test_cli_returns_structured_error(self):
        payload = request_payload()
        payload["scenarios"] = []
        cli = PLANNING_DIR / "robust_plan.py"
        completed = subprocess.run(
            [sys.executable, str(cli), "--input", "-"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 2)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "error")
        self.assertIn("at least two", result["error"])


if __name__ == "__main__":
    unittest.main()
