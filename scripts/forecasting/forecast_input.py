from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping


HISTORY_HOURS = 168
FORECAST_HOURS = 24
MAX_ABSOLUTE_VALUE = 1_000_000_000_000.0

# Bounds are deliberately generous enough for both documented units (load in kW,
# PV in W) while rejecting signs and magnitudes that are physically impossible.
VALUE_RANGES = {
    "load": (0.0, 1_000_000_000.0),
    "load_power": (0.0, 1_000_000_000.0),
    "load_power_conversion": (0.0, 1_000_000_000.0),
    "load_power_convertion": (0.0, 1_000_000_000.0),
    "pv": (0.0, 1_000_000_000.0),
    "pv_power": (0.0, 1_000_000_000.0),
    "target": (0.0, 1_000_000_000.0),
    "total_power": (0.0, 1_000_000_000.0),
    "solar_radiation": (0.0, 2_000.0),
    "srad": (0.0, 2_000.0),
    "humidity": (0.0, 100.0),
    "hum": (0.0, 100.0),
    "hum_weather": (0.0, 100.0),
    "tmax": (-100.0, 100.0),
    "tmin": (-100.0, 100.0),
    "vp": (0.0, 200.0),
    "wind_power": (0.0, 1_000_000_000.0),
    "wp": (0.0, 1_000_000_000.0),
    "e_pv_today": (0.0, MAX_ABSOLUTE_VALUE),
    "julian": (1.0, 366.0),
    "swe": (0.0, 1_000_000.0),
    "dayl": (0.0, 86_400.0),
    "history_days": (1.0, 3_650.0),
    "data_quality_score": (0.0, 1.0),
    "load_mean": (0.0, 1_000_000_000.0),
    "load_std": (0.0, 1_000_000_000.0),
    "load_max": (0.0, 1_000_000_000.0),
    "load_p95": (0.0, 1_000_000_000.0),
    "load_factor": (0.0, 1.0),
    "profile_confidence": (0.0, 1.0),
    "has_external_cluster": (0.0, 1.0),
}


class ForecastInputError(ValueError):
    pass


@dataclass(frozen=True)
class ForecastRecord:
    timestamp: datetime
    values: dict[str, float]


@dataclass(frozen=True)
class ForecastRequest:
    series_id: str
    history: tuple[ForecastRecord, ...]
    future: tuple[ForecastRecord, ...]
    profile: Mapping[str, float]


def _parse_timestamp(value: Any, *, location: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ForecastInputError(f"{location}.timestamp must be a non-empty ISO-8601 string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ForecastInputError(f"{location}.timestamp must be ISO-8601: {value}") from exc
    offset = parsed.utcoffset()
    if offset is None:
        raise ForecastInputError(f"{location}.timestamp must include a UTC offset")
    if offset.total_seconds() % 60:
        raise ForecastInputError(f"{location}.timestamp UTC offset must use whole minutes")
    if parsed.minute or parsed.second or parsed.microsecond:
        raise ForecastInputError(f"{location}.timestamp must be aligned to an hourly boundary")
    return parsed


def _parse_number(value: Any, *, location: str, key: str | None = None) -> float:
    if isinstance(value, bool):
        raise ForecastInputError(f"{location} must be numeric, got {value!r}")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ForecastInputError(f"{location} must be numeric, got {value!r}") from exc
    if not math.isfinite(parsed):
        raise ForecastInputError(f"{location} must be finite")

    lower, upper = VALUE_RANGES.get(
        str(key).lower() if key is not None else "",
        (-MAX_ABSOLUTE_VALUE, MAX_ABSOLUTE_VALUE),
    )
    if not lower <= parsed <= upper:
        raise ForecastInputError(
            f"{location} must be between {lower:g} and {upper:g}, got {parsed:g}"
        )
    return parsed


def _reject_json_constant(value: str) -> None:
    raise ForecastInputError(f"Forecast JSON contains non-finite value: {value}")


def _parse_records(value: Any, *, name: str, expected: int) -> tuple[ForecastRecord, ...]:
    if not isinstance(value, list) or len(value) != expected:
        raise ForecastInputError(f"{name} must contain exactly {expected} hourly records")

    records = []
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise ForecastInputError(f"{name}[{index}] must be an object")
        timestamp = _parse_timestamp(raw.get("timestamp"), location=f"{name}[{index}]")
        values = {}
        for key, item in raw.items():
            if key == "timestamp" or item is None:
                continue
            values[str(key)] = _parse_number(
                item, location=f"{name}[{index}].{key}", key=str(key)
            )
        if "tmin" in values and "tmax" in values and values["tmin"] > values["tmax"]:
            raise ForecastInputError(f"{name}[{index}].tmin must not exceed tmax")
        records.append(ForecastRecord(timestamp=timestamp, values=values))

    for previous, current in zip(records, records[1:]):
        if current.timestamp == previous.timestamp:
            raise ForecastInputError(
                f"{name} contains a duplicate timestamp; hourly timestamps must be unique"
            )
        if current.timestamp - previous.timestamp != timedelta(hours=1):
            raise ForecastInputError(f"{name} must be strictly ordered, contiguous hourly data")
    return tuple(records)


def _validate_timezones(records: tuple[ForecastRecord, ...]) -> None:
    offsets = {record.timestamp.utcoffset() for record in records}
    if len(offsets) != 1:
        raise ForecastInputError("history and future timestamps must use the same UTC offset")

    instants = [record.timestamp.astimezone(timezone.utc) for record in records]
    if len(set(instants)) != len(instants):
        raise ForecastInputError("history and future contain duplicate timestamps")


def load_forecast_request(path: str | Path) -> ForecastRequest:
    input_path = Path(path)
    try:
        payload = json.loads(
            input_path.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise ForecastInputError(f"Failed to read forecast JSON {input_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ForecastInputError("Forecast input root must be an object")

    history = _parse_records(payload.get("history"), name="history", expected=HISTORY_HOURS)
    future = _parse_records(payload.get("future"), name="future", expected=FORECAST_HOURS)
    _validate_timezones(history + future)
    if future[0].timestamp - history[-1].timestamp != timedelta(hours=1):
        raise ForecastInputError("future must start exactly one hour after history ends")

    raw_profile = payload.get("profile", {})
    if not isinstance(raw_profile, dict):
        raise ForecastInputError("profile must be an object when supplied")
    profile = {}
    for key, value in raw_profile.items():
        profile[str(key)] = _parse_number(
            value, location=f"profile.{key}", key=str(key)
        )

    return ForecastRequest(
        series_id=str(payload.get("series_id") or "default"),
        history=history,
        future=future,
        profile=profile,
    )
