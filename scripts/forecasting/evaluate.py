#!/usr/bin/env python3
"""Evaluate timestamp-aligned PV point or load quantile forecasts."""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any


QUANTILES = (("p10", 0.1), ("p50", 0.5), ("p90", 0.9))
MINIMUM_MATCHED_POINTS = 2
MINIMUM_ALIGNMENT_RATIO = 0.8


class ForecastEvaluationError(ValueError):
    """Raised when evaluation input violates the documented contract."""


def _timestamp(value: Any, location: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ForecastEvaluationError(
            f"{location}.timestamp must be a non-empty ISO 8601 string"
        )
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ForecastEvaluationError(
            f"{location}.timestamp must be ISO 8601: {value}"
        ) from exc
    offset = parsed.utcoffset()
    if offset is None:
        raise ForecastEvaluationError(f"{location}.timestamp must include a UTC offset")
    if offset.total_seconds() % 60:
        raise ForecastEvaluationError(
            f"{location}.timestamp UTC offset must use whole minutes"
        )
    if parsed.minute or parsed.second or parsed.microsecond:
        raise ForecastEvaluationError(
            f"{location}.timestamp must be aligned to an hourly boundary"
        )
    return parsed


def _number(value: Any, location: str) -> float:
    if isinstance(value, bool):
        raise ForecastEvaluationError(f"{location} must be numeric")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ForecastEvaluationError(f"{location} must be numeric") from exc
    if not math.isfinite(number) or number < 0:
        raise ForecastEvaluationError(f"{location} must be finite and non-negative")
    return number


def _first_value(point: dict[str, Any], fields: tuple[str, ...], location: str) -> float:
    for field in fields:
        if field in point and point[field] is not None:
            return _number(point[field], f"{location}.{field}")
    raise ForecastEvaluationError(
        f"{location} must include one of: {', '.join(fields)}"
    )


def _parse_points(
    raw_points: Any, *, name: str, model: str
) -> list[tuple[datetime, dict[str, float]]]:
    if not isinstance(raw_points, list) or not raw_points:
        raise ForecastEvaluationError(f"{name} must be a non-empty list")

    parsed: list[tuple[datetime, dict[str, float]]] = []
    for index, raw in enumerate(raw_points):
        location = f"{name}[{index}]"
        if not isinstance(raw, dict):
            raise ForecastEvaluationError(f"{location} must be an object")
        timestamp = _timestamp(raw.get("timestamp"), location)
        if name == "actual":
            fields = (
                ("value", "actual", "pv_power", "pv")
                if model == "pv"
                else ("value", "actual", "load", "load_power")
            )
            values = {"actual": _first_value(raw, fields, location)}
        elif model == "pv":
            values = {
                "forecast": _first_value(raw, ("pv_power", "value"), location)
            }
        else:
            values = {
                field: _number(raw.get(field), f"{location}.{field}")
                for field, _ in QUANTILES
            }
            if not values["p10"] <= values["p50"] <= values["p90"]:
                raise ForecastEvaluationError(
                    f"{location} quantiles must satisfy p10 <= p50 <= p90"
                )
        parsed.append((timestamp, values))

    timestamps = [timestamp for timestamp, _ in parsed]
    if len(set(timestamps)) != len(timestamps):
        raise ForecastEvaluationError(f"{name} timestamps must be unique")
    if any(current <= previous for previous, current in zip(timestamps, timestamps[1:])):
        raise ForecastEvaluationError(f"{name} timestamps must be strictly increasing")
    offsets = {timestamp.utcoffset() for timestamp in timestamps}
    if len(offsets) != 1:
        raise ForecastEvaluationError(
            f"{name} timestamps must use one consistent UTC offset"
        )
    return parsed


def _rounded(value: float) -> float:
    return round(value, 6)


def _point_metrics(actual: list[float], forecast: list[float]) -> dict[str, float | None]:
    if not actual:
        return {"mae": None, "rmse": None, "wape": None, "bias": None}
    errors = [predicted - observed for observed, predicted in zip(actual, forecast)]
    absolute_errors = [abs(error) for error in errors]
    denominator = sum(abs(value) for value in actual)
    return {
        "mae": _rounded(sum(absolute_errors) / len(errors)),
        "rmse": _rounded(math.sqrt(sum(error * error for error in errors) / len(errors))),
        "wape": _rounded(100 * sum(absolute_errors) / denominator)
        if denominator
        else None,
        "bias": _rounded(sum(errors) / len(errors)),
    }


def _pinball(observed: float, predicted: float, quantile: float) -> float:
    error = observed - predicted
    return max(quantile * error, (quantile - 1) * error)


def evaluate_forecast(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and evaluate timestamped actual and forecast points."""
    if not isinstance(payload, dict):
        raise ForecastEvaluationError("evaluation input root must be an object")
    model = payload.get("model")
    if model not in {"pv", "load"}:
        raise ForecastEvaluationError("model must be 'pv' or 'load'")

    actual_points = _parse_points(payload.get("actual"), name="actual", model=model)
    forecast_points = _parse_points(
        payload.get("forecast"), name="forecast", model=model
    )
    offsets = {
        timestamp.utcoffset()
        for timestamp, _ in actual_points + forecast_points
    }
    if len(offsets) != 1:
        raise ForecastEvaluationError(
            "actual and forecast timestamps must use the same UTC offset"
        )

    actual_by_time = dict(actual_points)
    forecast_by_time = dict(forecast_points)
    actual_times = set(actual_by_time)
    forecast_times = set(forecast_by_time)
    matched_times = sorted(actual_times & forecast_times)
    missing_actual = sorted(forecast_times - actual_times)
    missing_forecast = sorted(actual_times - forecast_times)
    union_count = len(actual_times | forecast_times)
    alignment_ratio = len(matched_times) / union_count

    actual_values = [actual_by_time[item]["actual"] for item in matched_times]
    central_values = [
        forecast_by_time[item]["forecast" if model == "pv" else "p50"]
        for item in matched_times
    ]
    metrics = _point_metrics(actual_values, central_values)
    hourly_errors = []
    for timestamp, observed, predicted in zip(
        matched_times, actual_values, central_values
    ):
        error = predicted - observed
        hourly_errors.append(
            {
                "timestamp": timestamp.isoformat(),
                "actual": _rounded(observed),
                "forecast": _rounded(predicted),
                "error": _rounded(error),
                "absolute_error": _rounded(abs(error)),
            }
        )

    quantile_metrics = None
    if model == "load":
        pinball = {
            field: (
                _rounded(
                    sum(
                        _pinball(
                            actual_by_time[timestamp]["actual"],
                            forecast_by_time[timestamp][field],
                            quantile,
                        )
                        for timestamp in matched_times
                    )
                    / len(matched_times)
                )
                if matched_times
                else None
            )
            for field, quantile in QUANTILES
        }
        valid_losses = [value for value in pinball.values() if value is not None]
        covered = sum(
            forecast_by_time[timestamp]["p10"]
            <= actual_by_time[timestamp]["actual"]
            <= forecast_by_time[timestamp]["p90"]
            for timestamp in matched_times
        )
        quantile_metrics = {
            "p10_p90_coverage": _rounded(covered / len(matched_times))
            if matched_times
            else None,
            "pinball_loss": pinball,
            "mean_pinball_loss": _rounded(sum(valid_losses) / len(valid_losses))
            if valid_losses
            else None,
        }

    enough = (
        len(matched_times) >= MINIMUM_MATCHED_POINTS
        and alignment_ratio >= MINIMUM_ALIGNMENT_RATIO
    )
    return {
        "schema_version": "hems-forecast-evaluation-v1",
        "model": model,
        "matched_points": len(matched_times),
        "alignment_ratio": _rounded(alignment_ratio),
        "missing_points": {
            "actual": [timestamp.isoformat() for timestamp in missing_actual],
            "forecast": [timestamp.isoformat() for timestamp in missing_forecast],
        },
        "sufficient_for_evaluation": enough,
        "sufficiency_criteria": {
            "minimum_matched_points": MINIMUM_MATCHED_POINTS,
            "minimum_alignment_ratio": MINIMUM_ALIGNMENT_RATIO,
        },
        "metrics": metrics,
        "hourly_errors": hourly_errors,
        "quantile_metrics": quantile_metrics,
    }


def _reject_json_constant(value: str) -> None:
    raise ForecastEvaluationError(f"evaluation JSON contains non-finite value: {value}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="预测评估 JSON 文件")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    args = parser.parse_args()
    try:
        payload = json.loads(
            args.input.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
        )
        result = {"status": "ok", **evaluate_forecast(payload)}
    except (OSError, json.JSONDecodeError, ForecastEvaluationError) as exc:
        result = {"status": "error", "error": str(exc)}
        exit_code = 1
    else:
        exit_code = 0

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
