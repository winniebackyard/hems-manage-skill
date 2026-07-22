#!/usr/bin/env python3
"""Calculate a preliminary residential PV, battery, and inverter size from JSON."""

from __future__ import annotations

import argparse
import json
import math
import sys
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from typing import Any, Mapping, TextIO


DISCLAIMER = (
    "Preliminary estimate only; not an engineering design or installation specification."
)
INPUT_SCHEMA_VERSION = "hems-sizing-v1"
OUTPUT_SCHEMA_VERSION = "hems-sizing-result-v1"
INPUT_FIELDS = {
    "daily_energy_kwh",
    "peak_load_kw",
    "peak_sun_hours",
    "system_loss_fraction",
    "target_pv_coverage_fraction",
    "battery_backup_hours",
    "battery_depth_of_discharge_fraction",
    "battery_efficiency_fraction",
}
DEFAULTS = {
    "system_loss_fraction": 0.14,
    "target_pv_coverage_fraction": 1.0,
    "battery_backup_hours": 0.0,
    "battery_depth_of_discharge_fraction": 0.8,
    "battery_efficiency_fraction": 0.9,
}


class SizingInputError(ValueError):
    """Raised when the sizing request is malformed or outside supported bounds."""


def _number(payload: Mapping[str, Any], name: str) -> float:
    value = payload[name]
    if isinstance(value, bool):
        raise SizingInputError(f"{name} must be a finite number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise SizingInputError(f"{name} must be a finite number") from exc
    if not math.isfinite(parsed):
        raise SizingInputError(f"{name} must be a finite number")
    return parsed


def _validate(values: Mapping[str, float]) -> None:
    for name in ("daily_energy_kwh", "peak_load_kw", "peak_sun_hours"):
        if values[name] <= 0:
            raise SizingInputError(f"{name} must be greater than 0")
    if values["peak_sun_hours"] > 24:
        raise SizingInputError("peak_sun_hours must not exceed 24")
    if not 0 <= values["system_loss_fraction"] < 1:
        raise SizingInputError("system_loss_fraction must be at least 0 and less than 1")
    if not 0 < values["target_pv_coverage_fraction"] <= 2:
        raise SizingInputError(
            "target_pv_coverage_fraction must be greater than 0 and at most 2"
        )
    if not 0 <= values["battery_backup_hours"] <= 168:
        raise SizingInputError("battery_backup_hours must be between 0 and 168")
    for name in (
        "battery_depth_of_discharge_fraction",
        "battery_efficiency_fraction",
    ):
        if not 0 < values[name] <= 1:
            raise SizingInputError(f"{name} must be greater than 0 and at most 1")


def _ceil_hundredth(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def calculate_system_size(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return deterministic preliminary capacities for a validated sizing request."""
    if not isinstance(payload, Mapping):
        raise SizingInputError("input root must be a JSON object")

    unknown = sorted(set(payload) - INPUT_FIELDS - {"schema_version"})
    if unknown:
        raise SizingInputError(f"unknown input field(s): {', '.join(unknown)}")
    schema_version = payload.get("schema_version", INPUT_SCHEMA_VERSION)
    if schema_version != INPUT_SCHEMA_VERSION:
        raise SizingInputError(f"schema_version must be {INPUT_SCHEMA_VERSION}")
    missing = sorted({"daily_energy_kwh", "peak_load_kw", "peak_sun_hours"} - set(payload))
    if missing:
        raise SizingInputError(f"missing required field(s): {', '.join(missing)}")

    normalized = {**DEFAULTS, **payload}
    values = {name: _number(normalized, name) for name in sorted(INPUT_FIELDS)}
    _validate(values)

    pv_kwp = (
        values["daily_energy_kwh"]
        * values["target_pv_coverage_fraction"]
        / (values["peak_sun_hours"] * (1 - values["system_loss_fraction"]))
    )
    backup_load_kwh = values["peak_load_kw"] * values["battery_backup_hours"]
    if values["battery_backup_hours"] == 0:
        usable_kwh = 0.0
        nominal_kwh = 0.0
    else:
        usable_kwh = backup_load_kwh / values["battery_efficiency_fraction"]
        nominal_kwh = usable_kwh / values["battery_depth_of_discharge_fraction"]

    warnings = [
        "Actual equipment sizes must be checked against local codes, site conditions, "
        "manufacturer limits, surge loads, and available standard product sizes."
    ]
    if values["battery_backup_hours"] == 0:
        warnings.append("Battery sizing is disabled because battery_backup_hours is 0.")
    else:
        warnings.append(
            "Battery backup uses the peak load for every backup hour; use a critical-load "
            "profile for a less conservative design."
        )
    if values["target_pv_coverage_fraction"] > 1:
        warnings.append(
            "PV coverage above 100% assumes surplus energy can be exported, curtailed, or stored."
        )

    return {
        "status": "ok",
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": schema_version,
        "estimate_type": "preliminary_system_sizing",
        "disclaimer": DISCLAIMER,
        "inputs": values,
        "recommendations": {
            "pv_capacity_kwp": _ceil_hundredth(pv_kwp),
            "battery_nominal_capacity_kwh": _ceil_hundredth(nominal_kwh),
            "battery_usable_capacity_kwh": _ceil_hundredth(usable_kwh),
            "inverter_minimum_continuous_power_kw": _ceil_hundredth(
                values["peak_load_kw"]
            ),
        },
        "key_assumptions": [
            "daily_energy_kwh is representative of the design period.",
            "peak_sun_hours already represents the selected site's design-period solar resource.",
            "system_loss_fraction covers aggregate PV derating after peak-sun-hours yield.",
            "PV coverage is an annual or design-period energy target, not an autonomy guarantee.",
            "Battery efficiency is the usable-battery-to-AC-load discharge-path efficiency.",
            "Battery usable capacity equals nominal capacity multiplied by depth of discharge.",
            "The inverter minimum covers continuous peak load only, not motor surge power.",
            "Recommended capacities are rounded upward to 0.01 kWp, kWh, or kW.",
        ],
        "warnings": warnings,
    }


def _load_json(path: str, stdin: TextIO) -> Any:
    try:
        if path == "-":
            return json.load(stdin)
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SizingInputError(f"failed to read sizing JSON from {path}: {exc}") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        default="-",
        help="请求 JSON 路径，使用 - 表示标准输入（默认）",
    )
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入此路径")
    return parser


def main(argv: list[str] | None = None, *, stdin: TextIO = sys.stdin) -> int:
    args = _parser().parse_args(argv)
    try:
        result = calculate_system_size(_load_json(args.input, stdin))
        exit_code = 0
    except SizingInputError as exc:
        result = {"status": "error", "error": str(exc), "disclaimer": DISCLAIMER}
        exit_code = 2

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n", encoding="utf-8")
        except OSError as exc:
            print(json.dumps({"status": "error", "error": str(exc)}))
            return 2
    else:
        print(rendered)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
