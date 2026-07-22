#!/usr/bin/env python3
"""Calculate energy use and optional cost from a constant-power estimate."""

from __future__ import annotations

import argparse
import json
from typing import Any


def calculate_energy(
    *,
    power_w: float,
    hours_per_day: float,
    days: float = 1,
    tariff_per_kwh: float | None = None,
    carbon_kg_per_kwh: float | None = None,
) -> dict[str, Any]:
    values = {
        "power_w": float(power_w),
        "hours_per_day": float(hours_per_day),
        "days": float(days),
    }
    if any(value < 0 for value in values.values()):
        raise ValueError("power, hours, and days must be non-negative")
    if hours_per_day > 24:
        raise ValueError("hours_per_day must not exceed 24")
    if tariff_per_kwh is not None and tariff_per_kwh < 0:
        raise ValueError("tariff_per_kwh must be non-negative")
    if carbon_kg_per_kwh is not None and carbon_kg_per_kwh < 0:
        raise ValueError("carbon_kg_per_kwh must be non-negative")

    energy_kwh = power_w * hours_per_day * days / 1000.0
    result: dict[str, Any] = {
        **values,
        "energy_kwh": round(energy_kwh, 6),
    }
    if tariff_per_kwh is not None:
        result["tariff_per_kwh"] = float(tariff_per_kwh)
        result["cost"] = round(energy_kwh * tariff_per_kwh, 6)
    if carbon_kg_per_kwh is not None:
        result["carbon_kg_per_kwh"] = float(carbon_kg_per_kwh)
        result["estimated_emissions_kg_co2e"] = round(
            energy_kwh * carbon_kg_per_kwh, 6
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--power-w", type=float, required=True)
    parser.add_argument("--hours-per-day", type=float, required=True)
    parser.add_argument("--days", type=float, default=1)
    parser.add_argument("--tariff-per-kwh", type=float)
    parser.add_argument("--carbon-kg-per-kwh", type=float)
    args = parser.parse_args()
    try:
        result = calculate_energy(
            power_w=args.power_w,
            hours_per_day=args.hours_per_day,
            days=args.days,
            tariff_per_kwh=args.tariff_per_kwh,
            carbon_kg_per_kwh=args.carbon_kg_per_kwh,
        )
        print(json.dumps({"status": "ok", **result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
