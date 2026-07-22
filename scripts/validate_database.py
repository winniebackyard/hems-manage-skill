#!/usr/bin/env python3
"""Validate the bundled appliance profile SQLite database."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any


REQUIRED_TABLES = {
    "metadata",
    "sources",
    "appliance_types",
    "aliases",
    "operating_profiles",
}
VALID_CONFIDENCE = {"low", "medium", "high"}


def _ordered(values: tuple[float | None, ...]) -> bool:
    present = [float(value) for value in values if value is not None]
    return all(left <= right for left, right in zip(present, present[1:]))


def validate_database(database_path: Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    counts: dict[str, int] = {}
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    try:
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing = sorted(REQUIRED_TABLES - tables)
        if missing:
            return {
                "valid": False,
                "errors": [f"missing required tables: {', '.join(missing)}"],
                "warnings": [],
                "counts": {},
            }

        for table in ("sources", "appliance_types", "aliases", "operating_profiles"):
            counts[table] = int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
            if counts[table] == 0:
                errors.append(f"{table} must not be empty")

        duplicate_aliases = connection.execute(
            """
            SELECT normalized_alias, COUNT(DISTINCT appliance_type_id) AS count
            FROM aliases
            GROUP BY normalized_alias
            HAVING count > 1
            """
        ).fetchall()
        for row in duplicate_aliases:
            errors.append(f"ambiguous alias: {row['normalized_alias']}")

        rows = connection.execute(
            """
            SELECT p.*, a.canonical_name, s.kind AS source_kind
            FROM operating_profiles p
            JOIN appliance_types a ON a.id = p.appliance_type_id
            JOIN sources s ON s.id = p.source_id
            ORDER BY p.id
            """
        ).fetchall()
        counts["profiles_with_sample_count"] = sum(
            row["sample_count"] is not None for row in rows
        )
        counts["empirical_profiles"] = sum(
            row["source_kind"] == "empirical" for row in rows
        )
        counts["empirical_profiles_with_sample_count"] = sum(
            row["source_kind"] == "empirical" and row["sample_count"] is not None
            for row in rows
        )
        for row in rows:
            label = f"profile {row['id']} ({row['canonical_name']}/{row['mode']})"
            active = (
                row["active_min_w"],
                row["active_typical_w"],
                row["active_max_w"],
            )
            reactive = (
                row["reactive_min_var"],
                row["reactive_typical_var"],
                row["reactive_max_var"],
            )
            power_factor = (
                row["power_factor_min"],
                row["power_factor_typical"],
                row["power_factor_max"],
            )
            if not _ordered(active):
                errors.append(f"{label}: invalid active power range")
            if not _ordered(reactive):
                errors.append(f"{label}: invalid reactive power range")
            if not _ordered(power_factor):
                errors.append(f"{label}: invalid power factor range")
            if any(value is not None and value < 0 for value in (*active, *reactive)):
                errors.append(f"{label}: power values must be non-negative")
            if any(
                value is not None and not 0 <= value <= 1 for value in power_factor
            ):
                errors.append(f"{label}: power factor must be between 0 and 1")
            if (
                row["apparent_typical_va"] is not None
                and row["apparent_typical_va"] < row["active_typical_w"]
            ):
                errors.append(f"{label}: apparent power is below active power")
            if row["confidence"] not in VALID_CONFIDENCE:
                errors.append(f"{label}: invalid confidence '{row['confidence']}'")
            sample_count = row["sample_count"]
            if sample_count is not None and (
                not isinstance(sample_count, int) or sample_count <= 0
            ):
                errors.append(f"{label}: sample_count must be a positive integer")
            if row["source_kind"] == "empirical" and row["sample_count"] is None:
                warnings.append(f"{label}: empirical source has no sample_count")

        foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        for row in foreign_key_errors:
            errors.append(f"foreign key violation: {tuple(row)}")
    finally:
        connection.close()

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "counts": counts,
    }


def main() -> int:
    skill_dir = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database",
        type=Path,
        default=skill_dir / "assets" / "appliance-profiles.sqlite",
    )
    args = parser.parse_args()
    try:
        report = validate_database(args.database)
        print(json.dumps({"status": "ok", **report}, ensure_ascii=False))
        return 0 if report["valid"] else 1
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
