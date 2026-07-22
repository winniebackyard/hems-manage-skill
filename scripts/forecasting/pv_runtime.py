from __future__ import annotations

from pathlib import Path

import joblib
import numpy as np

from forecast_features import build_pv_frames
from pv_baseline import (
    apply_postprocessing,
    baseline_scale_factor,
    day_ago_baseline,
    history_scale,
    irradiance_gate,
    potential_envelope_baseline,
    robust_srad_ratio_baseline,
)


def predict_pv(request, model_dir: Path):
    import tensorflow as tf
    scaler_x = joblib.load(model_dir / "scaler_x.pkl")
    scaler_f = joblib.load(model_dir / "scaler_f.pkl")
    scaler_y = joblib.load(model_dir / "scaler_y.pkl")
    hist_cols = joblib.load(model_dir / "hist_cols.pkl")
    fut_cols = joblib.load(model_dir / "fut_cols.pkl")
    meta = joblib.load(model_dir / "prediction_meta.pkl")
    history, future = build_pv_frames(request)

    x_history = scaler_x.transform(history[hist_cols].to_numpy()).astype("float32")[np.newaxis, ...]
    x_future = scaler_f.transform(future[fut_cols].to_numpy()).astype("float32")[np.newaxis, ...]
    hist_pv = history["target"].to_numpy(dtype="float32")
    hist_srad = history["solar_radiation"].to_numpy(dtype="float32")
    future_srad = future["solar_radiation"].to_numpy(dtype="float32")
    hist_hour = history["hour"].to_numpy(dtype="int32")
    future_hour = future["hour"].to_numpy(dtype="int32")
    scale = history_scale(hist_pv, hist_srad, meta)
    model = tf.keras.models.load_model(model_dir / "final_model.h5", compile=False)
    residual = model.predict([x_history, x_future, np.array([[scale]], dtype="float32")], verbose=0)[0]

    baseline_mode = str(meta.get("baseline_mode", "potential_envelope")).lower()
    if baseline_mode == "potential_envelope":
        baseline = potential_envelope_baseline(
            hist_pv,
            hist_srad,
            hist_hour,
            future_srad,
            future_hour,
            meta,
            hist_temp=history["temp_mean"].to_numpy(dtype="float32"),
            fut_temp=future["temp_mean"].to_numpy(dtype="float32"),
        )
    elif baseline_mode == "robust_srad_ratio":
        baseline = robust_srad_ratio_baseline(
            hist_pv, hist_srad, hist_hour, future_srad, future_hour, meta
        )
    else:
        baseline = day_ago_baseline(hist_pv, len(future))
        if bool(meta.get("gated_baseline", True)):
            baseline *= irradiance_gate(hist_srad, future_srad, len(future), meta)

    baseline_factor = float(
        baseline_scale_factor([[scale]], meta.get("baseline_scale_ref", 1.0), meta)[0, 0]
    )
    # Training applies the factor after target scaling; preserve that exact residual target.
    baseline_scaled = scaler_y.transform(baseline.reshape(-1, 1)).reshape(-1) * baseline_factor
    prediction = scaler_y.inverse_transform((residual + baseline_scaled).reshape(-1, 1)).reshape(-1)
    prediction = apply_postprocessing(
        prediction,
        [request.series_id],
        future_srad,
        [hist_pv[-1]],
        meta,
        potential_map=meta.get("device_potential_map", {}),
        quality_map=meta.get("device_quality_map", {}),
        global_potential=float(meta.get("global_potential", 0.0)),
        ramp_map=meta.get("device_ramp_map", {}),
        global_ramp=float(meta.get("global_ramp", meta.get("ramp_min", 5.0))),
    )

    return [
        {"timestamp": record.timestamp.isoformat(), "pv_power": round(float(value), 6)}
        for record, value in zip(request.future, prediction)
    ]
