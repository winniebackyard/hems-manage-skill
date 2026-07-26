#!/usr/bin/env python3
"""Detect deterministic household-energy anomalies in interval measurements."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections.abc import Callable
from datetime import datetime, timedelta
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
EPSILON = 1e-9
DEFAULT_THRESHOLDS: dict[str, float] = {
    "night_start_hour": 0,
    "night_end_hour": 5,
    "night_baseload_drift_pct": 30,
    "night_baseload_drift_min_w": 50,
    "sustained_high_load_w": 3000,
    "sustained_high_load_minutes": 120,
    "sensor_freeze_minutes": 180,
    "sensor_freeze_epsilon_w": 0.01,
    "daylight_start_hour": 9,
    "daylight_end_hour": 16,
    "pv_zero_epsilon_w": 1,
    "pv_zero_minutes": 120,
    "pv_clipping_min_w": 500,
    "pv_clipping_tolerance_pct": 1,
    "pv_clipping_minutes": 60,
    "pv_clipping_min_samples": 3,
    "flow_residual_abs_w": 100,
    "flow_residual_pct_load": 5,
    "flow_residual_minutes": 30,
    "rolling_spike_window_samples": 30,
    "rolling_spike_min_samples": 10,
    "rolling_spike_max_z_score": 5,
    "rolling_spike_min_step_w": 1000,
    "rolling_spike_step_confirmation_samples": 3,
}


def _number(value: Any, label: str, *, non_negative: bool = True) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be numeric")  # noqa: TRY004
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be numeric") from exc
    if not math.isfinite(result) or (non_negative and result < 0):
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


def _parse_points(raw_points: Any, label: str = "points") -> tuple[list[dict[str, Any]], float]:
    if not isinstance(raw_points, list) or len(raw_points) < 2:
        raise ValueError(f"{label} must contain at least two interval measurements")
    points: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_points):
        if not isinstance(raw, dict):
            raise ValueError(  # noqa: TRY004
                f"{label}[{index}] must be an object"
            )
        point: dict[str, Any] = {"timestamp": _timestamp(raw.get("timestamp")), "present": set()}
        for field in POWER_FIELDS:
            if field in raw and raw[field] is not None:
                point[field] = _number(raw[field], f"{label}[{index}].{field}")
                point["present"].add(field)
            else:
                point[field] = 0.0
        points.append(point)
    points.sort(key=lambda item: item["timestamp"])
    timestamps = [point["timestamp"] for point in points]
    if len(set(timestamps)) != len(timestamps):
        raise ValueError(f"{label} timestamps must be unique")
    intervals = [
        (timestamps[index + 1] - timestamps[index]).total_seconds() / 60
        for index in range(len(points) - 1)
    ]
    if any(value <= 0 for value in intervals):
        raise ValueError(f"{label} timestamps must be strictly increasing")
    cadence = float(statistics.median_low(intervals))
    if cadence > 1440:
        raise ValueError(f"{label} median interval must not exceed 24 hours")
    for index, point in enumerate(points):
        point["duration_minutes"] = cadence if index == len(points) - 1 else intervals[index]
    return points, cadence


def _thresholds(raw: Any) -> dict[str, float]:
    if raw is None:
        return dict(DEFAULT_THRESHOLDS)
    if not isinstance(raw, dict):
        raise ValueError("thresholds must be an object")  # noqa: TRY004
    unknown = sorted(set(raw) - set(DEFAULT_THRESHOLDS))
    if unknown:
        raise ValueError(f"unknown thresholds: {', '.join(unknown)}")
    result = dict(DEFAULT_THRESHOLDS)
    for key, value in raw.items():
        result[key] = _number(value, f"thresholds.{key}")
    for key in ("night_start_hour", "night_end_hour", "daylight_start_hour", "daylight_end_hour"):
        if result[key] > 24:
            raise ValueError(f"thresholds.{key} must be between 0 and 24")
    if result["night_start_hour"] >= result["night_end_hour"]:
        raise ValueError("night_start_hour must be before night_end_hour")
    if result["daylight_start_hour"] >= result["daylight_end_hour"]:
        raise ValueError("daylight_start_hour must be before daylight_end_hour")
    for key in (
        "rolling_spike_window_samples",
        "rolling_spike_min_samples",
        "rolling_spike_step_confirmation_samples",
    ):
        if result[key] < 2 or not result[key].is_integer():
            raise ValueError(f"thresholds.{key} must be an integer >= 2")
    if (
        result["rolling_spike_min_samples"]
        > result["rolling_spike_window_samples"]
    ):
        raise ValueError(
            "rolling_spike_min_samples must not exceed "
            "rolling_spike_window_samples"
        )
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


def _runs(
    points: list[dict[str, Any]],
    predicate: Callable[[dict[str, Any]], bool],
    cadence: float,
) -> list[list[dict[str, Any]]]:
    result: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for point in points:
        contiguous = not current or (
            (point["timestamp"] - current[-1]["timestamp"]).total_seconds() / 60
            <= max(cadence * 1.5, cadence + 1)
        )
        if predicate(point) and contiguous:
            current.append(point)
        elif predicate(point):
            if current:
                result.append(current)
            current = [point]
        else:
            if current:
                result.append(current)
            current = []
    if current:
        result.append(current)
    return result


def _duration(run: list[dict[str, Any]], cadence: float) -> float:
    return sum(min(point["duration_minutes"], cadence * 1.5) for point in run)


def _event(code: str, run: list[dict[str, Any]], cadence: float, evidence: dict[str, Any]) -> dict[str, Any]:
    duration = _duration(run, cadence)
    return {
        "code": code,
        "severity": "warning",
        "start": run[0]["timestamp"].isoformat(),
        "end": (run[-1]["timestamp"] + timedelta(minutes=min(run[-1]["duration_minutes"], cadence))).isoformat(),
        "duration_minutes": round(duration, 6),
        "evidence": evidence,
    }


def _night_values(points: list[dict[str, Any]], thresholds: dict[str, float]) -> dict[Any, list[float]]:
    grouped: dict[Any, list[float]] = {}
    for point in points:
        hour = point["timestamp"].hour + point["timestamp"].minute / 60
        if (
            thresholds["night_start_hour"] <= hour < thresholds["night_end_hour"]
            and "load_w" in point["present"]
        ):
            grouped.setdefault(point["timestamp"].date(), []).append(point["load_w"])
    return grouped


def detect_anomalies(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("input must be an object")  # noqa: TRY004
    points, cadence = _parse_points(payload.get("points"))
    thresholds = _thresholds(payload.get("thresholds"))
    anomalies: list[dict[str, Any]] = []
    checks: dict[str, dict[str, Any]] = {}

    high_runs = _runs(
        points,
        lambda point: "load_w" in point["present"]
        and point["load_w"] >= thresholds["sustained_high_load_w"],
        cadence,
    )
    for run in high_runs:
        if _duration(run, cadence) >= thresholds["sustained_high_load_minutes"]:
            anomalies.append(_event("sustained_high_load", run, cadence, {
                "threshold_w": thresholds["sustained_high_load_w"],
                "minimum_duration_minutes": thresholds["sustained_high_load_minutes"],
                "maximum_load_w": round(max(point["load_w"] for point in run), 6),
                "sample_count": len(run),
            }))
    checks["sustained_high_load"] = {"status": "evaluated", "candidate_runs": len(high_runs)}

    frozen_fields: list[str] = []
    for field in POWER_FIELDS:
        field_points = [point for point in points if field in point["present"]]
        if len(field_points) < 2:
            continue
        frozen_fields.append(field)
        current: list[dict[str, Any]] = [field_points[0]]
        for point in field_points[1:]:
            gap = (point["timestamp"] - current[-1]["timestamp"]).total_seconds() / 60
            if gap <= max(cadence * 1.5, cadence + 1) and abs(point[field] - current[-1][field]) <= thresholds["sensor_freeze_epsilon_w"]:
                current.append(point)
            else:
                if len(current) >= 2 and _duration(current, cadence) >= thresholds["sensor_freeze_minutes"]:
                    anomalies.append(_event("sensor_freeze", current, cadence, {
                        "field": field,
                        "constant_value_w": round(statistics.mean(item[field] for item in current), 6),
                        "epsilon_w": thresholds["sensor_freeze_epsilon_w"],
                        "sample_count": len(current),
                    }))
                current = [point]
        if len(current) >= 2 and _duration(current, cadence) >= thresholds["sensor_freeze_minutes"]:
            anomalies.append(_event("sensor_freeze", current, cadence, {
                "field": field,
                "constant_value_w": round(statistics.mean(item[field] for item in current), 6),
                "epsilon_w": thresholds["sensor_freeze_epsilon_w"],
                "sample_count": len(current),
            }))
    checks["sensor_freeze"] = {"status": "evaluated" if frozen_fields else "not_evaluated", "fields": frozen_fields}

    spike_fields = []
    spike_count = 0
    gap_reset_count = 0
    step_baseline_reset_count = 0
    window_size = int(thresholds["rolling_spike_window_samples"])
    min_samples = int(thresholds["rolling_spike_min_samples"])
    step_confirmation_samples = int(
        thresholds["rolling_spike_step_confirmation_samples"]
    )
    for field in POWER_FIELDS:
        field_points = [
            point for point in points if field in point["present"]
        ]
        if len(field_points) < min_samples + 1:
            continue
        spike_fields.append(field)
        accepted_history: list[tuple[datetime, float]] = []
        pending_step: list[tuple[datetime, float]] = []
        for point in field_points:
            value = point[field]
            timestamp = point["timestamp"]
            latest_timestamp = (
                pending_step[-1][0]
                if pending_step
                else accepted_history[-1][0]
                if accepted_history
                else None
            )
            if (
                latest_timestamp is not None
                and (timestamp - latest_timestamp).total_seconds() / 60
                > cadence * 1.5
            ):
                accepted_history.clear()
                pending_step.clear()
                gap_reset_count += 1
            history = [
                item[1] for item in accepted_history[-window_size:]
            ]
            is_candidate = False
            median = None
            mad = None
            modified_z = None
            if len(history) >= min_samples:
                median = statistics.median(history)
                step = value - median
                if step >= thresholds["rolling_spike_min_step_w"]:
                    deviations = [
                        abs(item - median) for item in history
                    ]
                    mad = statistics.median(deviations)
                    if mad <= EPSILON:
                        is_candidate = True
                    else:
                        modified_z = 0.6745 * step / mad
                        is_candidate = (
                            modified_z
                            > thresholds["rolling_spike_max_z_score"]
                        )
            if is_candidate:
                same_step_tolerance = max(
                    thresholds["rolling_spike_min_step_w"] * 0.1,
                    thresholds["sensor_freeze_epsilon_w"],
                )
                continues_step = (
                    bool(pending_step)
                    and (
                        timestamp - pending_step[-1][0]
                    ).total_seconds()
                    / 60
                    <= cadence * 1.5
                    and abs(
                        value
                        - statistics.median(
                            item[1] for item in pending_step
                        )
                    )
                    <= same_step_tolerance
                )
                if continues_step:
                    pending_step.append((timestamp, value))
                else:
                    pending_step = [(timestamp, value)]
                    spike_count += 1
                    anomalies.append(
                        _event(
                            "rolling_upward_spike_candidate",
                            [point],
                            cadence,
                            {
                                "field": field,
                                "value_w": round(value, 6),
                                "rolling_median_w": round(
                                    float(median),
                                    6,
                                ),
                                "rolling_mad_w": round(float(mad), 6),
                                "modified_z_score": (
                                    None
                                    if modified_z is None
                                    else round(modified_z, 6)
                                ),
                                "minimum_step_w": thresholds[
                                    "rolling_spike_min_step_w"
                                ],
                                "window_sample_count": len(history),
                                "classification": (
                                    "candidate_not_filter"
                                ),
                            },
                        )
                    )
                if len(pending_step) >= step_confirmation_samples:
                    accepted_history = pending_step[-window_size:]
                    pending_step = []
                    step_baseline_reset_count += 1
                continue
            pending_step.clear()
            accepted_history.append((timestamp, value))
    checks["rolling_upward_spike_candidate"] = {
        "status": "evaluated" if spike_fields else "not_evaluated",
        "fields": spike_fields,
        "candidate_count": spike_count,
        "data_modified": False,
        "time_gap_reset_count": gap_reset_count,
        "step_baseline_reset_count": step_baseline_reset_count,
    }

    def daylight(point):
        return (
            thresholds["daylight_start_hour"]
            <= point["timestamp"].hour + point["timestamp"].minute / 60
            < thresholds["daylight_end_hour"]
        )
    pv_zero_runs = _runs(points, lambda point: daylight(point) and "pv_w" in point["present"] and point["pv_w"] <= thresholds["pv_zero_epsilon_w"], cadence)
    for run in pv_zero_runs:
        if _duration(run, cadence) >= thresholds["pv_zero_minutes"]:
            anomalies.append(_event("pv_daytime_zero", run, cadence, {
                "zero_epsilon_w": thresholds["pv_zero_epsilon_w"],
                "daylight_hours": [thresholds["daylight_start_hour"], thresholds["daylight_end_hour"]],
                "sample_count": len(run),
            }))
    checks["pv_daytime_zero"] = {"status": "evaluated" if any("pv_w" in p["present"] for p in points) else "not_evaluated"}

    clipping_days = 0
    for day in sorted({point["timestamp"].date() for point in points}):
        day_points = [point for point in points if point["timestamp"].date() == day and daylight(point) and "pv_w" in point["present"]]
        if not day_points:
            continue
        daily_max = max(point["pv_w"] for point in day_points)
        if daily_max < thresholds["pv_clipping_min_w"]:
            continue
        clipping_days += 1
        floor = daily_max * (1 - thresholds["pv_clipping_tolerance_pct"] / 100)
        for run in _runs(
            day_points,
            lambda point, floor=floor: point["pv_w"] >= floor,
            cadence,
        ):
            if len(run) >= thresholds["pv_clipping_min_samples"] and _duration(run, cadence) >= thresholds["pv_clipping_minutes"]:
                anomalies.append(_event("pv_clipping_candidate", run, cadence, {
                    "daily_max_w": round(daily_max, 6),
                    "plateau_floor_w": round(floor, 6),
                    "tolerance_pct": thresholds["pv_clipping_tolerance_pct"],
                    "sample_count": len(run),
                    "classification": "candidate_not_diagnosis",
                }))
    checks["pv_clipping_candidate"] = {"status": "evaluated" if clipping_days else "not_evaluated", "eligible_days": clipping_days}

    residual_fields = set(POWER_FIELDS)
    residual_runs = _runs(points, lambda point: residual_fields.issubset(point["present"]) and abs(
        point["pv_w"] + point["grid_import_w"] + point["battery_discharge_w"]
        - point["load_w"] - point["grid_export_w"] - point["battery_charge_w"]
    ) > max(thresholds["flow_residual_abs_w"], point["load_w"] * thresholds["flow_residual_pct_load"] / 100), cadence)
    for run in residual_runs:
        if _duration(run, cadence) >= thresholds["flow_residual_minutes"]:
            residuals = [
                point["pv_w"] + point["grid_import_w"] + point["battery_discharge_w"]
                - point["load_w"] - point["grid_export_w"] - point["battery_charge_w"]
                for point in run
            ]
            anomalies.append(_event("energy_flow_residual", run, cadence, {
                "absolute_threshold_w": thresholds["flow_residual_abs_w"],
                "load_relative_threshold_pct": thresholds["flow_residual_pct_load"],
                "maximum_absolute_residual_w": round(max(abs(value) for value in residuals), 6),
                "mean_signed_residual_w": round(statistics.mean(residuals), 6),
                "sample_count": len(run),
            }))
    complete_flow_points = sum(residual_fields.issubset(point["present"]) for point in points)
    checks["energy_flow_residual"] = {"status": "evaluated" if complete_flow_points else "not_evaluated", "complete_sample_count": complete_flow_points}

    current_nights = _night_values(points, thresholds)
    baseline_raw = payload.get("baseline_points")
    baseline_mode = "explicit"
    if baseline_raw is not None:
        baseline_points, _ = _parse_points(baseline_raw, "baseline_points")
        baseline_nights = _night_values(baseline_points, thresholds)
    else:
        dates = sorted(current_nights)
        split = len(dates) // 2
        baseline_nights = {day: current_nights[day] for day in dates[:split]}
        current_nights = {day: current_nights[day] for day in dates[split:]}
        baseline_mode = "chronological_split"
    if baseline_nights and current_nights:
        baseline_bases = [_percentile(values, 0.1) for values in baseline_nights.values()]
        current_bases = [_percentile(values, 0.1) for values in current_nights.values()]
        baseline_base = statistics.median(baseline_bases)
        current_base = statistics.median(current_bases)
        drift_w = current_base - baseline_base
        drift_pct = drift_w / baseline_base * 100 if baseline_base else None
        triggered = drift_w >= thresholds["night_baseload_drift_min_w"] and (
            drift_pct is None or drift_pct >= thresholds["night_baseload_drift_pct"]
        )
        if triggered:
            selected = [point for point in points if point["timestamp"].date() in current_nights and thresholds["night_start_hour"] <= point["timestamp"].hour + point["timestamp"].minute / 60 < thresholds["night_end_hour"]]
            anomalies.append(_event("night_baseload_drift", selected, cadence, {
                "baseline_p10_median_w": round(baseline_base, 6),
                "current_p10_median_w": round(current_base, 6),
                "absolute_change_w": round(drift_w, 6),
                "percent_change": None if drift_pct is None else round(drift_pct, 6),
                "baseline_nights": len(baseline_nights),
                "current_nights": len(current_nights),
                "baseline_mode": baseline_mode,
            }))
        checks["night_baseload_drift"] = {"status": "evaluated", "baseline_mode": baseline_mode, "triggered": triggered}
    else:
        checks["night_baseload_drift"] = {"status": "not_evaluated", "reason": "requires_baseline_and_current_night_samples", "baseline_mode": baseline_mode}

    anomalies.sort(key=lambda item: (item["start"], item["code"]))
    coverage = {
        field: round(sum(field in point["present"] for point in points) / len(points), 6)
        for field in POWER_FIELDS
    }
    return {
        "status": "ok",
        "summary": {"anomaly_count": len(anomalies), "codes": sorted({item["code"] for item in anomalies})},
        "period": {"start": points[0]["timestamp"].isoformat(), "end": points[-1]["timestamp"].isoformat(), "sample_count": len(points), "median_interval_minutes": round(cadence, 6)},
        "thresholds": {key: round(value, 6) for key, value in thresholds.items()},
        "anomalies": anomalies,
        "checks": checks,
        "evidence": {"tier": 1, "method": "deterministic_rule_evaluation", "channel_coverage_ratio": coverage},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="输入 JSON 文件")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    args = parser.parse_args()
    try:
        result = detect_anomalies(json.loads(args.input.read_text(encoding="utf-8")))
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
