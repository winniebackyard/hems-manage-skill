import copy
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
PLANNING_DIR = SKILL_DIR / "scripts" / "planning"
SCRIPTS_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(PLANNING_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

from generate_examples import robust_planning_example  # noqa: E402
from monitor_engine import PlanMonitorInputError, assess_plan  # noqa: E402
from robust_engine import robust_plan  # noqa: E402


def monitor_request() -> dict:
    plan = robust_plan(robust_planning_example())
    interval_start = datetime.fromisoformat(
        plan["planning_context"]["timestamps"][0]
    )
    recorded_at = interval_start + timedelta(hours=1)
    planned_soc = plan["shared_policy"]["hourly"][0]["battery_soc_end_kwh"]
    return {
        "schema_version": "hems-plan-monitor-v1",
        "plan": plan,
        "evaluation_time": (recorded_at + timedelta(minutes=5)).isoformat(),
        "observation": {
            "interval_start": interval_start.isoformat(),
            "recorded_at": recorded_at.isoformat(),
            "load_kwh": plan["envelope"]["load_upper_kwh"][0],
            "pv_kwh": plan["envelope"]["pv_lower_kwh"][0],
            "battery_soc": {
                "value": planned_soc,
                "unit": "kWh",
            },
        },
        "thresholds": {
            "max_observation_age_minutes": 15,
            "energy_tolerance_kwh": 0.05,
            "load_excess_fraction": 0.2,
            "pv_shortfall_fraction": 0.2,
            "soc_deviation_kwh": 0.25,
        },
    }


class PlanMonitorTests(unittest.TestCase):
    def test_continues_when_fresh_observation_is_within_thresholds(self):
        result = assess_plan(monitor_request())

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["decision"], "continue")
        self.assertEqual(
            result["reason_codes"],
            ["observations_within_declared_thresholds"],
        )
        self.assertFalse(
            result["safety_boundary"]["device_control_permitted"]
        )
        self.assertEqual(result["interval"]["index"], 0)

    def test_converts_explicit_percent_soc_before_comparison(self):
        request = monitor_request()
        planned_soc = request["plan"]["shared_policy"]["hourly"][0][
            "battery_soc_end_kwh"
        ]
        request["observation"]["battery_soc"] = {
            "value": planned_soc / 5 * 100,
            "unit": "percent",
            "capacity_kwh": 5,
        }

        result = assess_plan(request)

        self.assertEqual(result["decision"], "continue")
        conversion = result["comparisons"]["battery_soc"]["conversion"]
        self.assertEqual(conversion["source_unit"], "percent")
        self.assertEqual(conversion["converted_kwh"], planned_soc)

    def test_replans_when_load_exceeds_declared_envelope(self):
        request = monitor_request()
        request["observation"]["load_kwh"] += 5

        result = assess_plan(request)

        self.assertEqual(result["decision"], "replan")
        self.assertIn(
            "load_above_declared_envelope", result["reason_codes"]
        )
        self.assertEqual(
            result["recommended_action"],
            "refresh_forecasts_and_regenerate_plan",
        )

    def test_accepts_soc_inside_declared_scenario_trajectory_range(self):
        request = monitor_request()
        plan = request["plan"]
        index = 20
        interval_start = datetime.fromisoformat(
            plan["planning_context"]["timestamps"][index]
        )
        recorded_at = interval_start + timedelta(hours=1)
        scenario_soc = [
            scenario["hourly"][index]["battery_soc_end_kwh"]
            for scenario in plan["scenario_results"]
        ]
        request["evaluation_time"] = (
            recorded_at + timedelta(minutes=5)
        ).isoformat()
        request["observation"] = {
            "interval_start": interval_start.isoformat(),
            "recorded_at": recorded_at.isoformat(),
            "load_kwh": plan["envelope"]["load_upper_kwh"][index],
            "pv_kwh": plan["envelope"]["pv_lower_kwh"][index],
            "battery_soc": {
                "value": max(scenario_soc),
                "unit": "kWh",
            },
        }

        result = assess_plan(request)

        self.assertEqual(result["decision"], "continue")
        self.assertEqual(
            result["comparisons"]["battery_soc"][
                "declared_scenario_range_kwh"
            ],
            {"minimum": min(scenario_soc), "maximum": max(scenario_soc)},
        )
        self.assertEqual(
            result["comparisons"]["battery_soc"]["absolute_deviation_kwh"],
            0.0,
        )

    def test_stops_when_observation_is_stale(self):
        request = monitor_request()
        recorded_at = datetime.fromisoformat(
            request["observation"]["recorded_at"]
        )
        request["evaluation_time"] = (
            recorded_at + timedelta(minutes=30)
        ).isoformat()

        result = assess_plan(request)

        self.assertEqual(result["decision"], "stop")
        self.assertIn("observation_stale", result["reason_codes"])

    def test_delayed_historical_record_is_stale_even_if_just_recorded(self):
        request = monitor_request()
        interval_start = datetime.fromisoformat(
            request["observation"]["interval_start"]
        )
        recorded_at = interval_start + timedelta(hours=12)
        request["observation"]["recorded_at"] = recorded_at.isoformat()
        request["evaluation_time"] = (
            recorded_at + timedelta(minutes=5)
        ).isoformat()

        result = assess_plan(request)

        self.assertEqual(result["decision"], "stop")
        self.assertIn("observation_stale", result["reason_codes"])
        self.assertEqual(result["interval"]["recording_delay_minutes"], 660.0)
        self.assertEqual(
            result["interval"]["post_recording_age_minutes"], 5.0
        )

    def test_stops_when_battery_soc_is_missing(self):
        request = monitor_request()
        request["observation"].pop("battery_soc")

        result = assess_plan(request)

        self.assertEqual(result["decision"], "stop")
        self.assertIn("battery_soc_missing", result["reason_codes"])
        self.assertEqual(
            result["comparisons"]["battery_soc"]["status"], "missing"
        )

    def test_stops_when_plan_certificate_failed(self):
        request = monitor_request()
        request["plan"]["robustness_certificate"]["status"] = "failed"

        result = assess_plan(request)

        self.assertEqual(result["decision"], "stop")
        self.assertIn("plan_evidence_inconsistent", result["reason_codes"])

    def test_stops_when_constraint_summary_hides_measured_failure(self):
        request = monitor_request()
        request["plan"]["scenario_results"][0]["after"][
            "peak_grid_import_kw"
        ] = 100

        result = assess_plan(request)

        self.assertEqual(result["decision"], "stop")
        self.assertIn("plan_evidence_inconsistent", result["reason_codes"])
        self.assertIn("plan_constraints_failed", result["reason_codes"])
        self.assertFalse(
            result["plan_evidence"]["constraints_independently_verified"]
        )

    def test_evidence_warnings_trigger_replan(self):
        request = monitor_request()
        certificate = request["plan"]["robustness_certificate"]
        certificate["status"] = "passed_with_evidence_warnings"
        certificate["evidence_warnings_present"] = True
        certificate["evidence_warnings"] = ["forecast evidence is stale"]

        result = assess_plan(request)

        self.assertEqual(result["decision"], "replan")
        self.assertIn(
            "plan_evidence_warnings_present", result["reason_codes"]
        )

    def test_rejects_ambiguous_or_impossible_soc_units(self):
        request = monitor_request()
        request["observation"]["battery_soc"] = {
            "value": 50,
            "unit": "fraction",
            "capacity_kwh": 5,
        }
        with self.assertRaisesRegex(PlanMonitorInputError, "<= 1"):
            assess_plan(request)

        request = monitor_request()
        request["observation"]["battery_soc"] = {
            "value": 50,
            "unit": "percent",
        }
        with self.assertRaisesRegex(PlanMonitorInputError, "capacity_kwh"):
            assess_plan(request)

        request = monitor_request()
        request["observation"]["battery_soc"] = {
            "value": 10,
            "unit": "percent",
            "capacity_kwh": 10,
        }
        with self.assertRaisesRegex(PlanMonitorInputError, "does not match"):
            assess_plan(request)

    def test_rejects_fraction_thresholds_above_one(self):
        request = monitor_request()
        request["thresholds"]["pv_shortfall_fraction"] = 1.1

        with self.assertRaisesRegex(PlanMonitorInputError, "<= 1"):
            assess_plan(request)

    def test_does_not_mutate_request(self):
        request = monitor_request()
        original = copy.deepcopy(request)

        assess_plan(request)

        self.assertEqual(request, original)


class PlanMonitorCliTests(unittest.TestCase):
    def test_cli_reads_stdin(self):
        completed = subprocess.run(
            [
                sys.executable,
                str(PLANNING_DIR / "monitor_plan.py"),
                "--input",
                "-",
            ],
            input=json.dumps(monitor_request()),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["decision"], "continue")

    def test_cli_returns_structured_error(self):
        request = monitor_request()
        request["observation"]["interval_start"] = "not-a-time"
        completed = subprocess.run(
            [
                sys.executable,
                str(PLANNING_DIR / "monitor_plan.py"),
                "--input",
                "-",
            ],
            input=json.dumps(request),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 2)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "error")
        self.assertIn("offset-aware", result["error"])


if __name__ == "__main__":
    unittest.main()
