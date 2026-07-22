#!/usr/bin/env python3
"""Reconcile household energy flows over complete, gap-free intervals."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

try:
    from .validate import POWER_FIELDS, _prepare_timeseries, _write_result
except ImportError:
    from validate import POWER_FIELDS, _prepare_timeseries, _write_result


SUPPLY_FIELDS = ("pv_w", "battery_discharge_w", "grid_import_w")
DEMAND_FIELDS = ("load_w", "battery_charge_w", "grid_export_w")
OUTPUT_SCHEMA_VERSION = "hems-timeseries-reconciliation-v1"


def _confidence(
    report: dict[str, Any], valid_ratio: float, residual_ratio: float | None
) -> tuple[str, float]:
    minimum_coverage = min(
        item["coverage_ratio"] for item in report["field_coverage"].values()
    )
    score = 0.55 * valid_ratio + 0.25 * minimum_coverage + 0.20
    if not report["is_sorted"]:
        score -= 0.05
    if report["duplicate_timestamps"]:
        score -= 0.15
    if report["sign_conflicts"]:
        score -= min(0.20, 0.05 * len(report["sign_conflicts"]))
    if residual_ratio is not None:
        score -= min(0.30, residual_ratio)
    score = round(max(0.0, min(1.0, score)), 6)
    if valid_ratio == 0:
        label = "insufficient"
    elif score >= 0.85:
        label = "high"
    elif score >= 0.60:
        label = "medium"
    else:
        label = "low"
    return label, score


def reconcile_timeseries(payload: dict[str, Any]) -> dict[str, Any]:
    """Integrate the six-channel balance over valid intervals only."""
    validation, points = _prepare_timeseries(payload)
    energies = {field.replace("_w", "_kwh"): 0.0 for field in POWER_FIELDS}
    residual_kwh = 0.0
    analyzed_hours = 0.0
    valid_intervals: list[dict[str, Any]] = []

    for interval in validation["intervals"]:
        if not interval["valid_for_reconciliation"]:
            continue
        duration_h = interval["minutes"] / 60
        values = points[interval["start_index"]]["values"]
        for field in POWER_FIELDS:
            energies[field.replace("_w", "_kwh")] += values[field] * duration_h / 1000
        interval_residual = (
            sum(values[field] for field in SUPPLY_FIELDS)
            - sum(values[field] for field in DEMAND_FIELDS)
        ) * duration_h / 1000
        residual_kwh += interval_residual
        analyzed_hours += duration_h
        valid_intervals.append(
            {
                "start": interval["start"],
                "end": interval["end"],
                "hours": round(duration_h, 6),
                "residual_kwh": round(interval_residual, 6),
            }
        )

    supply_kwh = sum(energies[field.replace("_w", "_kwh")] for field in SUPPLY_FIELDS)
    demand_kwh = sum(energies[field.replace("_w", "_kwh")] for field in DEMAND_FIELDS)
    throughput_kwh = max(supply_kwh, demand_kwh)
    residual_ratio = abs(residual_kwh) / throughput_kwh if throughput_kwh else None
    candidate_count = validation["interval_quality"]["candidate_count"]
    valid_ratio = len(valid_intervals) / candidate_count if candidate_count else 0.0

    observed_missing = [
        field
        for field, item in validation["field_coverage"].items()
        if item["missing"] or item["invalid"]
    ]
    inferred_candidates: list[str] = []
    if residual_ratio is not None and residual_ratio > 0.02:
        inferred_candidates = list(DEMAND_FIELDS if residual_kwh > 0 else SUPPLY_FIELDS)
    suspected_missing_channels = list(observed_missing)
    for field in inferred_candidates:
        if field not in suspected_missing_channels:
            suspected_missing_channels.append(field)

    confidence, confidence_score = _confidence(validation, valid_ratio, residual_ratio)
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": validation["input_schema_version"],
        "interval_semantics": validation["interval_semantics"],
        "provenance": validation["provenance"],
        "period": {
            "start": points[0]["timestamp_text"],
            "end": validation["period_end"] or points[-1]["timestamp_text"],
            "sample_count": validation["sample_count"],
            "expected_interval_minutes": validation["expected_interval_minutes"],
            "candidate_interval_count": candidate_count,
            "valid_interval_count": len(valid_intervals),
            "excluded_interval_count": candidate_count - len(valid_intervals),
            "analyzed_hours": round(analyzed_hours, 6),
        },
        "energy": {key: round(value, 6) for key, value in energies.items()},
        "balance": {
            "supply_kwh": round(supply_kwh, 6),
            "demand_kwh": round(demand_kwh, 6),
            "residual_kwh": round(residual_kwh, 6),
            "absolute_residual_ratio": (
                round(residual_ratio, 6) if residual_ratio is not None else None
            ),
        },
        "confidence": {"level": confidence, "score": confidence_score},
        "suspected_missing_channels": suspected_missing_channels,
        "missing_channel_evidence": {
            "observed_missing_or_invalid": observed_missing,
            "inferred_from_residual_direction": inferred_candidates,
        },
        "valid_intervals": valid_intervals,
        "validation": validation,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="输入 JSON 文件")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        result = {"status": "ok", **reconcile_timeseries(payload)}
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        _write_result({"status": "error", "error": str(exc)}, args.output)
        return 1
    _write_result(result, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
