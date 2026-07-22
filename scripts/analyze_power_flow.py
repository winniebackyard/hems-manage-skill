#!/usr/bin/env python3
"""Analyze a household PV, load, battery, and grid power snapshot."""

from __future__ import annotations

import argparse
import json
from typing import Any


def analyze_power_flow(
    *,
    pv_w: float,
    load_w: float,
    battery_charge_w: float = 0,
    battery_discharge_w: float = 0,
    grid_import_w: float = 0,
    grid_export_w: float = 0,
    tolerance_w: float = 20,
) -> dict[str, Any]:
    values = {
        "pv_w": float(pv_w),
        "load_w": float(load_w),
        "battery_charge_w": float(battery_charge_w),
        "battery_discharge_w": float(battery_discharge_w),
        "grid_import_w": float(grid_import_w),
        "grid_export_w": float(grid_export_w),
        "tolerance_w": float(tolerance_w),
    }
    if any(value < 0 for value in values.values()):
        raise ValueError("all power flow values must be non-negative")
    if battery_charge_w > 0 and battery_discharge_w > 0:
        raise ValueError("battery cannot charge and discharge simultaneously")
    if grid_import_w > 0 and grid_export_w > 0:
        raise ValueError("grid cannot import and export simultaneously")

    supply_w = pv_w + battery_discharge_w + grid_import_w
    demand_w = load_w + battery_charge_w + grid_export_w
    residual_w = supply_w - demand_w
    effective_tolerance = max(float(tolerance_w), load_w * 0.02)
    pv_used_locally_w = min(pv_w, load_w + battery_charge_w)

    return {
        **values,
        "supply_w": round(supply_w, 6),
        "demand_w": round(demand_w, 6),
        "residual_w": round(residual_w, 6),
        "balance_status": "balanced" if abs(residual_w) <= effective_tolerance else "unbalanced",
        "effective_tolerance_w": round(effective_tolerance, 6),
        "self_consumption_ratio": round(pv_used_locally_w / pv_w, 6) if pv_w > 0 else None,
        "grid_dependency_ratio": round(grid_import_w / load_w, 6) if load_w > 0 else None,
        "battery_load_contribution_ratio": (
            round(min(battery_discharge_w, load_w) / load_w, 6) if load_w > 0 else None
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "pv_w",
        "load_w",
        "battery_charge_w",
        "battery_discharge_w",
        "grid_import_w",
        "grid_export_w",
        "tolerance_w",
    ):
        parser.add_argument(f"--{name.replace('_', '-')}", type=float)
    args = parser.parse_args()
    try:
        result = analyze_power_flow(
            pv_w=args.pv_w or 0,
            load_w=args.load_w or 0,
            battery_charge_w=args.battery_charge_w or 0,
            battery_discharge_w=args.battery_discharge_w or 0,
            grid_import_w=args.grid_import_w or 0,
            grid_export_w=args.grid_export_w or 0,
            tolerance_w=20 if args.tolerance_w is None else args.tolerance_w,
        )
        print(json.dumps({"status": "ok", **result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
