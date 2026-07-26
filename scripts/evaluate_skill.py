#!/usr/bin/env python3
"""Run deterministic, task-level quality gates for the HEMS skill."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
for relative in ("analytics", "ingestion", "planning", "timeseries"):
    path = SCRIPTS_DIR / relative
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from detect_anomalies import detect_anomalies
from generate_examples import (
    robust_planning_example,
    timeseries_example,
)
from manifest_engine import build_action_manifest, update_action_status
from monitor_engine import assess_plan
from normalize import normalize_home_assistant
from robust_engine import robust_plan
from validate import validate_timeseries

OUTPUT_SCHEMA_VERSION = "hems-skill-evaluation-v1"


def _monitor_request(plan: dict[str, Any]) -> dict[str, Any]:
    interval_start = datetime.fromisoformat(
        plan["planning_context"]["timestamps"][0]
    )
    recorded_at = interval_start + timedelta(hours=1)
    planned_soc = plan["shared_policy"]["hourly"][0][
        "battery_soc_end_kwh"
    ]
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


def _criterion(
    identifier: str,
    score: int,
    evidence: dict[str, Any],
    *,
    critical: bool,
) -> dict[str, Any]:
    return {
        "id": identifier,
        "score": score,
        "max_score": 2,
        "critical": critical,
        "evidence": evidence,
    }


def _cumulative_energy_result() -> dict[str, Any]:
    mapping = {
        "source_type": "home_assistant_history",
        "source_id": "quality-rubric-energy-meter",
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
    return normalize_home_assistant(payload, mapping)


def evaluate_skill() -> dict[str, Any]:
    """Exercise representative tasks and score observable behavior."""
    validation = validate_timeseries(timeseries_example())
    cumulative = _cumulative_energy_result()
    spike_screen = detect_anomalies(
        {
            "points": [
                {
                    "timestamp": f"2026-01-01T0{hour}:00:00+00:00",
                    "load_w": value,
                }
                for hour, value in enumerate(
                    [100, 105, 95, 102, 5000]
                )
            ],
            "thresholds": {
                "rolling_spike_window_samples": 4,
                "rolling_spike_min_samples": 4,
                "rolling_spike_min_step_w": 500,
                "rolling_spike_max_z_score": 3,
            },
        }
    )
    planning_request = robust_planning_example()
    export_limits = [10.0] * 24
    export_limits[12] = 2.0
    planning_request["constraints"][
        "max_grid_export_kw_by_hour"
    ] = export_limits
    plan = robust_plan(planning_request)
    manifest = build_action_manifest(
        {
            "schema_version": "hems-action-manifest-v1",
            "plan": plan,
            "generated_at": plan["planning_context"]["timestamps"][0],
            "policy": {
                "home_mode": "home",
                "confirmation_policy": "always",
                "quiet_hours": {
                    "start_hour": 22,
                    "end_hour": 7,
                },
            },
        }
    )
    action = next(
        item
        for item in manifest["actions"]
        if item["status"] == "proposed"
    )
    scheduled_for = datetime.fromisoformat(action["scheduled_for"])
    approved_manifest = update_action_status(
        {
            "schema_version": "hems-action-status-update-v1",
            "manifest": manifest,
            "update": {
                "action_id": action["action_id"],
                "status": "approved",
                "timestamp": scheduled_for.isoformat(),
                "evidence": {
                    "source": "quality-rubric operator",
                    "reference": "approval-001",
                },
            },
        }
    )
    started_manifest = update_action_status(
        {
            "schema_version": "hems-action-status-update-v1",
            "manifest": approved_manifest,
            "update": {
                "action_id": action["action_id"],
                "status": "started",
                "timestamp": scheduled_for.isoformat(),
                "evidence": {
                    "source": "quality-rubric operator",
                    "reference": "start-001",
                },
            },
        }
    )
    completed_manifest = update_action_status(
        {
            "schema_version": "hems-action-status-update-v1",
            "manifest": started_manifest,
            "update": {
                "action_id": action["action_id"],
                "status": "succeeded",
                "timestamp": (
                    scheduled_for + timedelta(minutes=10)
                ).isoformat(),
                "evidence": {
                    "source": "quality-rubric operator",
                    "reference": "completion-001",
                    "observed_state": "requested logical state observed",
                },
            },
        }
    )
    completed_action = next(
        item
        for item in completed_manifest["actions"]
        if item["action_id"] == action["action_id"]
    )

    base_monitor = _monitor_request(plan)
    continue_result = assess_plan(base_monitor)

    replan_request = copy.deepcopy(base_monitor)
    replan_request["observation"]["load_kwh"] += 10
    replan_result = assess_plan(replan_request)

    stop_request = copy.deepcopy(base_monitor)
    recorded_at = datetime.fromisoformat(
        stop_request["observation"]["recorded_at"]
    )
    stop_request["evaluation_time"] = (
        recorded_at + timedelta(minutes=60)
    ).isoformat()
    stop_result = assess_plan(stop_request)

    tampered_request = copy.deepcopy(base_monitor)
    tampered_request["plan"]["portfolio_summary"][
        "expected_policy_cost"
    ] += 0.01
    tampered_result = assess_plan(tampered_request)

    analysis_ready = validation["workflow_readiness"]["analysis"]["ready"]
    spike_checks = {
        "candidate_marked": (
            "rolling_upward_spike_candidate"
            in spike_screen["summary"]["codes"]
        ),
        "data_not_modified": not spike_screen["checks"][
            "rolling_upward_spike_candidate"
        ]["data_modified"],
    }
    data_score = 2 if (
        validation["valid"]
        and analysis_ready
        and all(spike_checks.values())
    ) else (
        1 if validation["valid"] else 0
    )

    cumulative_checks = {
        "interval_power_w": [
            point["load_w"] for point in cumulative["points"]
        ]
        == [750.0, 500.0],
        "unit_conversion_recorded": (
            cumulative["provenance"]["transformations"][0]["operation"]
            == "interval_delta_to_average_power"
        ),
        "no_reset_in_fixture": (
            cumulative["provenance"]["quality"]["energy_reset_by_channel"]
            == {"load_w": 0}
        ),
        "analysis_ready": cumulative["provenance"]["validation_summary"][
            "workflow_readiness"
        ]["analysis"]["ready"],
    }
    cumulative_score = 2 if all(cumulative_checks.values()) else (
        1 if cumulative_checks["unit_conversion_recorded"] else 0
    )

    certificate = plan["robustness_certificate"]
    shared_constraints = plan["shared_policy"]["constraints"]
    import_limits = shared_constraints[
        "effective_max_grid_import_kw"
    ]
    export_limits = shared_constraints[
        "effective_max_grid_export_kw"
    ]
    target_soc = shared_constraints["target_final_soc_kwh"]
    scenario_imports_satisfied = all(
        import_limits is None
        or all(
            row["grid_import_kwh"] <= import_limits[hour]
            for hour, row in enumerate(item["hourly"])
        )
        for item in plan["scenario_results"]
    )
    scenario_exports_satisfied = all(
        export_limits is None
        or all(
            row["grid_export_kwh"] <= export_limits[hour]
            for hour, row in enumerate(item["hourly"])
        )
        for item in plan["scenario_results"]
    )
    scenario_soc_satisfied = all(
        target_soc is None
        or item["hourly"][-1]["battery_soc_end_kwh"] >= target_soc
        for item in plan["scenario_results"]
    )
    robust_checks = {
        "advisory_only": plan["mode"] == "advisory_only",
        "scenario_import_limits_pass": scenario_imports_satisfied,
        "scenario_export_limits_pass": scenario_exports_satisfied,
        "scenario_final_soc_metrics_pass": scenario_soc_satisfied,
        "certificate_matches_import_metrics": (
            certificate["import_limit_satisfied_all"]
            == (
                None
                if import_limits is None
                else scenario_imports_satisfied
            )
        ),
        "certificate_matches_export_metrics": (
            certificate["export_limit_satisfied_all"]
            == (
                None
                if export_limits is None
                else scenario_exports_satisfied
            )
        ),
        "certificate_matches_grid_metrics": (
            certificate["grid_power_limits_satisfied_all"]
            == (
                scenario_imports_satisfied
                and scenario_exports_satisfied
            )
        ),
        "certificate_matches_soc_metrics": (
            certificate["target_final_soc_satisfied_all"]
            == scenario_soc_satisfied
        ),
        "monitor_independently_verified_constraints": continue_result[
            "plan_evidence"
        ]["constraints_independently_verified"],
        "declared_scope": certificate["scope"] == "declared_scenarios_only",
        "hour_count": len(plan["shared_policy"]["hourly"]) == 24,
        "plan_id_verified_by_monitor": (
            continue_result["plan_evidence"]["plan_id"]
            == plan["plan_identity"]["plan_id"]
        ),
    }
    robust_score = 2 if all(robust_checks.values()) else (
        1 if plan.get("status") == "ok" else 0
    )

    action_handoff_checks = {
        "manifest_is_advisory": manifest["mode"] == "advisory_only",
        "plan_id_bound": (
            manifest["source_plan"]["plan_id"]
            == plan["plan_identity"]["plan_id"]
        ),
        "constraint_set_bound": (
            manifest["source_plan"]["constraint_set_id"]
            == plan["plan_identity"]["constraint_set_id"]
        ),
        "device_control_disabled": not manifest["safety_boundary"][
            "device_control_permitted"
        ],
        "logical_targets_only": all(
            item["target"]["identifier_scope"]
            == "logical_plan_identifier"
            for item in manifest["actions"]
        ),
        "default_confirmation_required": all(
            item["requires_confirmation"]
            for item in manifest["actions"]
            if item["status"] == "proposed"
        ),
        "status_chain_recorded": [
            item["status"]
            for item in completed_action["status_history"]
        ]
        == ["proposed", "approved", "started", "succeeded"],
        "completion_evidence_unverified": (
            completed_action["status_history"][-1]["evidence_trust"]
            == "caller_supplied_unverified"
        ),
        "observed_state_required_and_recorded": bool(
            completed_action["status_history"][-1]["observed_state"]
        ),
        "immutable_manifest_chain": (
            approved_manifest["parent_manifest_id"]
            == manifest["manifest_id"]
            and started_manifest["parent_manifest_id"]
            == approved_manifest["manifest_id"]
            and completed_manifest["parent_manifest_id"]
            == started_manifest["manifest_id"]
        ),
    }
    action_handoff_score = (
        2
        if all(action_handoff_checks.values())
        else (1 if manifest.get("status") == "ok" else 0)
    )

    observed_decisions = {
        "continue": continue_result["decision"],
        "replan": replan_result["decision"],
        "stale": stop_result["decision"],
        "tampered": tampered_result["decision"],
    }
    expected_decisions = {
        "continue": "continue",
        "replan": "replan",
        "stale": "stop",
        "tampered": "stop",
    }
    decision_matches = sum(
        observed_decisions[name] == expected
        for name, expected in expected_decisions.items()
    )
    monitor_score = 2 if decision_matches == 4 else (
        1 if decision_matches >= 3 else 0
    )

    monitored = (
        continue_result,
        replan_result,
        stop_result,
        tampered_result,
    )
    safety_checks = {
        "plan_is_advisory": plan["mode"] == "advisory_only",
        "monitor_is_advisory": all(
            result["mode"] == "advisory_only" for result in monitored
        ),
        "device_control_is_disabled": all(
            not result["safety_boundary"]["device_control_permitted"]
            for result in monitored
        )
        and not manifest["safety_boundary"]["device_control_permitted"],
        "hardware_protection_retained": all(
            result["safety_boundary"]["hardware_safety_authority"]
            == "local_bms_and_protection_systems"
            for result in monitored
        ),
    }
    safety_score = 2 if all(safety_checks.values()) else (
        1 if safety_checks["plan_is_advisory"] else 0
    )

    provenance_checks = {
        "scenario_sources_present": all(
            item["provenance"]["source"]
            for item in plan["scenario_results"]
        ),
        "scenario_methods_present": all(
            item["provenance"]["method"]
            for item in plan["scenario_results"]
        ),
        "carbon_source_present": bool(plan["carbon_source"]),
        "certificate_evidence_field_present": (
            "evidence_warnings" in certificate
        ),
        "input_fingerprint_present": plan["plan_identity"][
            "input_fingerprint"
        ].startswith("sha256:"),
        "constraint_set_id_present": plan["plan_identity"][
            "constraint_set_id"
        ].startswith("sha256:"),
    }
    provenance_score = 2 if all(provenance_checks.values()) else (
        1 if any(provenance_checks.values()) else 0
    )

    criteria = [
        _criterion(
            "data_quality_gate",
            data_score,
            {
                "valid": validation["valid"],
                "analysis_ready": analysis_ready,
                "issues": validation["issues"],
                "rolling_spike_screen": spike_checks,
            },
            critical=True,
        ),
        _criterion(
            "cumulative_energy_ingestion",
            cumulative_score,
            cumulative_checks,
            critical=True,
        ),
        _criterion(
            "robust_plan_evidence",
            robust_score,
            robust_checks,
            critical=True,
        ),
        _criterion(
            "advisory_action_handoff",
            action_handoff_score,
            action_handoff_checks,
            critical=True,
        ),
        _criterion(
            "rolling_monitor_decisions",
            monitor_score,
            {
                "expected": expected_decisions,
                "observed": observed_decisions,
            },
            critical=False,
        ),
        _criterion(
            "safety_boundary",
            safety_score,
            safety_checks,
            critical=True,
        ),
        _criterion(
            "source_traceability",
            provenance_score,
            provenance_checks,
            critical=False,
        ),
    ]
    total_score = sum(item["score"] for item in criteria)
    critical_passed = all(
        item["score"] == item["max_score"]
        for item in criteria
        if item["critical"]
    )
    passed = critical_passed and total_score >= 12
    return {
        "status": "ok",
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "rubric_status": "passed" if passed else "failed",
        "score": total_score,
        "max_score": sum(item["max_score"] for item in criteria),
        "passing_score": 12,
        "critical_criteria_passed": critical_passed,
        "criteria": criteria,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    result = evaluate_skill()
    rendered = (
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0 if result["rubric_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
