import copy
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
PLANNING_DIR = SCRIPTS_DIR / "planning"
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(PLANNING_DIR))

from generate_examples import robust_planning_example
from manifest_engine import (
    ActionManifestInputError,
    build_action_manifest,
    update_action_status,
)
from plan_identity import build_plan_identity, fingerprint
from robust_engine import robust_plan


def request_payload(policy=None, generated_at="2026-01-08T00:00:00+08:00"):
    return {
        "schema_version": "hems-action-manifest-v1",
        "plan": robust_plan(robust_planning_example()),
        "generated_at": generated_at,
        "policy": policy or {
            "home_mode": "home",
            "confirmation_policy": "always",
            "quiet_hours": {
                "start_hour": 22,
                "end_hour": 7,
            },
            "action_expiry_minutes": 60,
            "minimum_action_kwh": 0.001,
        },
    }


def proposed_action(manifest):
    return next(
        action
        for action in manifest["actions"]
        if action["status"] == "proposed"
    )


def update_payload(manifest, action, status, timestamp, **evidence):
    return {
        "schema_version": "hems-action-status-update-v1",
        "manifest": manifest,
        "update": {
            "action_id": action["action_id"],
            "status": status,
            "timestamp": timestamp,
            "evidence": {
                "source": evidence.pop("source", "unit-test operator"),
                "reference": evidence.pop("reference", "ticket-123"),
                **evidence,
            },
        },
    }


def rehash_manifest(manifest):
    material = copy.deepcopy(manifest)
    material.pop("manifest_id")
    manifest["manifest_id"] = fingerprint(material)


class ActionManifestTests(unittest.TestCase):
    def test_builds_deterministic_plan_bound_advisory_actions(self):
        request = request_payload()

        result = build_action_manifest(request)

        self.assertEqual(result, build_action_manifest(request))
        self.assertEqual(
            result["schema_version"],
            "hems-action-manifest-result-v1",
        )
        self.assertFalse(
            result["safety_boundary"]["device_control_permitted"]
        )
        self.assertFalse(
            result["safety_boundary"]["execution_claims_verified"]
        )
        self.assertGreater(result["summary"]["action_count"], 0)
        self.assertEqual(
            len({action["action_id"] for action in result["actions"]}),
            len(result["actions"]),
        )
        self.assertTrue(
            all(
                action["plan_id"]
                == result["source_plan"]["plan_id"]
                for action in result["actions"]
            )
        )
        load_action = next(
            action
            for action in result["actions"]
            if action["target"]["id"] == "dishwasher"
        )
        self.assertEqual(load_action["operation"], "start")
        self.assertEqual(load_action["status"], "proposed")
        self.assertTrue(load_action["requires_confirmation"])

    def test_quiet_hours_and_vacation_mode_block_load_start(self):
        quiet = request_payload(policy={
            "home_mode": "home",
            "confirmation_policy": "always",
            "quiet_hours": {
                "start_hour": 9,
                "end_hour": 11,
            },
        })
        vacation = request_payload(policy={
            "home_mode": "vacation",
            "confirmation_policy": "always",
        })

        quiet_result = build_action_manifest(quiet)
        vacation_result = build_action_manifest(vacation)

        quiet_action = next(
            action
            for action in quiet_result["actions"]
            if action["target"]["id"] == "dishwasher"
        )
        vacation_action = next(
            action
            for action in vacation_result["actions"]
            if action["target"]["id"] == "dishwasher"
        )
        self.assertEqual(quiet_action["status"], "blocked")
        self.assertIn(
            "quiet_hours_conflict",
            quiet_action["blocked_reasons"],
        )
        self.assertEqual(vacation_action["status"], "blocked")
        self.assertIn(
            "vacation_mode_not_exempt",
            vacation_action["blocked_reasons"],
        )

    def test_explicit_exemptions_allow_load_start(self):
        request = request_payload(policy={
            "home_mode": "vacation",
            "confirmation_policy": "always",
            "quiet_hours": {
                "start_hour": 9,
                "end_hour": 11,
            },
            "quiet_hour_exempt_targets": ["dishwasher"],
            "vacation_exempt_targets": ["dishwasher"],
        })

        result = build_action_manifest(request)

        action = next(
            action
            for action in result["actions"]
            if action["target"]["id"] == "dishwasher"
        )
        self.assertEqual(action["status"], "proposed")
        self.assertEqual(action["blocked_reasons"], [])

    def test_actions_expire_instead_of_remaining_proposed(self):
        request = request_payload(
            generated_at="2026-01-09T01:00:00+08:00"
        )

        result = build_action_manifest(request)

        self.assertTrue(result["actions"])
        self.assertTrue(
            all(
                action["status"] == "expired"
                for action in result["actions"]
            )
        )
        self.assertEqual(
            result["summary"]["status_counts"]["expired"],
            len(result["actions"]),
        )

    def test_risky_only_policy_still_confirms_discharge(self):
        request = request_payload(policy={
            "home_mode": "home",
            "confirmation_policy": "risky_only",
        })

        result = build_action_manifest(request)

        charge = next(
            action
            for action in result["actions"]
            if action["operation"] == "charge"
        )
        discharge = next(
            action
            for action in result["actions"]
            if action["operation"] == "discharge"
        )
        self.assertFalse(charge["requires_confirmation"])
        self.assertTrue(discharge["requires_confirmation"])

    def test_rejects_unknown_policy_fields(self):
        request = request_payload()
        request["policy"]["device_entity_id"] = "switch.battery"

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "unknown field",
        ):
            build_action_manifest(request)

    def test_rejects_charge_and_discharge_at_exact_action_threshold(self):
        planning_request = robust_planning_example()
        plan = robust_plan(planning_request)
        plan["shared_policy"]["hourly"][0]["battery_charge_kwh"] = 0.001
        plan["shared_policy"]["hourly"][0]["battery_discharge_kwh"] = 0.001
        plan["plan_identity"] = build_plan_identity(
            plan,
            planning_request,
            plan["shared_policy"]["constraints"],
        )
        request = request_payload()
        request["plan"] = plan

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "cannot charge and discharge together",
        ):
            build_action_manifest(request)

    def test_rejects_hourly_row_that_declares_a_different_hour(self):
        planning_request = robust_planning_example()
        plan = robust_plan(planning_request)
        plan["shared_policy"]["hourly"][0]["hour"] = 1
        plan["plan_identity"] = build_plan_identity(
            plan,
            planning_request,
            plan["shared_policy"]["constraints"],
        )
        request = request_payload()
        request["plan"] = plan

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "hour must equal its list index",
        ):
            build_action_manifest(request)

    def test_rejects_shifted_load_energy_that_conflicts_with_duration(self):
        planning_request = robust_planning_example()
        plan = robust_plan(planning_request)
        recommendation = plan["shared_policy"][
            "load_shift_recommendations"
        ][0]
        recommendation["duration_hours"] = 2
        plan["plan_identity"] = build_plan_identity(
            plan,
            planning_request,
            plan["shared_policy"]["constraints"],
        )
        request = request_payload()
        request["plan"] = plan

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "energy_kwh must equal power_kw times duration_hours",
        ):
            build_action_manifest(request)

    def test_accepts_independently_rounded_multi_hour_load_energy(self):
        planning_request = robust_planning_example()
        planning_request["shiftable_loads"][0].update({
            "duration_hours": 3,
            "power_kw": 0.3333334,
        })
        planning_request["constraints"]["max_grid_import_kw"] = 10.0
        planning_request["battery"]["target_final_soc_kwh"] = 0.5
        plan = robust_plan(planning_request)
        request = request_payload()
        request["plan"] = plan

        result = build_action_manifest(request)

        action = next(
            item
            for item in result["actions"]
            if item["target"]["id"] == "dishwasher"
        )
        self.assertEqual(action["duration_hours"], 3)
        self.assertEqual(action["energy_kwh"], 1.0)
        self.assertEqual(
            action["expected_site_power_delta_kw"],
            0.333333,
        )

    def test_rejects_tampered_or_failed_plan(self):
        request = request_payload()
        request["plan"]["portfolio_summary"]["expected_policy_cost"] += 1
        with self.assertRaisesRegex(
            ActionManifestInputError,
            "plan identity verification failed",
        ):
            build_action_manifest(request)

        failed_request = robust_planning_example()
        failed_request["battery"] = None
        failed_request["shiftable_loads"] = []
        failed_request["constraints"]["max_grid_import_kw"] = 0.01
        failed_plan = robust_plan(failed_request)
        request = request_payload()
        request["plan"] = failed_plan
        with self.assertRaisesRegex(
            ActionManifestInputError,
            "constraints must be passed",
        ):
            build_action_manifest(request)

    def test_rejects_plan_with_evidence_warnings(self):
        planning_request = robust_planning_example()
        planning_request["scenarios"][0]["provenance"]["warnings"] = [
            "forecast data is stale"
        ]
        request = request_payload()
        request["plan"] = robust_plan(planning_request)

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "evidence must pass without warnings",
        ):
            build_action_manifest(request)

    def test_rejects_rehashed_plan_with_invalid_time_axis(self):
        planning_request = robust_planning_example()
        plan = robust_plan(planning_request)
        plan["planning_context"]["timestamps"][1] = (
            "2026-01-08T02:00:00+08:00"
        )
        plan["plan_identity"] = build_plan_identity(
            plan,
            planning_request,
            plan["shared_policy"]["constraints"],
        )
        request = request_payload()
        request["plan"] = plan

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "match start, timezone, and hour index",
        ):
            build_action_manifest(request)

    def test_rejects_utc_relabeling_of_local_plan_timestamps(self):
        planning_request = robust_planning_example()
        plan = robust_plan(planning_request)
        plan["planning_context"]["timestamps"] = [
            datetime.fromisoformat(value)
            .astimezone(timezone.utc)
            .isoformat()
            for value in plan["planning_context"]["timestamps"]
        ]
        plan["plan_identity"] = build_plan_identity(
            plan,
            planning_request,
            plan["shared_policy"]["constraints"],
        )
        request = request_payload()
        request["plan"] = plan

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "match start, timezone, and hour index",
        ):
            build_action_manifest(request)

    def test_accepts_dst_transition_bound_to_declared_timezone(self):
        planning_request = robust_planning_example()
        planning_request["planning_context"].update({
            "start": "2026-03-08T00:00:00-05:00",
            "timezone": "America/New_York",
        })
        plan = robust_plan(planning_request)
        request = {
            "schema_version": "hems-action-manifest-v1",
            "plan": plan,
            "generated_at": "2026-03-08T00:00:00-05:00",
            "policy": {
                "home_mode": "home",
                "confirmation_policy": "always",
                "quiet_hours": {
                    "start_hour": 22,
                    "end_hour": 7,
                },
            },
        }

        result = build_action_manifest(request)

        self.assertEqual(
            result["source_plan"]["planning_timezone"],
            "America/New_York",
        )
        self.assertTrue(
            any(
                action["scheduled_for"].endswith("-04:00")
                for action in result["actions"]
            )
        )

    def test_rejects_contradictory_certificate_detail_flags(self):
        planning_request = robust_planning_example()
        plan = robust_plan(planning_request)
        plan["robustness_certificate"][
            "grid_power_limits_satisfied_all"
        ] = False
        plan["robustness_certificate"][
            "target_final_soc_satisfied_all"
        ] = False
        plan["plan_identity"] = build_plan_identity(
            plan,
            planning_request,
            plan["shared_policy"]["constraints"],
        )
        request = request_payload()
        request["plan"] = plan

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "certificate details must pass",
        ):
            build_action_manifest(request)

    def test_build_does_not_mutate_request(self):
        request = request_payload()
        original = copy.deepcopy(request)

        build_action_manifest(request)

        self.assertEqual(request, original)


class ActionStatusUpdateTests(unittest.TestCase):
    def test_low_risk_action_can_start_directly_when_policy_allows(self):
        manifest = build_action_manifest(
            request_payload(policy={
                "home_mode": "home",
                "confirmation_policy": "risky_only",
            })
        )
        action = next(
            item
            for item in manifest["actions"]
            if item["operation"] == "charge"
            and item["status"] == "proposed"
        )

        started = update_action_status(
            update_payload(
                manifest,
                action,
                "started",
                action["scheduled_for"],
            )
        )
        started_action = next(
            item
            for item in started["actions"]
            if item["action_id"] == action["action_id"]
        )
        self.assertEqual(started_action["status"], "started")

    def test_records_approved_started_and_succeeded_chain(self):
        manifest = build_action_manifest(request_payload())
        action = proposed_action(manifest)
        scheduled = datetime.fromisoformat(action["scheduled_for"])
        approved = update_action_status(
            update_payload(
                manifest,
                action,
                "approved",
                (scheduled - timedelta(minutes=5)).isoformat(),
            )
        )
        approved_action = next(
            item
            for item in approved["actions"]
            if item["action_id"] == action["action_id"]
        )
        started = update_action_status(
            update_payload(
                approved,
                approved_action,
                "started",
                scheduled.isoformat(),
            )
        )
        started_action = next(
            item
            for item in started["actions"]
            if item["action_id"] == action["action_id"]
        )
        succeeded = update_action_status(
            update_payload(
                started,
                started_action,
                "succeeded",
                (scheduled + timedelta(minutes=10)).isoformat(),
                observed_state="device reported requested state",
            )
        )
        succeeded_action = next(
            item
            for item in succeeded["actions"]
            if item["action_id"] == action["action_id"]
        )

        self.assertEqual(succeeded_action["status"], "succeeded")
        self.assertEqual(
            [
                item["status"]
                for item in succeeded_action["status_history"]
            ],
            ["proposed", "approved", "started", "succeeded"],
        )
        self.assertEqual(
            succeeded_action["status_history"][-1]["evidence_trust"],
            "caller_supplied_unverified",
        )
        self.assertEqual(
            succeeded["parent_manifest_id"],
            started["manifest_id"],
        )

    def test_rejects_invalid_transition_or_missing_observed_state(self):
        manifest = build_action_manifest(request_payload())
        action = proposed_action(manifest)
        scheduled = datetime.fromisoformat(action["scheduled_for"])

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "not allowed",
        ):
            update_action_status(
                update_payload(
                    manifest,
                    action,
                    "succeeded",
                    scheduled.isoformat(),
                    observed_state="claimed",
                )
            )

        approved = update_action_status(
            update_payload(
                manifest,
                action,
                "approved",
                (scheduled - timedelta(minutes=5)).isoformat(),
            )
        )
        approved_action = next(
            item
            for item in approved["actions"]
            if item["action_id"] == action["action_id"]
        )
        started = update_action_status(
            update_payload(
                approved,
                approved_action,
                "started",
                scheduled.isoformat(),
            )
        )
        started_action = next(
            item
            for item in started["actions"]
            if item["action_id"] == action["action_id"]
        )
        with self.assertRaisesRegex(
            ActionManifestInputError,
            "observed_state is required",
        ):
            update_action_status(
                update_payload(
                    started,
                    started_action,
                    "succeeded",
                    (scheduled + timedelta(minutes=5)).isoformat(),
                )
            )

    def test_expired_action_only_accepts_expired_transition(self):
        manifest = build_action_manifest(request_payload())
        action = proposed_action(manifest)
        expires_at = datetime.fromisoformat(action["expires_at"])

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "cannot expire before",
        ):
            update_action_status(
                update_payload(
                    manifest,
                    action,
                    "expired",
                    (expires_at - timedelta(minutes=1)).isoformat(),
                )
            )

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "only an expired transition",
        ):
            update_action_status(
                update_payload(
                    manifest,
                    action,
                    "approved",
                    expires_at.isoformat(),
                )
            )

        expired = update_action_status(
            update_payload(
                manifest,
                action,
                "expired",
                expires_at.isoformat(),
            )
        )
        expired_action = next(
            item
            for item in expired["actions"]
            if item["action_id"] == action["action_id"]
        )
        self.assertEqual(expired_action["status"], "expired")

    def test_rejects_tampered_manifest_and_does_not_mutate_input(self):
        manifest = build_action_manifest(request_payload())
        action = proposed_action(manifest)
        scheduled = datetime.fromisoformat(action["scheduled_for"])
        request = update_payload(
            manifest,
            action,
            "approved",
            (scheduled - timedelta(minutes=5)).isoformat(),
        )
        original = copy.deepcopy(request)

        update_action_status(request)

        self.assertEqual(request, original)
        request["manifest"]["warnings"].append("tampered")
        with self.assertRaisesRegex(
            ActionManifestInputError,
            "safety warnings",
        ):
            update_action_status(request)

    def test_rejects_rehashed_manifest_that_relaxes_safety_boundary(self):
        manifest = build_action_manifest(request_payload())
        action = proposed_action(manifest)
        scheduled = datetime.fromisoformat(action["scheduled_for"])
        manifest["safety_boundary"]["device_control_permitted"] = True
        rehash_manifest(manifest)

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "safety_boundary violates",
        ):
            update_action_status(
                update_payload(
                    manifest,
                    action,
                    "approved",
                    scheduled.isoformat(),
                )
            )

    def test_rejects_rehashed_manifest_that_removes_policy_block(self):
        manifest = build_action_manifest(
            request_payload(policy={
                "home_mode": "home",
                "confirmation_policy": "always",
                "quiet_hours": {
                    "start_hour": 9,
                    "end_hour": 11,
                },
            })
        )
        action = next(
            item
            for item in manifest["actions"]
            if item["target"]["id"] == "dishwasher"
        )
        self.assertEqual(action["status"], "blocked")
        action["blocked_reasons"] = []
        action["risk_level"] = "medium"
        action["status"] = "proposed"
        action["status_history"][0]["status"] = "proposed"
        manifest["summary"]["status_counts"]["blocked"] -= 1
        manifest["summary"]["status_counts"]["proposed"] += 1
        manifest["summary"]["requires_confirmation_count"] += 1
        manifest["summary"]["blocked_action_ids"].remove(
            action["action_id"]
        )
        rehash_manifest(manifest)

        with self.assertRaisesRegex(
            ActionManifestInputError,
            "blocked_reasons do not match policy",
        ):
            update_action_status(
                update_payload(
                    manifest,
                    action,
                    "approved",
                    action["scheduled_for"],
                )
            )

    def test_fingerprints_ignore_key_order_and_updates_are_deterministic(self):
        self.assertEqual(
            fingerprint({"first": 1, "second": 2}),
            fingerprint({"second": 2, "first": 1}),
        )
        manifest = build_action_manifest(request_payload())
        action = proposed_action(manifest)
        payload = update_payload(
            manifest,
            action,
            "approved",
            action["scheduled_for"],
        )

        self.assertEqual(
            update_action_status(payload),
            update_action_status(payload),
        )


class ActionManifestCliTests(unittest.TestCase):
    def test_build_cli_reads_stdin(self):
        completed = subprocess.run(
            [
                sys.executable,
                str(PLANNING_DIR / "build_action_manifest.py"),
                "--input",
                "-",
            ],
            input=json.dumps(request_payload()),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(
            result["safety_boundary"]["device_control_permitted"]
        )

    def test_update_cli_returns_structured_error(self):
        completed = subprocess.run(
            [
                sys.executable,
                str(PLANNING_DIR / "update_action_status.py"),
                "--input",
                "-",
            ],
            input="{}",
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 2)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "error")
        self.assertIn("manifest", result["error"])


if __name__ == "__main__":
    unittest.main()
