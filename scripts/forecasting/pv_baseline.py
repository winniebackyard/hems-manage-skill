from __future__ import annotations

from collections.abc import Mapping

import numpy as np


def _value(config, name, default):
    if isinstance(config, Mapping):
        return config.get(name, default)
    return getattr(config, name, default)


def history_scale(hist_pv, hist_srad, config):
    pv = np.asarray(hist_pv, dtype=np.float64)
    srad = np.asarray(hist_srad, dtype=np.float64)
    valid = np.isfinite(pv) & np.isfinite(srad)
    pv = np.maximum(pv[valid], 0.0)
    srad = np.maximum(srad[valid], 0.0)
    if len(pv) == 0:
        return 1.0

    eps = float(_value(config, "scale_eps", 1e-3))
    mask = (srad > float(_value(config, "scale_min_srad", 200.0))) & (pv > 0.0)
    if int(mask.sum()) >= int(_value(config, "scale_min_points", 3)):
        ratios = pv[mask] / np.maximum(srad[mask], eps)
        if len(ratios) >= 4:
            low = np.nanquantile(ratios, float(_value(config, "scale_winsor_low", 0.05)))
            high = np.nanquantile(ratios, float(_value(config, "scale_winsor_high", 0.95)))
            ratios = np.clip(ratios, low, high)
        result = float(np.nanmedian(ratios))
    else:
        quantile = float(_value(config, "scale_fallback_quantile", 0.90))
        pv_ref = float(np.nanquantile(pv, quantile))
        srad_ref = float(np.nanquantile(srad, quantile))
        result = pv_ref / max(srad_ref, eps) if srad_ref > 0 else 1.0

    if not np.isfinite(result):
        result = 1.0
    return float(
        np.clip(
            result,
            float(_value(config, "scale_clip_min", 0.05)),
            float(_value(config, "scale_clip_max", 20.0)),
        )
    )


def baseline_scale_factor(scales, scale_ref, config):
    values = np.asarray(scales, dtype=np.float32).reshape(-1, 1)
    if len(values) == 0 or not bool(_value(config, "use_history_scaled_baseline", True)):
        return np.ones_like(values, dtype=np.float32)

    eps = float(_value(config, "baseline_scale_eps", 1e-3))
    ratio = np.maximum(values, eps) / max(float(scale_ref), eps)
    factor = np.power(ratio, float(_value(config, "baseline_scale_alpha", 0.5)))
    factor = np.clip(
        factor,
        float(_value(config, "baseline_scale_min", 0.85)),
        float(_value(config, "baseline_scale_max", 1.15)),
    )
    return np.where(np.isfinite(factor), factor, 1.0).astype(np.float32)


def temperature_factor(temperatures, config):
    if temperatures is None:
        return None
    values = np.asarray(temperatures, dtype=np.float32)
    factor = 1.0 + float(_value(config, "potential_temp_beta", 0.0)) * (values - 25.0)
    factor = np.clip(
        factor,
        float(_value(config, "potential_temp_clip_min", 0.7)),
        float(_value(config, "potential_temp_clip_max", 1.1)),
    )
    return np.where(np.isfinite(factor), factor, 1.0).astype(np.float32)


def potential_envelope_baseline(
    hist_pv,
    hist_srad,
    hist_hour,
    fut_srad,
    fut_hour,
    config,
    *,
    hist_temp=None,
    fut_temp=None,
):
    eps = float(_value(config, "potential_eps", 1e-3))
    day_min_srad = float(_value(config, "potential_day_min_srad", 50.0))
    ratio_min_srad = float(_value(config, "potential_ratio_min_srad", 200.0))
    avail_quantile = float(_value(config, "potential_avail_quantile", 0.70))
    avail_min = float(_value(config, "potential_avail_min", 0.75))
    avail_max = float(_value(config, "potential_avail_max", 1.05))

    pv = np.maximum(np.asarray(hist_pv, dtype=np.float32), 0.0)
    hist_srad = np.maximum(np.asarray(hist_srad, dtype=np.float32), 0.0)
    hist_hour = np.asarray(hist_hour, dtype=np.int32)
    fut_srad = np.maximum(np.asarray(fut_srad, dtype=np.float32), 0.0)
    fut_hour = np.asarray(fut_hour, dtype=np.int32)

    cap_mask = (hist_srad > day_min_srad) & np.isfinite(pv) & np.isfinite(hist_srad)
    cap_samples = pv[cap_mask]
    if len(cap_samples):
        cap = float(np.nanquantile(cap_samples, float(_value(config, "potential_cap_quantile", 0.98))))
    elif len(pv):
        cap = float(np.nanquantile(pv, float(_value(config, "potential_cap_quantile", 0.98))))
    else:
        cap = 0.0
    cap = max(cap, 0.0)

    ratio_mask = (hist_srad > ratio_min_srad) & np.isfinite(pv) & np.isfinite(hist_srad)
    ratios = pv[ratio_mask] / np.maximum(hist_srad[ratio_mask], eps)
    ratios = ratios[np.isfinite(ratios)]
    if len(ratios):
        ratio = float(np.nanquantile(ratios, float(_value(config, "potential_ratio_quantile", 0.90))))
    elif cap > 0 and np.any(np.isfinite(hist_srad)):
        srad_ref = float(np.nanquantile(hist_srad[np.isfinite(hist_srad)], 0.90))
        ratio = cap / max(srad_ref, eps) if srad_ref > 0 else 0.0
    else:
        ratio = 0.0
    ratio = max(ratio, 0.0)

    hist_factor = temperature_factor(hist_temp, config)
    fut_factor = temperature_factor(fut_temp, config)
    if hist_factor is None:
        hist_factor = np.ones_like(hist_srad, dtype=np.float32)
    if fut_factor is None:
        fut_factor = np.ones_like(fut_srad, dtype=np.float32)

    hist_potential = np.maximum(np.minimum(cap, hist_srad * ratio * hist_factor), 0.0)
    availability = pv / np.maximum(hist_potential, eps)
    availability = np.where(np.isfinite(availability), availability, np.nan)
    valid = np.isfinite(availability) & (hist_srad > day_min_srad)
    global_availability = (
        float(np.nanquantile(availability[valid], avail_quantile)) if np.any(valid) else 1.0
    )
    global_availability = float(np.clip(global_availability, avail_min, avail_max))

    future_availability = np.full(len(fut_srad), global_availability, dtype=np.float32)
    shrink_k = float(_value(config, "potential_avail_shrink_k", 12.0))
    for index, hour in enumerate(fut_hour):
        if fut_srad[index] <= 0:
            future_availability[index] = 0.0
            continue
        hour_mask = valid & (hist_hour == hour)
        count = int(hour_mask.sum())
        local = (
            float(np.nanquantile(availability[hour_mask], avail_quantile))
            if count
            else global_availability
        )
        weight = count / (count + shrink_k) if count else 0.0
        future_availability[index] = np.clip(
            weight * local + (1.0 - weight) * global_availability,
            avail_min,
            avail_max,
        )

    future_potential = np.minimum(cap, fut_srad * ratio * fut_factor)
    upper = cap * float(_value(config, "potential_cap_margin", 1.05)) if cap > 0 else np.inf
    baseline = np.clip(future_potential * future_availability, 0.0, upper).astype(np.float32)
    baseline[fut_srad <= 0] = 0.0
    return baseline


def day_ago_baseline(hist_pv, prediction_length):
    history = np.asarray(hist_pv, dtype=np.float32)
    if len(history) >= prediction_length:
        return history[-prediction_length:].copy()
    if len(history):
        padding = np.full(prediction_length - len(history), history[0], dtype=np.float32)
        return np.concatenate([padding, history])
    return np.zeros(prediction_length, dtype=np.float32)


def robust_srad_ratio_baseline(hist_pv, hist_srad, hist_hour, fut_srad, fut_hour, config):
    pv = np.asarray(hist_pv, dtype=np.float32)
    srad = np.asarray(hist_srad, dtype=np.float32)
    hours = np.asarray(hist_hour, dtype=np.int32)
    future_srad = np.maximum(np.asarray(fut_srad, dtype=np.float32), 0.0)
    future_hours = np.asarray(fut_hour, dtype=np.int32)
    days = int(_value(config, "baseline_days", 7))
    quantile = float(_value(config, "baseline_ratio_quantile", 0.8))
    min_samples = int(_value(config, "baseline_min_ratio_samples", 2))
    min_srad = float(_value(config, "baseline_min_srad", 20.0))
    max_ratio = float(_value(config, "baseline_ratio_clip_max", 5.0))
    eps = float(_value(config, "baseline_ratio_eps", 1e-3))
    baseline = np.zeros(len(future_srad), dtype=np.float32)

    for index, (irradiance, hour) in enumerate(zip(future_srad, future_hours)):
        if irradiance <= 0:
            continue
        candidates = np.flatnonzero((hours == hour) & np.isfinite(srad) & np.isfinite(pv))
        candidates = candidates[(srad[candidates] > min_srad) & (pv[candidates] >= 0)]
        candidates = candidates[-days:]
        ratios = pv[candidates] / (srad[candidates] + eps)
        if len(ratios) >= min_samples:
            ratio = float(np.quantile(ratios, quantile))
        elif len(ratios):
            ratio = float(np.median(ratios))
        else:
            ratio = 0.0
        baseline[index] = np.clip(ratio, 0.0, max_ratio) * irradiance
    return baseline


def irradiance_gate(hist_srad, fut_srad, prediction_length, config):
    history = np.maximum(np.asarray(hist_srad, dtype=np.float32), 0.0)
    future = np.maximum(np.asarray(fut_srad, dtype=np.float32), 0.0)
    reference = day_ago_baseline(history, prediction_length)
    eps = float(_value(config, "baseline_gate_eps", 1e-3))
    ratio = (future + eps) / (reference + eps)
    ratio = np.clip(
        ratio,
        float(_value(config, "baseline_gate_min", 0.0)),
        float(_value(config, "baseline_gate_max", 2.0)),
    )
    gate = np.power(ratio, float(_value(config, "baseline_gate_power", 1.0))).astype(np.float32)
    gate[future <= 0] = 0.0
    return gate


def apply_postprocessing(
    predictions,
    series_ids,
    future_srad,
    history_last,
    config,
    *,
    potential_map=None,
    quality_map=None,
    global_potential=0.0,
    ramp_map=None,
    global_ramp=0.0,
):
    output = np.array(predictions, dtype=np.float32, copy=True)
    one_dimensional = output.ndim == 1
    if one_dimensional:
        output = output[np.newaxis, :]
    srad = np.maximum(np.asarray(future_srad, dtype=np.float32), 0.0)
    if srad.ndim == 1:
        srad = srad[np.newaxis, :]
    ids = np.asarray(series_ids, dtype=object).reshape(-1)
    previous_values = np.asarray(history_last, dtype=np.float32).reshape(-1)
    potential_map = potential_map or {}
    quality_map = quality_map or {}
    ramp_map = ramp_map or {}

    if bool(_value(config, "use_potential_anchor", True)):
        for index in range(len(output)):
            series_id = str(ids[index]) if index < len(ids) else ""
            quality = quality_map.get(series_id, np.nan)
            if not np.isfinite(quality) or quality < float(_value(config, "potential_quality_high_threshold", 0.7)):
                continue
            potential = float(potential_map.get(series_id, global_potential))
            anchor = srad[index] * max(potential, 0.0)
            difference = anchor - output[index]
            mask = (srad[index] > float(_value(config, "potential_min_srad", 200.0))) & (
                difference > float(_value(config, "potential_margin", 0.0))
            )
            if len(mask) > 1:
                sustained = mask.copy()
                sustained[1:] &= mask[:-1]
                mask &= sustained
            cap = float(_value(config, "potential_uplift_cap", 0.30)) * np.maximum(anchor, 1.0)
            uplift = np.minimum(np.maximum(difference, 0.0), cap)
            output[index, mask] += float(_value(config, "potential_gate", 0.3)) * uplift[mask]

    if bool(_value(config, "use_ramp_constraint", True)):
        ramp_floor = float(_value(config, "ramp_min", 5.0))
        for index in range(len(output)):
            series_id = str(ids[index]) if index < len(ids) else ""
            limit = max(float(ramp_map.get(series_id, global_ramp)), ramp_floor)
            previous = (
                float(previous_values[index])
                if index < len(previous_values) and np.isfinite(previous_values[index])
                else float(output[index, 0])
            )
            for step in range(output.shape[1]):
                output[index, step] = np.clip(
                    output[index, step], max(0.0, previous - limit), previous + limit
                )
                previous = float(output[index, step])

    output = np.maximum(output, 0.0)
    output[srad <= 0.0] = 0.0
    return output[0] if one_dimensional else output
