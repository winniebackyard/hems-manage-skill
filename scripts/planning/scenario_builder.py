"""Convert HEMS load and PV forecasts into a validated robust-planning request."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from robust_engine import RobustPlanningInputError, robust_plan

HOURS = 24
CONFIG_SCHEMA_VERSION = "hems-robust-planning-config-v1"
CONFIG_FIELDS = {
    "schema_version",
    "planning_context",
    "scenario_probabilities",
    "pv_relative_uncertainty",
    "import_price_per_kwh",
    "export_price_per_kwh",
    "carbon",
    "battery",
    "shiftable_loads",
    "constraints",
}
REQUIRED_CONFIG_FIELDS = {
    "planning_context",
    "scenario_probabilities",
    "pv_relative_uncertainty",
    "import_price_per_kwh",
}
SCENARIO_IDS = ("optimistic", "expected", "stress")
LOAD_POINT_FIELDS = {"timestamp", "p10", "p50", "p90"}
PV_POINT_FIELDS = {"timestamp", "pv_power"}


class ForecastScenarioInputError(ValueError):
    """Raised when forecast outputs cannot form trustworthy scenarios."""


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ForecastScenarioInputError(
            f"{path} contains unknown field(s): {', '.join(unknown)}"
        )


def _number(
    value: Any,
    path: str,
    *,
    minimum: float = 0.0,
    maximum: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ForecastScenarioInputError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ForecastScenarioInputError(f"{path} must be a finite number")
    if result < minimum:
        raise ForecastScenarioInputError(f"{path} must be >= {minimum}")
    if maximum is not None and result > maximum:
        raise ForecastScenarioInputError(f"{path} must be <= {maximum}")
    return result


def _timestamp(value: Any, path: str) -> datetime:
    if not isinstance(value, str):
        raise ForecastScenarioInputError(
            f"{path} must be an offset-aware ISO 8601 timestamp"
        )
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ForecastScenarioInputError(
            f"{path} must be an offset-aware ISO 8601 timestamp"
        ) from exc
    if result.utcoffset() is None:
        raise ForecastScenarioInputError(f"{path} must include a UTC offset")
    return result


def _forecast_metadata(payload: Any, kind: str) -> dict[str, Any]:
    path = f"{kind}_forecast"
    if not isinstance(payload, dict):
        raise ForecastScenarioInputError(f"{path} must be an object")
    required = {
        "status",
        "schema_version",
        "model",
        "forecast_method",
        "model_bundle_sha256",
        "series_id",
        "horizon_hours",
        "units",
        "warnings",
        "points",
    }
    missing = sorted(required - set(payload))
    if missing:
        raise ForecastScenarioInputError(
            f"{path} is missing required field: {missing[0]}"
        )
    if payload["status"] != "ok":
        raise ForecastScenarioInputError(f"{path}.status must be ok")
    if payload["schema_version"] != "hems-forecast-v1":
        raise ForecastScenarioInputError(
            f"{path}.schema_version must be hems-forecast-v1"
        )
    if payload["model"] != kind:
        raise ForecastScenarioInputError(f"{path}.model must be {kind}")
    if payload["horizon_hours"] != HOURS:
        raise ForecastScenarioInputError(
            f"{path}.horizon_hours must be {HOURS}"
        )
    units = payload["units"]
    expected_units = (
        {"p10_p50_p90": "kW"} if kind == "load" else {"pv_power": "W"}
    )
    if units != expected_units:
        raise ForecastScenarioInputError(
            f"{path}.units must be {expected_units}"
        )
    for name in ("forecast_method", "model_bundle_sha256", "series_id"):
        if not isinstance(payload[name], str) or not payload[name].strip():
            raise ForecastScenarioInputError(
                f"{path}.{name} must be a non-empty string"
            )
    sha256 = payload["model_bundle_sha256"].strip().lower()
    if len(sha256) != 64 or any(
        character not in "0123456789abcdef" for character in sha256
    ):
        raise ForecastScenarioInputError(
            f"{path}.model_bundle_sha256 must be 64 hexadecimal characters"
        )
    warnings = payload["warnings"]
    if (
        not isinstance(warnings, list)
        or any(
            not isinstance(warning, str) or not warning.strip()
            for warning in warnings
        )
    ):
        raise ForecastScenarioInputError(
            f"{path}.warnings must be an array of non-empty strings"
        )
    points = payload["points"]
    if not isinstance(points, list) or len(points) != HOURS:
        raise ForecastScenarioInputError(
            f"{path}.points must contain exactly {HOURS} values"
        )
    return {
        "forecast_method": payload["forecast_method"].strip(),
        "model_bundle_sha256": sha256,
        "series_id": payload["series_id"].strip(),
        "warnings": [warning.strip() for warning in warnings],
        "points": points,
    }


def _load_points(payload: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    metadata = _forecast_metadata(payload, "load")
    parsed = []
    for index, raw in enumerate(metadata["points"]):
        path = f"load_forecast.points[{index}]"
        if not isinstance(raw, dict):
            raise ForecastScenarioInputError(f"{path} must be an object")
        _reject_unknown(raw, LOAD_POINT_FIELDS, path)
        missing = sorted(LOAD_POINT_FIELDS - set(raw))
        if missing:
            raise ForecastScenarioInputError(
                f"{path} is missing required field: {missing[0]}"
            )
        p10 = _number(raw["p10"], f"{path}.p10")
        p50 = _number(raw["p50"], f"{path}.p50")
        p90 = _number(raw["p90"], f"{path}.p90")
        if not p10 <= p50 <= p90:
            raise ForecastScenarioInputError(
                f"{path} must satisfy p10 <= p50 <= p90"
            )
        parsed.append(
            {
                "timestamp": _timestamp(raw["timestamp"], f"{path}.timestamp"),
                "p10": p10,
                "p50": p50,
                "p90": p90,
            }
        )
    return metadata, parsed


def _pv_points(payload: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    metadata = _forecast_metadata(payload, "pv")
    parsed = []
    for index, raw in enumerate(metadata["points"]):
        path = f"pv_forecast.points[{index}]"
        if not isinstance(raw, dict):
            raise ForecastScenarioInputError(f"{path} must be an object")
        _reject_unknown(raw, PV_POINT_FIELDS, path)
        missing = sorted(PV_POINT_FIELDS - set(raw))
        if missing:
            raise ForecastScenarioInputError(
                f"{path} is missing required field: {missing[0]}"
            )
        parsed.append(
            {
                "timestamp": _timestamp(raw["timestamp"], f"{path}.timestamp"),
                "pv_power": _number(raw["pv_power"], f"{path}.pv_power"),
            }
        )
    return metadata, parsed


def _validate_timeline(
    load_points: list[dict[str, Any]],
    pv_points: list[dict[str, Any]],
    planning_start: Any,
) -> None:
    start = _timestamp(planning_start, "planning_context.start")
    start_utc = start.astimezone(timezone.utc)
    for index in range(HOURS):
        load_time = load_points[index]["timestamp"]
        pv_time = pv_points[index]["timestamp"]
        if load_time.astimezone(timezone.utc) != pv_time.astimezone(timezone.utc):
            raise ForecastScenarioInputError(
                f"forecast timestamps differ at hour {index}"
            )
        expected = start_utc + timedelta(hours=index)
        if load_time.astimezone(timezone.utc) != expected:
            raise ForecastScenarioInputError(
                f"forecast timestamp at hour {index} does not match "
                "planning_context.start and hourly cadence"
            )


def _probabilities(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        raise ForecastScenarioInputError(
            "scenario_probabilities must be an object"
        )
    _reject_unknown(raw, set(SCENARIO_IDS), "scenario_probabilities")
    missing = sorted(set(SCENARIO_IDS) - set(raw))
    if missing:
        raise ForecastScenarioInputError(
            f"scenario_probabilities is missing required field: {missing[0]}"
        )
    values = {
        name: _number(
            raw[name],
            f"scenario_probabilities.{name}",
            minimum=0.0,
        )
        for name in SCENARIO_IDS
    }
    if any(value <= 0 for value in values.values()):
        raise ForecastScenarioInputError(
            "scenario probabilities must all be > 0"
        )
    total = sum(values.values())
    if not math.isclose(total, 1.0, abs_tol=1e-6):
        raise ForecastScenarioInputError(
            f"scenario probabilities must sum to 1.0; got {total:.6f}"
        )
    return values


def _source(metadata: dict[str, Any], kind: str) -> str:
    return (
        f"{kind}:series={metadata['series_id']};"
        f"method={metadata['forecast_method']};"
        f"bundle_sha256={metadata['model_bundle_sha256']}"
    )


def build_robust_request(
    load_forecast: Any,
    pv_forecast: Any,
    config: Any,
) -> dict[str, Any]:
    """Build a robust-planning request from two HEMS forecast outputs."""
    if not isinstance(config, dict):
        raise ForecastScenarioInputError("config must be an object")
    _reject_unknown(config, CONFIG_FIELDS, "config")
    missing = sorted(REQUIRED_CONFIG_FIELDS - set(config))
    if missing:
        raise ForecastScenarioInputError(
            f"config is missing required field: {missing[0]}"
        )
    config_schema = config.get("schema_version", CONFIG_SCHEMA_VERSION)
    if config_schema != CONFIG_SCHEMA_VERSION:
        raise ForecastScenarioInputError(
            f"config.schema_version must be {CONFIG_SCHEMA_VERSION}"
        )
    if not isinstance(config["planning_context"], dict):
        raise ForecastScenarioInputError(
            "config.planning_context must be an object"
        )

    probabilities = _probabilities(config["scenario_probabilities"])
    pv_uncertainty = _number(
        config["pv_relative_uncertainty"],
        "pv_relative_uncertainty",
        minimum=0.0,
        maximum=1.0,
    )
    load_meta, load_points = _load_points(load_forecast)
    pv_meta, pv_points = _pv_points(pv_forecast)
    _validate_timeline(
        load_points,
        pv_points,
        config["planning_context"].get("start"),
    )

    warning_evidence = [
        *[f"load: {warning}" for warning in load_meta["warnings"]],
        *[f"pv: {warning}" for warning in pv_meta["warnings"]],
    ]
    source = f"{_source(load_meta, 'load')} | {_source(pv_meta, 'pv')}"
    definitions = (
        ("optimistic", "p10", 1.0 + pv_uncertainty),
        ("expected", "p50", 1.0),
        ("stress", "p90", 1.0 - pv_uncertainty),
    )
    scenarios = []
    for identifier, load_quantile, pv_scale in definitions:
        scenarios.append(
            {
                "id": identifier,
                "probability": probabilities[identifier],
                "load_kwh": [
                    round(point[load_quantile], 6) for point in load_points
                ],
                "pv_kwh": [
                    round(point["pv_power"] * pv_scale / 1000.0, 6)
                    for point in pv_points
                ],
                "provenance": {
                    "source": source,
                    "method": (
                        f"load {load_quantile} kW converted to hourly kWh; "
                        f"PV point forecast scaled by {pv_scale:.6f} and "
                        "converted from W to hourly kWh"
                    ),
                    "warnings": warning_evidence,
                },
            }
        )

    request = {
        "schema_version": "hems-robust-planning-v1",
        "planning_context": config["planning_context"],
        "scenarios": scenarios,
        "import_price_per_kwh": config["import_price_per_kwh"],
        "export_price_per_kwh": config.get(
            "export_price_per_kwh", [0.0] * HOURS
        ),
        "carbon": config.get("carbon"),
        "battery": config.get("battery"),
        "shiftable_loads": config.get("shiftable_loads", []),
        "constraints": config.get("constraints", {}),
    }
    try:
        robust_plan(request)
    except RobustPlanningInputError as exc:
        raise ForecastScenarioInputError(
            f"generated robust request is invalid: {exc}"
        ) from exc
    return request
