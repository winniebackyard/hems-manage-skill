#!/usr/bin/env python3
"""Build the bundled HEMS appliance profile database from reviewed JSON."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    kind TEXT NOT NULL,
    license TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE appliance_types (
    id INTEGER PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    name_zh TEXT NOT NULL,
    category TEXT NOT NULL,
    load_type TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE aliases (
    appliance_type_id INTEGER NOT NULL REFERENCES appliance_types(id),
    alias TEXT NOT NULL,
    normalized_alias TEXT NOT NULL,
    UNIQUE(appliance_type_id, normalized_alias)
);

CREATE INDEX aliases_normalized_idx ON aliases(normalized_alias);

CREATE TABLE operating_profiles (
    id INTEGER PRIMARY KEY,
    appliance_type_id INTEGER NOT NULL REFERENCES appliance_types(id),
    mode TEXT NOT NULL,
    region TEXT NOT NULL,
    voltage_v REAL,
    frequency_hz REAL,
    active_min_w REAL NOT NULL,
    active_typical_w REAL NOT NULL,
    active_max_w REAL NOT NULL,
    reactive_min_var REAL,
    reactive_typical_var REAL,
    reactive_max_var REAL,
    apparent_typical_va REAL,
    power_factor_min REAL,
    power_factor_typical REAL,
    power_factor_max REAL,
    startup_peak_w REAL,
    duty_cycle REAL,
    source_id TEXT NOT NULL REFERENCES sources(id),
    sample_count INTEGER,
    confidence TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE INDEX profiles_appliance_idx
ON operating_profiles(appliance_type_id, mode, region);
"""


def normalize_alias(value: str) -> str:
    return "".join(character for character in value.casefold().strip() if character.isalnum())


def _require_mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return value


def _range_values(profile: dict[str, Any], field: str) -> tuple[float | None, ...]:
    raw = profile.get(field)
    if raw is None:
        return (None, None, None)
    values = _require_mapping(raw, field)
    return tuple(float(values[name]) for name in ("min", "typical", "max"))


def build_database(seed_path: Path, database_path: Path) -> dict[str, int]:
    seed = json.loads(Path(seed_path).read_text(encoding="utf-8"))
    if not isinstance(seed, dict):
        raise ValueError("seed root must be an object")

    sources = seed.get("sources")
    appliances = seed.get("appliances")
    if not isinstance(sources, list) or not sources:
        raise ValueError("seed sources must be a non-empty list")
    if not isinstance(appliances, list) or not appliances:
        raise ValueError("seed appliances must be a non-empty list")

    database_path = Path(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    if database_path.exists():
        database_path.unlink()

    alias_count = 0
    profile_count = 0
    with sqlite3.connect(database_path) as connection:
        connection.executescript(SCHEMA_SQL)
        connection.execute(
            "INSERT INTO metadata(key, value) VALUES (?, ?)",
            ("schema_version", str(seed.get("schema_version", 1))),
        )

        for source in sources:
            source = _require_mapping(source, "source")
            connection.execute(
                "INSERT INTO sources(id, title, url, kind, license, notes) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    source["id"],
                    source["title"],
                    source["url"],
                    source["kind"],
                    source["license"],
                    source.get("notes", ""),
                ),
            )

        for appliance in appliances:
            appliance = _require_mapping(appliance, "appliance")
            cursor = connection.execute(
                "INSERT INTO appliance_types(canonical_name, name_zh, category, load_type, description) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    appliance["canonical_name"],
                    appliance["name_zh"],
                    appliance["category"],
                    appliance["load_type"],
                    appliance.get("description", ""),
                ),
            )
            appliance_id = int(cursor.lastrowid)

            aliases = list(appliance.get("aliases", []))
            aliases.extend([appliance["canonical_name"], appliance["name_zh"]])
            seen_aliases: set[str] = set()
            for alias in aliases:
                normalized = normalize_alias(str(alias))
                if not normalized or normalized in seen_aliases:
                    continue
                seen_aliases.add(normalized)
                connection.execute(
                    "INSERT INTO aliases(appliance_type_id, alias, normalized_alias) VALUES (?, ?, ?)",
                    (appliance_id, str(alias), normalized),
                )
                alias_count += 1

            for profile in appliance.get("profiles", []):
                profile = _require_mapping(profile, "profile")
                active_min, active_typical, active_max = _range_values(
                    profile, "active_power_w"
                )
                reactive_min, reactive_typical, reactive_max = _range_values(
                    profile, "reactive_power_var"
                )
                pf_min, pf_typical, pf_max = _range_values(profile, "power_factor")
                connection.execute(
                    """
                    INSERT INTO operating_profiles(
                        appliance_type_id, mode, region, voltage_v, frequency_hz,
                        active_min_w, active_typical_w, active_max_w,
                        reactive_min_var, reactive_typical_var, reactive_max_var,
                        apparent_typical_va, power_factor_min, power_factor_typical,
                        power_factor_max, startup_peak_w, duty_cycle, source_id,
                        sample_count, confidence, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        appliance_id,
                        profile["mode"],
                        profile.get("region", "global"),
                        profile.get("voltage_v"),
                        profile.get("frequency_hz"),
                        active_min,
                        active_typical,
                        active_max,
                        reactive_min,
                        reactive_typical,
                        reactive_max,
                        profile.get("apparent_power_typical_va"),
                        pf_min,
                        pf_typical,
                        pf_max,
                        profile.get("startup_peak_w"),
                        profile.get("duty_cycle"),
                        profile["source_id"],
                        profile.get("sample_count"),
                        profile["confidence"],
                        profile.get("notes", ""),
                    ),
                )
                profile_count += 1

    connection.close()
    return {
        "sources": len(sources),
        "appliances": len(appliances),
        "aliases": alias_count,
        "profiles": profile_count,
    }


def main() -> int:
    skill_dir = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seed",
        type=Path,
        default=skill_dir / "assets" / "appliance-profiles.seed.json",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=skill_dir / "assets" / "appliance-profiles.sqlite",
    )
    args = parser.parse_args()
    try:
        result = build_database(args.seed, args.database)
        print(json.dumps({"status": "ok", **result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
