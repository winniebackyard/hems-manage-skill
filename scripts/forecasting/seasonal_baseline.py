from __future__ import annotations

import math


LOAD_ALIASES = (
    "load",
    "load_power",
    "load_power_conversion",
    "load_power_convertion",
)


def _load_value(record) -> float:
    for alias in LOAD_ALIASES:
        value = record.values.get(alias)
        if value is not None:
            return float(value)
    raise ValueError("seasonal-naive forecast requires load history for all 168 hours")


def _quantile(values, probability: float) -> float:
    ordered = sorted(float(value) for value in values)
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def seasonal_naive_load(request):
    """Build hourly load quantiles from the seven same-hour history samples."""
    by_hour = {hour: [] for hour in range(24)}
    for record in request.history:
        by_hour[record.timestamp.hour].append(_load_value(record))

    if any(len(samples) != 7 for samples in by_hour.values()):
        raise ValueError(
            "seasonal-naive forecast requires exactly seven history samples per hour"
        )

    points = []
    for record in request.future:
        samples = by_hour[record.timestamp.hour]
        points.append(
            {
                "timestamp": record.timestamp.isoformat(),
                "p10": round(_quantile(samples, 0.1), 6),
                "p50": round(_quantile(samples, 0.5), 6),
                "p90": round(_quantile(samples, 0.9), 6),
            }
        )
    return points
