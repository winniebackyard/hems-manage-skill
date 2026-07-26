#!/usr/bin/env python3
"""Generate deterministic example JSON inputs for HEMS workflows."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

START = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=8)))


def appliance_example() -> dict[str, Any]:
    return {
        "appliance": "refrigerator",
        "frequency_hz": 50,
        "mode": "compressor_running",
        "region": "global",
        "voltage_v": 230,
    }


def timeseries_example() -> dict[str, Any]:
    points = []
    for hour in range(24):
        daylight = max(0, 1 - abs(hour - 12) / 6)
        pv_w = round(3600 * daylight)
        load_w = 450 + (900 if hour in {7, 18, 19} else 0)
        local_surplus = pv_w - load_w
        points.append(
            {
                "battery_charge_w": 0,
                "battery_discharge_w": 0,
                "grid_export_w": max(0, local_surplus),
                "grid_import_w": max(0, -local_surplus),
                "load_w": load_w,
                "pv_w": pv_w,
                "timestamp": (START + timedelta(hours=hour)).isoformat(),
            }
        )
    return {
        "schema_version": "hems-timeseries-v1",
        "interval_semantics": "left_endpoint_average",
        "period_end": (START + timedelta(hours=24)).isoformat(),
        "site_capabilities": {
            "pv": "installed",
            "battery": "absent",
            "grid_export": "metered",
        },
        "points": points,
        "tariff_per_kwh": 0.6,
    }


def bill_summary_example() -> dict[str, Any]:
    return {
        "billing_period": {"end": "2026-06-30", "start": "2026-06-01"},
        "currency": "CNY",
        "declared": {
            "export_credit": 4,
            "export_kwh": 20,
            "import_charge": 200,
            "import_kwh": 300,
            "subtotal": 246,
            "tax": 25,
            "total": 271,
        },
        "demand_charge": {
            "demand_kw": 5,
            "name": "最大需量费",
            "rate_per_kw": 8,
        },
        "energy_bands": [
            {"import_kwh": 100, "import_rate_per_kwh": 1.0, "name": "峰"},
            {
                "export_kwh": 20,
                "export_rate_per_kwh": 0.2,
                "import_kwh": 200,
                "import_rate_per_kwh": 0.5,
                "name": "谷",
            },
        ],
        "fixed_charges": [{"amount": 10, "name": "基本电费"}],
        "meter": {"end_kwh": 1300, "start_kwh": 1000},
        "tax_rate": 0.1,
    }


def _weather(hour: int) -> dict[str, float]:
    daylight = max(0.0, 1 - abs(hour - 12) / 6)
    return {
        "humidity": round(72 - daylight * 22, 1),
        "srad": round(900 * daylight, 1),
        "tmax": round(24 + daylight * 6, 1),
        "tmin": round(17 + daylight * 3, 1),
    }


def forecast_example() -> dict[str, Any]:
    history = []
    for offset in range(168):
        timestamp = START + timedelta(hours=offset)
        weather = _weather(timestamp.hour)
        history.append(
            {
                "load": round(0.55 + (0.8 if timestamp.hour in {7, 18, 19} else 0), 2),
                "pv": round(weather["srad"] * 4.0, 1),
                "timestamp": timestamp.isoformat(),
                **weather,
            }
        )
    future = []
    for offset in range(168, 192):
        timestamp = START + timedelta(hours=offset)
        future.append({"timestamp": timestamp.isoformat(), **_weather(timestamp.hour)})
    return {
        "future": future,
        "history": history,
        "series_id": "home-001",
    }


def ingestion_mapping_example() -> dict[str, Any]:
    """Return a CSV mapping accepted by ingestion/normalize.py."""
    return {
        "schema_version": "hems-ingestion-mapping-v1",
        "source_type": "csv",
        "source_id": "main-meter-export",
        "timestamp": {
            "field": "timestamp",
            "format": "iso8601",
            "timezone": "Asia/Shanghai",
        },
        "channels": {
            "load_w": {"source": "load_kw", "unit": "kW"},
            "pv_w": {"source": "pv_w", "unit": "W"},
            "grid_import_w": {"source": "grid_import_w", "unit": "W"},
        },
        "site_capabilities": {
            "pv": "installed",
            "battery": "absent",
            "grid_export": "not_applicable",
        },
        "expected_interval_minutes": 60,
        "final_interval_minutes": 60,
    }


def optimization_example() -> dict[str, Any]:
    """Return a request accepted by optimization/optimize.py."""
    load = [0.55 + (0.8 if hour in {7, 18, 19} else 0) for hour in range(24)]
    pv = [round(3.6 * max(0, 1 - abs(hour - 12) / 6), 2) for hour in range(24)]
    import_prices = [0.9 if 17 <= hour < 21 else 0.5 for hour in range(24)]
    return {
        "schema_version": "hems-optimization-v1",
        "battery": {
            "capacity_kwh": 5.0,
            "charge_efficiency": 0.95,
            "discharge_efficiency": 0.95,
            "initial_soc_kwh": 1.0,
            "max_charge_kw": 2.0,
            "max_discharge_kw": 2.0,
            "max_soc_kwh": 5.0,
            "min_soc_kwh": 0.5,
            "target_final_soc_kwh": 1.0,
        },
        "constraints": {
            "allow_grid_charging": False,
            "max_grid_import_kw": 3.0,
        },
        "export_price_per_kwh": [0.2] * 24,
        "import_price_per_kwh": import_prices,
        "load_kwh": load,
        "pv_kwh": pv,
        "shiftable_loads": [
            {
                "baseline_start": 18,
                "duration_hours": 1,
                "earliest_start": 10,
                "id": "dishwasher",
                "latest_end": 16,
                "power_kw": 0.8,
            }
        ],
    }


def robust_planning_example() -> dict[str, Any]:
    """Return a multi-scenario request accepted by planning/robust_plan.py."""
    base_load = [
        0.55 + (0.8 if hour in {7, 18, 19} else 0)
        for hour in range(24)
    ]
    base_pv = [
        round(3.6 * max(0, 1 - abs(hour - 12) / 6), 2)
        for hour in range(24)
    ]
    import_prices = [0.9 if 17 <= hour < 21 else 0.5 for hour in range(24)]
    scenarios = []
    for identifier, probability, load_scale, pv_scale in (
        ("sunny_low_load", 0.25, 0.9, 1.15),
        ("expected", 0.50, 1.0, 1.0),
        ("cloudy_high_load", 0.25, 1.1, 0.65),
    ):
        scenarios.append(
            {
                "id": identifier,
                "probability": probability,
                "provenance": {
                    "source": "generated competition demonstration",
                    "method": "scaled representative-day load and PV forecast",
                },
                "load_kwh": [
                    round(value * load_scale, 4) for value in base_load
                ],
                "pv_kwh": [
                    round(value * pv_scale, 4) for value in base_pv
                ],
            }
        )
    return {
        "schema_version": "hems-robust-planning-v1",
        "planning_context": {
            "start": "2026-01-08T00:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "currency": "CNY",
            "interval_minutes": 60,
        },
        "scenarios": scenarios,
        "import_price_per_kwh": import_prices,
        "export_price_per_kwh": [0.2] * 24,
        "carbon": {
            "grid_intensity_kg_per_kwh": [0.58] * 24,
            "source": "competition-demo-user-supplied-factor",
        },
        "battery": {
            "capacity_kwh": 5.0,
            "charge_efficiency": 0.95,
            "discharge_efficiency": 0.95,
            "initial_soc_kwh": 1.0,
            "max_charge_kw": 2.0,
            "max_discharge_kw": 2.0,
            "max_soc_kwh": 5.0,
            "min_soc_kwh": 0.5,
            "target_final_soc_kwh": 1.0,
        },
        "constraints": {
            "allow_grid_charging": False,
            "max_grid_import_kw": 3.0,
        },
        "shiftable_loads": [
            {
                "baseline_start": 18,
                "duration_hours": 1,
                "earliest_start": 10,
                "id": "dishwasher",
                "latest_end": 16,
                "power_kw": 0.7,
            }
        ],
    }


def robust_planning_config_example() -> dict[str, Any]:
    """Return configuration for planning/build_request.py."""
    request = robust_planning_example()
    return {
        "schema_version": "hems-robust-planning-config-v1",
        "planning_context": request["planning_context"],
        "scenario_probabilities": {
            "optimistic": 0.25,
            "expected": 0.50,
            "stress": 0.25,
        },
        "pv_relative_uncertainty": 0.25,
        "import_price_per_kwh": request["import_price_per_kwh"],
        "export_price_per_kwh": request["export_price_per_kwh"],
        "carbon": request["carbon"],
        "battery": request["battery"],
        "shiftable_loads": request["shiftable_loads"],
        "constraints": request["constraints"],
    }


def sizing_example() -> dict[str, Any]:
    """Return a request accepted by sizing/system_sizing.py."""
    return {
        "schema_version": "hems-sizing-v1",
        "battery_backup_hours": 4.0,
        "battery_depth_of_discharge_fraction": 0.8,
        "battery_efficiency_fraction": 0.9,
        "daily_energy_kwh": 30.0,
        "peak_load_kw": 6.0,
        "peak_sun_hours": 5.0,
        "system_loss_fraction": 0.2,
        "target_pv_coverage_fraction": 1.0,
    }


GENERATORS: dict[str, Callable[[], dict[str, Any]]] = {
    "appliance": appliance_example,
    "bill-summary": bill_summary_example,
    "forecast": forecast_example,
    "ingestion-mapping": ingestion_mapping_example,
    "optimization": optimization_example,
    "robust-planning-config": robust_planning_config_example,
    "robust-planning": robust_planning_example,
    "sizing": sizing_example,
    "timeseries": timeseries_example,
}


def generate_examples(output_dir: str | Path) -> list[Path]:
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    written = []
    for name, factory in sorted(GENERATORS.items()):
        path = destination / f"{name}.json"
        path.write_text(
            json.dumps(factory(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("examples"))
    args = parser.parse_args(argv)
    paths = generate_examples(args.output_dir)
    print(json.dumps({"status": "ok", "files": [str(path) for path in paths]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
