#!/usr/bin/env python3
"""Validate interval power time series without hiding missing measurements."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any


INPUT_SCHEMA_VERSION = "hems-timeseries-v1"
OUTPUT_SCHEMA_VERSION = "hems-timeseries-validation-v1"
INTERVAL_SEMANTICS = "left_endpoint_average"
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
ROOT_FIELDS = {
    "schema_version",
    "interval_semantics",
    "points",
    "period_end",
    "expected_interval_minutes",
    "interval_tolerance_ratio",
    "flow_deadband_w",
    "site_capabilities",
    "tariff_per_kwh",
    "provenance",
}
POINT_FIELDS = {"timestamp", "tariff_per_kwh", *POWER_FIELDS}
CAPABILITY_VALUES = {
    "pv": {"installed", "absent", "unknown"},
    "battery": {"installed", "absent", "unknown"},
    "grid_export": {"metered", "unmetered", "not_applicable", "unknown"},
}
DEFAULT_CAPABILITIES = {
    "pv": "unknown",
    "battery": "unknown",
    "grid_export": "unknown",
}
USABLE_STATES = {"present", "zero", "not_applicable"}
PROVENANCE_FIELDS = {
    "adapter_schema_version",
    "source_type",
    "source_id",
    "source_name",
    "record_counts",
    "channel_mappings",
    "quality",
    "transformations",
    "warnings",
    "validation_summary",
}


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ValueError(f"{path} contains unknown field(s): {', '.join(unknown)}")


def _timestamp(value: Any, path: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path} must be a non-empty ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{path} is invalid: {value}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{path} must include a UTC offset")
    return parsed


def _number(value: Any, name: str, *, minimum: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(number) or number < minimum:
        raise ValueError(f"{name} must be finite and >= {minimum}")
    return number


def _positive_number(value: Any, name: str) -> float:
    number = _number(value, name, minimum=0.0)
    if number == 0:
        raise ValueError(f"{name} must be greater than zero")
    return number


def _measurement(value: Any, *, not_applicable: bool) -> tuple[str, float | None]:
    if value is None:
        return ("not_applicable", 0.0) if not_applicable else ("missing", None)
    if isinstance(value, bool):
        return "invalid", None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "invalid", None
    if not math.isfinite(number):
        return "invalid", None
    return ("zero" if number == 0 else "present"), number


def _capabilities(raw: Any) -> dict[str, str]:
    if raw is None:
        return dict(DEFAULT_CAPABILITIES)
    if not isinstance(raw, dict):
        raise ValueError("site_capabilities must be an object")
    _reject_unknown(raw, set(CAPABILITY_VALUES), "site_capabilities")
    result = dict(DEFAULT_CAPABILITIES)
    for name, value in raw.items():
        if value not in CAPABILITY_VALUES[name]:
            allowed = ", ".join(sorted(CAPABILITY_VALUES[name]))
            raise ValueError(f"site_capabilities.{name} must be one of: {allowed}")
        result[name] = value
    return result


def _provenance(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("provenance must be an object")
    _reject_unknown(raw, PROVENANCE_FIELDS, "provenance")
    for field in ("adapter_schema_version", "source_type", "source_id"):
        value = raw.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"provenance.{field} must be a non-empty string")
    for field in ("record_counts", "channel_mappings", "quality"):
        if field in raw and not isinstance(raw[field], dict):
            raise ValueError(f"provenance.{field} must be an object")
    for field in ("transformations", "warnings"):
        if field in raw and not isinstance(raw[field], list):
            raise ValueError(f"provenance.{field} must be an array")
    if "validation_summary" in raw and not isinstance(raw["validation_summary"], dict):
        raise ValueError("provenance.validation_summary must be an object")
    return raw


def _not_applicable(field: str, capabilities: dict[str, str]) -> bool:
    if field == "pv_w":
        return capabilities["pv"] == "absent"
    if field in {"battery_charge_w", "battery_discharge_w"}:
        return capabilities["battery"] == "absent"
    if field == "grid_export_w":
        return capabilities["grid_export"] == "not_applicable"
    return False


def _readiness(
    report: dict[str, Any], points: list[dict[str, Any]], expected_seconds: float | None
) -> dict[str, dict[str, Any]]:
    intervals = report["intervals"]
    cadence_valid = [item for item in intervals if item["cadence_status"] == "valid"]

    def result(ready: bool, reasons: list[str]) -> dict[str, Any]:
        return {"ready": ready, "reasons": reasons}

    analysis_reasons = []
    if not intervals:
        analysis_reasons.append("no_intervals")
    if any(not item["valid_for_analysis"] for item in intervals):
        analysis_reasons.append("one_or_more_intervals_are_not_analysis_ready")

    reconciliation_reasons = []
    if not intervals:
        reconciliation_reasons.append("no_intervals")
    if any(not item["valid_for_reconciliation"] for item in intervals):
        reconciliation_reasons.append("one_or_more_intervals_are_not_reconciliation_ready")

    billing_reasons = []
    if not intervals:
        billing_reasons.append("no_intervals")
    if len(cadence_valid) != len(intervals):
        billing_reasons.append("cadence_is_not_complete")
    if any(
        points[item["start_index"]]["states"]["grid_import_w"] not in USABLE_STATES
        for item in cadence_valid
    ):
        billing_reasons.append("grid_import_measurements_are_incomplete")

    forecast_reasons = []
    if len(points) < 168:
        forecast_reasons.append("requires_at_least_168_history_points")
    if expected_seconds is None or abs(expected_seconds - 3600) > 1:
        forecast_reasons.append("requires_hourly_cadence")
    if report["interval_quality"]["gap_count"] or report["duplicate_timestamps"]:
        forecast_reasons.append("history_is_not_contiguous")
    if report["field_coverage"]["load_w"]["measured_ratio"] < 1:
        forecast_reasons.append("load_measurements_are_incomplete")

    optimization_reasons = []
    if len(cadence_valid) < 24:
        optimization_reasons.append("requires_24_valid_intervals")
    if expected_seconds is None or abs(expected_seconds - 3600) > 1:
        optimization_reasons.append("requires_hourly_cadence")
    for field in ("load_w", "pv_w"):
        if any(
            points[item["start_index"]]["states"][field] not in USABLE_STATES
            for item in cadence_valid[:24]
        ):
            optimization_reasons.append(f"{field}_measurements_are_incomplete")

    return {
        "analysis": result(not analysis_reasons, analysis_reasons),
        "reconciliation": result(not reconciliation_reasons, reconciliation_reasons),
        "billing": result(not billing_reasons, billing_reasons),
        "load_forecast_history": result(not forecast_reasons, forecast_reasons),
        "optimization": result(not optimization_reasons, optimization_reasons),
    }


def _prepare_timeseries(payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(payload, dict):
        raise ValueError("input must be a JSON object")
    _reject_unknown(payload, ROOT_FIELDS, "input")

    input_schema = payload.get("schema_version", INPUT_SCHEMA_VERSION)
    if input_schema != INPUT_SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {INPUT_SCHEMA_VERSION}")
    interval_semantics = payload.get("interval_semantics", INTERVAL_SEMANTICS)
    if interval_semantics != INTERVAL_SEMANTICS:
        raise ValueError(f"interval_semantics must be {INTERVAL_SEMANTICS}")

    raw_points = payload.get("points")
    if not isinstance(raw_points, list) or not raw_points:
        raise ValueError("points must be a non-empty array")
    capabilities = _capabilities(payload.get("site_capabilities"))
    provenance = _provenance(payload.get("provenance"))
    tolerance_ratio = _positive_number(
        payload.get("interval_tolerance_ratio", 0.05), "interval_tolerance_ratio"
    )
    if tolerance_ratio >= 1:
        raise ValueError("interval_tolerance_ratio must be less than one")
    flow_deadband_w = _number(
        payload.get("flow_deadband_w", 0), "flow_deadband_w", minimum=0.0
    )
    root_tariff = payload.get("tariff_per_kwh")
    if root_tariff is not None:
        root_tariff = _number(root_tariff, "tariff_per_kwh", minimum=0.0)

    points: list[dict[str, Any]] = []
    field_counts = {
        field: {
            "present": 0,
            "zero": 0,
            "missing": 0,
            "invalid": 0,
            "not_applicable": 0,
        }
        for field in POWER_FIELDS
    }
    for index, raw in enumerate(raw_points):
        if not isinstance(raw, dict):
            raise ValueError(f"points[{index}] must be an object")
        _reject_unknown(raw, POINT_FIELDS, f"points[{index}]")
        timestamp = _timestamp(raw.get("timestamp"), f"points[{index}].timestamp")
        point: dict[str, Any] = {
            "timestamp": timestamp,
            "timestamp_text": timestamp.isoformat(),
            "input_index": index,
            "values": {},
            "states": {},
        }
        for field in POWER_FIELDS:
            state, number = _measurement(
                raw.get(field) if field in raw else None,
                not_applicable=_not_applicable(field, capabilities),
            )
            field_counts[field][state] += 1
            point["states"][field] = state
            point["values"][field] = number
        tariff = raw.get("tariff_per_kwh", root_tariff)
        point["tariff_per_kwh"] = (
            None
            if tariff is None
            else _number(tariff, f"points[{index}].tariff_per_kwh", minimum=0.0)
        )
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

    period_end = None
    if payload.get("period_end") is not None:
        period_end = _timestamp(payload["period_end"], "period_end")
        if period_end <= points[-1]["timestamp"]:
            raise ValueError("period_end must be later than the final point timestamp")

    positive_deltas = [
        (points[index + 1]["timestamp"] - points[index]["timestamp"]).total_seconds()
        for index in range(len(points) - 1)
        if points[index + 1]["timestamp"] > points[index]["timestamp"]
    ]
    if period_end is not None:
        positive_deltas.append((period_end - points[-1]["timestamp"]).total_seconds())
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
        contradictory = [
            field
            for field in POWER_FIELDS
            if _not_applicable(field, capabilities)
            and point["values"][field] is not None
            and point["values"][field] > flow_deadband_w
        ]
        if contradictory:
            conflict_indexes.add(point["input_index"])
            sign_conflicts.append(
                {
                    "timestamp": point["timestamp_text"],
                    "type": "capability_contradiction",
                    "fields": contradictory,
                }
            )
        for first, second in MUTUALLY_EXCLUSIVE_PAIRS:
            first_value = point["values"][first]
            second_value = point["values"][second]
            if (
                first_value is not None
                and second_value is not None
                and first_value > flow_deadband_w
                and second_value > flow_deadband_w
            ):
                conflict_indexes.add(point["input_index"])
                sign_conflicts.append(
                    {
                        "timestamp": point["timestamp_text"],
                        "type": "simultaneous_opposing_flows",
                        "fields": [first, second],
                    }
                )

    interval_ends = [point["timestamp"] for point in points[1:]]
    if period_end is not None:
        interval_ends.append(period_end)
    intervals: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    valid_cadence_count = 0
    reconciliation_valid_count = 0
    analysis_valid_count = 0
    for index, end_timestamp in enumerate(interval_ends):
        start = points[index]
        seconds = (end_timestamp - start["timestamp"]).total_seconds()
        missing_fields = [
            field for field in POWER_FIELDS if start["states"][field] == "missing"
        ]
        invalid_fields = [
            field for field in POWER_FIELDS if start["states"][field] == "invalid"
        ]
        duplicate_endpoint = start["timestamp"] in duplicate_values or (
            index + 1 < len(points) and end_timestamp in duplicate_values
        )
        if duplicate_endpoint:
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
        no_conflict = start["input_index"] not in conflict_indexes
        is_complete = not missing_fields and not invalid_fields
        is_reconciliation_valid = cadence_status == "valid" and is_complete and no_conflict
        is_analysis_valid = (
            cadence_status == "valid"
            and start["states"]["load_w"] in USABLE_STATES
            and no_conflict
        )
        if is_reconciliation_valid:
            reconciliation_valid_count += 1
        if is_analysis_valid:
            analysis_valid_count += 1
        item = {
            "start_index": index,
            "start": start["timestamp_text"],
            "end": end_timestamp.isoformat(),
            "minutes": round(seconds / 60, 6),
            "cadence_status": cadence_status,
            "missing_fields": missing_fields,
            "invalid_fields": invalid_fields,
            "valid_for_analysis": is_analysis_valid,
            "valid_for_reconciliation": is_reconciliation_valid,
        }
        intervals.append(item)
        if cadence_status == "gap":
            gaps.append({key: item[key] for key in ("start", "end", "minutes")})

    sample_count = len(points)
    coverage = {}
    for field, counts in field_counts.items():
        usable_count = counts["present"] + counts["zero"] + counts["not_applicable"]
        measured_count = counts["present"] + counts["zero"]
        coverage[field] = {
            **counts,
            "coverage_ratio": round(usable_count / sample_count, 6),
            "measured_ratio": round(measured_count / sample_count, 6),
        }

    issues: list[str] = []
    if not is_sorted:
        issues.append("timestamps_not_sorted")
    if duplicate_timestamps:
        issues.append("duplicate_timestamps")
    if not intervals:
        issues.append("insufficient_interval_data")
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

    structural_issue_names = {
        "duplicate_timestamps",
        "invalid_values",
        "sign_conflicts",
    }
    report = {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": input_schema,
        "interval_semantics": INTERVAL_SEMANTICS,
        "site_capabilities": capabilities,
        "provenance": provenance,
        "flow_deadband_w": flow_deadband_w,
        "sample_count": sample_count,
        "is_sorted": is_sorted,
        "duplicate_timestamps": duplicate_timestamps,
        "period_end": period_end.isoformat() if period_end is not None else None,
        "expected_interval_minutes": (
            round(expected_seconds / 60, 6) if expected_seconds is not None else None
        ),
        "expected_interval_source": interval_source,
        "interval_tolerance_ratio": tolerance_ratio,
        "interval_quality": {
            "candidate_count": len(intervals),
            "valid_cadence_count": valid_cadence_count,
            "valid_analysis_count": analysis_valid_count,
            "valid_reconciliation_count": reconciliation_valid_count,
            "gap_count": len(gaps),
        },
        "gaps": gaps,
        "field_coverage": coverage,
        "sign_conflicts": sign_conflicts,
        "intervals": intervals,
        "issues": issues,
        "structurally_valid": not any(
            issue in structural_issue_names for issue in issues
        ),
        "valid": not issues,
    }
    report["workflow_readiness"] = _readiness(report, points, expected_seconds)
    return report, points


def validate_timeseries(payload: dict[str, Any]) -> dict[str, Any]:
    """Return structural, cadence, topology, readiness, and sign-quality checks."""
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
    parser.add_argument("--input", required=True, type=Path, help="Input JSON file")
    parser.add_argument("--output", type=Path, help="Write JSON to this file")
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
