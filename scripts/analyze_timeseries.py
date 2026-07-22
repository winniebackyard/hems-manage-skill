#!/usr/bin/env python3
"""Build a deterministic household-energy profile from interval measurements."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path
from typing import Any

from timeseries.validate import POWER_FIELDS, USABLE_STATES, _prepare_timeseries


OUTPUT_SCHEMA_VERSION = "hems-timeseries-analysis-v1"


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def analyze_timeseries(payload: dict[str, Any]) -> dict[str, Any]:
    validation, points = _prepare_timeseries(payload)
    if validation["duplicate_timestamps"]:
        raise ValueError("timestamps must be unique")
    if "invalid_values" in validation["issues"]:
        raise ValueError("measurements must contain finite numeric values or null")
    intervals = validation["intervals"]
    analysis_intervals = [item for item in intervals if item["valid_for_analysis"]]
    if not analysis_intervals:
        raise ValueError("no interval is valid for analysis")

    analyzed_hours = sum(float(item["minutes"]) / 60 for item in analysis_intervals)
    if analyzed_hours <= 0:
        raise ValueError("analyzed interval duration must be greater than zero")

    energy: dict[str, float] = {}
    channel_hours: dict[str, float] = {}
    for field in POWER_FIELDS:
        field_energy = 0.0
        field_hours = 0.0
        for interval in analysis_intervals:
            point = points[interval["start_index"]]
            if point["states"][field] not in USABLE_STATES:
                continue
            duration_h = float(interval["minutes"]) / 60
            field_energy += float(point["values"][field]) * duration_h / 1000
            field_hours += duration_h
        energy[field.replace("_w", "_kwh")] = field_energy
        channel_hours[field] = field_hours

    def complete(field: str) -> bool:
        return math.isclose(channel_hours[field], analyzed_hours, abs_tol=1e-9)

    analyzed_points = [points[item["start_index"]] for item in analysis_intervals]
    load_values = [float(point["values"]["load_w"]) for point in analyzed_points]
    peak_point = max(analyzed_points, key=lambda point: float(point["values"]["load_w"]))
    average_load_w = energy["load_kwh"] * 1000 / analyzed_hours

    median_load = statistics.median(load_values)
    deviations = [abs(value - median_load) for value in load_values]
    mad = statistics.median(deviations)
    anomaly_threshold = (
        median_load + 6 * 1.4826 * mad if mad > 0 else max(median_load * 2, 1)
    )
    anomalies = [
        {
            "timestamp": point["timestamp_text"],
            "load_w": round(float(point["values"]["load_w"]), 6),
            "reason": "load_above_robust_threshold",
        }
        for point in analyzed_points
        if float(point["values"]["load_w"]) > anomaly_threshold
    ]

    cost = 0.0
    tariff_hours = 0.0
    for interval in analysis_intervals:
        point = points[interval["start_index"]]
        if (
            point["states"]["grid_import_w"] in USABLE_STATES
            and point["tariff_per_kwh"] is not None
        ):
            duration_h = float(interval["minutes"]) / 60
            cost += (
                float(point["values"]["grid_import_w"])
                * duration_h
                / 1000
                * float(point["tariff_per_kwh"])
            )
            tariff_hours += duration_h
    tariff_coverage = tariff_hours / analyzed_hours

    pv_kwh = energy["pv_kwh"]
    load_kwh = energy["load_kwh"]
    export_kwh = energy["grid_export_kwh"]
    import_kwh = energy["grid_import_kwh"]
    pv_metrics_ready = complete("pv_w") and complete("grid_export_w")
    balance_ready = all(complete(field) for field in POWER_FIELDS)
    local_pv_kwh = max(0.0, pv_kwh - export_kwh) if pv_metrics_ready else None
    balance_residual_kwh = (
        pv_kwh
        + energy["battery_discharge_kwh"]
        + import_kwh
        - load_kwh
        - energy["battery_charge_kwh"]
        - export_kwh
        if balance_ready
        else None
    )

    warnings: list[str] = []
    if validation["gaps"]:
        warnings.append("measurement_gaps_detected")
    incomplete_channels = [field for field in POWER_FIELDS if not complete(field)]
    if incomplete_channels:
        warnings.append("channel_energy_is_partial_due_to_missing_measurements")
    if tariff_coverage < 1:
        warnings.append("cost_is_partial_due_to_missing_tariff_or_import_measurement")
    if balance_residual_kwh is None:
        warnings.append("energy_balance_not_evaluated_due_to_incomplete_channels")
    elif abs(balance_residual_kwh) > max(0.05, load_kwh * 0.02):
        warnings.append("energy_balance_residual_is_high")

    period_end = validation["period_end"] or points[-1]["timestamp_text"]
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": validation["input_schema_version"],
        "interval_semantics": validation["interval_semantics"],
        "provenance": validation["provenance"],
        "period": {
            "start": points[0]["timestamp_text"],
            "end": period_end,
            "sample_count": len(points),
            "candidate_interval_count": len(intervals),
            "analyzed_interval_count": len(analysis_intervals),
            "median_interval_minutes": validation["expected_interval_minutes"],
            "analyzed_hours": round(analyzed_hours, 6),
        },
        "energy": {key: round(value, 6) for key, value in energy.items()},
        "load_profile": {
            "average_w": round(average_load_w, 6),
            "base_load_p10_w": round(_percentile(load_values, 0.1), 6),
            "peak_w": round(float(peak_point["values"]["load_w"]), 6),
            "peak_timestamp": peak_point["timestamp_text"],
            "load_factor": (
                round(average_load_w / float(peak_point["values"]["load_w"]), 6)
                if float(peak_point["values"]["load_w"])
                else None
            ),
        },
        "performance": {
            "pv_self_consumption_ratio": (
                round(float(local_pv_kwh) / pv_kwh, 6)
                if local_pv_kwh is not None and pv_kwh
                else None
            ),
            "self_sufficiency_ratio": (
                round(min(float(local_pv_kwh), load_kwh) / load_kwh, 6)
                if local_pv_kwh is not None and load_kwh
                else None
            ),
            "grid_dependency_ratio": (
                round(import_kwh / load_kwh, 6)
                if complete("grid_import_w") and load_kwh
                else None
            ),
            "energy_balance_residual_kwh": (
                round(balance_residual_kwh, 6)
                if balance_residual_kwh is not None
                else None
            ),
        },
        "cost": {
            "grid_import_cost": round(cost, 6),
            "tariff_coverage_ratio": round(tariff_coverage, 6),
        },
        "data_quality": {
            "structurally_valid": validation["structurally_valid"],
            "workflow_readiness": validation["workflow_readiness"],
            "gaps": validation["gaps"],
            "anomalies": anomalies,
            "channel_analyzed_hours": {
                field: round(hours, 6) for field, hours in channel_hours.items()
            },
            "channel_coverage_ratio": {
                field: round(hours / analyzed_hours, 6)
                for field, hours in channel_hours.items()
            },
            "missing_channels": incomplete_channels,
            "warnings": warnings,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Input JSON file")
    parser.add_argument("--output", type=Path, help="Write JSON to this file")
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        result = {"status": "ok", **analyze_timeseries(payload)}
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        result = {"status": "error", "error": str(exc)}
        rendered = json.dumps(result, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n", encoding="utf-8")
        else:
            print(rendered)
        return 1

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
