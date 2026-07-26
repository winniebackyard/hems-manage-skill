"""Deterministic, advisory-only household energy schedule optimization."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

HOURS = 24
EPSILON = 1e-9
INPUT_SCHEMA_VERSION = "hems-optimization-v1"
OUTPUT_SCHEMA_VERSION = "hems-optimization-result-v1"
ROOT_FIELDS = {
    "schema_version",
    "load_kwh",
    "pv_kwh",
    "import_price_per_kwh",
    "export_price_per_kwh",
    "battery",
    "shiftable_loads",
    "constraints",
}


class OptimizationInputError(ValueError):
    """Raised when an optimization request violates the input contract."""


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise OptimizationInputError(
            f"{path} contains unknown field(s): {', '.join(unknown)}"
        )


def _number(value: Any, path: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OptimizationInputError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise OptimizationInputError(f"{path} must be a finite number")
    if minimum is not None and result < minimum:
        raise OptimizationInputError(f"{path} must be >= {minimum}")
    return result


def _series(payload: dict[str, Any], name: str, *, default: float | None = None) -> list[float]:
    value = payload.get(name)
    if value is None and default is not None:
        return [default] * HOURS
    if not isinstance(value, list) or len(value) != HOURS:
        raise OptimizationInputError(f"{name} must contain exactly 24 hourly values")
    return [_number(item, f"{name}[{index}]", minimum=0) for index, item in enumerate(value)]


def _integer(value: Any, path: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise OptimizationInputError(f"{path} must be an integer")
    if not minimum <= value <= maximum:
        raise OptimizationInputError(f"{path} must be between {minimum} and {maximum}")
    return value


@dataclass(frozen=True)
class Battery:
    capacity: float
    initial_soc: float
    minimum_soc: float
    maximum_soc: float
    target_soc: float
    charge_limit: float
    discharge_limit: float
    charge_efficiency: float
    discharge_efficiency: float


@dataclass(frozen=True)
class Constraints:
    max_grid_import: float | None
    max_grid_import_by_hour: tuple[float, ...] | None
    max_grid_export: float | None
    max_grid_export_by_hour: tuple[float, ...] | None
    allow_grid_charging: bool

    def import_limits(self) -> list[float] | None:
        return _effective_limits(
            self.max_grid_import,
            self.max_grid_import_by_hour,
        )

    def export_limits(self) -> list[float] | None:
        return _effective_limits(
            self.max_grid_export,
            self.max_grid_export_by_hour,
        )


def _limit_profile(value: Any, path: str) -> tuple[float, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != HOURS:
        raise OptimizationInputError(
            f"{path} must contain exactly {HOURS} hourly values"
        )
    return tuple(
        _number(item, f"{path}[{index}]", minimum=0)
        for index, item in enumerate(value)
    )


def _effective_limits(
    scalar: float | None,
    profile: tuple[float, ...] | None,
) -> list[float] | None:
    if scalar is None and profile is None:
        return None
    if profile is None:
        return [float(scalar)] * HOURS
    if scalar is None:
        return list(profile)
    return [min(scalar, value) for value in profile]


def _battery(payload: dict[str, Any]) -> Battery | None:
    raw = payload.get("battery")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise OptimizationInputError("battery must be an object or null")
    _reject_unknown(
        raw,
        {
            "capacity_kwh",
            "initial_soc_kwh",
            "min_soc_kwh",
            "max_soc_kwh",
            "target_final_soc_kwh",
            "max_charge_kw",
            "max_discharge_kw",
            "charge_efficiency",
            "discharge_efficiency",
        },
        "battery",
    )

    required = ("capacity_kwh", "initial_soc_kwh", "max_charge_kw", "max_discharge_kw")
    missing = [name for name in required if name not in raw]
    if missing:
        raise OptimizationInputError(f"battery is missing required field: {missing[0]}")

    capacity = _number(raw["capacity_kwh"], "battery.capacity_kwh", minimum=EPSILON)
    minimum_soc = _number(raw.get("min_soc_kwh", 0), "battery.min_soc_kwh", minimum=0)
    maximum_soc = _number(raw.get("max_soc_kwh", capacity), "battery.max_soc_kwh", minimum=0)
    initial_soc = _number(raw["initial_soc_kwh"], "battery.initial_soc_kwh", minimum=0)
    target_soc = _number(
        raw.get("target_final_soc_kwh", initial_soc),
        "battery.target_final_soc_kwh",
        minimum=0,
    )
    if maximum_soc > capacity + EPSILON:
        raise OptimizationInputError("battery.max_soc_kwh must not exceed capacity_kwh")
    if minimum_soc > maximum_soc:
        raise OptimizationInputError("battery.min_soc_kwh must not exceed max_soc_kwh")
    for name, value in (("initial_soc_kwh", initial_soc), ("target_final_soc_kwh", target_soc)):
        if not minimum_soc - EPSILON <= value <= maximum_soc + EPSILON:
            raise OptimizationInputError(
                f"battery.{name} must be between min_soc_kwh and max_soc_kwh"
            )

    charge_efficiency = _number(
        raw.get("charge_efficiency", 0.95), "battery.charge_efficiency", minimum=EPSILON
    )
    discharge_efficiency = _number(
        raw.get("discharge_efficiency", 0.95),
        "battery.discharge_efficiency",
        minimum=EPSILON,
    )
    if charge_efficiency > 1 or discharge_efficiency > 1:
        raise OptimizationInputError("battery efficiencies must be > 0 and <= 1")

    return Battery(
        capacity=capacity,
        initial_soc=initial_soc,
        minimum_soc=minimum_soc,
        maximum_soc=maximum_soc,
        target_soc=target_soc,
        charge_limit=_number(raw["max_charge_kw"], "battery.max_charge_kw", minimum=0),
        discharge_limit=_number(
            raw["max_discharge_kw"], "battery.max_discharge_kw", minimum=0
        ),
        charge_efficiency=charge_efficiency,
        discharge_efficiency=discharge_efficiency,
    )


def _constraints(payload: dict[str, Any]) -> Constraints:
    raw = payload.get("constraints", {})
    if not isinstance(raw, dict):
        raise OptimizationInputError("constraints must be an object")
    unknown = set(raw) - {
        "max_grid_import_kw",
        "max_grid_import_kw_by_hour",
        "max_grid_export_kw",
        "max_grid_export_kw_by_hour",
        "allow_grid_charging",
    }
    if unknown:
        raise OptimizationInputError(f"unknown constraint: {min(unknown)}")
    peak = raw.get("max_grid_import_kw")
    max_grid_import = None if peak is None else _number(
        peak, "constraints.max_grid_import_kw", minimum=0
    )
    export = raw.get("max_grid_export_kw")
    max_grid_export = None if export is None else _number(
        export, "constraints.max_grid_export_kw", minimum=0
    )
    allow_grid_charging = raw.get("allow_grid_charging", True)
    if not isinstance(allow_grid_charging, bool):
        raise OptimizationInputError("constraints.allow_grid_charging must be boolean")
    return Constraints(
        max_grid_import=max_grid_import,
        max_grid_import_by_hour=_limit_profile(
            raw.get("max_grid_import_kw_by_hour"),
            "constraints.max_grid_import_kw_by_hour",
        ),
        max_grid_export=max_grid_export,
        max_grid_export_by_hour=_limit_profile(
            raw.get("max_grid_export_kw_by_hour"),
            "constraints.max_grid_export_kw_by_hour",
        ),
        allow_grid_charging=allow_grid_charging,
    )


def _grid_flows(
    load: list[float],
    pv: list[float],
) -> tuple[list[float], list[float]]:
    imports = [max(load[hour] - pv[hour], 0) for hour in range(HOURS)]
    exports = [max(pv[hour] - load[hour], 0) for hour in range(HOURS)]
    return imports, exports


def _limit_violations(
    imports: list[float],
    exports: list[float],
    import_limits: list[float] | None,
    export_limits: list[float] | None,
) -> dict[str, Any]:
    import_excess = [
        0.0
        if import_limits is None
        else max(imports[hour] - import_limits[hour], 0.0)
        for hour in range(HOURS)
    ]
    export_excess = [
        0.0
        if export_limits is None
        else max(exports[hour] - export_limits[hour], 0.0)
        for hour in range(HOURS)
    ]
    violations = []
    for hour in range(HOURS):
        if import_excess[hour] > EPSILON:
            violations.append(
                {
                    "hour": hour,
                    "direction": "import",
                    "actual_kw": round(imports[hour], 6),
                    "limit_kw": round(import_limits[hour], 6),
                    "excess_kw": round(import_excess[hour], 6),
                }
            )
        if export_excess[hour] > EPSILON:
            violations.append(
                {
                    "hour": hour,
                    "direction": "export",
                    "actual_kw": round(exports[hour], 6),
                    "limit_kw": round(export_limits[hour], 6),
                    "excess_kw": round(export_excess[hour], 6),
                }
            )
    import_satisfied = not any(value > EPSILON for value in import_excess)
    export_satisfied = not any(value > EPSILON for value in export_excess)
    return {
        "import_satisfied": import_satisfied,
        "export_satisfied": export_satisfied,
        "all_satisfied": import_satisfied and export_satisfied,
        "maximum_import_violation_kw": round(max(import_excess, default=0.0), 6),
        "maximum_export_violation_kw": round(max(export_excess, default=0.0), 6),
        "total_violation_kwh": round(sum(import_excess) + sum(export_excess), 6),
        "violations": violations,
    }


def _flow_metrics(
    load: list[float],
    pv: list[float],
    import_price: list[float],
    export_price: list[float],
) -> dict[str, float | None]:
    imports, exports = _grid_flows(load, pv)
    cost = sum(imports[h] * import_price[h] - exports[h] * export_price[h] for h in range(HOURS))
    pv_total = sum(pv)
    return {
        "cost": round(cost, 6),
        "grid_import_kwh": round(sum(imports), 6),
        "grid_export_kwh": round(sum(exports), 6),
        "pv_self_consumption_ratio": round((pv_total - sum(exports)) / pv_total, 6)
        if pv_total > EPSILON
        else None,
        "peak_grid_import_kw": round(max(imports, default=0), 6),
        "peak_grid_export_kw": round(max(exports, default=0), 6),
    }


def _shift_loads(
    original_load: list[float],
    pv: list[float],
    import_price: list[float],
    export_price: list[float],
    raw_jobs: Any,
    constraints: Constraints,
) -> tuple[list[float], list[dict[str, Any]]]:
    if raw_jobs is None:
        raw_jobs = []
    if not isinstance(raw_jobs, list):
        raise OptimizationInputError("shiftable_loads must be an array")

    load = original_load.copy()
    parsed: list[tuple[str, float, int, int, int, int]] = []
    identifiers: set[str] = set()
    removal = [0.0] * HOURS
    for index, raw in enumerate(raw_jobs):
        path = f"shiftable_loads[{index}]"
        if not isinstance(raw, dict):
            raise OptimizationInputError(f"{path} must be an object")
        _reject_unknown(
            raw,
            {
                "id",
                "power_kw",
                "duration_hours",
                "baseline_start",
                "earliest_start",
                "latest_end",
            },
            path,
        )
        identifier = raw.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            raise OptimizationInputError(f"{path}.id must be a non-empty string")
        if identifier in identifiers:
            raise OptimizationInputError(f"duplicate shiftable load id: {identifier}")
        identifiers.add(identifier)
        power = _number(raw.get("power_kw"), f"{path}.power_kw", minimum=EPSILON)
        duration = _integer(raw.get("duration_hours"), f"{path}.duration_hours", minimum=1, maximum=24)
        baseline = _integer(raw.get("baseline_start"), f"{path}.baseline_start", minimum=0, maximum=23)
        earliest = _integer(raw.get("earliest_start"), f"{path}.earliest_start", minimum=0, maximum=23)
        latest_end = _integer(raw.get("latest_end"), f"{path}.latest_end", minimum=1, maximum=24)
        if baseline + duration > HOURS:
            raise OptimizationInputError(f"{path} baseline operation exceeds the 24-hour horizon")
        if earliest + duration > latest_end:
            raise OptimizationInputError(f"{path} has no feasible start in its allowed window")
        for hour in range(baseline, baseline + duration):
            removal[hour] += power
        parsed.append((identifier, power, duration, baseline, earliest, latest_end))

    for hour, amount in enumerate(removal):
        if amount > original_load[hour] + EPSILON:
            raise OptimizationInputError(
                f"shiftable baseline load exceeds load_kwh[{hour}]"
            )
        load[hour] -= amount

    recommendations: list[dict[str, Any]] = []
    import_limits = constraints.import_limits()
    export_limits = constraints.export_limits()
    for identifier, power, duration, baseline, earliest, latest_end in parsed:
        candidates: list[
            tuple[float, float, float, float, int, list[float]]
        ] = []
        for start in range(earliest, latest_end - duration + 1):
            candidate = load.copy()
            for hour in range(start, start + duration):
                candidate[hour] += power
            metrics = _flow_metrics(candidate, pv, import_price, export_price)
            imports, exports = _grid_flows(candidate, pv)
            assessment = _limit_violations(
                imports,
                exports,
                import_limits,
                export_limits,
            )
            peak = float(metrics["peak_grid_import_kw"])
            candidates.append(
                (
                    float(assessment["total_violation_kwh"]),
                    max(
                        float(assessment["maximum_import_violation_kw"]),
                        float(assessment["maximum_export_violation_kw"]),
                    ),
                    float(metrics["cost"]),
                    peak,
                    start,
                    candidate,
                )
            )
        _, _, _, _, selected, load = min(
            candidates,
            key=lambda item: (
                item[0],
                item[1],
                item[2],
                item[3],
                item[4],
            ),
        )
        recommendations.append(
            {
                "id": identifier,
                "baseline_start": baseline,
                "recommended_start": selected,
                "duration_hours": duration,
                "power_kw": round(power, 6),
                "energy_kwh": round(power * duration, 6),
                "shifted": selected != baseline,
            }
        )
    return load, recommendations


def _battery_schedule(
    load: list[float],
    pv: list[float],
    import_price: list[float],
    export_price: list[float],
    battery: Battery | None,
    constraints: Constraints,
) -> tuple[list[dict[str, float]], list[str]]:
    warnings: list[str] = []
    if battery is None:
        warnings.append("No battery configured; battery charge and discharge remain zero.")
    high_price = max(import_price)
    soc = battery.initial_soc if battery else 0.0
    schedule: list[dict[str, float]] = []
    import_limits = constraints.import_limits()
    export_limits = constraints.export_limits()

    for hour in range(HOURS):
        net = load[hour] - pv[hour]
        import_limit = None if import_limits is None else import_limits[hour]
        export_limit = None if export_limits is None else export_limits[hour]
        charge = 0.0
        discharge = 0.0
        if battery:
            def future_output_need(
                source_price: float,
                source_is_pv: bool,
                current_hour: int = hour,
            ) -> float:
                need = 0.0
                for future in range(current_hour + 1, HOURS):
                    deficit = max(load[future] - pv[future], 0)
                    future_import_limit = (
                        None
                        if import_limits is None
                        else import_limits[future]
                    )
                    forced = (
                        future_import_limit is not None
                        and deficit > future_import_limit + EPSILON
                    )
                    source_cost = (
                        export_price[current_hour]
                        if source_is_pv
                        else source_price
                    )
                    economic = (
                        import_price[future]
                        * battery.charge_efficiency
                        * battery.discharge_efficiency
                        > source_cost + EPSILON
                    )
                    if forced or (import_price[future] >= high_price and economic):
                        need += min(deficit, battery.discharge_limit)
                return need

            def useful_charge_room(
                source_price: float,
                source_is_pv: bool,
                current_soc: float = soc,
            ) -> float:
                required_soc = battery.target_soc + (
                    future_output_need(source_price, source_is_pv)
                    / battery.discharge_efficiency
                )
                desired_soc = min(required_soc, battery.maximum_soc)
                return (
                    max(desired_soc - current_soc, 0)
                    / battery.charge_efficiency
                )

            if net < -EPSILON:
                charge = min(
                    -net,
                    battery.charge_limit,
                    useful_charge_room(export_price[hour], True),
                )
            elif net >= -EPSILON and constraints.allow_grid_charging:
                future_prices = import_price[hour + 1 :]
                best_future = max(future_prices, default=import_price[hour])
                profitable = (
                    best_future * battery.charge_efficiency * battery.discharge_efficiency
                    > import_price[hour] + EPSILON
                )
                future_pv_room = sum(
                    max(pv[h] - load[h], 0) * battery.charge_efficiency
                    for h in range(hour + 1, HOURS)
                )
                reserved_room = min(future_pv_room, battery.maximum_soc - battery.target_soc)
                room_input = max(
                    (battery.maximum_soc - soc - reserved_room) / battery.charge_efficiency,
                    0,
                )
                if profitable and import_price[hour] == min(import_price[hour:]):
                    charge = min(
                        battery.charge_limit,
                        room_input,
                        useful_charge_room(import_price[hour], False),
                    )

            room_input = max(
                (battery.maximum_soc - soc) / battery.charge_efficiency,
                0.0,
            )
            if net < -EPSILON and export_limit is not None:
                required_absorption = max(-net - export_limit, 0.0)
                feasible_absorption = min(
                    -net,
                    battery.charge_limit,
                    room_input,
                )
                charge = max(
                    charge,
                    min(required_absorption, feasible_absorption),
                )

            if charge > EPSILON and import_limit is not None:
                grid_without_charge = max(net, 0)
                pv_surplus = max(-net, 0)
                charge = min(
                    charge,
                    pv_surplus + max(import_limit - grid_without_charge, 0),
                )
            soc += charge * battery.charge_efficiency

            if charge <= EPSILON and net > EPSILON and import_price[hour] >= high_price:
                available_output = max(soc - battery.target_soc, 0) * battery.discharge_efficiency
                discharge = min(net, battery.discharge_limit, available_output)
                soc -= discharge / battery.discharge_efficiency

            if import_limit is not None and charge <= EPSILON:
                required = max(net - discharge - import_limit, 0)
                available_output = max(soc - battery.target_soc, 0) * battery.discharge_efficiency
                extra = min(required, battery.discharge_limit - discharge, available_output)
                discharge += max(extra, 0)
                soc -= max(extra, 0) / battery.discharge_efficiency

        grid_balance = net + charge - discharge
        schedule.append(
            {
                "charge_kwh": charge,
                "discharge_kwh": discharge,
                "soc_end_kwh": soc,
                "grid_import_kwh": max(grid_balance, 0),
                "grid_export_kwh": max(-grid_balance, 0),
            }
        )

    if battery and soc + EPSILON < battery.target_soc:
        warnings.append("The target final battery SOC could not be maintained.")
    return schedule, warnings


def _optimized_metrics(
    schedule: list[dict[str, float]],
    pv: list[float],
    import_price: list[float],
    export_price: list[float],
) -> dict[str, float | None]:
    imports = [row["grid_import_kwh"] for row in schedule]
    exports = [row["grid_export_kwh"] for row in schedule]
    cost = sum(imports[h] * import_price[h] - exports[h] * export_price[h] for h in range(HOURS))
    pv_total = sum(pv)
    return {
        "cost": round(cost, 6),
        "grid_import_kwh": round(sum(imports), 6),
        "grid_export_kwh": round(sum(exports), 6),
        "pv_self_consumption_ratio": round((pv_total - sum(exports)) / pv_total, 6)
        if pv_total > EPSILON
        else None,
        "peak_grid_import_kw": round(max(imports, default=0), 6),
        "peak_grid_export_kw": round(max(exports, default=0), 6),
    }


def optimize_household_energy(payload: Any) -> dict[str, Any]:
    """Validate a request and return a deterministic 24-hour advisory schedule."""
    if not isinstance(payload, dict):
        raise OptimizationInputError("request must be a JSON object")
    _reject_unknown(payload, ROOT_FIELDS, "request")
    schema_version = payload.get("schema_version", INPUT_SCHEMA_VERSION)
    if schema_version != INPUT_SCHEMA_VERSION:
        raise OptimizationInputError(f"schema_version must be {INPUT_SCHEMA_VERSION}")
    load = _series(payload, "load_kwh")
    pv = _series(payload, "pv_kwh")
    import_price = _series(payload, "import_price_per_kwh")
    export_price = _series(payload, "export_price_per_kwh", default=0)
    battery = _battery(payload)
    constraints = _constraints(payload)

    shifted_load, shifts = _shift_loads(
        load,
        pv,
        import_price,
        export_price,
        payload.get("shiftable_loads", []),
        constraints,
    )
    schedule, warnings = _battery_schedule(
        shifted_load, pv, import_price, export_price, battery, constraints
    )
    before = _flow_metrics(load, pv, import_price, export_price)
    after = _optimized_metrics(schedule, pv, import_price, export_price)
    import_limits = constraints.import_limits()
    export_limits = constraints.export_limits()
    assessment = _limit_violations(
        [row["grid_import_kwh"] for row in schedule],
        [row["grid_export_kwh"] for row in schedule],
        import_limits,
        export_limits,
    )
    if not assessment["import_satisfied"]:
        warnings.append(
            "The grid import limit is infeasible with the supplied load, PV, "
            "and battery limits."
        )
    if not assessment["export_satisfied"]:
        warnings.append(
            "The grid export limit is infeasible with the supplied load, PV, "
            "and battery limits; no unconfigured PV curtailment was assumed."
        )
    if sum(pv) <= EPSILON:
        warnings.append("PV generation is zero; PV self-consumption ratio is not applicable.")

    hourly = []
    for hour, row in enumerate(schedule):
        hourly.append(
            {
                "hour": hour,
                "load_before_kwh": round(load[hour], 6),
                "load_after_shift_kwh": round(shifted_load[hour], 6),
                "pv_kwh": round(pv[hour], 6),
                "import_price_per_kwh": round(import_price[hour], 6),
                "export_price_per_kwh": round(export_price[hour], 6),
                "battery_charge_kwh": round(row["charge_kwh"], 6),
                "battery_discharge_kwh": round(row["discharge_kwh"], 6),
                "battery_soc_end_kwh": (
                    round(row["soc_end_kwh"], 6) if battery else None
                ),
                "grid_import_kwh": round(row["grid_import_kwh"], 6),
                "grid_export_kwh": round(row["grid_export_kwh"], 6),
                "site_power_kw": round(
                    row["grid_import_kwh"] - row["grid_export_kwh"],
                    6,
                ),
                "max_grid_import_kw": (
                    None
                    if import_limits is None
                    else round(import_limits[hour], 6)
                ),
                "max_grid_export_kw": (
                    None
                    if export_limits is None
                    else round(export_limits[hour], 6)
                ),
                "grid_import_limit_satisfied": (
                    None
                    if import_limits is None
                    else row["grid_import_kwh"]
                    <= import_limits[hour] + EPSILON
                ),
                "grid_export_limit_satisfied": (
                    None
                    if export_limits is None
                    else row["grid_export_kwh"]
                    <= export_limits[hour] + EPSILON
                ),
            }
        )

    return {
        "status": "ok",
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": schema_version,
        "mode": "advisory_only",
        "horizon_hours": HOURS,
        "hourly": hourly,
        "load_shift_recommendations": shifts,
        "comparison": {
            "before": before,
            "after": after,
            "cost_savings": round(float(before["cost"]) - float(after["cost"]), 6),
            "peak_reduction_kw": round(
                float(before["peak_grid_import_kw"]) - float(after["peak_grid_import_kw"]), 6
            ),
            "self_consumption_change": (
                round(
                    float(after["pv_self_consumption_ratio"])
                    - float(before["pv_self_consumption_ratio"]),
                    6,
                )
                if before["pv_self_consumption_ratio"] is not None
                and after["pv_self_consumption_ratio"] is not None
                else None
            ),
        },
        "constraints": {
            "max_grid_import_kw": constraints.max_grid_import,
            "max_grid_import_kw_by_hour": (
                None
                if constraints.max_grid_import_by_hour is None
                else list(constraints.max_grid_import_by_hour)
            ),
            "effective_max_grid_import_kw": import_limits,
            "max_grid_export_kw": constraints.max_grid_export,
            "max_grid_export_kw_by_hour": (
                None
                if constraints.max_grid_export_by_hour is None
                else list(constraints.max_grid_export_by_hour)
            ),
            "effective_max_grid_export_kw": export_limits,
            "allow_grid_charging": constraints.allow_grid_charging,
            "max_grid_import_satisfied": assessment["import_satisfied"],
            "max_grid_export_satisfied": assessment["export_satisfied"],
            "grid_power_limits_satisfied": assessment["all_satisfied"],
            "maximum_import_violation_kw": assessment[
                "maximum_import_violation_kw"
            ],
            "maximum_export_violation_kw": assessment[
                "maximum_export_violation_kw"
            ],
            "violations": assessment["violations"],
            "target_final_soc_kwh": battery.target_soc if battery else None,
            "actual_final_soc_kwh": (
                round(schedule[-1]["soc_end_kwh"], 6) if battery else None
            ),
        },
        "warnings": warnings,
    }
