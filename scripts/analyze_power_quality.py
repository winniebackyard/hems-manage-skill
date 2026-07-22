#!/usr/bin/env python3
"""Analyze measured voltage, phase balance, power factor, and frequency."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any


DEFAULT_THRESHOLDS = {
    "undervoltage_pct": 10.0,
    "overvoltage_pct": 10.0,
    "voltage_unbalance_pct": 2.0,
    "current_unbalance_pct": 10.0,
    "low_pf": 0.9,
    "frequency_deviation_hz": 0.5,
}
PHASE_FIELDS = ("voltage", "current", "active_power", "pf")


def _finite(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field} must be finite")
    return number


def _phase_values(value: Any, field: str, *, required: bool = False) -> list[float] | None:
    if value is None:
        if required:
            raise ValueError(f"{field} is required")
        return None
    raw_values = value if isinstance(value, list) else [value]
    if len(raw_values) not in (1, 3):
        raise ValueError(f"{field} must be a number or an array of one or three numbers")
    return [_finite(item, f"{field}[{index}]") for index, item in enumerate(raw_values)]


def _unbalance(values: list[float] | None, threshold: float) -> dict[str, Any]:
    if values is None or len(values) == 1:
        return {
            "rate_pct": None,
            "status": "not_applicable",
            "threshold_pct": threshold,
            "evidence_level": "unavailable" if values is None else "not_applicable_single_phase",
        }
    average = sum(values) / 3
    rate = 0.0 if average == 0 else max(abs(value - average) for value in values) / average * 100
    return {
        "rate_pct": round(rate, 6),
        "status": "alert" if rate >= threshold else "normal",
        "threshold_pct": threshold,
        "evidence_level": "derived_from_current_measurement",
    }


def analyze_power_quality(payload: dict[str, Any]) -> dict[str, Any]:
    """Return deterministic measurement-derived power-quality indicators."""
    if not isinstance(payload, dict):
        raise ValueError("input must be a JSON object")

    values = {
        field: _phase_values(payload.get(field), field, required=field == "voltage")
        for field in PHASE_FIELDS
    }
    voltage = values["voltage"]
    assert voltage is not None
    phase_count = len(voltage)
    for field, field_values in values.items():
        if field_values is not None and len(field_values) != phase_count:
            raise ValueError(f"{field} phase count must match voltage phase count")

    if any(item <= 0 for item in voltage):
        raise ValueError("voltage values must be greater than zero")
    if values["current"] is not None and any(item < 0 for item in values["current"]):
        raise ValueError("current values must be non-negative")
    if values["pf"] is not None and any(abs(item) > 1 for item in values["pf"]):
        raise ValueError("pf values must be between -1 and 1")

    frequency = None
    if payload.get("frequency") is not None:
        frequency = _finite(payload["frequency"], "frequency")
        if frequency <= 0:
            raise ValueError("frequency must be greater than zero")

    nominal_voltage = _finite(payload.get("nominal_voltage", 230), "nominal_voltage")
    nominal_frequency = _finite(payload.get("nominal_frequency", 50), "nominal_frequency")
    if nominal_voltage <= 0 or nominal_frequency <= 0:
        raise ValueError("nominal voltage and frequency must be greater than zero")

    raw_thresholds = payload.get("thresholds", {})
    if not isinstance(raw_thresholds, dict):
        raise ValueError("thresholds must be an object")
    unknown_thresholds = set(raw_thresholds) - set(DEFAULT_THRESHOLDS)
    if unknown_thresholds:
        raise ValueError(f"unknown thresholds: {', '.join(sorted(unknown_thresholds))}")
    thresholds = {
        name: _finite(raw_thresholds.get(name, default), f"thresholds.{name}")
        for name, default in DEFAULT_THRESHOLDS.items()
    }
    if any(value < 0 for value in thresholds.values()):
        raise ValueError("thresholds must be non-negative")
    if thresholds["low_pf"] > 1:
        raise ValueError("thresholds.low_pf must not exceed 1")

    phase_names = ["L1"] if phase_count == 1 else ["L1", "L2", "L3"]
    alerts: list[dict[str, Any]] = []
    voltage_rows = []
    for phase, measured in zip(phase_names, voltage):
        deviation = (measured - nominal_voltage) / nominal_voltage * 100
        status = "normal"
        if deviation <= -thresholds["undervoltage_pct"]:
            status = "undervoltage"
        elif deviation >= thresholds["overvoltage_pct"]:
            status = "overvoltage"
        voltage_rows.append(
            {
                "phase": phase,
                "measured_v": round(measured, 6),
                "deviation_pct": round(deviation, 6),
                "status": status,
                "evidence_level": "derived_from_current_measurement",
            }
        )
        if status != "normal":
            alerts.append({"code": status, "phase": phase, "evidence_level": "tier_1_measurement"})

    voltage_unbalance = _unbalance(voltage, thresholds["voltage_unbalance_pct"])
    current_unbalance = _unbalance(values["current"], thresholds["current_unbalance_pct"])
    if voltage_unbalance["status"] == "alert":
        alerts.append({"code": "voltage_unbalance", "evidence_level": "tier_1_derived"})
    if current_unbalance["status"] == "alert":
        alerts.append({"code": "current_unbalance", "evidence_level": "tier_1_derived"})

    pf_values = values["pf"]
    pf_source = "measured" if pf_values is not None else "unavailable"
    if pf_values is None and values["current"] is not None and values["active_power"] is not None:
        pf_values = []
        for index, (voltage_v, current_a, power_w) in enumerate(
            zip(voltage, values["current"], values["active_power"])
        ):
            apparent_power = voltage_v * current_a
            if apparent_power == 0:
                if power_w != 0:
                    raise ValueError(
                        f"phase {phase_names[index]} has non-zero active_power with zero current"
                    )
                pf_values.append(None)
                continue
            derived_pf = abs(power_w) / apparent_power
            if derived_pf > 1 + 1e-9:
                raise ValueError(f"phase {phase_names[index]} has |active_power| greater than voltage * current")
            pf_values.append(min(derived_pf, 1.0))
        pf_source = "derived_from_active_power_voltage_current"

    pf_rows = []
    for index, phase in enumerate(phase_names):
        value = None if pf_values is None else pf_values[index]
        low_pf = value is not None and abs(value) < thresholds["low_pf"]
        pf_rows.append(
            {
                "phase": phase,
                "value": None if value is None else round(value, 6),
                "status": "unavailable" if value is None else ("low" if low_pf else "normal"),
                "source": pf_source,
                "evidence_level": (
                    "unavailable"
                    if value is None
                    else ("tier_1_measurement" if pf_source == "measured" else "tier_1_derived")
                ),
            }
        )
        if low_pf:
            alerts.append({"code": "low_pf", "phase": phase, "evidence_level": pf_rows[-1]["evidence_level"]})

    frequency_result: dict[str, Any]
    if frequency is None:
        frequency_result = {
            "measured_hz": None,
            "deviation_hz": None,
            "status": "unavailable",
            "threshold_hz": thresholds["frequency_deviation_hz"],
            "evidence_level": "unavailable",
        }
    else:
        frequency_deviation = frequency - nominal_frequency
        frequency_alert = abs(frequency_deviation) >= thresholds["frequency_deviation_hz"]
        frequency_result = {
            "measured_hz": round(frequency, 6),
            "deviation_hz": round(frequency_deviation, 6),
            "status": "alert" if frequency_alert else "normal",
            "threshold_hz": thresholds["frequency_deviation_hz"],
            "evidence_level": "derived_from_current_measurement",
        }
        if frequency_alert:
            alerts.append({"code": "frequency_deviation", "evidence_level": "tier_1_derived"})

    safety_warnings = [
        "measurement_analysis_only_not_fault_diagnosis",
        "do_not_use_this_output_for_automatic_control_or_protection",
    ]
    if alerts:
        safety_warnings.append("confirm_sustained_or_severe_alerts_with_a_qualified_electrician")

    return {
        "analysis_scope": "measurement_only",
        "phase_count": phase_count,
        "nominal": {"voltage_v": nominal_voltage, "frequency_hz": nominal_frequency},
        "thresholds": thresholds,
        "measurements": {
            "voltage_v": voltage,
            "current_a": values["current"],
            "active_power_w": values["active_power"],
            "pf": values["pf"],
            "frequency_hz": frequency,
        },
        "voltage": {"phases": voltage_rows},
        "three_phase_unbalance": {
            "method": "maximum_deviation_from_phase_average",
            "voltage": voltage_unbalance,
            "current": current_unbalance,
        },
        "power_factor": {"phases": pf_rows, "low_pf_threshold": thresholds["low_pf"]},
        "frequency": frequency_result,
        "alerts": alerts,
        "evidence": {
            "tier": 1,
            "level": "current_measurement",
            "note": "Indicators are calculated only from the supplied measurements.",
        },
        "safety_warnings": safety_warnings,
    }


def _cli_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.input:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        return payload
    if args.voltage is None:
        raise ValueError("--voltage is required when --input is not used")
    payload: dict[str, Any] = {
        name: getattr(args, name)
        for name in PHASE_FIELDS
        if getattr(args, name) is not None
    }
    if args.frequency is not None:
        payload["frequency"] = args.frequency
    payload["nominal_voltage"] = args.nominal_voltage
    payload["nominal_frequency"] = args.nominal_frequency
    payload["thresholds"] = {
        name: getattr(args, name) for name in DEFAULT_THRESHOLDS
    }
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="从 JSON 文件读取完整请求")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    for field in PHASE_FIELDS:
        parser.add_argument(f"--{field.replace('_', '-')}", type=float, nargs="+")
    parser.add_argument("--frequency", type=float)
    parser.add_argument("--nominal-voltage", type=float, default=230)
    parser.add_argument("--nominal-frequency", type=float, default=50)
    for name, default in DEFAULT_THRESHOLDS.items():
        parser.add_argument(f"--{name.replace('_', '-')}", type=float, default=default)
    args = parser.parse_args()

    try:
        result = {"status": "ok", **analyze_power_quality(_cli_payload(args))}
        exit_code = 0
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        result = {"status": "error", "error": str(exc)}
        exit_code = 1
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
            return 1
    else:
        print(rendered, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
