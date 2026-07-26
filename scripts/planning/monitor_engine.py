"""Assess whether an advisory robust plan should continue, replan, or stop."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from plan_identity import verify_plan_identity

INPUT_SCHEMA_VERSION = "hems-plan-monitor-v1"
OUTPUT_SCHEMA_VERSION = "hems-plan-monitor-result-v1"
PLAN_SCHEMA_VERSION = "hems-robust-planning-result-v1"
ROOT_FIELDS = {
    "schema_version",
    "plan",
    "evaluation_time",
    "observation",
    "thresholds",
}
OBSERVATION_FIELDS = {
    "interval_start",
    "recorded_at",
    "load_kwh",
    "pv_kwh",
    "battery_soc",
}
SOC_FIELDS = {"value", "unit", "capacity_kwh"}
BATTERY_CONTEXT_FIELDS = {
    "capacity_kwh",
    "min_soc_kwh",
    "max_soc_kwh",
}
THRESHOLD_FIELDS = {
    "max_observation_age_minutes",
    "energy_tolerance_kwh",
    "load_excess_fraction",
    "pv_shortfall_fraction",
    "soc_deviation_kwh",
}
EPSILON = 1e-9
SERIALIZATION_TOLERANCE = 5e-6


class PlanMonitorInputError(ValueError):
    """Raised when a plan-monitor request violates its data contract."""


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise PlanMonitorInputError(
            f"{path} contains unknown field(s): {', '.join(unknown)}"
        )


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PlanMonitorInputError(f"{path} must be an object")
    return value


def _number(
    value: Any,
    path: str,
    *,
    minimum: float = 0.0,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlanMonitorInputError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result) or result < minimum:
        raise PlanMonitorInputError(f"{path} must be finite and >= {minimum}")
    if strictly_positive and result <= 0:
        raise PlanMonitorInputError(f"{path} must be > 0")
    return result


def _timestamp(value: Any, path: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise PlanMonitorInputError(
            f"{path} must be an offset-aware ISO 8601 timestamp"
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PlanMonitorInputError(
            f"{path} must be an offset-aware ISO 8601 timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PlanMonitorInputError(f"{path} must include a UTC offset")
    return parsed


def _limit_series(value: Any, path: str) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 24:
        raise PlanMonitorInputError(f"{path} must contain 24 values or be null")
    return [
        _number(item, f"{path}[{index}]")
        for index, item in enumerate(value)
    ]


def _signed_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlanMonitorInputError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise PlanMonitorInputError(f"{path} must be a finite number")
    return result


def _hourly_power_flows(
    rows: list[Any],
    path: str,
    issue_prefix: str,
    issues: list[str],
) -> tuple[list[float], list[float]]:
    imports = []
    exports = []
    for hour, raw in enumerate(rows):
        row_path = f"{path}[{hour}]"
        row = _object(raw, row_path)
        load = _number(
            row.get("load_after_shift_kwh"),
            f"{row_path}.load_after_shift_kwh",
        )
        pv = _number(row.get("pv_kwh"), f"{row_path}.pv_kwh")
        charge = _number(
            row.get("battery_charge_kwh"),
            f"{row_path}.battery_charge_kwh",
        )
        discharge = _number(
            row.get("battery_discharge_kwh"),
            f"{row_path}.battery_discharge_kwh",
        )
        grid_import = _number(
            row.get("grid_import_kwh"),
            f"{row_path}.grid_import_kwh",
        )
        grid_export = _number(
            row.get("grid_export_kwh"),
            f"{row_path}.grid_export_kwh",
        )
        site_power = _signed_number(
            row.get("site_power_kw"),
            f"{row_path}.site_power_kw",
        )
        declared_balance = grid_import - grid_export
        physical_balance = load - pv + charge - discharge
        if (
            grid_import > SERIALIZATION_TOLERANCE
            and grid_export > SERIALIZATION_TOLERANCE
        ):
            issues.append(
                f"{issue_prefix}:hour_{hour}:simultaneous_import_export"
            )
        if (
            abs(declared_balance - physical_balance)
            > SERIALIZATION_TOLERANCE
        ):
            issues.append(
                f"{issue_prefix}:hour_{hour}:power_balance_mismatch"
            )
        if (
            abs(site_power - declared_balance)
            > SERIALIZATION_TOLERANCE
        ):
            issues.append(
                f"{issue_prefix}:hour_{hour}:site_power_mismatch"
            )
        imports.append(grid_import)
        exports.append(grid_export)
    return imports, exports


def _thresholds(raw: Any) -> dict[str, float]:
    value = _object(raw, "thresholds")
    _reject_unknown(value, THRESHOLD_FIELDS, "thresholds")
    missing = sorted(THRESHOLD_FIELDS - set(value))
    if missing:
        raise PlanMonitorInputError(
            f"thresholds is missing required field: {missing[0]}"
        )
    result = {
        "max_observation_age_minutes": _number(
            value["max_observation_age_minutes"],
            "thresholds.max_observation_age_minutes",
            strictly_positive=True,
        ),
        "energy_tolerance_kwh": _number(
            value["energy_tolerance_kwh"],
            "thresholds.energy_tolerance_kwh",
        ),
        "load_excess_fraction": _number(
            value["load_excess_fraction"],
            "thresholds.load_excess_fraction",
        ),
        "pv_shortfall_fraction": _number(
            value["pv_shortfall_fraction"],
            "thresholds.pv_shortfall_fraction",
        ),
        "soc_deviation_kwh": _number(
            value["soc_deviation_kwh"],
            "thresholds.soc_deviation_kwh",
        ),
    }
    for field in ("load_excess_fraction", "pv_shortfall_fraction"):
        if result[field] > 1:
            raise PlanMonitorInputError(f"thresholds.{field} must be <= 1")
    return result


def _plan_battery_capacity(plan: dict[str, Any]) -> float | None:
    raw = plan.get("battery_context")
    if raw is None:
        return None
    context = _object(raw, "plan.battery_context")
    _reject_unknown(
        context, BATTERY_CONTEXT_FIELDS, "plan.battery_context"
    )
    missing = sorted(BATTERY_CONTEXT_FIELDS - set(context))
    if missing:
        raise PlanMonitorInputError(
            f"plan.battery_context is missing required field: {missing[0]}"
        )
    capacity = _number(
        context["capacity_kwh"],
        "plan.battery_context.capacity_kwh",
        strictly_positive=True,
    )
    minimum = _number(
        context["min_soc_kwh"], "plan.battery_context.min_soc_kwh"
    )
    maximum = _number(
        context["max_soc_kwh"], "plan.battery_context.max_soc_kwh"
    )
    if minimum > maximum or maximum > capacity:
        raise PlanMonitorInputError(
            "plan.battery_context SOC bounds are inconsistent with capacity"
        )
    return capacity


def _soc_kwh(
    raw: Any, plan_capacity_kwh: float | None
) -> tuple[float | None, dict[str, Any] | None]:
    if raw is None:
        return None, None
    if plan_capacity_kwh is None:
        raise PlanMonitorInputError(
            "observation.battery_soc is not applicable to a plan without a battery"
        )
    value = _object(raw, "observation.battery_soc")
    _reject_unknown(value, SOC_FIELDS, "observation.battery_soc")
    for field in ("value", "unit"):
        if field not in value:
            raise PlanMonitorInputError(
                f"observation.battery_soc is missing required field: {field}"
            )
    unit = value["unit"]
    if unit not in {"kWh", "fraction", "percent"}:
        raise PlanMonitorInputError(
            "observation.battery_soc.unit must be kWh, fraction, or percent"
        )
    observed = _number(value["value"], "observation.battery_soc.value")
    capacity = value.get("capacity_kwh")
    if unit == "kWh":
        if capacity is not None:
            raise PlanMonitorInputError(
                "observation.battery_soc.capacity_kwh is only valid for "
                "fraction or percent"
            )
        if observed > plan_capacity_kwh + EPSILON:
            raise PlanMonitorInputError(
                "observation.battery_soc.value exceeds plan battery capacity"
            )
        return observed, {
            "source_value": observed,
            "source_unit": unit,
            "converted_kwh": observed,
        }
    if capacity is None:
        raise PlanMonitorInputError(
            "observation.battery_soc.capacity_kwh is required for "
            "fraction or percent"
        )
    capacity_kwh = _number(
        capacity,
        "observation.battery_soc.capacity_kwh",
        strictly_positive=True,
    )
    if not math.isclose(
        capacity_kwh,
        plan_capacity_kwh,
        rel_tol=0.0,
        abs_tol=EPSILON,
    ):
        raise PlanMonitorInputError(
            "observation.battery_soc.capacity_kwh does not match "
            "plan.battery_context.capacity_kwh"
        )
    upper = 1.0 if unit == "fraction" else 100.0
    if observed > upper:
        raise PlanMonitorInputError(
            f"observation.battery_soc.value must be <= {upper:g} for {unit}"
        )
    fraction = observed if unit == "fraction" else observed / 100.0
    converted = fraction * capacity_kwh
    return converted, {
        "source_value": observed,
        "source_unit": unit,
        "capacity_kwh": capacity_kwh,
        "converted_kwh": round(converted, 6),
    }


def _plan_context(plan: dict[str, Any]) -> tuple[list[datetime], int]:
    if plan.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise PlanMonitorInputError(
            f"plan.schema_version must be {PLAN_SCHEMA_VERSION}"
        )
    if plan.get("status") != "ok":
        raise PlanMonitorInputError("plan.status must be ok")
    if plan.get("mode") != "advisory_only":
        raise PlanMonitorInputError("plan.mode must be advisory_only")
    context = _object(plan.get("planning_context"), "plan.planning_context")
    interval_minutes = context.get("interval_minutes")
    if interval_minutes != 60:
        raise PlanMonitorInputError(
            "plan.planning_context.interval_minutes must be 60"
        )
    raw_timestamps = context.get("timestamps")
    if not isinstance(raw_timestamps, list) or len(raw_timestamps) != 24:
        raise PlanMonitorInputError(
            "plan.planning_context.timestamps must contain 24 values"
        )
    timestamps = [
        _timestamp(value, f"plan.planning_context.timestamps[{index}]")
        for index, value in enumerate(raw_timestamps)
    ]
    for earlier, later in pairwise(timestamps):
        if later - earlier != timedelta(hours=1):
            raise PlanMonitorInputError(
                "plan.planning_context.timestamps must be contiguous hourly values"
            )
    return timestamps, interval_minutes


def assess_plan(payload: Any) -> dict[str, Any]:
    """Return an auditable advisory decision for the latest completed interval."""
    request = _object(payload, "request")
    _reject_unknown(request, ROOT_FIELDS, "request")
    schema_version = request.get("schema_version", INPUT_SCHEMA_VERSION)
    if schema_version != INPUT_SCHEMA_VERSION:
        raise PlanMonitorInputError(
            f"schema_version must be {INPUT_SCHEMA_VERSION}"
        )

    plan = _object(request.get("plan"), "plan")
    timestamps, interval_minutes = _plan_context(plan)
    plan_integrity_issues = verify_plan_identity(plan)
    plan_identity = (
        plan["plan_identity"]
        if isinstance(plan.get("plan_identity"), dict)
        else {}
    )
    plan_capacity_kwh = _plan_battery_capacity(plan)
    evaluation_time = _timestamp(
        request.get("evaluation_time"), "evaluation_time"
    )
    observation = _object(request.get("observation"), "observation")
    _reject_unknown(observation, OBSERVATION_FIELDS, "observation")
    missing_observation = sorted(
        {"interval_start", "recorded_at", "load_kwh", "pv_kwh"} - set(observation)
    )
    if missing_observation:
        raise PlanMonitorInputError(
            "observation is missing required field: "
            f"{missing_observation[0]}"
        )
    interval_start = _timestamp(
        observation["interval_start"], "observation.interval_start"
    )
    recorded_at = _timestamp(
        observation["recorded_at"], "observation.recorded_at"
    )
    matching = [
        index
        for index, planned in enumerate(timestamps)
        if planned == interval_start
        and planned.utcoffset() == interval_start.utcoffset()
    ]
    if not matching:
        raise PlanMonitorInputError(
            "observation.interval_start must exactly match a planned timestamp"
        )
    interval_index = matching[0]
    interval_end = interval_start + timedelta(minutes=interval_minutes)
    if recorded_at < interval_end:
        raise PlanMonitorInputError(
            "observation.recorded_at must be at or after the completed interval end"
        )
    if evaluation_time < recorded_at:
        raise PlanMonitorInputError(
            "evaluation_time must be at or after observation.recorded_at"
        )

    observed_load = _number(
        observation["load_kwh"], "observation.load_kwh"
    )
    observed_pv = _number(observation["pv_kwh"], "observation.pv_kwh")
    observed_soc, soc_conversion = _soc_kwh(
        observation.get("battery_soc"), plan_capacity_kwh
    )
    thresholds = _thresholds(request.get("thresholds"))

    envelope = _object(plan.get("envelope"), "plan.envelope")
    load_envelope = envelope.get("load_upper_kwh")
    pv_envelope = envelope.get("pv_lower_kwh")
    if (
        not isinstance(load_envelope, list)
        or len(load_envelope) != 24
        or not isinstance(pv_envelope, list)
        or len(pv_envelope) != 24
    ):
        raise PlanMonitorInputError(
            "plan.envelope load and PV series must contain 24 values"
        )
    planned_load = _number(
        load_envelope[interval_index],
        f"plan.envelope.load_upper_kwh[{interval_index}]",
    )
    planned_pv = _number(
        pv_envelope[interval_index],
        f"plan.envelope.pv_lower_kwh[{interval_index}]",
    )

    policy = _object(plan.get("shared_policy"), "plan.shared_policy")
    hourly = policy.get("hourly")
    if not isinstance(hourly, list) or len(hourly) != 24:
        raise PlanMonitorInputError(
            "plan.shared_policy.hourly must contain 24 values"
        )
    row = _object(
        hourly[interval_index],
        f"plan.shared_policy.hourly[{interval_index}]",
    )
    raw_planned_soc = row.get("battery_soc_end_kwh")
    policy_soc = (
        None
        if raw_planned_soc is None
        else _number(
            raw_planned_soc,
            f"plan.shared_policy.hourly[{interval_index}].battery_soc_end_kwh",
        )
    )
    policy_constraints = _object(
        policy.get("constraints"), "plan.shared_policy.constraints"
    )
    import_limits = _limit_series(
        policy_constraints.get("effective_max_grid_import_kw"),
        "plan.shared_policy.constraints.effective_max_grid_import_kw",
    )
    export_limits = _limit_series(
        policy_constraints.get("effective_max_grid_export_kw"),
        "plan.shared_policy.constraints.effective_max_grid_export_kw",
    )
    shared_imports, shared_exports = _hourly_power_flows(
        hourly,
        "plan.shared_policy.hourly",
        "shared_policy",
        plan_integrity_issues,
    )
    shared_import_satisfied = policy_constraints.get(
        "max_grid_import_satisfied"
    )
    if not isinstance(shared_import_satisfied, bool):
        raise PlanMonitorInputError(
            "plan.shared_policy.constraints.max_grid_import_satisfied "
            "must be boolean"
        )
    shared_export_satisfied = policy_constraints.get(
        "max_grid_export_satisfied"
    )
    if not isinstance(shared_export_satisfied, bool):
        raise PlanMonitorInputError(
            "plan.shared_policy.constraints.max_grid_export_satisfied "
            "must be boolean"
        )
    shared_grid_satisfied = policy_constraints.get(
        "grid_power_limits_satisfied"
    )
    if not isinstance(shared_grid_satisfied, bool):
        raise PlanMonitorInputError(
            "plan.shared_policy.constraints.grid_power_limits_satisfied "
            "must be boolean"
        )
    if shared_grid_satisfied != (
        shared_import_satisfied and shared_export_satisfied
    ):
        plan_integrity_issues.append(
            "shared_policy_grid_limit_summary_mismatch"
        )
    derived_shared_import = (
        import_limits is None
        or all(
            value <= import_limits[hour] + SERIALIZATION_TOLERANCE
            for hour, value in enumerate(shared_imports)
        )
    )
    derived_shared_export = (
        export_limits is None
        or all(
            value <= export_limits[hour] + SERIALIZATION_TOLERANCE
            for hour, value in enumerate(shared_exports)
        )
    )
    if shared_import_satisfied != derived_shared_import:
        plan_integrity_issues.append(
            "shared_policy_import_summary_mismatch"
        )
    if shared_export_satisfied != derived_shared_export:
        plan_integrity_issues.append(
            "shared_policy_export_summary_mismatch"
        )
    if shared_grid_satisfied != (
        derived_shared_import and derived_shared_export
    ):
        plan_integrity_issues.append(
            "shared_policy_grid_constraint_summary_mismatch"
        )
    raw_target_soc = policy_constraints.get("target_final_soc_kwh")
    target_final_soc = (
        None
        if raw_target_soc is None
        else _number(
            raw_target_soc,
            "plan.shared_policy.constraints.target_final_soc_kwh",
        )
    )
    raw_actual_final_soc = policy_constraints.get("actual_final_soc_kwh")
    actual_final_soc = (
        None
        if raw_actual_final_soc is None
        else _number(
            raw_actual_final_soc,
            "plan.shared_policy.constraints.actual_final_soc_kwh",
        )
    )
    if (target_final_soc is None) != (actual_final_soc is None):
        raise PlanMonitorInputError(
            "plan shared-policy target and actual final SOC must be "
            "consistently present or absent"
        )
    scenario_results = plan.get("scenario_results")
    if not isinstance(scenario_results, list) or len(scenario_results) < 2:
        raise PlanMonitorInputError(
            "plan.scenario_results must contain at least two scenarios"
        )
    scenario_soc_values = []
    scenario_ids = []
    derived_import_flags = []
    derived_export_flags = []
    derived_grid_flags = []
    derived_final_soc_flags = []
    for scenario_index, scenario_raw in enumerate(scenario_results):
        scenario = _object(
            scenario_raw, f"plan.scenario_results[{scenario_index}]"
        )
        scenario_hourly = scenario.get("hourly")
        if not isinstance(scenario_hourly, list) or len(scenario_hourly) != 24:
            raise PlanMonitorInputError(
                f"plan.scenario_results[{scenario_index}].hourly must "
                "contain 24 values"
            )
        scenario_id = scenario.get("id")
        if not isinstance(scenario_id, str) or not scenario_id.strip():
            raise PlanMonitorInputError(
                f"plan.scenario_results[{scenario_index}].id must be "
                "a non-empty string"
            )
        if scenario_id in scenario_ids:
            raise PlanMonitorInputError(
                "plan.scenario_results ids must be unique"
            )
        scenario_ids.append(scenario_id)
        reported_peak_flag = scenario.get("peak_limit_satisfied")
        reported_import_flag = scenario.get("import_limit_satisfied")
        reported_export_flag = scenario.get("export_limit_satisfied")
        reported_grid_flag = scenario.get("grid_power_limits_satisfied")
        reported_final_flag = scenario.get("target_final_soc_satisfied")
        if not all(
            isinstance(value, bool)
            for value in (
                reported_peak_flag,
                reported_import_flag,
                reported_export_flag,
                reported_grid_flag,
            )
        ):
            raise PlanMonitorInputError(
                f"plan.scenario_results[{scenario_index}]"
                " grid-limit summaries must be boolean"
            )
        if not isinstance(reported_final_flag, bool):
            raise PlanMonitorInputError(
                f"plan.scenario_results[{scenario_index}]"
                ".target_final_soc_satisfied must be boolean"
            )
        after = _object(
            scenario.get("after"),
            f"plan.scenario_results[{scenario_index}].after",
        )
        scenario_peak = _number(
            after.get("peak_grid_import_kw"),
            f"plan.scenario_results[{scenario_index}]"
            ".after.peak_grid_import_kw",
        )
        scenario_export_peak = _number(
            after.get("peak_grid_export_kw"),
            f"plan.scenario_results[{scenario_index}]"
            ".after.peak_grid_export_kw",
        )
        scenario_imports, scenario_exports = _hourly_power_flows(
            scenario_hourly,
            f"plan.scenario_results[{scenario_index}].hourly",
            scenario_id,
            plan_integrity_issues,
        )
        if (
            abs(scenario_peak - max(scenario_imports))
            > SERIALIZATION_TOLERANCE
        ):
            plan_integrity_issues.append(
                f"{scenario_id}:peak_import_metric_mismatch"
            )
        if (
            abs(scenario_export_peak - max(scenario_exports))
            > SERIALIZATION_TOLERANCE
        ):
            plan_integrity_issues.append(
                f"{scenario_id}:peak_export_metric_mismatch"
            )
        derived_import = (
            import_limits is None
            or all(
                value
                <= import_limits[hour] + SERIALIZATION_TOLERANCE
                for hour, value in enumerate(scenario_imports)
            )
        )
        derived_export = (
            export_limits is None
            or all(
                value
                <= export_limits[hour] + SERIALIZATION_TOLERANCE
                for hour, value in enumerate(scenario_exports)
            )
        )
        derived_grid = derived_import and derived_export
        if reported_peak_flag != derived_import:
            plan_integrity_issues.append(
                f"{scenario_id}:peak_constraint_summary_mismatch"
            )
        if reported_import_flag != derived_import:
            plan_integrity_issues.append(
                f"{scenario_id}:import_constraint_summary_mismatch"
            )
        if reported_export_flag != derived_export:
            plan_integrity_issues.append(
                f"{scenario_id}:export_constraint_summary_mismatch"
            )
        if reported_grid_flag != derived_grid:
            plan_integrity_issues.append(
                f"{scenario_id}:grid_constraint_summary_mismatch"
            )
        derived_import_flags.append(derived_import)
        derived_export_flags.append(derived_export)
        derived_grid_flags.append(derived_grid)
        final_row = _object(
            scenario_hourly[-1],
            f"plan.scenario_results[{scenario_index}].hourly[23]",
        )
        raw_final_soc = final_row.get("battery_soc_end_kwh")
        final_soc = (
            None
            if raw_final_soc is None
            else _number(
                raw_final_soc,
                f"plan.scenario_results[{scenario_index}]"
                ".hourly[23].battery_soc_end_kwh",
            )
        )
        derived_final_soc = (
            target_final_soc is None
            or (
                final_soc is not None
                and final_soc + EPSILON >= target_final_soc
            )
        )
        if reported_final_flag != derived_final_soc:
            plan_integrity_issues.append(
                f"{scenario_id}:final_soc_summary_mismatch"
            )
        derived_final_soc_flags.append(derived_final_soc)
        scenario_row = _object(
            scenario_hourly[interval_index],
            f"plan.scenario_results[{scenario_index}].hourly[{interval_index}]",
        )
        raw_scenario_soc = scenario_row.get("battery_soc_end_kwh")
        scenario_soc_values.append(
            None
            if raw_scenario_soc is None
            else _number(
                raw_scenario_soc,
                "plan.scenario_results"
                f"[{scenario_index}].hourly[{interval_index}]"
                ".battery_soc_end_kwh",
            )
        )
    if any(value is None for value in scenario_soc_values) and not all(
        value is None for value in scenario_soc_values
    ):
        raise PlanMonitorInputError(
            "plan scenario SOC values must be consistently present or absent"
        )
    scenario_soc_lower = (
        None
        if not scenario_soc_values or scenario_soc_values[0] is None
        else min(scenario_soc_values)
    )
    scenario_soc_upper = (
        None
        if not scenario_soc_values or scenario_soc_values[0] is None
        else max(scenario_soc_values)
    )
    if (policy_soc is None) != (scenario_soc_lower is None):
        raise PlanMonitorInputError(
            "plan shared-policy and scenario SOC availability is inconsistent"
        )
    if (plan_capacity_kwh is None) != (scenario_soc_lower is None):
        raise PlanMonitorInputError(
            "plan battery context and scenario SOC availability is inconsistent"
        )
    if (
        scenario_soc_upper is not None
        and scenario_soc_upper > plan_capacity_kwh + EPSILON
    ):
        plan_integrity_issues.append(
            "scenario_soc_exceeds_plan_battery_capacity"
        )

    absolute_tolerance = thresholds["energy_tolerance_kwh"]
    load_limit = (
        planned_load * (1 + thresholds["load_excess_fraction"])
        + absolute_tolerance
    )
    pv_floor = max(
        planned_pv * (1 - thresholds["pv_shortfall_fraction"])
        - absolute_tolerance,
        0.0,
    )
    load_breached = observed_load > load_limit + EPSILON
    pv_breached = observed_pv + EPSILON < pv_floor
    soc_deviation = (
        None
        if scenario_soc_lower is None or observed_soc is None
        else max(
            scenario_soc_lower - observed_soc,
            observed_soc - scenario_soc_upper,
            0.0,
        )
    )
    soc_breached = (
        soc_deviation is not None
        and soc_deviation > thresholds["soc_deviation_kwh"] + EPSILON
    )

    certificate = _object(
        plan.get("robustness_certificate"),
        "plan.robustness_certificate",
    )
    certificate_status = certificate.get("status")
    if certificate_status not in {
        "passed",
        "passed_with_evidence_warnings",
        "failed",
    }:
        raise PlanMonitorInputError(
            "plan.robustness_certificate.status is invalid"
        )
    constraint_status = certificate.get("constraint_status")
    if constraint_status not in {"passed", "failed"}:
        raise PlanMonitorInputError(
            "plan.robustness_certificate.constraint_status is invalid"
        )
    if certificate.get("scope") != "declared_scenarios_only":
        raise PlanMonitorInputError(
            "plan.robustness_certificate.scope must be declared_scenarios_only"
        )
    evidence_warnings = certificate.get("evidence_warnings", [])
    if (
        not isinstance(evidence_warnings, list)
        or any(
            not isinstance(item, str) or not item.strip()
            for item in evidence_warnings
        )
    ):
        raise PlanMonitorInputError(
            "plan.robustness_certificate.evidence_warnings must be an array "
            "of non-empty strings"
        )
    derived_import_all = (
        None if import_limits is None else all(derived_import_flags)
    )
    derived_export_all = (
        None if export_limits is None else all(derived_export_flags)
    )
    derived_grid_all = all(derived_grid_flags)
    derived_final_soc_all = all(derived_final_soc_flags)
    derived_constraint_passed = (
        derived_grid_all
        and derived_final_soc_all
    )
    if (
        certificate.get("peak_limit_satisfied_all")
        != derived_import_all
    ):
        plan_integrity_issues.append(
            "certificate_peak_summary_mismatch"
        )
    if (
        certificate.get("import_limit_satisfied_all")
        != derived_import_all
    ):
        plan_integrity_issues.append(
            "certificate_import_summary_mismatch"
        )
    if (
        certificate.get("export_limit_satisfied_all")
        != derived_export_all
    ):
        plan_integrity_issues.append(
            "certificate_export_summary_mismatch"
        )
    if (
        certificate.get("grid_power_limits_satisfied_all")
        != derived_grid_all
    ):
        plan_integrity_issues.append(
            "certificate_grid_summary_mismatch"
        )
    if (
        certificate.get("target_final_soc_satisfied_all")
        != derived_final_soc_all
    ):
        plan_integrity_issues.append(
            "certificate_final_soc_summary_mismatch"
        )
    expected_constraint_status = (
        "passed" if derived_constraint_passed else "failed"
    )
    if constraint_status != expected_constraint_status:
        plan_integrity_issues.append(
            "certificate_constraint_status_mismatch"
        )
    expected_certificate_status = (
        "failed"
        if not derived_constraint_passed
        else "passed_with_evidence_warnings"
        if evidence_warnings
        else "passed"
    )
    if certificate_status != expected_certificate_status:
        plan_integrity_issues.append("certificate_status_mismatch")
    if certificate.get("evidence_warnings_present") != bool(
        evidence_warnings
    ):
        plan_integrity_issues.append(
            "certificate_evidence_warning_summary_mismatch"
        )
    if certificate.get("scenario_ids") != scenario_ids:
        plan_integrity_issues.append("certificate_scenario_ids_mismatch")
    if certificate.get("envelope_dominance_verified") is not True:
        plan_integrity_issues.append(
            "certificate_envelope_verification_missing"
        )
    stop_reasons = []
    replan_reasons = []
    if plan_integrity_issues:
        stop_reasons.append("plan_evidence_inconsistent")
    if not derived_constraint_passed:
        stop_reasons.append("plan_constraints_failed")
    observation_age_minutes = (
        evaluation_time - interval_end
    ).total_seconds() / 60
    recording_delay_minutes = (
        recorded_at - interval_end
    ).total_seconds() / 60
    post_recording_age_minutes = (
        evaluation_time - recorded_at
    ).total_seconds() / 60
    if (
        observation_age_minutes
        > thresholds["max_observation_age_minutes"] + EPSILON
    ):
        stop_reasons.append("observation_stale")
    if scenario_soc_lower is not None and observed_soc is None:
        stop_reasons.append("battery_soc_missing")
    if load_breached:
        replan_reasons.append("load_above_declared_envelope")
    if pv_breached:
        replan_reasons.append("pv_below_declared_envelope")
    if soc_breached:
        replan_reasons.append("battery_soc_deviation")
    if evidence_warnings:
        replan_reasons.append("plan_evidence_warnings_present")

    if stop_reasons:
        decision = "stop"
        recommended_action = (
            "do_not_follow_plan_until_inputs_and_constraints_are_resolved"
        )
        reason_codes = stop_reasons + replan_reasons
    elif replan_reasons:
        decision = "replan"
        recommended_action = "refresh_forecasts_and_regenerate_plan"
        reason_codes = replan_reasons
    else:
        decision = "continue"
        recommended_action = "keep_advisory_plan_under_monitoring"
        reason_codes = ["observations_within_declared_thresholds"]

    return {
        "status": "ok",
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": schema_version,
        "mode": "advisory_only",
        "decision": decision,
        "recommended_action": recommended_action,
        "reason_codes": reason_codes,
        "interval": {
            "index": interval_index,
            "start": interval_start.isoformat(),
            "end": interval_end.isoformat(),
            "recorded_at": recorded_at.isoformat(),
            "evaluation_time": evaluation_time.isoformat(),
            "observation_age_minutes": round(observation_age_minutes, 6),
            "recording_delay_minutes": round(recording_delay_minutes, 6),
            "post_recording_age_minutes": round(
                post_recording_age_minutes, 6
            ),
        },
        "comparisons": {
            "load": {
                "observed_kwh": round(observed_load, 6),
                "envelope_upper_kwh": round(planned_load, 6),
                "replan_above_kwh": round(load_limit, 6),
                "status": "breach" if load_breached else "within_threshold",
            },
            "pv": {
                "observed_kwh": round(observed_pv, 6),
                "envelope_lower_kwh": round(planned_pv, 6),
                "replan_below_kwh": round(pv_floor, 6),
                "status": "breach" if pv_breached else "within_threshold",
            },
            "battery_soc": {
                "observed_kwh": (
                    None if observed_soc is None else round(observed_soc, 6)
                ),
                "planned_end_kwh": (
                    None if policy_soc is None else round(policy_soc, 6)
                ),
                "declared_scenario_range_kwh": (
                    None
                    if scenario_soc_lower is None
                    else {
                        "minimum": round(scenario_soc_lower, 6),
                        "maximum": round(scenario_soc_upper, 6),
                    }
                ),
                "absolute_deviation_kwh": (
                    None if soc_deviation is None else round(soc_deviation, 6)
                ),
                "status": (
                    "not_applicable"
                    if scenario_soc_lower is None
                    else "missing"
                    if observed_soc is None
                    else "breach"
                    if soc_breached
                    else "within_threshold"
                ),
                "conversion": soc_conversion,
            },
        },
        "thresholds": thresholds,
        "plan_evidence": {
            "plan_id": plan_identity.get("plan_id"),
            "constraint_set_id": plan_identity.get("constraint_set_id"),
            "certificate_status": certificate_status,
            "constraint_status": constraint_status,
            "scope": certificate.get("scope"),
            "evidence_warnings": evidence_warnings,
            "integrity_issues": plan_integrity_issues,
            "constraints_independently_verified": (
                not plan_integrity_issues and derived_constraint_passed
            ),
        },
        "safety_boundary": {
            "device_control_permitted": False,
            "hardware_safety_authority": "local_bms_and_protection_systems",
        },
    }
