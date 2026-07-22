from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import tempfile
from pathlib import Path

from forecast_input import ForecastInputError, load_forecast_request
from model_bundle import ModelBundleError, extract_model_bundle
from seasonal_baseline import LOAD_ALIASES, seasonal_naive_load


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parents[1]


MODEL_SPECS = {
    "pv": (
        "PV_model.zip",
        ("final_model.h5", "scaler_x.pkl", "scaler_f.pkl", "scaler_y.pkl", "hist_cols.pkl", "fut_cols.pkl", "prediction_meta.pkl"),
    ),
    "load": (
        "load_model.zip",
        ("strong_transformer_quantile_v2.weights.h5", "strong_transformer_quantile_v2_config.json", "scaler.save", "profile_scaler.save", "target_scaler.save"),
    ),
}


def _parser():
    parser = argparse.ArgumentParser(
        description="运行内置的 24 小时光伏或家庭负载预测模型。"
    )
    parser.add_argument("kind", choices=sorted(MODEL_SPECS))
    parser.add_argument("--input", required=True, type=Path, help="预测请求 JSON 文件")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    parser.add_argument("--model-bundle", type=Path, help="覆盖内置模型 ZIP")
    parser.add_argument(
        "--model-sha256",
        help="外部模型包预期的 SHA-256",
    )
    parser.add_argument(
        "--allow-unsafe-model-pickle",
        action="store_true",
        help="允许没有可信 SHA-256 的 pickle 兼容文件（不安全）",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path(os.getenv("HEMS_MODEL_CACHE", Path(tempfile.gettempdir()) / "hems-manager-models")),
    )
    return parser


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _first_value(record, aliases):
    for alias in aliases:
        value = record.values.get(alias)
        if value is not None:
            return float(value)
    return None


def _quality_warnings(kind, request, points):
    warnings = []
    if kind == "load":
        history = [
            value
            for record in request.history
            if (value := _first_value(record, LOAD_ALIASES)) is not None
        ]
        forecast = [float(point["p50"]) for point in points]
        if history and statistics.median(history) > 0:
            ratio = statistics.median(forecast) / statistics.median(history)
            if ratio < 0.1 or ratio > 10:
                warnings.append(
                    "load_forecast_scale_differs_materially_from_recent_history; "
                    "verify units and model feature compatibility before use"
                )
    elif kind == "pv":
        irradiance = [
            value
            for record in request.future
            if (value := _first_value(record, ("srad", "solar_radiation"))) is not None
        ]
        if irradiance and max(irradiance) > 100 and not any(
            float(point["pv_power"]) > 0 for point in points
        ):
            warnings.append(
                "pv_forecast_is_zero_despite_daylight_irradiance; verify model inputs and site"
            )
    return warnings


def _select_forecast(kind, request, learned_points):
    warnings = _quality_warnings(kind, request, learned_points)
    if kind != "load":
        return "learned_model", learned_points, warnings

    history = [
        value
        for record in request.history
        if (value := _first_value(record, LOAD_ALIASES)) is not None
    ]
    model_p50 = [float(point["p50"]) for point in learned_points]
    history_median = statistics.median(history) if history else 0.0
    model_median = statistics.median(model_p50) if model_p50 else 0.0
    scale_is_invalid = history_median > 0 and (
        model_median < history_median * 0.1 or model_median > history_median * 10
    )
    if scale_is_invalid:
        return "seasonal_naive_scale_guard", seasonal_naive_load(request), warnings
    return "learned_model", learned_points, warnings


def main():
    args = _parser().parse_args()
    archive_name, required = MODEL_SPECS[args.kind]
    archive = args.model_bundle or (SKILL_DIR / "assets" / "models" / archive_name)
    try:
        request = load_forecast_request(args.input)
        model_dir = extract_model_bundle(
            archive,
            args.cache_dir,
            required_files=required,
            expected_sha256=args.model_sha256,
            allow_unsafe_pickle=args.allow_unsafe_model_pickle,
        )
        if args.kind == "pv":
            from pv_runtime import predict_pv

            points = predict_pv(request, model_dir)
        else:
            from load_runtime import predict_load

            points = predict_load(request, model_dir)
    except ImportError as exc:
        raise SystemExit(
            "forecast failed: optional dependencies are missing; install "
            "scripts/forecasting/requirements.txt"
        ) from exc
    except (ForecastInputError, ModelBundleError, RuntimeError) as exc:
        raise SystemExit(f"forecast failed: {exc}") from exc

    forecast_method, points, warnings = _select_forecast(args.kind, request, points)
    payload = {
        "status": "ok",
        "schema_version": "hems-forecast-v1",
        "model": args.kind,
        "forecast_method": forecast_method,
        "model_bundle_sha256": _sha256(archive),
        "series_id": request.series_id,
        "history_hours": len(request.history),
        "horizon_hours": len(request.future),
        "units": {"pv_power": "W"} if args.kind == "pv" else {"p10_p50_p90": "kW"},
        "warnings": warnings,
        "points": points,
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
