import argparse
import glob
import json
import os

import joblib
import numpy as np
import pandas as pd
import tensorflow as tf
from sklearn.preprocessing import MinMaxScaler

from load_model import (
    PRED_LEN,
    QUANTILES,
    QUANTILE_WEIGHTS,
    SEQ_LEN,
    TARGET_NORMALIZATION_COL,
    TARGET_NORM_CLIP_MAX,
    TARGET_NORM_CLIP_MIN,
    QuantileTransformerFusion,
    median_mae,
    quantile_loss,
    target_scale_from_profile,
)

from feature_engineering import (
    DEFAULT_MAX_LOAD_BEFORE_FILL,
    DEFAULT_MAX_LOAD_P99_BEFORE_FILL,
    DEFAULT_MAX_NEGATIVE_LOAD_RATE,
    DEFAULT_MIN_CONTIGUOUS_DIFF_RATE,
    DEFAULT_PROFILE_HISTORY_DAYS,
    FEATURE_COLS,
    FUTURE_KNOWN_INDICES,
    add_forecast_features,
    load_hourly_frame,
)
from user_profile import (
    EXTERNAL_CLUSTER_ONE_HOT_COLS,
    PROFILE_FEATURE_COLS,
    build_profile_from_hourly,
    load_external_cluster_map,
)


def list_candidate_files(data_path, max_files=0):
    files = sorted(glob.glob(os.path.join(data_path, "*.parquet")))
    if max_files > 0:
        files = files[:max_files]
    print(f"[INFO] candidate parquet files: {len(files)}")
    return files


def _attach_profile_window_attrs(history_hourly, profile_history_days):
    load = history_hourly["load"].astype(float)
    valid_load = load.dropna()
    missing_mask = history_hourly.attrs.get("load_missing_mask")
    if isinstance(missing_mask, pd.Series):
        window_missing = missing_mask.reindex(history_hourly.index).fillna(True)
        missing_rate = float(window_missing.mean()) if len(window_missing) else 1.0
    else:
        missing_rate = float(load.isna().mean()) if len(load) else 1.0
    history_hourly.attrs["history_window_days"] = profile_history_days
    history_hourly.attrs["history_window_start"] = str(history_hourly.index.min()) if len(history_hourly) else ""
    history_hourly.attrs["history_window_end"] = str(history_hourly.index.max()) if len(history_hourly) else ""
    history_hourly.attrs["load_missing_rate"] = missing_rate
    history_hourly.attrs["contiguous_diff_rate"] = max(0.0, 1.0 - missing_rate)
    history_hourly.attrs["negative_load_rate"] = 0.0
    history_hourly.attrs["raw_diff_max"] = float(valid_load.max()) if len(valid_load) else np.nan
    history_hourly.attrs["load_max_before_fill"] = float(valid_load.max()) if len(valid_load) else np.nan
    history_hourly.attrs["load_p99_before_fill"] = float(valid_load.quantile(0.99)) if len(valid_load) else np.nan
    return history_hourly


def collect_raw_training_samples(parquet_files, external_cluster_map, max_selected_files, args):
    samples = []
    selected_records = []
    skipped_files = 0
    skipped_windows = 0
    selected_source_files = 0
    allowed_statuses = {s.strip() for s in args.allowed_statuses.split(",") if s.strip()}

    print("[INFO] dynamic sample filters:")
    print(f"       allowed_statuses       = {args.allowed_statuses}")
    print(f"       min_history_days       = {args.min_history_days}")
    print(f"       min_data_quality       = {args.min_data_quality}")
    print(f"       min_profile_confidence = {args.min_profile_confidence}")
    print(f"       max_missing_rate       = {args.max_missing_rate}")
    print(f"       min_contiguous_diff_rate = {args.min_contiguous_diff_rate}")
    print(f"       max_negative_load_rate   = {args.max_negative_load_rate}")
    print(f"       max_load_before_fill     = {args.max_load_before_fill}")
    print(f"       max_load_p99_before_fill = {args.max_load_p99_before_fill}")
    print(f"       max_selected_files       = {max_selected_files}")

    for file_idx, file_path in enumerate(parquet_files, start=1):
        file_name = os.path.basename(file_path)
        external_cluster_id = external_cluster_map.get(file_name) if external_cluster_map else None
        hourly = load_hourly_frame(
            file_path,
            min_hours=SEQ_LEN + PRED_LEN,
            max_missing_rate=None,
            include_weather=args.include_weather,
            history_days=None,
        )
        if hourly is None:
            skipped_files += 1
            continue

        features = add_forecast_features(hourly, dt_window=48)
        file_samples = []
        for i in range(SEQ_LEN, len(features) - PRED_LEN + 1, args.sample_step):
            history_hourly = hourly.iloc[i - SEQ_LEN : i].copy()
            history_hourly = _attach_profile_window_attrs(history_hourly, args.profile_history_days)
            profile = build_profile_from_hourly(
                history_hourly,
                file_name=file_name,
                external_cluster_id=external_cluster_id,
                profile_history_days=args.profile_history_days,
                max_missing_rate=args.max_missing_rate,
                min_contiguous_diff_rate=args.min_contiguous_diff_rate,
                max_negative_load_rate=args.max_negative_load_rate,
                max_load_before_fill=args.max_load_before_fill,
                max_load_p99_before_fill=args.max_load_p99_before_fill,
            )
            if profile is None or profile["profile_status"] == "bad_data":
                skipped_windows += 1
                continue
            if allowed_statuses and profile["profile_status"] not in allowed_statuses:
                skipped_windows += 1
                continue
            if (
                profile["history_days"] < args.min_history_days
                or profile["data_quality_score"] < args.min_data_quality
                or profile["profile_confidence"] < args.min_profile_confidence
            ):
                skipped_windows += 1
                continue

            feature_window = features.iloc[i - SEQ_LEN : i + PRED_LEN]
            target = features["load"].iloc[i : i + PRED_LEN].values.astype("float32")
            if (
                np.nanmax(target) > args.max_load_before_fill
                or np.nanquantile(target, 0.99) > args.max_load_p99_before_fill
            ):
                skipped_windows += 1
                continue
            target_scale = target_scale_from_profile(profile)
            target_norm_raw = (target / target_scale).astype("float32")
            target_norm = np.clip(
                target_norm_raw,
                args.target_norm_clip_min,
                args.target_norm_clip_max,
            ).astype("float32")
            profile_values = np.array([profile[col] for col in PROFILE_FEATURE_COLS], dtype="float32")
            if (
                not np.isfinite(feature_window.values).all()
                or not np.isfinite(target).all()
                or not np.isfinite(target_norm).all()
                or not np.isfinite(profile_values).all()
            ):
                skipped_windows += 1
                continue

            file_samples.append(
                {
                    "file_name": file_name,
                    "external_cluster_id": profile["external_cluster_id"],
                    "has_external_cluster": profile["has_external_cluster"],
                    "feature_window": feature_window.values.astype("float32"),
                    "profile": profile_values,
                    "target": target,
                    "target_norm": target_norm,
                    "target_norm_raw": target_norm_raw,
                    "target_scale": target_scale,
                }
            )

        if file_samples:
            samples.extend(file_samples)
            selected_source_files += 1
            selected_records.append(
                {
                    "file_name": file_name,
                    "sample_count": len(file_samples),
                    "external_cluster_id": external_cluster_id if external_cluster_id is not None else 0.0,
                    "has_external_cluster": 1 if external_cluster_id is not None else 0,
                }
            )

        if file_idx % 50 == 0 or file_idx == len(parquet_files):
            print(
                f"[PROGRESS] scanned {file_idx}/{len(parquet_files)}, "
                f"selected_files={len(selected_records)}, samples={len(samples)}, "
                f"skipped_windows={skipped_windows}"
            )
        if max_selected_files > 0 and selected_source_files >= max_selected_files:
            print("[INFO] max selected source files reached; stop scanning.")
            break

    print(
        f"[OK] raw training samples collected: {len(samples)}; "
        f"skipped_files={skipped_files}; skipped_windows={skipped_windows}"
    )
    return samples, selected_records


def build_training_arrays(samples, feature_scaler, profile_scaler, target_scaler):
    x_h_list, x_f_list, x_profile_list, y_list = [], [], [], []
    for sample in samples:
        vals = feature_scaler.transform(sample["feature_window"]).astype("float32")
        profile_vals = profile_scaler.transform(sample["profile"].reshape(1, -1)).astype("float32")[0]
        target_vals = target_scaler.transform(sample["target_norm"].reshape(-1, 1)).astype("float32").reshape(-1)
        x_h_list.append(vals[:SEQ_LEN])
        x_f_list.append(vals[SEQ_LEN:, FUTURE_KNOWN_INDICES])
        x_profile_list.append(profile_vals)
        y_list.append(target_vals)

    return (
        np.array(x_h_list, dtype="float32"),
        np.array(x_f_list, dtype="float32"),
        np.array(x_profile_list, dtype="float32"),
        np.array(y_list, dtype="float32"),
    )


def main():
    parser = argparse.ArgumentParser(description="Train a P10/P50/P90 load forecast model.")
    parser.add_argument("--train_data_path", default="/mnt/oss/load_forecast/data/", type=str)
    parser.add_argument("--output_dir", default="/mnt/workspace/load_v3/load_forecast_output", type=str)
    parser.add_argument("--external_cluster_path", default="/mnt/workspace/load_v3/load_forecast_output/user_cluster_mapping.csv", type=str)
    parser.add_argument("--allowed_statuses", default="ready", type=str)
    parser.add_argument("--min_history_days", default=DEFAULT_PROFILE_HISTORY_DAYS, type=float)
    parser.add_argument("--min_data_quality", default=0.8, type=float)
    parser.add_argument("--min_profile_confidence", default=0.5, type=float)
    parser.add_argument("--max_missing_rate", default=0.2, type=float)
    parser.add_argument("--min_contiguous_diff_rate", default=DEFAULT_MIN_CONTIGUOUS_DIFF_RATE, type=float)
    parser.add_argument("--max_negative_load_rate", default=DEFAULT_MAX_NEGATIVE_LOAD_RATE, type=float)
    parser.add_argument("--max_load_before_fill", default=DEFAULT_MAX_LOAD_BEFORE_FILL, type=float)
    parser.add_argument("--max_load_p99_before_fill", default=DEFAULT_MAX_LOAD_P99_BEFORE_FILL, type=float)
    parser.add_argument("--profile_history_days", default=DEFAULT_PROFILE_HISTORY_DAYS, type=float)
    parser.add_argument("--target_norm_clip_min", default=TARGET_NORM_CLIP_MIN, type=float)
    parser.add_argument("--target_norm_clip_max", default=TARGET_NORM_CLIP_MAX, type=float)
    parser.add_argument("--max_files", default=0, type=int)
    parser.add_argument("--max_selected_files", default=0, type=int)
    parser.add_argument("--sample_step", default=12, type=int)
    parser.add_argument("--batch_size", default=32, type=int)
    parser.add_argument("--include_weather", action="store_true")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)
    if args.target_norm_clip_max <= args.target_norm_clip_min:
        raise ValueError("target_norm_clip_max must be greater than target_norm_clip_min.")

    print("=" * 80)
    print("[STEP 3] Train P10/P50/P90 quantile load forecast model")
    print(f"[INFO] train_data_path   = {args.train_data_path}")
    print(f"[INFO] output_dir        = {args.output_dir}")
    print(f"[INFO] sample_step       = {args.sample_step}")
    print(f"[INFO] batch_size        = {args.batch_size}")
    print(f"[INFO] include_weather   = {args.include_weather}")
    print(f"[INFO] dynamic profile   = previous {args.profile_history_days} days per training sample")
    print(f"[INFO] target_norm_clip  = [{args.target_norm_clip_min}, {args.target_norm_clip_max}]")
    print(f"[INFO] external_cluster_path = {args.external_cluster_path}")

    external_cluster_map = load_external_cluster_map(args.external_cluster_path)
    if external_cluster_map:
        print(f"[OK] loaded external cluster keys: {len(external_cluster_map)}")
    else:
        print("[WARN] external cluster mapping not found or empty. has_external_cluster will be 0.")

    parquet_files = list_candidate_files(args.train_data_path, max_files=args.max_files)
    if not parquet_files:
        raise ValueError("No parquet files found for training.")

    max_selected_files = args.max_selected_files
    if max_selected_files <= 0:
        max_selected_files = args.max_files

    samples, selected_records = collect_raw_training_samples(
        parquet_files,
        external_cluster_map=external_cluster_map,
        max_selected_files=max_selected_files,
        args=args,
    )
    if not samples:
        raise ValueError("No sliding-window training samples passed dynamic profile filters.")
    selected_manifest_path = os.path.join(args.output_dir, "selected_training_files.csv")
    pd.DataFrame(selected_records).to_csv(selected_manifest_path, index=False)
    print(f"[SAVE] selected training files = {selected_manifest_path}")

    all_feature_rows = np.concatenate([sample["feature_window"] for sample in samples], axis=0)
    all_profiles = np.stack([sample["profile"] for sample in samples], axis=0)
    all_targets = np.concatenate([sample["target_norm"] for sample in samples], axis=0).reshape(-1, 1)
    all_targets_raw = np.concatenate([sample["target_norm_raw"] for sample in samples], axis=0).reshape(-1, 1)
    all_target_scales = np.array([sample["target_scale"] for sample in samples], dtype="float32")
    print(f"[INFO] scaler fit rows: {len(all_feature_rows)}; feature_dim={all_feature_rows.shape[1]}")
    print(
        "[INFO] raw load range before scaler: "
        f"[{all_feature_rows[:, 0].min():.3f}, {all_feature_rows[:, 0].max():.3f}]"
    )
    feature_scaler = MinMaxScaler().fit(all_feature_rows)
    if feature_scaler.data_max_[0] > 1e10:
        raise ValueError(
            "Invalid load scaler: load max is too large "
            f"({feature_scaler.data_max_[0]}). Check load column detection and rebuild features."
        )
    joblib.dump(feature_scaler, os.path.join(args.output_dir, "scaler.save"))
    print(
        "[SAVE] scaler.save; load scaler range: "
        f"[{feature_scaler.data_min_[0]:.3f}, {feature_scaler.data_max_[0]:.3f}]"
    )

    profile_scaler = MinMaxScaler().fit(all_profiles)
    joblib.dump(profile_scaler, os.path.join(args.output_dir, "profile_scaler.save"))
    print(f"[SAVE] profile_scaler.save; profile_dim={len(PROFILE_FEATURE_COLS)}, fit_rows={len(all_profiles)}")
    if "has_external_cluster" in PROFILE_FEATURE_COLS:
        has_idx = PROFILE_FEATURE_COLS.index("has_external_cluster")
        print(f"[INFO] samples with external cluster: {int(np.sum(all_profiles[:, has_idx] > 0.5))}/{len(all_profiles)}")
    for col in EXTERNAL_CLUSTER_ONE_HOT_COLS:
        col_idx = PROFILE_FEATURE_COLS.index(col)
        print(f"[INFO] {col} samples: {int(np.sum(all_profiles[:, col_idx] > 0.5))}")

    if len(all_targets) == 0:
        raise ValueError("No target load values were collected for target scaler.")
    target_scaler = MinMaxScaler().fit(all_targets)
    joblib.dump(target_scaler, os.path.join(args.output_dir, "target_scaler.save"))
    print(
        "[SAVE] target_scaler.save; normalized target range: "
        f"[{target_scaler.data_min_[0]:.3f}, {target_scaler.data_max_[0]:.3f}], "
        f"target_values={len(all_targets)}"
    )
    print(
        f"[INFO] target normalization: future_load / profile_{TARGET_NORMALIZATION_COL}; "
        f"target_scale range=[{all_target_scales.min():.3f}, {all_target_scales.max():.3f}]"
    )
    clipped_low = int(np.sum(all_targets_raw < args.target_norm_clip_min))
    clipped_high = int(np.sum(all_targets_raw > args.target_norm_clip_max))
    clipped_total = clipped_low + clipped_high
    print(
        "[INFO] target_norm clipping: "
        f"raw_range=[{all_targets_raw.min():.3f}, {all_targets_raw.max():.3f}], "
        f"clipped_range=[{all_targets.min():.3f}, {all_targets.max():.3f}], "
        f"clipped={clipped_total}/{len(all_targets_raw)} "
        f"(low={clipped_low}, high={clipped_high})"
    )

    x_h, x_f, x_profile, y = build_training_arrays(
        samples,
        feature_scaler,
        profile_scaler,
        target_scaler,
    )
    if len(x_h) == 0:
        raise ValueError("No sliding-window training samples were built.")

    print(f"[OK] training samples: {len(x_h)}")
    print(f"[INFO] History shape: {x_h.shape}, future shape: {x_f.shape}, profile shape: {x_profile.shape}, target shape: {y.shape}")
    print(f"[INFO] target scaled normalized-load range: [{y.min():.4f}, {y.max():.4f}]")

    model = QuantileTransformerFusion(
        profile_dim=len(PROFILE_FEATURE_COLS),
        pred_len=PRED_LEN,
        quantile_count=len(QUANTILES),
    )
    model.compile(
        optimizer=tf.keras.optimizers.Adam(1e-3, clipnorm=1.0),
        loss=quantile_loss(QUANTILES, QUANTILE_WEIGHTS),
        metrics=[median_mae],
    )

    print("[INFO] starting model.fit ...")
    history = model.fit(
        [x_h, x_f, x_profile],
        y,
        validation_split=0.15,
        epochs=25,
        batch_size=args.batch_size,
        callbacks=[tf.keras.callbacks.EarlyStopping(patience=5, restore_best_weights=True)],
    )
    final_loss = history.history["loss"][-1]
    final_val_loss = history.history.get("val_loss", [None])[-1]
    print(f"[OK] training finished; final_loss={final_loss}, final_val_loss={final_val_loss}")

    weights_path = os.path.join(args.output_dir, "strong_transformer_quantile_v2.weights.h5")
    model.save_weights(weights_path)
    metadata_path = os.path.join(args.output_dir, "strong_transformer_quantile_v2_config.json")
    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "model": "QuantileTransformerFusion",
                "output_parameterization": "bounded_sigmoid_quantiles_v2",
                "quantiles": QUANTILES,
                "quantile_weights": QUANTILE_WEIGHTS,
                "seq_len": SEQ_LEN,
                "pred_len": PRED_LEN,
                "profile_feature_cols": PROFILE_FEATURE_COLS,
                "feature_cols": FEATURE_COLS,
                "future_known_indices": FUTURE_KNOWN_INDICES,
                "target_scaler": "target_scaler.save",
                "target_normalization": {
                    "method": "divide_by_dynamic_profile_scale",
                    "scale_col": TARGET_NORMALIZATION_COL,
                    "fallback_cols": ["load_mean", "load_max"],
                    "formula": "target_norm = future_load / target_scale",
                    "clip_min": args.target_norm_clip_min,
                    "clip_max": args.target_norm_clip_max,
                },
                "external_cluster_path": args.external_cluster_path,
                "external_cluster_features": EXTERNAL_CLUSTER_ONE_HOT_COLS + ["has_external_cluster"],
                "sample_step": args.sample_step,
                "batch_size": args.batch_size,
                "include_weather": args.include_weather,
                "dynamic_profile_per_sample": True,
                "allowed_statuses": args.allowed_statuses,
                "min_history_days": args.min_history_days,
                "min_data_quality": args.min_data_quality,
                "min_profile_confidence": args.min_profile_confidence,
                "max_missing_rate": args.max_missing_rate,
                "min_contiguous_diff_rate": args.min_contiguous_diff_rate,
                "max_negative_load_rate": args.max_negative_load_rate,
                "max_load_before_fill": args.max_load_before_fill,
                "max_load_p99_before_fill": args.max_load_p99_before_fill,
                "profile_history_days": args.profile_history_days,
                "target_norm_clip_min": args.target_norm_clip_min,
                "target_norm_clip_max": args.target_norm_clip_max,
                "max_selected_files": max_selected_files,
                "max_files": args.max_files,
                "selected_training_files": selected_manifest_path,
            },
            f,
            indent=2,
        )
    print(f"[SAVE] quantile model weights = {weights_path}")
    print(f"[SAVE] quantile model config  = {metadata_path}")
    print("[DONE] training completed successfully")


if __name__ == "__main__":
    main()
