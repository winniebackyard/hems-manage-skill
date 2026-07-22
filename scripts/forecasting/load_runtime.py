from __future__ import annotations

import json
from pathlib import Path

import joblib
import h5py
import numpy as np

from forecast_features import build_load_frame, build_load_profile
from load_model import QuantileTransformerFusion


def _variables(group):
    return [group[str(index)][()] for index in range(len(group))]


def _dense_weights(root, path):
    return _variables(root[f"{path}/vars"])


def _load_model_weights(model, weights_path):
    with h5py.File(weights_path, "r") as archive:
        root = archive["layers"]
        model.hist_proj.set_weights(_dense_weights(archive, "hist_proj"))
        for index, layer in enumerate(model.enc_layers):
            suffix = "" if index == 0 else f"_{index}"
            attention = root[f"multi_head_attention{suffix}"]
            attention_weights = []
            for dense_name in ("query_dense", "key_dense", "value_dense", "output_dense"):
                attention_weights.extend(_variables(attention[f"{dense_name}/vars"]))
            layer["mha"].set_weights(attention_weights)

            ffn = root["sequential" if index == 0 else f"sequential_{index}"]
            layer["ffn"].layers[0].set_weights(_variables(ffn["layers/dense/vars"]))
            layer["ffn"].layers[1].set_weights(_variables(ffn["layers/dense_1/vars"]))
            layer["ln1"].set_weights(
                _variables(root[f"layer_normalization{'_' + str(index * 2) if index else ''}/vars"])
            )
            layer["ln2"].set_weights(
                _variables(root[f"layer_normalization_{index * 2 + 1}/vars"])
            )

        model.fut_proj.set_weights(_dense_weights(archive, "fut_proj"))
        profile = root["sequential_2/layers"]
        model.profile_fc.layers[0].set_weights(_variables(profile["dense/vars"]))
        model.profile_fc.layers[1].set_weights(_variables(profile["dense_1/vars"]))
        model.final_fc.layers[0].set_weights(_variables(archive["final_fc/layers/dense/vars"]))
        model.final_fc.layers[1].set_weights(_variables(archive["final_fc/layers/dense_1/vars"]))


def predict_load(request, model_dir: Path):
    config = json.loads((model_dir / "strong_transformer_quantile_v2_config.json").read_text())
    feature_scaler = joblib.load(model_dir / "scaler.save")
    profile_scaler = joblib.load(model_dir / "profile_scaler.save")
    target_scaler = joblib.load(model_dir / "target_scaler.save")

    features = build_load_frame(
        request,
        config["feature_cols"],
        include_weather=bool(config.get("include_weather")),
    )
    profile, profile_values = build_load_profile(request, config["profile_feature_cols"])
    scaled = feature_scaler.transform(features.to_numpy()).astype("float32")
    x_history = scaled[:168][np.newaxis, ...]
    x_future = scaled[168:, config["future_known_indices"]][np.newaxis, ...]
    x_profile = profile_scaler.transform(profile.reshape(1, -1)).astype("float32")

    model = QuantileTransformerFusion(
        profile_dim=len(config["profile_feature_cols"]),
        pred_len=config["pred_len"],
        quantile_count=len(config["quantiles"]),
    )
    model([x_history, x_future, x_profile], training=False)
    _load_model_weights(model, model_dir / "strong_transformer_quantile_v2.weights.h5")
    scaled_quantiles = model([x_history, x_future, x_profile], training=False).numpy()[0]
    normalized = target_scaler.inverse_transform(scaled_quantiles.reshape(-1, 1)).reshape(24, 3)
    target_scale = next(
        (
            float(profile_values[name])
            for name in ("load_p95", "load_mean", "load_max")
            if float(profile_values.get(name) or 0) > 1e-6
        ),
        1.0,
    )
    quantiles = np.maximum(normalized * target_scale, 0.0)
    return [
        {
            "timestamp": record.timestamp.isoformat(),
            "p10": round(float(values[0]), 6),
            "p50": round(float(values[1]), 6),
            "p90": round(float(values[2]), 6),
        }
        for record, values in zip(request.future, quantiles)
    ]
