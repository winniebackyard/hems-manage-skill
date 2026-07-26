import sys
import unittest
from pathlib import Path

OPTIMIZATION_DIR = Path(__file__).resolve().parents[1] / "scripts" / "optimization"
sys.path.insert(0, str(OPTIMIZATION_DIR))

from optimization_engine import (
    OptimizationInputError,
    optimize_household_energy,
)


def request_payload():
    load = [1.0] * 24
    load[18] = 3.0
    pv = [0.0] * 24
    pv[12] = 4.0
    prices = [0.2] * 24
    for hour in range(17, 22):
        prices[hour] = 1.0
    return {
        "schema_version": "hems-optimization-v1",
        "load_kwh": load,
        "pv_kwh": pv,
        "import_price_per_kwh": prices,
        "export_price_per_kwh": [0.05] * 24,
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
                "power_kw": 2,
                "duration_hours": 1,
                "baseline_start": 18,
                "earliest_start": 10,
                "latest_end": 15,
            }
        ],
        "constraints": {"allow_grid_charging": False, "max_grid_import_kw": 3},
    }


class OptimizationTests(unittest.TestCase):
    def test_normal_case_shifts_load_and_uses_pv_battery(self):
        result = optimize_household_energy(request_payload())

        recommendation = result["load_shift_recommendations"][0]
        self.assertEqual(recommendation["recommended_start"], 12)
        self.assertTrue(recommendation["shifted"])
        self.assertGreater(result["hourly"][12]["battery_charge_kwh"], 0)
        self.assertGreater(
            sum(row["battery_discharge_kwh"] for row in result["hourly"][17:22]), 0
        )
        self.assertGreater(result["comparison"]["cost_savings"], 0)
        self.assertGreater(result["comparison"]["self_consumption_change"], 0)
        self.assertLess(result["comparison"]["after"]["peak_grid_import_kw"], 3)
        self.assertGreaterEqual(result["constraints"]["actual_final_soc_kwh"], 1)
        self.assertEqual(result["schema_version"], "hems-optimization-result-v1")

    def test_without_battery_returns_zero_battery_schedule(self):
        payload = request_payload()
        payload["battery"] = None
        payload["shiftable_loads"] = []
        result = optimize_household_energy(payload)

        self.assertTrue(all(row["battery_charge_kwh"] == 0 for row in result["hourly"]))
        self.assertTrue(all(row["battery_soc_end_kwh"] is None for row in result["hourly"]))
        self.assertIn("No battery configured", result["warnings"][0])

    def test_without_pv_marks_self_consumption_not_applicable(self):
        payload = request_payload()
        payload["pv_kwh"] = [0.0] * 24
        payload["shiftable_loads"] = []
        result = optimize_household_energy(payload)

        self.assertIsNone(result["comparison"]["before"]["pv_self_consumption_ratio"])
        self.assertIsNone(result["comparison"]["after"]["pv_self_consumption_ratio"])
        self.assertIsNone(result["comparison"]["self_consumption_change"])
        self.assertTrue(any("PV generation is zero" in item for item in result["warnings"]))

    def test_rejects_illegal_constraint(self):
        payload = request_payload()
        payload["constraints"]["max_grid_import_kw"] = -1
        with self.assertRaisesRegex(OptimizationInputError, "max_grid_import_kw"):
            optimize_household_energy(payload)

    def test_rejects_illegal_battery_soc_bounds(self):
        payload = request_payload()
        payload["battery"]["initial_soc_kwh"] = 6
        with self.assertRaisesRegex(OptimizationInputError, "initial_soc_kwh"):
            optimize_household_energy(payload)

    def test_warns_when_peak_constraint_is_infeasible(self):
        payload = request_payload()
        payload["battery"] = None
        payload["shiftable_loads"] = []
        payload["constraints"]["max_grid_import_kw"] = 0.5
        result = optimize_household_energy(payload)

        self.assertFalse(result["constraints"]["max_grid_import_satisfied"])
        self.assertTrue(any("infeasible" in item for item in result["warnings"]))

    def test_constraint_check_uses_unrounded_internal_power(self):
        payload = request_payload()
        payload["battery"] = None
        payload["shiftable_loads"] = []
        payload["load_kwh"] = [1.2345676] * 24
        payload["pv_kwh"] = [0.0] * 24
        payload["constraints"]["max_grid_import_kw"] = 1.2345676

        result = optimize_household_energy(payload)

        self.assertEqual(result["hourly"][0]["grid_import_kwh"], 1.234568)
        self.assertEqual(result["hourly"][0]["max_grid_import_kw"], 1.234568)
        self.assertTrue(
            result["hourly"][0]["grid_import_limit_satisfied"]
        )
        self.assertTrue(result["constraints"]["max_grid_import_satisfied"])
        self.assertEqual(
            result["constraints"]["maximum_import_violation_kw"],
            0.0,
        )

    def test_hourly_import_envelope_changes_shift_selection(self):
        payload = request_payload()
        payload["battery"] = None
        payload["pv_kwh"] = [0.0] * 24
        payload["import_price_per_kwh"] = [1.0] * 24
        payload["import_price_per_kwh"][10] = 0.01
        payload["import_price_per_kwh"][11] = 0.02
        limits = [3.0] * 24
        limits[10] = 1.5
        payload["constraints"]["max_grid_import_kw_by_hour"] = limits

        result = optimize_household_energy(payload)

        self.assertEqual(
            result["load_shift_recommendations"][0]["recommended_start"],
            11,
        )
        self.assertTrue(result["constraints"]["max_grid_import_satisfied"])
        self.assertEqual(
            result["hourly"][10]["max_grid_import_kw"],
            1.5,
        )
        self.assertTrue(
            result["hourly"][10]["grid_import_limit_satisfied"]
        )

    def test_battery_absorbs_pv_to_honor_export_limit(self):
        payload = request_payload()
        payload["load_kwh"] = [1.0] * 24
        payload["pv_kwh"] = [0.0] * 24
        payload["pv_kwh"][12] = 3.0
        payload["import_price_per_kwh"] = [0.2] * 24
        payload["export_price_per_kwh"] = [1.0] * 24
        payload["shiftable_loads"] = []
        payload["constraints"] = {
            "allow_grid_charging": False,
            "max_grid_export_kw": 0.2,
        }

        result = optimize_household_energy(payload)

        self.assertAlmostEqual(
            result["hourly"][12]["battery_charge_kwh"],
            1.8,
        )
        self.assertAlmostEqual(result["hourly"][12]["grid_export_kwh"], 0.2)
        self.assertTrue(result["constraints"]["max_grid_export_satisfied"])
        self.assertTrue(
            result["constraints"]["grid_power_limits_satisfied"]
        )

    def test_reports_export_limit_infeasible_without_curtailment(self):
        payload = request_payload()
        payload["battery"] = None
        payload["shiftable_loads"] = []
        payload["constraints"] = {
            "allow_grid_charging": False,
            "max_grid_export_kw": 0.5,
        }

        result = optimize_household_energy(payload)

        self.assertFalse(result["constraints"]["max_grid_export_satisfied"])
        self.assertGreater(
            result["constraints"]["maximum_export_violation_kw"],
            0,
        )
        self.assertTrue(
            any("no unconfigured PV curtailment" in item for item in result["warnings"])
        )

    def test_rejects_invalid_hourly_grid_limit_profile(self):
        payload = request_payload()
        payload["constraints"]["max_grid_export_kw_by_hour"] = [1.0] * 23

        with self.assertRaisesRegex(
            OptimizationInputError,
            "exactly 24 hourly values",
        ):
            optimize_household_energy(payload)

    def test_result_is_deterministic(self):
        payload = request_payload()
        self.assertEqual(
            optimize_household_energy(payload),
            optimize_household_energy(payload),
        )

    def test_does_not_charge_energy_that_cannot_be_used_in_horizon(self):
        payload = request_payload()
        payload["shiftable_loads"] = []
        payload["pv_kwh"] = [0.0] * 23 + [5.0]
        result = optimize_household_energy(payload)

        self.assertEqual(result["hourly"][23]["battery_charge_kwh"], 0)
        self.assertEqual(result["constraints"]["actual_final_soc_kwh"], 1)

    def test_rejects_unknown_fields(self):
        payload = request_payload()
        payload["import_price_per_kwhh"] = payload["import_price_per_kwh"]
        with self.assertRaisesRegex(OptimizationInputError, "unknown field"):
            optimize_household_energy(payload)

        payload = request_payload()
        payload["battery"]["cycle_cost"] = 0.1
        with self.assertRaisesRegex(OptimizationInputError, "unknown field"):
            optimize_household_energy(payload)


if __name__ == "__main__":
    unittest.main()
