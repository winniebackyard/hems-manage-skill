#!/usr/bin/env python3
"""Compare two household-energy periods using deterministic interval arithmetic."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any


POWER_FIELDS = (
    "load_w", "pv_w", "grid_import_w", "grid_export_w",
    "battery_charge_w", "battery_discharge_w",
)


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be numeric")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be numeric") from exc
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{label} must be finite and non-negative")
    return result


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a non-empty ISO 8601 string")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {value}") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("timestamps must include a UTC offset")
    return result


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def summarize_period(period: dict[str, Any], label: str = "period") -> dict[str, Any]:
    if not isinstance(period, dict):
        raise ValueError(f"{label} must be an object")
    raw_points = period.get("points")
    if not isinstance(raw_points, list) or len(raw_points) < 2:
        raise ValueError(f"{label}.points must contain at least two interval measurements")
    points: list[dict[str, Any]] = []
    coverage = {field: 0 for field in POWER_FIELDS}
    tariff_count = 0
    for index, raw in enumerate(raw_points):
        if not isinstance(raw, dict):
            raise ValueError(f"{label}.points[{index}] must be an object")
        point: dict[str, Any] = {
            "timestamp": _timestamp(raw.get("timestamp")),
            "present": set(),
        }
        for field in POWER_FIELDS:
            if field in raw and raw[field] is not None:
                coverage[field] += 1
                point[field] = _number(raw[field], f"{label}.points[{index}].{field}")
                point["present"].add(field)
            else:
                point[field] = 0.0
        tariff = raw.get("tariff_per_kwh", period.get("tariff_per_kwh"))
        if tariff is None:
            point["tariff_per_kwh"] = None
        else:
            tariff_count += 1
            point["tariff_per_kwh"] = _number(tariff, f"{label}.points[{index}].tariff_per_kwh")
        points.append(point)
    points.sort(key=lambda point: point["timestamp"])
    timestamps = [point["timestamp"] for point in points]
    if len(set(timestamps)) != len(timestamps):
        raise ValueError(f"{label} timestamps must be unique")
    intervals = [(timestamps[index + 1] - timestamps[index]).total_seconds() / 3600 for index in range(len(points) - 1)]
    if any(value <= 0 for value in intervals):
        raise ValueError(f"{label} timestamps must be strictly increasing")
    cadence = float(statistics.median_low(intervals))
    if cadence > 24:
        raise ValueError(f"{label} median interval must not exceed 24 hours")
    gap_limit = max(cadence * 1.5, cadence + 1 / 60)
    durations = [value if value <= gap_limit else 0.0 for value in intervals] + [cadence]
    analyzed_hours = sum(durations)
    if analyzed_hours <= 0:
        raise ValueError(f"{label} has no analyzable interval coverage")
    explicit_days = period.get("days")
    days = _number(explicit_days, f"{label}.days") if explicit_days is not None else analyzed_hours / 24
    if days <= 0:
        raise ValueError(f"{label}.days must be greater than zero")
    energy = {
        field.replace("_w", "_kwh"): sum(point[field] * duration for point, duration in zip(points, durations)) / 1000
        for field in POWER_FIELDS
    }
    cost = sum(
        point["grid_import_w"] * duration / 1000 * point["tariff_per_kwh"]
        for point, duration in zip(points, durations)
        if point["tariff_per_kwh"] is not None
    )
    tariff_hours = sum(duration for point, duration in zip(points, durations) if point["tariff_per_kwh"] is not None)
    load_values = [point["load_w"] for point in points if "load_w" in point["present"]]
    if not load_values:
        load_values = [0.0]
    gaps = sum(value > gap_limit for value in intervals)
    return {
        "energy": energy,
        "peak_load_w": max(load_values),
        "base_load_p10_w": _percentile(load_values, 0.1),
        "grid_import_cost": cost,
        "days": days,
        "evidence": {
            "start": timestamps[0].isoformat(), "end": timestamps[-1].isoformat(),
            "sample_count": len(points), "analyzed_hours": analyzed_hours,
            "median_interval_minutes": cadence * 60, "gap_count": gaps,
            "channel_coverage_ratio": {field: coverage[field] / len(points) for field in POWER_FIELDS},
            "tariff_coverage_ratio": tariff_hours / analyzed_hours,
            "normalization_days_source": "explicit" if explicit_days is not None else "analyzed_hours_divided_by_24",
            "tariff_sample_count": tariff_count,
        },
    }


def _change(baseline: float, comparison: float, unit: str, normalized: bool) -> dict[str, Any]:
    difference = comparison - baseline
    return {
        "baseline": round(baseline, 6),
        "comparison": round(comparison, 6),
        "absolute_change": round(difference, 6),
        "percent_change": None if baseline == 0 else round(difference / baseline * 100, 6),
        "unit": unit,
        "normalized_by_days": normalized,
    }


def compare_periods(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("input must be an object")
    baseline = summarize_period(payload.get("baseline"), "baseline")
    comparison = summarize_period(payload.get("comparison"), "comparison")
    normalize = payload.get("normalize_by_days", True)
    if not isinstance(normalize, bool):
        raise ValueError("normalize_by_days must be boolean")
    energy_changes: dict[str, Any] = {}
    for metric in sorted(baseline["energy"]):
        left = baseline["energy"][metric]
        right = comparison["energy"][metric]
        if normalize:
            left /= baseline["days"]
            right /= comparison["days"]
        name = f"{metric}_per_day" if normalize else metric
        energy_changes[name] = _change(left, right, "kWh/day" if normalize else "kWh", normalize)
    baseline_cost = baseline["grid_import_cost"] / baseline["days"] if normalize else baseline["grid_import_cost"]
    comparison_cost = comparison["grid_import_cost"] / comparison["days"] if normalize else comparison["grid_import_cost"]
    return {
        "status": "ok",
        "normalization": {
            "enabled": normalize,
            "basis": "analyzed_days",
            "baseline_days": round(baseline["days"], 6),
            "comparison_days": round(comparison["days"], 6),
        },
        "changes": {
            "energy": energy_changes,
            "peak_load_w": _change(baseline["peak_load_w"], comparison["peak_load_w"], "W", False),
            "base_load_p10_w": _change(baseline["base_load_p10_w"], comparison["base_load_p10_w"], "W", False),
            "grid_import_cost_per_day" if normalize else "grid_import_cost": _change(
                baseline_cost, comparison_cost, "currency/day" if normalize else "currency", normalize
            ),
        },
        "evidence": {
            "tier": 1,
            "method": "deterministic_interval_comparison",
            "baseline": _rounded_evidence(baseline["evidence"]),
            "comparison": _rounded_evidence(comparison["evidence"]),
            "interpretation": "positive changes mean the comparison period is higher",
        },
    }


def _rounded_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in evidence.items():
        if isinstance(value, float):
            result[key] = round(value, 6)
        elif isinstance(value, dict):
            result[key] = {nested_key: round(nested_value, 6) for nested_key, nested_value in value.items()}
        else:
            result[key] = value
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="输入 JSON 文件")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    args = parser.parse_args()
    try:
        result = compare_periods(json.loads(args.input.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        result = {"status": "error", "error": str(exc)}
        code = 1
    else:
        code = 0
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
