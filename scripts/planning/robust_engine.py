"""Auditable planning across declared load and PV forecast scenarios."""

from __future__ import annotations

import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

OPTIMIZATION_DIR = Path(__file__).resolve().parents[1] / "optimization"
if str(OPTIMIZATION_DIR) not in sys.path:
    sys.path.insert(0, str(OPTIMIZATION_DIR))

from optimization_engine import (
    OptimizationInputError,
    optimize_household_energy,
)
from plan_identity import build_plan_identity

HOURS = 24
EPSILON = 1e-9
INPUT_SCHEMA_VERSION = "hems-robust-planning-v1"
OUTPUT_SCHEMA_VERSION = "hems-robust-planning-result-v1"
ROOT_FIELDS = {
    "schema_version",
    "planning_context",
    "scenarios",
    "import_price_per_kwh",
    "export_price_per_kwh",
    "carbon",
    "battery",
    "shiftable_loads",
    "constraints",
}
CONTEXT_FIELDS = {"start", "timezone", "currency", "interval_minutes"}
SCENARIO_FIELDS = {"id", "probability", "load_kwh", "pv_kwh", "provenance"}
PROVENANCE_FIELDS = {"source", "method", "warnings"}
REQUIRED_PROVENANCE_FIELDS = {"source", "method"}
CARBON_FIELDS = {"grid_intensity_kg_per_kwh", "source"}


class RobustPlanningInputError(ValueError):
    """Raised when a robust planning request violates its data contract."""


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise RobustPlanningInputError(
            f"{path} contains unknown field(s): {', '.join(unknown)}"
        )


def _number(
    value: Any,
    path: str,
    *,
    minimum: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RobustPlanningInputError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise RobustPlanningInputError(f"{path} must be a finite number")
    if minimum is not None and result < minimum:
        raise RobustPlanningInputError(f"{path} must be >= {minimum}")
    if strictly_positive and result <= 0:
        raise RobustPlanningInputError(f"{path} must be > 0")
    return result


def _series(value: Any, path: str) -> list[float]:
    if not isinstance(value, list) or len(value) != HOURS:
        raise RobustPlanningInputError(
            f"{path} must contain exactly {HOURS} hourly values"
        )
    return [
        _number(item, f"{path}[{index}]", minimum=0)
        for index, item in enumerate(value)
    ]


def _planning_context(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RobustPlanningInputError("planning_context must be an object")
    _reject_unknown(raw, CONTEXT_FIELDS, "planning_context")
    missing = sorted(CONTEXT_FIELDS - set(raw))
    if missing:
        raise RobustPlanningInputError(
            f"planning_context is missing required field: {missing[0]}"
        )

    interval = raw["interval_minutes"]
    if isinstance(interval, bool) or interval != 60:
        raise RobustPlanningInputError(
            "planning_context.interval_minutes must be 60"
        )

    currency = raw["currency"]
    if (
        not isinstance(currency, str)
        or len(currency) != 3
        or not currency.isalpha()
        or not currency.isupper()
    ):
        raise RobustPlanningInputError(
            "planning_context.currency must be a three-letter uppercase code"
        )

    timezone_name = raw["timezone"]
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise RobustPlanningInputError(
            "planning_context.timezone must be a non-empty IANA timezone"
        )
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise RobustPlanningInputError(
            f"planning_context.timezone is unknown: {timezone_name}"
        ) from exc

    start_text = raw["start"]
    if not isinstance(start_text, str):
        raise RobustPlanningInputError(
            "planning_context.start must be an offset-aware ISO 8601 timestamp"
        )
    try:
        start = datetime.fromisoformat(start_text)
    except ValueError as exc:
        raise RobustPlanningInputError(
            "planning_context.start must be an offset-aware ISO 8601 timestamp"
        ) from exc
    if start.utcoffset() is None:
        raise RobustPlanningInputError(
            "planning_context.start must include a UTC offset"
        )
    if start.minute or start.second or start.microsecond:
        raise RobustPlanningInputError(
            "planning_context.start must be aligned to a whole hour"
        )
    if start.astimezone(zone).utcoffset() != start.utcoffset():
        raise RobustPlanningInputError(
            "planning_context.start offset does not match planning_context.timezone"
        )

    return {
        "start": start,
        "timezone": timezone_name,
        "zone": zone,
        "currency": currency,
        "interval_minutes": 60,
    }


def _scenarios(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) < 2:
        raise RobustPlanningInputError(
            "scenarios must contain at least two forecast scenarios"
        )

    scenarios = []
    identifiers: set[str] = set()
    for index, item in enumerate(raw):
        path = f"scenarios[{index}]"
        if not isinstance(item, dict):
            raise RobustPlanningInputError(f"{path} must be an object")
        _reject_unknown(item, SCENARIO_FIELDS, path)
        missing = sorted(SCENARIO_FIELDS - set(item))
        if missing:
            raise RobustPlanningInputError(
                f"{path} is missing required field: {missing[0]}"
            )
        identifier = item["id"]
        if not isinstance(identifier, str) or not identifier.strip():
            raise RobustPlanningInputError(f"{path}.id must be a non-empty string")
        if identifier in identifiers:
            raise RobustPlanningInputError(f"duplicate scenario id: {identifier}")
        identifiers.add(identifier)
        provenance = item["provenance"]
        if not isinstance(provenance, dict):
            raise RobustPlanningInputError(f"{path}.provenance must be an object")
        _reject_unknown(
            provenance,
            PROVENANCE_FIELDS,
            f"{path}.provenance",
        )
        provenance_missing = sorted(REQUIRED_PROVENANCE_FIELDS - set(provenance))
        if provenance_missing:
            raise RobustPlanningInputError(
                f"{path}.provenance is missing required field: "
                f"{provenance_missing[0]}"
            )
        for name in sorted(REQUIRED_PROVENANCE_FIELDS):
            if (
                not isinstance(provenance[name], str)
                or not provenance[name].strip()
            ):
                raise RobustPlanningInputError(
                    f"{path}.provenance.{name} must be a non-empty string"
                )
        provenance_warnings = provenance.get("warnings", [])
        if (
            not isinstance(provenance_warnings, list)
            or any(
                not isinstance(warning, str) or not warning.strip()
                for warning in provenance_warnings
            )
        ):
            raise RobustPlanningInputError(
                f"{path}.provenance.warnings must be an array of non-empty strings"
            )
        scenarios.append(
            {
                "id": identifier,
                "probability": _number(
                    item["probability"],
                    f"{path}.probability",
                    strictly_positive=True,
                ),
                "load_kwh": _series(item["load_kwh"], f"{path}.load_kwh"),
                "pv_kwh": _series(item["pv_kwh"], f"{path}.pv_kwh"),
                "provenance": {
                    "source": provenance["source"].strip(),
                    "method": provenance["method"].strip(),
                    "warnings": [
                        warning.strip() for warning in provenance_warnings
                    ],
                },
            }
        )

    probability_sum = sum(item["probability"] for item in scenarios)
    if not math.isclose(probability_sum, 1.0, abs_tol=1e-6):
        raise RobustPlanningInputError(
            f"scenario probabilities must sum to 1.0; got {probability_sum:.6f}"
        )
    return scenarios


def _carbon(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RobustPlanningInputError("carbon must be an object or null")
    _reject_unknown(raw, CARBON_FIELDS, "carbon")
    missing = sorted(CARBON_FIELDS - set(raw))
    if missing:
        raise RobustPlanningInputError(
            f"carbon is missing required field: {missing[0]}"
        )
    source = raw["source"]
    if not isinstance(source, str) or not source.strip():
        raise RobustPlanningInputError("carbon.source must be a non-empty string")
    return {
        "grid_intensity_kg_per_kwh": _series(
            raw["grid_intensity_kg_per_kwh"],
            "carbon.grid_intensity_kg_per_kwh",
        ),
        "source": source.strip(),
    }


def _envelope(
    scenarios: list[dict[str, Any]],
) -> tuple[list[float], list[float], list[dict[str, Any]]]:
    load = []
    pv = []
    trace = []
    for hour in range(HOURS):
        load_value = max(item["load_kwh"][hour] for item in scenarios)
        pv_value = min(item["pv_kwh"][hour] for item in scenarios)
        load.append(load_value)
        pv.append(pv_value)
        trace.append(
            {
                "hour": hour,
                "load_upper_kwh": round(load_value, 6),
                "load_contributors": [
                    item["id"]
                    for item in scenarios
                    if math.isclose(item["load_kwh"][hour], load_value, abs_tol=EPSILON)
                ],
                "pv_lower_kwh": round(pv_value, 6),
                "pv_contributors": [
                    item["id"]
                    for item in scenarios
                    if math.isclose(item["pv_kwh"][hour], pv_value, abs_tol=EPSILON)
                ],
            }
        )
    return load, pv, trace


def _apply_shift_policy(
    original: list[float],
    recommendations: list[dict[str, Any]],
    scenario_id: str,
) -> list[float]:
    shifted = original.copy()
    removal = [0.0] * HOURS
    addition = [0.0] * HOURS
    for item in recommendations:
        baseline = item["baseline_start"]
        selected = item["recommended_start"]
        duration = item["duration_hours"]
        power = item["power_kw"]
        for hour in range(baseline, baseline + duration):
            removal[hour] += power
        for hour in range(selected, selected + duration):
            addition[hour] += power

    for hour in range(HOURS):
        if removal[hour] > original[hour] + EPSILON:
            raise RobustPlanningInputError(
                "shiftable baseline load exceeds "
                f"scenarios[{scenario_id}].load_kwh[{hour}]"
            )
        shifted[hour] = original[hour] - removal[hour] + addition[hour]
    return shifted


def _basic_metrics(
    load: list[float],
    pv: list[float],
    import_price: list[float],
    export_price: list[float],
    carbon_intensity: list[float] | None,
) -> dict[str, float | None]:
    imports = [max(load[hour] - pv[hour], 0.0) for hour in range(HOURS)]
    exports = [max(pv[hour] - load[hour], 0.0) for hour in range(HOURS)]
    pv_total = sum(pv)
    return {
        "cost": round(
            sum(
                imports[hour] * import_price[hour]
                - exports[hour] * export_price[hour]
                for hour in range(HOURS)
            ),
            6,
        ),
        "grid_import_kwh": round(sum(imports), 6),
        "grid_export_kwh": round(sum(exports), 6),
        "peak_grid_import_kw": round(max(imports, default=0.0), 6),
        "peak_grid_export_kw": round(max(exports, default=0.0), 6),
        "pv_self_consumption_ratio": (
            round((pv_total - sum(exports)) / pv_total, 6)
            if pv_total > EPSILON
            else None
        ),
        "operational_carbon_kg": (
            round(
                sum(
                    imports[hour] * carbon_intensity[hour]
                    for hour in range(HOURS)
                ),
                6,
            )
            if carbon_intensity is not None
            else None
        ),
    }


def _battery_values(raw: Any) -> dict[str, float] | None:
    if raw is None:
        return None
    capacity = float(raw["capacity_kwh"])
    return {
        "initial_soc": float(raw["initial_soc_kwh"]),
        "minimum_soc": float(raw.get("min_soc_kwh", 0.0)),
        "maximum_soc": float(raw.get("max_soc_kwh", capacity)),
        "target_soc": float(
            raw.get("target_final_soc_kwh", raw["initial_soc_kwh"])
        ),
        "charge_efficiency": float(raw.get("charge_efficiency", 0.95)),
        "discharge_efficiency": float(raw.get("discharge_efficiency", 0.95)),
        "charge_limit": float(raw["max_charge_kw"]),
        "discharge_limit": float(raw["max_discharge_kw"]),
    }


def _replay_policy(
    scenario: dict[str, Any],
    shared_plan: dict[str, Any],
    import_price: list[float],
    export_price: list[float],
    carbon_intensity: list[float] | None,
    battery_raw: Any,
    allow_grid_charging: bool,
    import_limits: list[float] | None,
    export_limits: list[float] | None,
    timestamps: list[str],
) -> dict[str, Any]:
    load = _apply_shift_policy(
        scenario["load_kwh"],
        shared_plan["load_shift_recommendations"],
        scenario["id"],
    )
    battery = _battery_values(battery_raw)
    soc = battery["initial_soc"] if battery else None
    imports = []
    exports = []
    hourly = []

    for hour, planned in enumerate(shared_plan["hourly"]):
        net = load[hour] - scenario["pv_kwh"][hour]
        charge = float(planned["battery_charge_kwh"]) if battery else 0.0
        discharge = float(planned["battery_discharge_kwh"]) if battery else 0.0
        import_limit = None if import_limits is None else import_limits[hour]
        export_limit = None if export_limits is None else export_limits[hour]

        if battery:
            charge = min(charge, battery["charge_limit"])
            if not allow_grid_charging:
                charge = min(charge, max(-net, 0.0))
            room_input = max(
                (battery["maximum_soc"] - float(soc))
                / battery["charge_efficiency"],
                0.0,
            )
            charge = min(charge, room_input)
            projected_soc = (
                float(soc) + charge * battery["charge_efficiency"]
            )

            local_deficit = max(net + charge, 0.0)
            available_output = max(
                projected_soc - battery["minimum_soc"], 0.0
            ) * battery["discharge_efficiency"]
            discharge = min(
                discharge,
                battery["discharge_limit"],
                local_deficit,
                available_output,
            )
            projected_soc -= discharge / battery["discharge_efficiency"]

            grid_balance = net + charge - discharge
            if import_limit is not None and grid_balance > import_limit:
                extra_discharge = min(
                    grid_balance - import_limit,
                    battery["discharge_limit"] - discharge,
                    max(
                        projected_soc - battery["minimum_soc"],
                        0.0,
                    )
                    * battery["discharge_efficiency"],
                )
                discharge += max(extra_discharge, 0.0)
                projected_soc -= (
                    max(extra_discharge, 0.0)
                    / battery["discharge_efficiency"]
                )
                grid_balance = net + charge - discharge

            if (
                export_limit is not None
                and grid_balance < -export_limit
            ):
                extra_charge = min(
                    -grid_balance - export_limit,
                    battery["charge_limit"] - charge,
                    max(
                        battery["maximum_soc"] - projected_soc,
                        0.0,
                    )
                    / battery["charge_efficiency"],
                )
                charge += max(extra_charge, 0.0)
                projected_soc += (
                    max(extra_charge, 0.0)
                    * battery["charge_efficiency"]
                )
            soc = projected_soc

        grid_balance = net + charge - discharge
        grid_import = max(grid_balance, 0.0)
        grid_export = max(-grid_balance, 0.0)
        imports.append(grid_import)
        exports.append(grid_export)
        hourly.append(
            {
                "hour": hour,
                "timestamp": timestamps[hour],
                "load_after_shift_kwh": round(load[hour], 6),
                "pv_kwh": round(scenario["pv_kwh"][hour], 6),
                "battery_charge_kwh": round(charge, 6),
                "battery_discharge_kwh": round(discharge, 6),
                "battery_soc_end_kwh": round(float(soc), 6) if battery else None,
                "grid_import_kwh": round(grid_import, 6),
                "grid_export_kwh": round(grid_export, 6),
                "site_power_kw": round(grid_import - grid_export, 6),
                "max_grid_import_kw": (
                    None
                    if import_limit is None
                    else round(import_limit, 6)
                ),
                "max_grid_export_kw": (
                    None
                    if export_limit is None
                    else round(export_limit, 6)
                ),
                "grid_import_limit_satisfied": (
                    None
                    if import_limit is None
                    else grid_import <= import_limit + EPSILON
                ),
                "grid_export_limit_satisfied": (
                    None
                    if export_limit is None
                    else grid_export <= export_limit + EPSILON
                ),
            }
        )

    pv_total = sum(scenario["pv_kwh"])
    after = {
        "cost": round(
            sum(
                imports[hour] * import_price[hour]
                - exports[hour] * export_price[hour]
                for hour in range(HOURS)
            ),
            6,
        ),
        "grid_import_kwh": round(sum(imports), 6),
        "grid_export_kwh": round(sum(exports), 6),
        "peak_grid_import_kw": round(max(imports, default=0.0), 6),
        "peak_grid_export_kw": round(max(exports, default=0.0), 6),
        "pv_self_consumption_ratio": (
            round((pv_total - sum(exports)) / pv_total, 6)
            if pv_total > EPSILON
            else None
        ),
        "operational_carbon_kg": (
            round(
                sum(
                    imports[hour] * carbon_intensity[hour]
                    for hour in range(HOURS)
                ),
                6,
            )
            if carbon_intensity is not None
            else None
        ),
    }
    before = _basic_metrics(
        scenario["load_kwh"],
        scenario["pv_kwh"],
        import_price,
        export_price,
        carbon_intensity,
    )
    final_soc_satisfied = (
        battery is None or float(soc) + EPSILON >= battery["target_soc"]
    )
    import_violations = [
        0.0
        if import_limits is None
        else max(imports[hour] - import_limits[hour], 0.0)
        for hour in range(HOURS)
    ]
    export_violations = [
        0.0
        if export_limits is None
        else max(exports[hour] - export_limits[hour], 0.0)
        for hour in range(HOURS)
    ]
    import_satisfied = not any(
        value > EPSILON for value in import_violations
    )
    export_satisfied = not any(
        value > EPSILON for value in export_violations
    )
    return {
        "id": scenario["id"],
        "probability": scenario["probability"],
        "provenance": scenario["provenance"],
        "before": before,
        "after": after,
        "cost_savings_vs_baseline": round(
            float(before["cost"]) - float(after["cost"]), 6
        ),
        "carbon_change_kg": (
            round(
                float(after["operational_carbon_kg"])
                - float(before["operational_carbon_kg"]),
                6,
            )
            if after["operational_carbon_kg"] is not None
            and before["operational_carbon_kg"] is not None
            else None
        ),
        "peak_limit_satisfied": import_satisfied,
        "import_limit_satisfied": import_satisfied,
        "export_limit_satisfied": export_satisfied,
        "grid_power_limits_satisfied": (
            import_satisfied and export_satisfied
        ),
        "maximum_import_violation_kw": round(
            max(import_violations, default=0.0),
            6,
        ),
        "maximum_export_violation_kw": round(
            max(export_violations, default=0.0),
            6,
        ),
        "target_final_soc_satisfied": final_soc_satisfied,
        "actual_final_soc_kwh": round(float(soc), 6) if battery else None,
        "hourly": hourly,
    }


def _weighted(
    results: list[dict[str, Any]], path: tuple[str, ...]
) -> float | None:
    values = []
    for result in results:
        value: Any = result
        for name in path:
            value = value[name]
        if value is None:
            return None
        values.append(result["probability"] * float(value))
    return round(sum(values), 6)


def robust_plan(payload: Any) -> dict[str, Any]:
    """Build one conservative policy and verify it against all declared scenarios."""
    if not isinstance(payload, dict):
        raise RobustPlanningInputError("request must be a JSON object")
    _reject_unknown(payload, ROOT_FIELDS, "request")
    schema_version = payload.get("schema_version", INPUT_SCHEMA_VERSION)
    if schema_version != INPUT_SCHEMA_VERSION:
        raise RobustPlanningInputError(
            f"schema_version must be {INPUT_SCHEMA_VERSION}"
        )

    context = _planning_context(payload.get("planning_context"))
    scenarios = _scenarios(payload.get("scenarios"))
    import_price = _series(
        payload.get("import_price_per_kwh"), "import_price_per_kwh"
    )
    export_price = _series(
        payload.get("export_price_per_kwh", [0.0] * HOURS),
        "export_price_per_kwh",
    )
    carbon = _carbon(payload.get("carbon"))
    carbon_intensity = (
        carbon["grid_intensity_kg_per_kwh"] if carbon is not None else None
    )
    envelope_load, envelope_pv, trace = _envelope(scenarios)

    optimization_request = {
        "schema_version": "hems-optimization-v1",
        "load_kwh": envelope_load,
        "pv_kwh": envelope_pv,
        "import_price_per_kwh": import_price,
        "export_price_per_kwh": export_price,
        "battery": payload.get("battery"),
        "shiftable_loads": payload.get("shiftable_loads", []),
        "constraints": payload.get("constraints", {}),
    }
    try:
        shared_plan = optimize_household_energy(optimization_request)
    except OptimizationInputError as exc:
        raise RobustPlanningInputError(str(exc)) from exc

    start_utc = context["start"].astimezone(timezone.utc)
    timestamps = [
        (start_utc + timedelta(hours=hour))
        .astimezone(context["zone"])
        .isoformat()
        for hour in range(HOURS)
    ]
    constraints = payload.get("constraints", {})
    allow_grid_charging = constraints.get("allow_grid_charging", True)
    shared_constraints = shared_plan["constraints"]
    import_limits = shared_constraints["effective_max_grid_import_kw"]
    export_limits = shared_constraints["effective_max_grid_export_kw"]
    results = []
    for scenario in scenarios:
        result = _replay_policy(
            scenario,
            shared_plan,
            import_price,
            export_price,
            carbon_intensity,
            payload.get("battery"),
            allow_grid_charging,
            import_limits,
            export_limits,
            timestamps,
        )
        scenario_request = {
            **optimization_request,
            "load_kwh": scenario["load_kwh"],
            "pv_kwh": scenario["pv_kwh"],
        }
        try:
            benchmark = optimize_household_energy(scenario_request)
        except OptimizationInputError as exc:
            raise RobustPlanningInputError(
                f"scenario {scenario['id']} is incompatible with the shared "
                f"device constraints: {exc}"
            ) from exc
        result["perfect_foresight_heuristic_cost"] = benchmark["comparison"]["after"][
            "cost"
        ]
        result["cost_delta_vs_perfect_foresight_heuristic"] = round(
            float(result["after"]["cost"])
            - float(result["perfect_foresight_heuristic_cost"]),
            6,
        )
        results.append(result)

    import_all = (
        None
        if import_limits is None
        else all(item["import_limit_satisfied"] for item in results)
    )
    export_all = (
        None
        if export_limits is None
        else all(item["export_limit_satisfied"] for item in results)
    )
    grid_power_all = (
        (import_all is not False)
        and (export_all is not False)
    )
    final_soc_all = all(item["target_final_soc_satisfied"] for item in results)
    certificate_passed = grid_power_all and final_soc_all
    worst = max(results, key=lambda item: (item["after"]["cost"], item["id"]))

    warnings = list(shared_plan["warnings"])
    evidence_warnings = []
    for scenario in scenarios:
        for warning in scenario["provenance"]["warnings"]:
            rendered = f"{scenario['id']}: {warning}"
            if rendered not in evidence_warnings:
                evidence_warnings.append(rendered)
    warnings.extend(
        f"Scenario evidence warning: {warning}"
        for warning in evidence_warnings
    )
    if not certificate_passed:
        warnings.append(
            "The shared policy does not satisfy every declared scenario constraint."
        )
    if not certificate_passed:
        certificate_status = "failed"
    elif evidence_warnings:
        certificate_status = "passed_with_evidence_warnings"
    else:
        certificate_status = "passed"

    expected_before_cost = _weighted(results, ("before", "cost"))
    expected_after_cost = _weighted(results, ("after", "cost"))
    expected_benchmark = _weighted(
        results, ("perfect_foresight_heuristic_cost",)
    )
    result = {
        "status": "ok",
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": schema_version,
        "mode": "advisory_only",
        "battery_context": (
            None
            if payload.get("battery") is None
            else {
                "capacity_kwh": float(payload["battery"]["capacity_kwh"]),
                "min_soc_kwh": float(payload["battery"]["min_soc_kwh"]),
                "max_soc_kwh": float(payload["battery"]["max_soc_kwh"]),
            }
        ),
        "planning_context": {
            "start": context["start"].isoformat(),
            "timezone": context["timezone"],
            "currency": context["currency"],
            "interval_minutes": context["interval_minutes"],
            "horizon_hours": HOURS,
            "timestamps": timestamps,
        },
        "method": {
            "name": "pointwise_upper_load_lower_pv_envelope",
            "description": (
                "Use the hourly maximum load and minimum PV across declared "
                "scenarios, then replay one conditional policy in every scenario."
            ),
            "perfect_foresight_reference": (
                "Scenario-specific runs of the same advisory heuristic; not a "
                "mathematical global optimum."
            ),
        },
        "scenario_count": len(scenarios),
        "envelope": {
            "load_upper_kwh": [round(value, 6) for value in envelope_load],
            "pv_lower_kwh": [round(value, 6) for value in envelope_pv],
            "decision_trace": trace,
        },
        "shared_policy": {
            "hourly": shared_plan["hourly"],
            "load_shift_recommendations": shared_plan[
                "load_shift_recommendations"
            ],
            "constraints": shared_plan["constraints"],
            "envelope_comparison": shared_plan["comparison"],
        },
        "scenario_results": results,
        "portfolio_summary": {
            "expected_baseline_cost": expected_before_cost,
            "expected_policy_cost": expected_after_cost,
            "expected_cost_savings": round(
                float(expected_before_cost) - float(expected_after_cost), 6
            ),
            "expected_perfect_foresight_heuristic_cost": expected_benchmark,
            "expected_cost_delta_vs_perfect_foresight_heuristic": round(
                float(expected_after_cost) - float(expected_benchmark), 6
            ),
            "expected_baseline_carbon_kg": _weighted(
                results, ("before", "operational_carbon_kg")
            ),
            "expected_policy_carbon_kg": _weighted(
                results, ("after", "operational_carbon_kg")
            ),
            "worst_case_scenario_id": worst["id"],
            "worst_case_policy_cost": worst["after"]["cost"],
            "worst_case_peak_grid_import_kw": max(
                item["after"]["peak_grid_import_kw"] for item in results
            ),
            "worst_case_peak_grid_export_kw": max(
                item["after"]["peak_grid_export_kw"] for item in results
            ),
            "maximum_import_limit_violation_kw": max(
                item["maximum_import_violation_kw"] for item in results
            ),
            "maximum_export_limit_violation_kw": max(
                item["maximum_export_violation_kw"] for item in results
            ),
        },
        "robustness_certificate": {
            "status": certificate_status,
            "constraint_status": "passed" if certificate_passed else "failed",
            "scope": "declared_scenarios_only",
            "envelope_dominance_verified": True,
            "peak_limit_satisfied_all": import_all,
            "import_limit_satisfied_all": import_all,
            "export_limit_satisfied_all": export_all,
            "grid_power_limits_satisfied_all": grid_power_all,
            "target_final_soc_satisfied_all": final_soc_all,
            "evidence_warnings_present": bool(evidence_warnings),
            "evidence_warnings": evidence_warnings,
            "scenario_ids": [item["id"] for item in scenarios],
        },
        "carbon_source": carbon["source"] if carbon is not None else None,
        "warnings": warnings,
    }
    result["plan_identity"] = build_plan_identity(
        result,
        payload,
        shared_constraints,
    )
    return result
