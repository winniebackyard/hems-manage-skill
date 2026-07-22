from __future__ import annotations

from typing import Iterable

import numpy as np
import pandas as pd

from forecast_input import ForecastInputError, ForecastRecord, ForecastRequest


ALIASES = {
    "load": ("load", "load_power", "load_power_conversion", "load_power_convertion"),
    "target": ("pv", "pv_power", "target", "total_power"),
    "solar_radiation": ("solar_radiation", "srad"),
    "humidity": ("humidity", "hum"),
    "hum_weather": ("hum_weather", "humidity", "hum"),
    "wind_power": ("wind_power", "Wp", "wp"),
    "Vp": ("Vp", "vp"),
    "tmax": ("tmax",),
    "tmin": ("tmin",),
    "e_pv_today": ("e_pv_today",),
    "julian": ("julian",),
    "swe": ("swe",),
    "dayl": ("dayl",),
}


def _value(record: ForecastRecord, name: str, default: float = 0.0) -> float:
    for alias in ALIASES.get(name, (name,)):
        if alias in record.values:
            return float(record.values[alias])
    return float(default)


def _require(records: Iterable[ForecastRecord], name: str, section: str) -> None:
    aliases = ALIASES.get(name, (name,))
    missing = [
        index
        for index, record in enumerate(records)
        if not any(alias in record.values for alias in aliases)
    ]
    if missing:
        preview = ", ".join(str(index) for index in missing[:5])
        raise ForecastInputError(
            f"{section} requires {name} in every record; missing at indices {preview}"
        )


def build_pv_frames(request: ForecastRequest):
    _require(request.history, "target", "PV history")
    _require(request.history, "solar_radiation", "PV history")
    _require(request.future, "solar_radiation", "PV future")

    rows = []
    for record in (*request.history, *request.future):
        timestamp = record.timestamp
        tmax = _value(record, "tmax", 25.0)
        tmin = _value(record, "tmin", tmax)
        rows.append(
            {
                "datetime": timestamp,
                "target": _value(record, "target"),
                "e_pv_today": _value(record, "e_pv_today"),
                "humidity": _value(record, "humidity", 70.0),
                "hum_weather": _value(record, "hum_weather", 70.0),
                "solar_radiation": max(0.0, _value(record, "solar_radiation")),
                "wind_power": _value(record, "wind_power"),
                "Vp": _value(record, "Vp"),
                "julian": _value(record, "julian", timestamp.timetuple().tm_yday),
                "swe": _value(record, "swe"),
                "dayl": _value(record, "dayl"),
                "hour": timestamp.hour,
                "month": timestamp.month,
                "hour_sin": np.sin(2 * np.pi * timestamp.hour / 24),
                "hour_cos": np.cos(2 * np.pi * timestamp.hour / 24),
                "temp_mean": (tmax + tmin) / 2.0,
            }
        )
    frame = pd.DataFrame(rows)
    return frame.iloc[:168].copy(), frame.iloc[168:].copy()


def build_load_frame(request: ForecastRequest, feature_cols, *, include_weather: bool):
    _require(request.history, "load", "Load history")
    rows = []
    last_load = _value(request.history[-1], "load")
    for record in (*request.history, *request.future):
        timestamp = record.timestamp
        load = _value(record, "load", last_load)
        if include_weather:
            humidity = _value(record, "humidity")
            srad = _value(record, "solar_radiation")
            tmax = _value(record, "tmax")
            tmin = _value(record, "tmin")
            vp = _value(record, "Vp")
        else:
            humidity = srad = tmax = tmin = vp = 0.0
        rows.append(
            {
                "timestamp": timestamp,
                "load": max(0.0, load),
                "humidity": humidity,
                "srad": max(0.0, srad),
                "tmax": tmax,
                "tmin": tmin,
                "vp": vp,
                "DT": max(0.0, (timestamp - request.history[0].timestamp).total_seconds() / 3600),
                "hour": timestamp.hour / 23.0,
                "weekday": timestamp.weekday() / 6.0,
            }
        )

    frame = pd.DataFrame(rows)
    load = frame["load"]
    rolling = load.rolling(24, min_periods=1)
    frame["load_rolling_mean_24h"] = rolling.mean()
    frame["load_rolling_std_24h"] = rolling.std().fillna(0.0)
    frame["load_diff_1h"] = load.diff().fillna(0.0)
    frame["load_diff_abs_1h"] = frame["load_diff_1h"].abs()
    frame["load_rolling_max_24h"] = rolling.max()
    frame["load_rolling_min_24h"] = rolling.min()
    frame["load_vs_rolling_mean_24h"] = load / frame["load_rolling_mean_24h"].clip(lower=1e-6)
    peak_threshold = float(load.quantile(0.95))
    zero_threshold = max(float(load.quantile(0.05)), 1e-6)
    frame["recent_peak_count_24h"] = (
        (load >= peak_threshold).astype(float).rolling(24, min_periods=1).sum()
    )
    frame["recent_zero_count_24h"] = (
        (load <= zero_threshold).astype(float).rolling(24, min_periods=1).sum()
    )
    frame["temp_diff"] = frame["tmax"] - frame["tmin"]
    return frame[list(feature_cols)].astype("float32")


def build_load_profile(request: ForecastRequest, profile_cols):
    load = np.array([_value(record, "load") for record in request.history], dtype=np.float32)
    hours = np.array([record.timestamp.hour for record in request.history])
    weekdays = np.array([record.timestamp.weekday() for record in request.history])
    mean = float(np.mean(load))
    maximum = float(np.max(load))
    p95 = float(np.quantile(load, 0.95))

    def ratio(mask, denominator):
        selected = load[mask]
        return float(np.mean(selected) / max(float(denominator), 1e-6)) if len(selected) else 0.0

    day = (hours >= 7) & (hours < 22)
    weekday = weekdays < 5
    values = {
        "history_days": 7.0,
        "data_quality_score": 1.0,
        "load_mean": mean,
        "load_std": float(np.std(load)),
        "load_max": maximum,
        "load_p95": p95,
        "load_factor": mean / max(maximum, 1e-6),
        "day_night_ratio": ratio(day, np.mean(load[~day]) if np.any(~day) else mean),
        "weekday_weekend_ratio": ratio(
            weekday, np.mean(load[~weekday]) if np.any(~weekday) else mean
        ),
        "morning_peak_ratio": ratio((hours >= 6) & (hours < 10), mean),
        "evening_peak_ratio": ratio((hours >= 17) & (hours < 22), mean),
        "volatility_score": float(np.mean(np.abs(np.diff(load)))) / max(mean, 1e-6),
        "external_cluster_0": 0.0,
        "external_cluster_1": 0.0,
        "external_cluster_2": 0.0,
        "external_cluster_3": 0.0,
        "has_external_cluster": 0.0,
        "profile_confidence": 1.0,
    }
    values.update(request.profile)
    return np.array([values[col] for col in profile_cols], dtype="float32"), values
