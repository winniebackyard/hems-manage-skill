#!/usr/bin/env python3
"""Normalize CSV or Home Assistant history into the HEMS time-series contract."""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import sys
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from timeseries.validate import POWER_FIELDS, validate_timeseries  # noqa: E402

MAPPING_SCHEMA_VERSION = "hems-ingestion-mapping-v1"
ADAPTER_SCHEMA_VERSION = "hems-ingestion-v1"
TIMESERIES_SCHEMA_VERSION = "hems-timeseries-v1"
POWER_UNIT_SCALE = {"W": 1.0, "kW": 1000.0, "MW": 1_000_000.0}
ENERGY_UNIT_SCALE_WH = {"Wh": 1.0, "kWh": 1000.0, "MWh": 1_000_000.0}
MAPPING_FIELDS = {
    "schema_version",
    "source_type",
    "source_id",
    "source_name",
    "timestamp",
    "channels",
    "site_capabilities",
    "expected_interval_minutes",
    "interval_tolerance_ratio",
    "flow_deadband_w",
    "period_end",
    "final_interval_minutes",
    "missing_values",
    "resample",
}
TIMESTAMP_FIELDS = {"field", "format", "timezone"}
CHANNEL_FIELDS = {"source", "unit", "measurement"}
RESAMPLE_FIELDS = {"start", "end", "interval_minutes", "max_age_minutes"}
DEFAULT_MISSING_VALUES = {"", "null", "none", "unknown", "unavailable"}


class IngestionError(ValueError):
    """Raised when source data or its mapping cannot be normalized safely."""


def _reject_unknown(mapping: Mapping[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise IngestionError(f"{path} contains unknown field(s): {', '.join(unknown)}")


def _positive_number(value: Any, path: str) -> float:
    if isinstance(value, bool):
        raise IngestionError(f"{path} must be a finite number greater than zero")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise IngestionError(f"{path} must be a finite number greater than zero") from exc
    if not math.isfinite(number) or number <= 0:
        raise IngestionError(f"{path} must be a finite number greater than zero")
    return number


def _mapping(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise IngestionError("mapping must be a JSON object")
    _reject_unknown(raw, MAPPING_FIELDS, "mapping")
    version = raw.get("schema_version", MAPPING_SCHEMA_VERSION)
    if version != MAPPING_SCHEMA_VERSION:
        raise IngestionError(f"schema_version must be {MAPPING_SCHEMA_VERSION}")
    source_type = raw.get("source_type")
    if source_type not in {"csv", "home_assistant_history"}:
        raise IngestionError("source_type must be csv or home_assistant_history")
    source_id = raw.get("source_id")
    if not isinstance(source_id, str) or not source_id.strip():
        raise IngestionError("source_id must be a non-empty string")
    channels = raw.get("channels")
    if not isinstance(channels, dict) or not channels:
        raise IngestionError("channels must be a non-empty object")
    unknown_channels = sorted(set(channels) - set(POWER_FIELDS))
    if unknown_channels:
        raise IngestionError(f"channels contains unsupported target(s): {', '.join(unknown_channels)}")
    normalized_channels = {}
    sources = set()
    for target, spec in channels.items():
        path = f"channels.{target}"
        if not isinstance(spec, dict):
            raise IngestionError(f"{path} must be an object")
        _reject_unknown(spec, CHANNEL_FIELDS, path)
        source = spec.get("source")
        unit = spec.get("unit")
        measurement = spec.get("measurement", "power")
        if not isinstance(source, str) or not source.strip():
            raise IngestionError(f"{path}.source must be a non-empty string")
        if source in sources:
            raise IngestionError(f"source is mapped more than once: {source}")
        if measurement not in {"power", "cumulative_energy"}:
            raise IngestionError(
                f"{path}.measurement must be power or cumulative_energy"
            )
        if measurement == "power" and unit not in POWER_UNIT_SCALE:
            raise IngestionError(f"{path}.unit must be W, kW, or MW for power")
        if measurement == "cumulative_energy":
            if source_type != "home_assistant_history":
                raise IngestionError(
                    f"{path}.measurement cumulative_energy is only supported "
                    "for Home Assistant history"
                )
            if unit not in ENERGY_UNIT_SCALE_WH:
                raise IngestionError(
                    f"{path}.unit must be Wh, kWh, or MWh for cumulative_energy"
                )
        sources.add(source)
        normalized_channels[target] = {
            "source": source,
            "unit": unit,
            "measurement": measurement,
        }
    result = dict(raw)
    result["schema_version"] = version
    result["source_id"] = source_id.strip()
    result["channels"] = normalized_channels
    if "expected_interval_minutes" in result:
        result["expected_interval_minutes"] = _positive_number(
            result["expected_interval_minutes"], "expected_interval_minutes"
        )
    if "final_interval_minutes" in result:
        result["final_interval_minutes"] = _positive_number(
            result["final_interval_minutes"], "final_interval_minutes"
        )
    if "period_end" in result and "final_interval_minutes" in result:
        raise IngestionError("period_end and final_interval_minutes cannot be combined")
    return result


def _zone(name: Any, path: str) -> ZoneInfo:
    if not isinstance(name, str) or not name.strip():
        raise IngestionError(f"{path} must be an IANA timezone name")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise IngestionError(f"{path} is not an available IANA timezone: {name}") from exc


def _localize(naive: datetime, zone: ZoneInfo, path: str) -> datetime:
    candidates = []
    for fold in (0, 1):
        aware = naive.replace(tzinfo=zone, fold=fold)
        roundtrip = aware.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
        if roundtrip == naive:
            candidates.append(aware)
    unique_offsets = {item.utcoffset() for item in candidates}
    if not candidates:
        raise IngestionError(f"{path} is a nonexistent local time")
    if len(unique_offsets) > 1:
        raise IngestionError(f"{path} is ambiguous; include an explicit UTC offset")
    return candidates[0]


def _parse_timestamp(value: Any, spec: Mapping[str, Any], path: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise IngestionError(f"{path} must be a non-empty timestamp")
    timestamp_format = spec.get("format", "iso8601")
    try:
        if timestamp_format == "iso8601":
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        elif isinstance(timestamp_format, str) and timestamp_format:
            parsed = datetime.strptime(value, timestamp_format)
        else:
            raise IngestionError(f"{path} timestamp format must be iso8601 or strptime text")
    except ValueError as exc:
        raise IngestionError(f"{path} is not a valid timestamp: {value}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        if "timezone" not in spec:
            raise IngestionError(f"{path} is naive and timestamp.timezone is not configured")
        parsed = _localize(parsed, _zone(spec["timezone"], "timestamp.timezone"), path)
    return parsed


def _power(value: Any, unit: str, path: str, missing: set[str]) -> float | None:
    if value is None or (isinstance(value, str) and value.strip().lower() in missing):
        return None
    if isinstance(value, bool):
        raise IngestionError(f"{path} must be numeric or a configured missing value")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise IngestionError(f"{path} must be numeric or a configured missing value") from exc
    if not math.isfinite(number):
        raise IngestionError(f"{path} must be finite")
    return number * POWER_UNIT_SCALE[unit]


def _energy_wh(value: Any, unit: str, path: str, missing: set[str]) -> float | None:
    if value is None or (isinstance(value, str) and value.strip().lower() in missing):
        return None
    if isinstance(value, bool):
        raise IngestionError(f"{path} must be numeric or a configured missing value")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise IngestionError(f"{path} must be numeric or a configured missing value") from exc
    if not math.isfinite(number) or number < 0:
        raise IngestionError(f"{path} must be finite and non-negative")
    return number * ENERGY_UNIT_SCALE_WH[unit]


def _base_output(mapping: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": TIMESERIES_SCHEMA_VERSION,
        "interval_semantics": "left_endpoint_average",
        "points": [],
    }
    for field in (
        "site_capabilities",
        "expected_interval_minutes",
        "interval_tolerance_ratio",
        "flow_deadband_w",
    ):
        if field in mapping:
            result[field] = mapping[field]
    return result


def _missing_values(mapping: Mapping[str, Any]) -> set[str]:
    raw = mapping.get("missing_values", sorted(DEFAULT_MISSING_VALUES))
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise IngestionError("missing_values must be an array of strings")
    return {item.strip().lower() for item in raw}


def _transformations(mapping: Mapping[str, Any]) -> list[dict[str, Any]]:
    transformations = []
    for target, spec in sorted(mapping["channels"].items()):
        if spec["measurement"] == "power":
            transformations.append(
                {
                    "target": target,
                    "source": spec["source"],
                    "measurement": "power",
                    "operation": "unit_scale",
                    "source_unit": spec["unit"],
                    "target_unit": "W",
                    "scale": POWER_UNIT_SCALE[spec["unit"]],
                }
            )
        else:
            transformations.append(
                {
                    "target": target,
                    "source": spec["source"],
                    "measurement": "cumulative_energy",
                    "operation": "interval_delta_to_average_power",
                    "source_unit": spec["unit"],
                    "target_unit": "W",
                    "energy_scale_to_wh": ENERGY_UNIT_SCALE_WH[spec["unit"]],
                }
            )
    return transformations


def _attach_provenance(
    result: dict[str, Any],
    mapping: dict[str, Any],
    *,
    source_name: str,
    input_records: int,
    quality: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    result["provenance"] = {
        "adapter_schema_version": ADAPTER_SCHEMA_VERSION,
        "source_type": mapping["source_type"],
        "source_id": mapping["source_id"],
        "source_name": mapping.get("source_name", source_name),
        "record_counts": {
            "input": input_records,
            "output": len(result["points"]),
        },
        "channel_mappings": mapping["channels"],
        "quality": quality,
        "transformations": _transformations(mapping),
        "warnings": warnings,
    }
    validation = validate_timeseries(result)
    result["provenance"]["validation_summary"] = {
        "valid": validation["valid"],
        "issues": validation["issues"],
        "workflow_readiness": validation["workflow_readiness"],
    }
    validate_timeseries(result)
    return result


def normalize_csv(path: str | Path, raw_mapping: Any) -> dict[str, Any]:
    mapping = _mapping(raw_mapping)
    if mapping["source_type"] != "csv":
        raise IngestionError("CSV normalization requires source_type csv")
    timestamp_spec = mapping.get("timestamp")
    if not isinstance(timestamp_spec, dict):
        raise IngestionError("timestamp must be an object for CSV input")
    _reject_unknown(timestamp_spec, TIMESTAMP_FIELDS, "timestamp")
    timestamp_field = timestamp_spec.get("field")
    if not isinstance(timestamp_field, str) or not timestamp_field.strip():
        raise IngestionError("timestamp.field must be a non-empty column name")
    missing = _missing_values(mapping)
    source_path = Path(path)
    try:
        with source_path.open("r", encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise IngestionError(f"failed to read CSV: {exc}") from exc
    if not rows:
        raise IngestionError("CSV contains no data rows")
    required_columns = {timestamp_field, *[spec["source"] for spec in mapping["channels"].values()]}
    missing_columns = sorted(required_columns - set(rows[0]))
    if missing_columns:
        raise IngestionError(f"CSV is missing column(s): {', '.join(missing_columns)}")

    parsed_points = []
    missing_by_channel = {field: 0 for field in mapping["channels"]}
    for index, row in enumerate(rows):
        timestamp = _parse_timestamp(
            row.get(timestamp_field), timestamp_spec, f"rows[{index}].{timestamp_field}"
        )
        point: dict[str, Any] = {"timestamp": timestamp.isoformat(), "_timestamp": timestamp}
        for target, spec in mapping["channels"].items():
            value = _power(
                row.get(spec["source"]),
                spec["unit"],
                f"rows[{index}].{spec['source']}",
                missing,
            )
            point[target] = value
            if value is None:
                missing_by_channel[target] += 1
        parsed_points.append(point)
    was_sorted = all(
        parsed_points[index]["_timestamp"] <= parsed_points[index + 1]["_timestamp"]
        for index in range(len(parsed_points) - 1)
    )
    parsed_points.sort(key=lambda point: point["_timestamp"])
    for point in parsed_points:
        point.pop("_timestamp")

    result = _base_output(mapping)
    result["points"] = parsed_points
    if "period_end" in mapping:
        result["period_end"] = _parse_timestamp(
            mapping["period_end"], timestamp_spec, "period_end"
        ).isoformat()
    elif "final_interval_minutes" in mapping:
        final_timestamp = datetime.fromisoformat(parsed_points[-1]["timestamp"])
        end_utc = final_timestamp.astimezone(timezone.utc) + timedelta(
            minutes=mapping["final_interval_minutes"]
        )
        result["period_end"] = end_utc.astimezone(final_timestamp.tzinfo).isoformat()
    warnings = [] if was_sorted else ["source_rows_were_sorted_by_timestamp"]
    return _attach_provenance(
        result,
        mapping,
        source_name=source_path.name,
        input_records=len(rows),
        quality={"missing_by_channel": missing_by_channel, "rows_reordered": not was_sorted},
        warnings=warnings,
    )


def _ha_series(payload: Any, mapping: Mapping[str, Any]) -> tuple[dict[str, list[dict[str, Any]]], int]:
    if not isinstance(payload, list):
        raise IngestionError("Home Assistant history must be an array of entity histories")
    requested = {spec["source"] for spec in mapping["channels"].values()}
    series: dict[str, list[dict[str, Any]]] = {}
    input_records = 0
    for group_index, group in enumerate(payload):
        if not isinstance(group, list) or not group:
            continue
        first = group[0]
        if not isinstance(first, dict):
            raise IngestionError(f"history[{group_index}][0] must be an object")
        entity_id = first.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id:
            raise IngestionError(f"history[{group_index}][0].entity_id is required")
        if entity_id not in requested:
            continue
        records = []
        for state_index, state in enumerate(group):
            input_records += 1
            if not isinstance(state, dict):
                raise IngestionError(
                    f"history[{group_index}][{state_index}] must be an object"
                )
            timestamp_text = state.get("last_changed", state.get("last_updated"))
            timestamp = _parse_timestamp(
                timestamp_text,
                {"format": "iso8601"},
                f"history[{group_index}][{state_index}].last_changed",
            )
            attributes = state.get("attributes", {})
            if attributes is not None and not isinstance(attributes, dict):
                raise IngestionError(
                    f"history[{group_index}][{state_index}].attributes must be an object"
                )
            records.append(
                {
                    "timestamp": timestamp.astimezone(timezone.utc),
                    "state": state.get("state"),
                    "unit": (attributes or {}).get("unit_of_measurement"),
                    "state_class": (attributes or {}).get("state_class"),
                    "device_class": (attributes or {}).get("device_class"),
                }
            )
        records.sort(key=lambda item: item["timestamp"])
        series[entity_id] = records
    missing_entities = sorted(requested - set(series))
    if missing_entities:
        raise IngestionError(
            f"Home Assistant history is missing entity/entities: {', '.join(missing_entities)}"
        )
    return series, input_records


def normalize_home_assistant(payload: Any, raw_mapping: Any) -> dict[str, Any]:
    mapping = _mapping(raw_mapping)
    if mapping["source_type"] != "home_assistant_history":
        raise IngestionError(
            "Home Assistant normalization requires source_type home_assistant_history"
        )
    if "timestamp" in mapping:
        raise IngestionError("timestamp mapping is only valid for CSV input")
    resample = mapping.get("resample")
    if not isinstance(resample, dict):
        raise IngestionError("resample must be an object for Home Assistant history")
    _reject_unknown(resample, RESAMPLE_FIELDS, "resample")
    for field in ("start", "end", "interval_minutes", "max_age_minutes"):
        if field not in resample:
            raise IngestionError(f"resample.{field} is required")
    start = _parse_timestamp(resample["start"], {"format": "iso8601"}, "resample.start")
    end = _parse_timestamp(resample["end"], {"format": "iso8601"}, "resample.end")
    start_utc = start.astimezone(timezone.utc)
    end_utc = end.astimezone(timezone.utc)
    if end_utc <= start_utc:
        raise IngestionError("resample.end must be later than resample.start")
    interval_minutes = _positive_number(
        resample["interval_minutes"], "resample.interval_minutes"
    )
    max_age_minutes = _positive_number(
        resample["max_age_minutes"], "resample.max_age_minutes"
    )
    interval_seconds = interval_minutes * 60
    duration_seconds = (end_utc - start_utc).total_seconds()
    quotient = duration_seconds / interval_seconds
    if not math.isclose(quotient, round(quotient), abs_tol=1e-9):
        raise IngestionError("resample range must contain a whole number of intervals")

    series, input_records = _ha_series(payload, mapping)
    missing = _missing_values(mapping)
    targets = {}
    for target, spec in mapping["channels"].items():
        records = series[spec["source"]]
        observed_units = {item["unit"] for item in records if item["unit"] is not None}
        observed_state_classes = {
            item["state_class"] for item in records if item["state_class"] is not None
        }
        observed_device_classes = {
            item["device_class"] for item in records if item["device_class"] is not None
        }
        if spec["measurement"] == "power":
            if observed_state_classes & {"total", "total_increasing"}:
                raise IngestionError(
                    f"{spec['source']} is an accumulating sensor; configure "
                    "measurement cumulative_energy or import power measurements"
                )
            if "energy" in observed_device_classes:
                raise IngestionError(
                    f"{spec['source']} has device_class energy; it cannot be "
                    "mapped to instantaneous power"
                )
        else:
            if not observed_state_classes & {"total", "total_increasing"}:
                raise IngestionError(
                    f"{spec['source']} cumulative_energy requires Home Assistant "
                    "state_class total or total_increasing"
                )
            if observed_device_classes != {"energy"}:
                raise IngestionError(
                    f"{spec['source']} cumulative_energy requires device_class energy"
                )
        if (
            spec["measurement"] == "cumulative_energy"
            and observed_units != {spec["unit"]}
        ):
            values = (
                ", ".join(sorted(str(item) for item in observed_units))
                if observed_units
                else "none"
            )
            raise IngestionError(
                f"{spec['source']} observed unit(s) {values} do not match "
                f"configured {spec['unit']}"
            )
        if (
            spec["measurement"] == "power"
            and observed_units
            and observed_units != {spec["unit"]}
        ):
            values = ", ".join(sorted(str(item) for item in observed_units))
            raise IngestionError(
                f"{spec['source']} observed unit(s) {values} do not match configured {spec['unit']}"
            )
        targets[target] = {
            "spec": spec,
            "records": records,
            "timestamps": [item["timestamp"] for item in records],
        }

    result = _base_output(mapping)
    result["expected_interval_minutes"] = interval_minutes
    result["period_end"] = end_utc.isoformat()
    stale_by_channel = {field: 0 for field in targets}
    missing_by_channel = {field: 0 for field in targets}
    energy_reset_by_channel = {
        field: 0
        for field, data in targets.items()
        if data["spec"]["measurement"] == "cumulative_energy"
    }
    ambiguous_energy_timing_by_channel = {
        field: 0
        for field, data in targets.items()
        if data["spec"]["measurement"] == "cumulative_energy"
    }
    points = []
    count = int(round(quotient))
    for offset in range(count):
        cursor = start_utc + timedelta(seconds=offset * interval_seconds)
        interval_end = cursor + timedelta(seconds=interval_seconds)
        point: dict[str, Any] = {"timestamp": cursor.isoformat()}
        for target, data in targets.items():
            start_index = bisect.bisect_right(data["timestamps"], cursor) - 1
            value = None
            if data["spec"]["measurement"] == "power":
                if start_index >= 0:
                    record = data["records"][start_index]
                    age_minutes = (
                        cursor - record["timestamp"]
                    ).total_seconds() / 60
                    if age_minutes <= max_age_minutes:
                        value = _power(
                            record["state"],
                            data["spec"]["unit"],
                            f"{data['spec']['source']} at "
                            f"{record['timestamp'].isoformat()}",
                            missing,
                        )
                    else:
                        stale_by_channel[target] += 1
                if value is None:
                    missing_by_channel[target] += 1
            else:
                end_index = (
                    bisect.bisect_right(data["timestamps"], interval_end) - 1
                )
                boundary_indexes = (start_index, end_index)
                if min(boundary_indexes) < 0:
                    missing_by_channel[target] += 1
                else:
                    start_record = data["records"][start_index]
                    end_record = data["records"][end_index]
                    start_age = (
                        cursor - start_record["timestamp"]
                    ).total_seconds() / 60
                    end_age = (
                        interval_end - end_record["timestamp"]
                    ).total_seconds() / 60
                    if max(start_age, end_age) > max_age_minutes:
                        stale_by_channel[target] += 1
                        missing_by_channel[target] += 1
                    else:
                        interval_values = []
                        for record_index in range(start_index, end_index + 1):
                            record = data["records"][record_index]
                            interval_values.append(
                                _energy_wh(
                                    record["state"],
                                    data["spec"]["unit"],
                                    f"{data['spec']['source']} at "
                                    f"{record['timestamp'].isoformat()}",
                                    missing,
                                )
                            )
                        has_missing = any(
                            item is None for item in interval_values
                        )
                        has_reset = any(
                            later < earlier
                            for earlier, later in zip(
                                interval_values, interval_values[1:]
                            )
                            if earlier is not None and later is not None
                        )
                        has_ambiguous_timing = any(
                            later_value > earlier_value
                            and (
                                later_record["timestamp"]
                                - earlier_record["timestamp"]
                            ).total_seconds()
                            > interval_seconds + 1e-9
                            for earlier_record, later_record, earlier_value, later_value
                            in zip(
                                data["records"][start_index:end_index],
                                data["records"][start_index + 1 : end_index + 1],
                                interval_values,
                                interval_values[1:],
                            )
                            if earlier_value is not None
                            and later_value is not None
                        )
                        if has_missing:
                            missing_by_channel[target] += 1
                        elif has_reset:
                            energy_reset_by_channel[target] += 1
                            missing_by_channel[target] += 1
                        elif has_ambiguous_timing:
                            ambiguous_energy_timing_by_channel[target] += 1
                            missing_by_channel[target] += 1
                        else:
                            start_wh = interval_values[0]
                            end_wh = interval_values[-1]
                            value = (end_wh - start_wh) / (
                                interval_seconds / 3600
                            )
            point[target] = value
        points.append(point)
    result["points"] = points
    warnings = []
    if any(stale_by_channel.values()):
        warnings.append("stale_states_were_not_carried_forward")
    if any(missing_by_channel.values()):
        warnings.append("unavailable_states_were_preserved_as_missing")
    if any(energy_reset_by_channel.values()):
        warnings.append("cumulative_energy_resets_were_preserved_as_missing")
    if any(ambiguous_energy_timing_by_channel.values()):
        warnings.append(
            "cumulative_energy_changes_spanning_multiple_intervals_"
            "were_preserved_as_missing"
        )
    return _attach_provenance(
        result,
        mapping,
        source_name="home-assistant-history.json",
        input_records=input_records,
        quality={
            "missing_by_channel": missing_by_channel,
            "stale_by_channel": stale_by_channel,
            "energy_reset_by_channel": energy_reset_by_channel,
            "ambiguous_energy_timing_by_channel": (
                ambiguous_energy_timing_by_channel
            ),
            "resample_method": "previous_with_max_age_and_interval_energy_delta",
            "max_age_minutes": max_age_minutes,
        },
        warnings=warnings,
    )


def normalize_file(input_path: str | Path, raw_mapping: Any) -> dict[str, Any]:
    mapping = _mapping(raw_mapping)
    if mapping["source_type"] == "csv":
        return normalize_csv(input_path, mapping)
    try:
        payload = json.loads(Path(input_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IngestionError(f"failed to read Home Assistant JSON: {exc}") from exc
    return normalize_home_assistant(payload, mapping)


def _write_json(payload: dict[str, Any], output: Path | None) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if output is None:
        print(rendered, end="")
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--mapping", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        raw_mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
        result = normalize_file(args.input, raw_mapping)
    except (OSError, json.JSONDecodeError, IngestionError, ValueError) as exc:
        _write_json({"status": "error", "error": str(exc)}, args.output)
        return 2
    _write_json(result, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
