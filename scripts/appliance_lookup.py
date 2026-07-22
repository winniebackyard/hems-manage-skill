#!/usr/bin/env python3
"""Query appliance operating profiles from the bundled SQLite catalog."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

from build_database import normalize_alias


def _range_payload(row: sqlite3.Row, prefix: str, unit: str) -> dict[str, Any] | None:
    values = {
        "min": row[f"{prefix}_min_{unit}"],
        "typical": row[f"{prefix}_typical_{unit}"],
        "max": row[f"{prefix}_max_{unit}"],
    }
    if all(value is None for value in values.values()):
        return None
    return values


def lookup_appliance(
    connection: sqlite3.Connection,
    query: str,
    *,
    mode: str | None = None,
    region: str | None = None,
    voltage: float | None = None,
    frequency: float | None = None,
) -> dict[str, Any]:
    normalized = normalize_alias(query)
    if not normalized:
        raise ValueError("appliance query must not be empty")

    matches = connection.execute(
        """
        SELECT a.id, a.canonical_name, a.name_zh, a.category, a.load_type,
               a.description, al.alias
        FROM aliases al
        JOIN appliance_types a ON a.id = al.appliance_type_id
        WHERE al.normalized_alias = ?
        ORDER BY a.canonical_name
        """,
        (normalized,),
    ).fetchall()
    if not matches:
        raise LookupError(f"unknown appliance: {query}")
    appliance_ids = {int(row["id"]) for row in matches}
    if len(appliance_ids) != 1:
        names = ", ".join(sorted({str(row["canonical_name"]) for row in matches}))
        raise LookupError(f"ambiguous appliance alias '{query}': {names}")

    appliance = matches[0]
    clauses = ["p.appliance_type_id = ?"]
    params: list[Any] = [int(appliance["id"])]
    if mode:
        clauses.append("p.mode = ?")
        params.append(mode)
    if region:
        clauses.append("p.region IN (?, 'global')")
        params.append(region)
    if voltage is not None:
        clauses.append("(p.voltage_v IS NULL OR ABS(p.voltage_v - ?) <= 1)")
        params.append(float(voltage))
    if frequency is not None:
        clauses.append("(p.frequency_hz IS NULL OR ABS(p.frequency_hz - ?) <= 0.1)")
        params.append(float(frequency))

    rows = connection.execute(
        f"""
        SELECT p.*, s.title AS source_title, s.url AS source_url,
               s.kind AS source_kind, s.license AS source_license
        FROM operating_profiles p
        JOIN sources s ON s.id = p.source_id
        WHERE {' AND '.join(clauses)}
        ORDER BY CASE WHEN p.region = ? THEN 0 ELSE 1 END, p.mode, p.id
        """,
        (*params, region or "global"),
    ).fetchall()
    if not rows:
        filters = ", ".join(
            item
            for item in (
                f"mode={mode}" if mode else "",
                f"region={region}" if region else "",
                f"voltage={voltage}" if voltage is not None else "",
                f"frequency={frequency}" if frequency is not None else "",
            )
            if item
        )
        raise LookupError(f"no operating profile for {query} ({filters or 'no filters'})")

    profiles = []
    for row in rows:
        profiles.append(
            {
                "mode": row["mode"],
                "region": row["region"],
                "voltage_v": row["voltage_v"],
                "frequency_hz": row["frequency_hz"],
                "active_power_w": _range_payload(row, "active", "w"),
                "reactive_power_var": _range_payload(row, "reactive", "var"),
                "apparent_power_typical_va": row["apparent_typical_va"],
                "power_factor": {
                    "min": row["power_factor_min"],
                    "typical": row["power_factor_typical"],
                    "max": row["power_factor_max"],
                },
                "startup_peak_w": row["startup_peak_w"],
                "duty_cycle": row["duty_cycle"],
                "sample_count": row["sample_count"],
                "confidence": row["confidence"],
                "notes": row["notes"],
                "source": {
                    "id": row["source_id"],
                    "title": row["source_title"],
                    "url": row["source_url"],
                    "kind": row["source_kind"],
                    "license": row["source_license"],
                },
            }
        )

    return {
        "appliance": {
            "canonical_name": appliance["canonical_name"],
            "name_zh": appliance["name_zh"],
            "category": appliance["category"],
            "load_type": appliance["load_type"],
            "description": appliance["description"],
        },
        "matched_alias": appliance["alias"],
        "profiles": profiles,
    }


def main() -> int:
    skill_dir = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("appliance")
    parser.add_argument("--mode")
    parser.add_argument("--region")
    parser.add_argument("--voltage", type=float)
    parser.add_argument("--frequency", type=float)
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
        result = lookup_appliance(
            connection,
            args.appliance,
            mode=args.mode,
            region=args.region,
            voltage=args.voltage,
            frequency=args.frequency,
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
