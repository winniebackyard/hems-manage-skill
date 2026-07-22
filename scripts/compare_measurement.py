#!/usr/bin/env python3
"""Compare an appliance measurement with a catalog reference profile."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from pathlib import Path
from typing import Any

from appliance_lookup import lookup_appliance


def _classify(value: float, reference: dict[str, Any]) -> str:
    if value < float(reference["min"]):
        return "below_range"
    if value > float(reference["max"]):
        return "above_range"
    return "within_range"


def _measurement_payload(value: float, reference: dict[str, Any]) -> dict[str, Any]:
    typical = float(reference["typical"])
    return {
        "observed": value,
        "reference": reference,
        "classification": _classify(value, reference),
        "ratio_to_typical": round(value / typical, 6) if typical else None,
    }


def compare_measurement(
    connection: sqlite3.Connection,
    appliance: str,
    *,
    active_power_w: float,
    reactive_power_var: float | None = None,
    apparent_power_va: float | None = None,
    power_factor: float | None = None,
    mode: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    measurements = [active_power_w, reactive_power_var, apparent_power_va]
    if any(value is not None and value < 0 for value in measurements):
        raise ValueError("power measurements must be non-negative")
    if power_factor is not None and not 0 <= power_factor <= 1:
        raise ValueError("power_factor must be between 0 and 1")

    lookup = lookup_appliance(connection, appliance, mode=mode, region=region)
    if len(lookup["profiles"]) != 1:
        modes = ", ".join(profile["mode"] for profile in lookup["profiles"])
        raise ValueError(f"select one operating mode before comparison; available modes: {modes}")
    profile = lookup["profiles"][0]

    active = _measurement_payload(float(active_power_w), profile["active_power_w"])
    comparisons = [active["classification"]]
    result: dict[str, Any] = {
        "appliance": lookup["appliance"],
        "mode": profile["mode"],
        "active_power": active,
        "reference_confidence": profile["confidence"],
        "source": profile["source"],
    }

    if reactive_power_var is not None and profile["reactive_power_var"] is not None:
        reactive = _measurement_payload(
            float(reactive_power_var), profile["reactive_power_var"]
        )
        result["reactive_power"] = reactive
        comparisons.append(reactive["classification"])

    derived: dict[str, Any] = {}
    if reactive_power_var is not None:
        derived_apparent = math.hypot(active_power_w, reactive_power_var)
        derived["apparent_power_va"] = round(derived_apparent, 6)
        derived["power_factor"] = (
            round(active_power_w / derived_apparent, 6) if derived_apparent else None
        )
        derived["note"] = (
            "Derived from P and Q; for nonlinear loads this does not isolate harmonic distortion."
        )
    if apparent_power_va is not None:
        if apparent_power_va < active_power_w:
            raise ValueError("apparent_power_va must be greater than or equal to active_power_w")
        derived["reported_apparent_power_va"] = apparent_power_va
        derived["reported_true_power_factor"] = (
            round(active_power_w / apparent_power_va, 6) if apparent_power_va else None
        )
    if power_factor is not None:
        derived["reported_power_factor"] = power_factor
    result["derived"] = derived
    result["assessment"] = (
        "within_reference_range"
        if all(item == "within_range" for item in comparisons)
        else "outside_reference_range"
    )
    result["warning"] = (
        "Category references do not replace the exact device nameplate or live measurements."
    )
    return result


def main() -> int:
    skill_dir = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("appliance")
    parser.add_argument("--active-power-w", type=float, required=True)
    parser.add_argument("--reactive-power-var", type=float)
    parser.add_argument("--apparent-power-va", type=float)
    parser.add_argument("--power-factor", type=float)
    parser.add_argument("--mode")
    parser.add_argument("--region")
    parser.add_argument(
        "--database",
        type=Path,
        default=skill_dir / "assets" / "appliance-profiles.sqlite",
    )
    args = parser.parse_args()

    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(args.database)
        connection.row_factory = sqlite3.Row
        result = compare_measurement(
            connection,
            args.appliance,
            active_power_w=args.active_power_w,
            reactive_power_var=args.reactive_power_var,
            apparent_power_va=args.apparent_power_va,
            power_factor=args.power_factor,
            mode=args.mode,
            region=args.region,
        )
        print(json.dumps({"status": "ok", **result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
