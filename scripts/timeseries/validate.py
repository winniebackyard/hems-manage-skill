#!/usr/bin/env python3
"""Validate interval power time series without converting missing values to zero."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any


POWER_FIELDS = (
    "pv_w",
    "battery_discharge_w",
    "grid_import_w",
    "load_w",
    "battery_charge_w",
    "grid_export_w",
)
MUTUALLY_EXCLUSIVE_PAIRS = (
    ("grid_import_w", "grid_export_w"),
    ("battery_charge_w", "battery_discharge_w"),
)


def _timestamp(value: Any, index: int) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"points[{index}].timestamp must be a non-empty ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"points[{index}].timestamp is invalid: {value}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"points[{index}].timestamp must include a UTC offset")
    return parsed


def _positive_number(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be finite and greater than zero")
    return number


def _measurement(value: Any) -> tuple[str, float | None]:
    if value is None:
        return "missing", None
    if isinstance(value, bool):
        return "invalid", None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "invalid", None
    if not math.isfinite(number):
        return "invalid", None
    return ("zero" if number == 0 else "present"), number


def _prepare_timeseries(payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(payload, dict):
        raise ValueError("input must be a JSON object")
    raw_points = payload.get("points")
    if not isinstance(raw_points, list) or not raw_points:
        raise ValueError("points must be a non-empty array")

    tolerance_ratio = _positive_number(
        payload.get("interval_tolerance_ratio", 0.05), "interval_tolerance_ratio"
    )
    if tolerance_ratio >= 1:
        raise ValueError("interval_tolerance_ratio must be less than one")

    points: list[dict[str, Any]] = []
    field_counts = {
        field: {"present": 0, "zero": 0, "missing": 0, "invalid": 0}
        for field in POWER_FIELDS
    }
    for index, raw in enumerate(raw_points):
        if not isinstance(raw, dict):
            raise ValueError(f"points[{index}] must be an object")
        timestamp = _timestamp(raw.get("timestamp"), index)
        point: dict[str, Any] = {
            "timestamp": timestamp,
            "timestamp_text": timestamp.isoformat(),
            "input_index": index,
            "values": {},
            "states": {},
        }
        for field in POWER_FIELDS:
            state, number = _measurement(raw.get(field) if field in raw else None)
            field_counts[field][state] += 1
            point["states"][field] = state
            point["values"][field] = number
        points.append(point)

    original_timestamps = [point["timestamp"] for point in points]
    is_sorted = all(
        original_timestamps[index] <= original_timestamps[index + 1]
        for index in range(len(original_timestamps) - 1)
    )
    points.sort(key=lambda point: (point["timestamp"], point["input_index"]))

    timestamp_counts: dict[datetime, int] = {}
    for point in points:
        timestamp_counts[point["timestamp"]] = timestamp_counts.get(point["timestamp"], 0) + 1
    duplicate_values = {
        timestamp for timestamp, count in timestamp_counts.items() if count > 1
    }
    duplicate_timestamps = [timestamp.isoformat() for timestamp in sorted(duplicate_values)]

    positive_deltas = [
        (points[index + 1]["timestamp"] - points[index]["timestamp"]).total_seconds()
        for index in range(len(points) - 1)
        if points[index + 1]["timestamp"] > points[index]["timestamp"]
    ]
    configured_interval = payload.get("expected_interval_minutes")
    if configured_interval is not None:
        expected_seconds = _positive_number(
            configured_interval, "expected_interval_minutes"
        ) * 60
        interval_source = "configured"
    elif positive_deltas:
        expected_seconds = statistics.median_low(positive_deltas)
        interval_source = "inferred"
    else:
        expected_seconds = None
        interval_source = None
    tolerance_seconds = (
        max(1.0, expected_seconds * tolerance_ratio)
        if expected_seconds is not None
        else None
    )

    sign_conflicts: list[dict[str, Any]] = []
    conflict_indexes: set[int] = set()
    for point in points:
        negative_fields = [
            field
            for field in POWER_FIELDS
            if point["values"][field] is not None and point["values"][field] < 0
        ]
        if negative_fields:
            conflict_indexes.add(point["input_index"])
            sign_conflicts.append(
                {
                    "timestamp": point["timestamp_text"],
                    "type": "negative_directional_value",
                    "fields": negative_fields,
                }
            )
        for first, second in MUTUALLY_EXCLUSIVE_PAIRS:
            first_value = point["values"][first]
            second_value = point["values"][second]
            if first_value is not None and second_value is not None and first_value > 0 and second_value > 0:
                conflict_indexes.add(point["input_index"])
                sign_conflicts.append(
                    {
                        "timestamp": point["timestamp_text"],
                        "type": "simultaneous_opposing_flows",
                        "fields": [first, second],
                    }
                )

    intervals: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    valid_cadence_count = 0
    reconciliation_valid_count = 0
    for index in range(len(points) - 1):
        start = points[index]
        end = points[index + 1]
        seconds = (end["timestamp"] - start["timestamp"]).total_seconds()
        missing_fields = [
            field for field in POWER_FIELDS if start["states"][field] == "missing"
        ]
        invalid_fields = [
            field for field in POWER_FIELDS if start["states"][field] == "invalid"
        ]
        if start["timestamp"] in duplicate_values or end["timestamp"] in duplicate_values:
            cadence_status = "duplicate_endpoint"
        elif expected_seconds is None:
            cadence_status = "unknown_interval"
        elif seconds > expected_seconds + tolerance_seconds:
            cadence_status = "gap"
        elif abs(seconds - expected_seconds) > tolerance_seconds:
            cadence_status = "irregular"
        else:
            cadence_status = "valid"
            valid_cadence_count += 1
        is_complete = not missing_fields and not invalid_fields
        is_reconciliation_valid = (
            cadence_status == "valid"
            and is_complete
            and start["input_index"] not in conflict_indexes
        )
        if is_reconciliation_valid:
            reconciliation_valid_count += 1
        item = {
            "start": start["timestamp_text"],
            "end": end["timestamp_text"],
            "minutes": round(seconds / 60, 6),
            "cadence_status": cadence_status,
            "missing_fields": missing_fields,
            "invalid_fields": invalid_fields,
            "valid_for_reconciliation": is_reconciliation_valid,
        }
        intervals.append(item)
        if cadence_status == "gap":
            gaps.append({key: item[key] for key in ("start", "end", "minutes")})

    sample_count = len(points)
    coverage = {}
    for field, counts in field_counts.items():
        valid_count = counts["present"] + counts["zero"]
        coverage[field] = {
            **counts,
            "coverage_ratio": round(valid_count / sample_count, 6),
        }

    issues: list[str] = []
    if not is_sorted:
        issues.append("timestamps_not_sorted")
    if duplicate_timestamps:
        issues.append("duplicate_timestamps")
    if gaps:
        issues.append("measurement_gaps")
    if any(item["cadence_status"] == "irregular" for item in intervals):
        issues.append("unexpected_intervals")
    if any(stats["missing"] for stats in field_counts.values()):
        issues.append("missing_values")
    if any(stats["invalid"] for stats in field_counts.values()):
        issues.append("invalid_values")
    if sign_conflicts:
        issues.append("sign_conflicts")

    report = {
        "sample_count": sample_count,
        "is_sorted": is_sorted,
        "duplicate_timestamps": duplicate_timestamps,
        "expected_interval_minutes": (
            round(expected_seconds / 60, 6) if expected_seconds is not None else None
        ),
        "expected_interval_source": interval_source,
        "interval_tolerance_ratio": tolerance_ratio,
        "interval_quality": {
            "candidate_count": len(intervals),
            "valid_cadence_count": valid_cadence_count,
            "valid_reconciliation_count": reconciliation_valid_count,
            "gap_count": len(gaps),
        },
        "gaps": gaps,
        "field_coverage": coverage,
        "sign_conflicts": sign_conflicts,
        "intervals": intervals,
        "issues": issues,
        "valid": not issues,
    }
    return report, points


def validate_timeseries(payload: dict[str, Any]) -> dict[str, Any]:
    """Return structural, cadence, coverage, and sign-quality checks."""
    report, _ = _prepare_timeseries(payload)
    return report


def _write_result(result: dict[str, Any], output: Path | None) -> None:
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="输入 JSON 文件")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        result = {"status": "ok", **validate_timeseries(payload)}
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        _write_result({"status": "error", "error": str(exc)}, args.output)
        return 1
    _write_result(result, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
