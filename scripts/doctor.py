#!/usr/bin/env python3
"""Check whether the HEMS skill's local runtime assets are usable."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sqlite3
import sys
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
    archive_path: str | Path, required_files: Iterable[str]
) -> dict[str, Any]:
    """Inspect ZIP metadata only; model members are never read or deserialized."""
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
    return _result(
        "ok" if not errors else "error",
        path=str(path),
        required_files=required,
        missing_files=missing,
        unsafe_members=unsafe,
        member_count=len(names),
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


def run_doctor(
    skill_dir: str | Path,
    *,
    database_path: str | Path | None = None,
    models_dir: str | Path | None = None,
) -> dict[str, Any]:
    root = Path(skill_dir).resolve()
    database = Path(database_path) if database_path else root / "assets" / "appliance-profiles.sqlite"
    model_root = Path(models_dir) if models_dir else root / "assets" / "models"
    sqlite_result = check_sqlite(database)
    model_results = [
        {
            "archive": archive_name,
            **check_model_bundle(model_root / archive_name, required),
        }
        for archive_name, required in sorted(MODEL_BUNDLES.items())
    ]
    core_ok = sqlite_result["status"] == "ok" and all(
        result["status"] == "ok" for result in model_results
    )
    return {
        "status": "ok" if core_ok else "error",
        "skill_dir": str(root),
        "checks": {
            "sqlite": sqlite_result,
            "model_bundles": model_results,
            "optional_dependencies": check_optional_dependencies(),
        },
    }


def main(argv: list[str] | None = None) -> int:
    skill_dir = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill-dir", type=Path, default=skill_dir)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--models-dir", type=Path)
    args = parser.parse_args(argv)
    report = run_doctor(
        args.skill_dir, database_path=args.database, models_dir=args.models_dir
    )
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
