#!/usr/bin/env python3
"""Build a deterministic household-energy profile from interval measurements."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any


POWER_FIELDS = (
    "load_w",
    "pv_w",
    "grid_import_w",
    "grid_export_w",
    "battery_charge_w",
    "battery_discharge_w",
)


def _finite_non_negative(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{field} must be finite and non-negative")
    return number


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a non-empty ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {value}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamps must include a UTC offset")
    return parsed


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
    raw_points = payload.get("points")
    if not isinstance(raw_points, list) or len(raw_points) < 2:
        raise ValueError("points must contain at least two interval measurements")

    points: list[dict[str, Any]] = []
    present_counts = {field: 0 for field in POWER_FIELDS}
    for index, raw in enumerate(raw_points):
        if not isinstance(raw, dict):
            raise ValueError(f"points[{index}] must be an object")
        point = {"timestamp": _timestamp(raw.get("timestamp"))}
        for field in POWER_FIELDS:
            if field in raw and raw[field] is not None:
                present_counts[field] += 1
            raw_value = raw.get(field)
            point[field] = _finite_non_negative(
                0 if raw_value is None else raw_value, f"points[{index}].{field}"
            )
        tariff = raw.get("tariff_per_kwh", payload.get("tariff_per_kwh"))
        point["tariff_per_kwh"] = (
            None if tariff is None else _finite_non_negative(tariff, f"points[{index}].tariff_per_kwh")
        )
        points.append(point)

    points.sort(key=lambda item: item["timestamp"])
    timestamps = [item["timestamp"] for item in points]
    if len(set(timestamps)) != len(timestamps):
        raise ValueError("timestamps must be unique")

    intervals_h = [
        (timestamps[index + 1] - timestamps[index]).total_seconds() / 3600
        for index in range(len(timestamps) - 1)
    ]
    if any(hours <= 0 for hours in intervals_h):
        raise ValueError("timestamps must be strictly increasing")
    # Prefer the lower middle value so a single large gap cannot redefine cadence.
    median_interval_h = statistics.median_low(intervals_h)
    if median_interval_h > 24:
        raise ValueError("median interval must not exceed 24 hours")
    gap_threshold_h = max(median_interval_h * 1.5, median_interval_h + 1 / 60)
    durations_h = [
        hours if hours <= gap_threshold_h else 0.0 for hours in intervals_h
    ] + [median_interval_h]

    energy = {
        field.replace("_w", "_kwh"): sum(point[field] * duration for point, duration in zip(points, durations_h))
        / 1000
        for field in POWER_FIELDS
    }
    load_values = [point["load_w"] for point in points]
    peak_index = max(range(len(points)), key=lambda index: points[index]["load_w"])
    average_load_w = sum(
        point["load_w"] * duration for point, duration in zip(points, durations_h)
    ) / sum(durations_h)
    peak_load_w = points[peak_index]["load_w"]

    median_load = statistics.median(load_values)
    deviations = [abs(value - median_load) for value in load_values]
    mad = statistics.median(deviations)
    anomaly_threshold = median_load + 6 * 1.4826 * mad if mad > 0 else max(median_load * 2, 1)
    anomalies = [
        {
            "timestamp": point["timestamp"].isoformat(),
            "load_w": round(point["load_w"], 6),
            "reason": "load_above_robust_threshold",
        }
        for point in points
        if point["load_w"] > anomaly_threshold
    ]

    cost = sum(
        point["grid_import_w"] * duration / 1000 * point["tariff_per_kwh"]
        for point, duration in zip(points, durations_h)
        if point["tariff_per_kwh"] is not None
    )
    tariff_coverage = sum(
        duration
        for point, duration in zip(points, durations_h)
        if point["tariff_per_kwh"] is not None
    ) / sum(durations_h)

    pv_kwh = energy["pv_kwh"]
    load_kwh = energy["load_kwh"]
    export_kwh = energy["grid_export_kwh"]
    import_kwh = energy["grid_import_kwh"]
    local_pv_kwh = max(0.0, pv_kwh - export_kwh)
    warnings: list[str] = []
    gaps = [
        {
            "after": timestamps[index].isoformat(),
            "hours": round(hours, 6),
        }
        for index, hours in enumerate(intervals_h)
        if hours > gap_threshold_h
    ]
    if gaps:
        warnings.append("measurement_gaps_detected")
    missing_channels = [
        field for field, count in present_counts.items() if count < len(points)
    ]
    if missing_channels:
        warnings.append("missing_channel_values_assumed_zero")
    if tariff_coverage < 1:
        warnings.append("cost_is_partial_due_to_missing_tariff")
    balance_residual_kwh = (
        pv_kwh + energy["battery_discharge_kwh"] + import_kwh
        - load_kwh
        - energy["battery_charge_kwh"]
        - export_kwh
    )
    if abs(balance_residual_kwh) > max(0.05, load_kwh * 0.02):
        warnings.append("energy_balance_residual_is_high")

    return {
        "period": {
            "start": timestamps[0].isoformat(),
            "end": timestamps[-1].isoformat(),
            "sample_count": len(points),
            "median_interval_minutes": round(median_interval_h * 60, 6),
            "analyzed_hours": round(sum(durations_h), 6),
        },
        "energy": {key: round(value, 6) for key, value in energy.items()},
        "load_profile": {
            "average_w": round(average_load_w, 6),
            "base_load_p10_w": round(_percentile(load_values, 0.1), 6),
            "peak_w": round(peak_load_w, 6),
            "peak_timestamp": points[peak_index]["timestamp"].isoformat(),
            "load_factor": round(average_load_w / peak_load_w, 6) if peak_load_w else None,
        },
        "performance": {
            "pv_self_consumption_ratio": round(local_pv_kwh / pv_kwh, 6) if pv_kwh else None,
            "self_sufficiency_ratio": round(min(local_pv_kwh, load_kwh) / load_kwh, 6) if load_kwh else None,
            "grid_dependency_ratio": round(import_kwh / load_kwh, 6) if load_kwh else None,
            "energy_balance_residual_kwh": round(balance_residual_kwh, 6),
        },
        "cost": {
            "grid_import_cost": round(cost, 6),
            "tariff_coverage_ratio": round(tariff_coverage, 6),
        },
        "data_quality": {
            "gaps": gaps,
            "anomalies": anomalies,
            "channel_coverage_ratio": {
                field: round(count / len(points), 6)
                for field, count in present_counts.items()
            },
            "missing_channels": missing_channels,
            "warnings": warnings,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="输入 JSON 文件")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        result = {"status": "ok", **analyze_timeseries(payload)}
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        result = {"status": "error", "error": str(exc)}
        rendered = json.dumps(result, ensure_ascii=False, indent=2)
        if args.output:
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
