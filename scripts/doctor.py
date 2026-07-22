#!/usr/bin/env python3
"""Check whether the HEMS skill's local runtime assets are usable."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Iterable


REQUIRED_TABLES = (
    "aliases",
    "appliance_types",
    "metadata",
    "operating_profiles",
    "sources",
)
MODEL_BUNDLES = {
    "PV_model.zip": (
        "final_model.h5",
        "fut_cols.pkl",
        "hist_cols.pkl",
        "prediction_meta.pkl",
        "scaler_f.pkl",
        "scaler_x.pkl",
        "scaler_y.pkl",
    ),
    "load_model.zip": (
        "profile_scaler.save",
        "scaler.save",
        "strong_transformer_quantile_v2.weights.h5",
        "strong_transformer_quantile_v2_config.json",
        "target_scaler.save",
    ),
}
OPTIONAL_DEPENDENCIES = {
    "h5py": "h5py",
    "joblib": "joblib",
    "numpy": "numpy",
    "pandas": "pandas",
    "scikit-learn": "sklearn",
    "tensorflow-cpu": "tensorflow",
}
OUTPUT_SCHEMA_VERSION = "hems-doctor-v1"


def _result(status: str, **details: Any) -> dict[str, Any]:
    return {"status": status, **details}


def check_sqlite(database_path: str | Path) -> dict[str, Any]:
    """Inspect schema and integrity through a read-only SQLite connection."""
    path = Path(database_path).resolve()
    if not path.is_file():
        return _result("error", path=str(path), error="database file does not exist")

    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        integrity_rows = connection.execute("PRAGMA quick_check").fetchall()
        integrity = [str(row[0]) for row in integrity_rows]
        tables = sorted(
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        )
        missing = sorted(set(REQUIRED_TABLES) - set(tables))
        errors = []
        if integrity != ["ok"]:
            errors.append("SQLite quick_check failed")
        if missing:
            errors.append(f"missing required tables: {', '.join(missing)}")
        return _result(
            "ok" if not errors else "error",
            path=str(path),
            quick_check=integrity,
            required_tables=list(REQUIRED_TABLES),
            missing_tables=missing,
            errors=errors,
        )
    except sqlite3.Error as exc:
        return _result("error", path=str(path), error=str(exc))
    finally:
        if connection is not None:
            connection.close()


def _unsafe_member_names(names: Iterable[str]) -> list[str]:
    unsafe = []
    for name in names:
        member = PurePosixPath(name.replace("\\", "/"))
        if member.is_absolute() or ".." in member.parts:
            unsafe.append(name)
    return sorted(unsafe)


def check_model_bundle(
    archive_path: str | Path, required_files: Iterable[str], *, deep: bool = False
) -> dict[str, Any]:
    """Inspect ZIP metadata and optionally verify every member's CRC."""
    path = Path(archive_path).resolve()
    required = sorted(set(required_files))
    if not path.is_file():
        return _result(
            "error",
            path=str(path),
            required_files=required,
            missing_files=required,
            error="model archive does not exist",
        )

    try:
        with zipfile.ZipFile(path) as archive:
            names = sorted(info.filename for info in archive.infolist() if not info.is_dir())
            corrupt_member = archive.testzip() if deep else None
    except (OSError, zipfile.BadZipFile) as exc:
        return _result(
            "error",
            path=str(path),
            required_files=required,
            missing_files=required,
            error=f"invalid model ZIP: {exc}",
        )

    missing = sorted(set(required) - set(names))
    unsafe = _unsafe_member_names(names)
    errors = []
    if missing:
        errors.append(f"missing required files: {', '.join(missing)}")
    if unsafe:
        errors.append(f"unsafe member paths: {', '.join(unsafe)}")
    if corrupt_member is not None:
        errors.append(f"model member failed CRC check: {corrupt_member}")
    return _result(
        "ok" if not errors else "error",
        path=str(path),
        required_files=required,
        missing_files=missing,
        unsafe_members=unsafe,
        member_count=len(names),
        payload_integrity=(
            "ok" if deep and corrupt_member is None else "error" if deep else "not_checked"
        ),
        errors=errors,
    )


def check_optional_dependencies() -> dict[str, Any]:
    packages = []
    for distribution, module in sorted(OPTIONAL_DEPENDENCIES.items()):
        try:
            available = importlib.util.find_spec(module) is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            available = False
        packages.append(
            {"distribution": distribution, "module": module, "available": available}
        )
    missing = [item["distribution"] for item in packages if not item["available"]]
    return _result(
        "ok" if not missing else "warning",
        packages=packages,
        missing=missing,
        required=False,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_forecast_inference(
    skill_dir: str | Path,
    model_root: str | Path,
    *,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """Run one generated request through each learned model when dependencies exist."""
    dependencies = check_optional_dependencies()
    if dependencies["missing"]:
        return _result(
            "warning",
            executed=False,
            reason="optional forecast dependencies are missing",
            missing_dependencies=dependencies["missing"],
            models=[],
        )

    root = Path(skill_dir).resolve()
    models = Path(model_root).resolve()
    try:
        from generate_examples import forecast_example
    except ImportError as exc:
        return _result("error", executed=False, error=str(exc), models=[])

    results = []
    with tempfile.TemporaryDirectory(prefix="hems-doctor-") as directory:
        temp_root = Path(directory)
        request_path = temp_root / "forecast.json"
        request_path.write_text(
            json.dumps(forecast_example(), ensure_ascii=False), encoding="utf-8"
        )
        for kind, archive_name in (
            ("load", "load_model.zip"),
            ("pv", "PV_model.zip"),
        ):
            archive_path = models / archive_name
            command = [
                sys.executable,
                str(root / "scripts" / "forecasting" / "forecast.py"),
                kind,
                "--input",
                str(request_path),
                "--cache-dir",
                str(temp_root / "cache"),
            ]
            default_archive = root / "assets" / "models" / archive_name
            if archive_path.resolve() != default_archive.resolve():
                command.extend(
                    [
                        "--model-bundle",
                        str(archive_path),
                        "--model-sha256",
                        _sha256(archive_path),
                    ]
                )
            try:
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                results.append(
                    {"model": kind, "status": "error", "error": "inference timed out"}
                )
                continue
            if completed.returncode != 0:
                results.append(
                    {
                        "model": kind,
                        "status": "error",
                        "error": (completed.stderr or completed.stdout).strip(),
                    }
                )
                continue
            try:
                output = json.loads(completed.stdout)
            except json.JSONDecodeError:
                results.append(
                    {"model": kind, "status": "error", "error": "non-JSON output"}
                )
                continue
            point_count = len(output.get("points", []))
            results.append(
                {
                    "model": kind,
                    "status": "ok" if point_count == 24 else "error",
                    "point_count": point_count,
                    "forecast_method": output.get("forecast_method"),
                }
            )
    return _result(
        "ok" if all(item["status"] == "ok" for item in results) else "error",
        executed=True,
        models=results,
    )


def run_doctor(
    skill_dir: str | Path,
    *,
    database_path: str | Path | None = None,
    models_dir: str | Path | None = None,
    deep: bool = False,
) -> dict[str, Any]:
    root = Path(skill_dir).resolve()
    database = Path(database_path) if database_path else root / "assets" / "appliance-profiles.sqlite"
    model_root = Path(models_dir) if models_dir else root / "assets" / "models"
    sqlite_result = check_sqlite(database)
    model_results = [
        {
            "archive": archive_name,
            **check_model_bundle(model_root / archive_name, required, deep=deep),
        }
        for archive_name, required in sorted(MODEL_BUNDLES.items())
    ]
    core_ok = sqlite_result["status"] == "ok" and all(
        result["status"] == "ok" for result in model_results
    )
    inference_result = check_forecast_inference(root, model_root) if deep and core_ok else None
    if inference_result is not None and inference_result["status"] == "error":
        core_ok = False
    return {
        "status": "ok" if core_ok else "error",
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "mode": "deep" if deep else "standard",
        "skill_dir": str(root),
        "checks": {
            "sqlite": sqlite_result,
            "model_bundles": model_results,
            "optional_dependencies": check_optional_dependencies(),
            "forecast_inference": inference_result,
        },
    }


def main(argv: list[str] | None = None) -> int:
    skill_dir = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill-dir", type=Path, default=skill_dir)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--models-dir", type=Path)
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Read every model member and run inference when optional dependencies are installed",
    )
    args = parser.parse_args(argv)
    report = run_doctor(
        args.skill_dir,
        database_path=args.database,
        models_dir=args.models_dir,
        deep=args.deep,
    )
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
