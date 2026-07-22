"""Deterministic household electricity bill calculation."""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any


EPSILON = 1e-12
INPUT_SCHEMA_VERSION = "hems-billing-v1"
OUTPUT_SCHEMA_VERSION = "hems-bill-v1"
ROOT_FIELDS = {"schema_version", "currency", "points", "tariff"}
POINT_FIELDS = {"timestamp", "import_kwh", "export_kwh", "demand_kw"}
TARIFF_FIELDS = {
    "time_of_use",
    "tiers",
    "import_rate_per_kwh",
    "export_rate_per_kwh",
    "fixed_charges",
    "demand_charge",
    "tax_rate",
}


class BillingInputError(ValueError):
    """Raised when a billing request violates the input contract."""


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise BillingInputError(f"{path} contains unknown field(s): {', '.join(unknown)}")


def _number(value: Any, path: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BillingInputError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise BillingInputError(f"{path} must be a finite number")
    if result < minimum:
        raise BillingInputError(f"{path} must be >= {minimum}")
    return result


def _timestamp(value: Any, path: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise BillingInputError(f"{path} must be a non-empty ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BillingInputError(f"{path} must be a valid ISO 8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BillingInputError(f"{path} must include a UTC offset")
    return parsed


def _minute(value: Any, path: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise BillingInputError(f"{path} must use HH:MM in 24-hour time")
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def _round(value: float) -> float:
    rounded = round(value, 6)
    return 0.0 if abs(rounded) < 0.0000005 else rounded


def _line_item(
    category: str,
    name: str,
    quantity: float,
    unit: str,
    rate: float | None,
    amount: float,
) -> dict[str, Any]:
    return {
        "category": category,
        "name": name,
        "quantity": _round(quantity),
        "unit": unit,
        "rate": None if rate is None else _round(rate),
        "amount": _round(amount),
    }


def _parse_windows(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise BillingInputError("tariff.time_of_use must be an array")
    windows: list[dict[str, Any]] = []
    occupied = [set() for _ in range(7)]
    for index, item in enumerate(raw):
        path = f"tariff.time_of_use[{index}]"
        if not isinstance(item, dict):
            raise BillingInputError(f"{path} must be an object")
        _reject_unknown(
            item,
            {"name", "days", "start", "end", "import_rate_per_kwh", "export_rate_per_kwh"},
            path,
        )
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise BillingInputError(f"{path}.name must be a non-empty string")
        days = item.get("days", list(range(1, 8)))
        if (
            not isinstance(days, list)
            or not days
            or any(
                isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 7
                for day in days
            )
            or len(set(days)) != len(days)
        ):
            raise BillingInputError(
                f"{path}.days must contain unique ISO weekdays 1 through 7"
            )
        start = _minute(item.get("start"), f"{path}.start")
        end = _minute(item.get("end"), f"{path}.end")
        if start == end:
            raise BillingInputError(f"{path} start and end must differ")
        import_rate = (
            _number(item["import_rate_per_kwh"], f"{path}.import_rate_per_kwh")
            if "import_rate_per_kwh" in item
            else None
        )
        export_rate = (
            _number(item["export_rate_per_kwh"], f"{path}.export_rate_per_kwh")
            if "export_rate_per_kwh" in item
            else None
        )
        if import_rate is None and export_rate is None:
            raise BillingInputError(f"{path} must define an import or export rate")
        for day in days:
            day_index = day - 1
            segments = [(day_index, set(range(start, end)))] if start < end else [
                (day_index, set(range(start, 1440))),
                ((day_index + 1) % 7, set(range(0, end))),
            ]
            for segment_day, minutes in segments:
                if occupied[segment_day] & minutes:
                    raise BillingInputError(
                        "tariff.time_of_use contains overlapping rates on ISO weekday "
                        f"{segment_day + 1}"
                    )
                occupied[segment_day].update(minutes)
        windows.append(
            {
                "name": name.strip(),
                "days": set(days),
                "start": start,
                "end": end,
                "import_rate": import_rate,
                "export_rate": export_rate,
            }
        )
    return windows


def _parse_tiers(raw: Any) -> list[dict[str, float | None]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        raise BillingInputError("tariff.tiers must be a non-empty array")
    tiers: list[dict[str, float | None]] = []
    previous = 0.0
    for index, item in enumerate(raw):
        path = f"tariff.tiers[{index}]"
        if not isinstance(item, dict):
            raise BillingInputError(f"{path} must be an object")
        _reject_unknown(item, {"up_to_kwh", "rate_per_kwh"}, path)
        if "rate_per_kwh" not in item:
            raise BillingInputError(f"{path}.rate_per_kwh is required")
        rate = _number(item["rate_per_kwh"], f"{path}.rate_per_kwh")
        upper_raw = item.get("up_to_kwh")
        if upper_raw is None:
            if index != len(raw) - 1:
                raise BillingInputError("only the final tariff tier may have a null up_to_kwh")
            upper = None
        else:
            upper = _number(upper_raw, f"{path}.up_to_kwh", minimum=EPSILON)
            if upper <= previous:
                raise BillingInputError("tariff tier up_to_kwh values must be strictly increasing")
            previous = upper
        tiers.append({"upper": upper, "rate": rate})
    if tiers[-1]["upper"] is not None:
        raise BillingInputError("the final tariff tier must have a null up_to_kwh")
    return tiers


def _window_matches(window: dict[str, Any], timestamp: datetime) -> bool:
    minute = timestamp.hour * 60 + timestamp.minute + timestamp.second / 60
    start, end = window["start"], window["end"]
    if start < end:
        return timestamp.isoweekday() in window["days"] and start <= minute < end
    if minute >= start:
        return timestamp.isoweekday() in window["days"]
    previous_day = 7 if timestamp.isoweekday() == 1 else timestamp.isoweekday() - 1
    return previous_day in window["days"] and minute < end


def calculate_bill(payload: Any) -> dict[str, Any]:
    """Validate a request and return an itemized deterministic bill."""
    if not isinstance(payload, dict):
        raise BillingInputError("request must be a JSON object")
    _reject_unknown(payload, ROOT_FIELDS, "request")
    schema_version = payload.get("schema_version", INPUT_SCHEMA_VERSION)
    if schema_version != INPUT_SCHEMA_VERSION:
        raise BillingInputError(f"schema_version must be {INPUT_SCHEMA_VERSION}")
    currency = payload.get("currency")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise BillingInputError("currency must be a three-letter uppercase code")
    raw_points = payload.get("points")
    if not isinstance(raw_points, list) or not raw_points:
        raise BillingInputError("points must be a non-empty array")
    tariff = payload.get("tariff")
    if not isinstance(tariff, dict):
        raise BillingInputError("tariff must be an object")
    _reject_unknown(tariff, TARIFF_FIELDS, "tariff")

    windows = _parse_windows(tariff.get("time_of_use"))
    tiers = _parse_tiers(tariff.get("tiers"))
    if windows and tiers:
        raise BillingInputError("tariff.time_of_use and tariff.tiers cannot be combined")
    default_import = (
        _number(tariff["import_rate_per_kwh"], "tariff.import_rate_per_kwh")
        if "import_rate_per_kwh" in tariff
        else None
    )
    default_export = (
        _number(tariff["export_rate_per_kwh"], "tariff.export_rate_per_kwh")
        if "export_rate_per_kwh" in tariff
        else None
    )

    points: list[dict[str, Any]] = []
    timestamps: set[datetime] = set()
    for index, raw in enumerate(raw_points):
        path = f"points[{index}]"
        if not isinstance(raw, dict):
            raise BillingInputError(f"{path} must be an object")
        _reject_unknown(raw, POINT_FIELDS, path)
        timestamp = _timestamp(raw.get("timestamp"), f"{path}.timestamp")
        if timestamp in timestamps:
            raise BillingInputError("point timestamps must be unique")
        timestamps.add(timestamp)
        points.append(
            {
                "timestamp": timestamp,
                "import": _number(raw.get("import_kwh", 0), f"{path}.import_kwh"),
                "export": _number(raw.get("export_kwh", 0), f"{path}.export_kwh"),
                "demand": (
                    _number(raw["demand_kw"], f"{path}.demand_kw")
                    if "demand_kw" in raw
                    else None
                ),
            }
        )
    points.sort(key=lambda point: point["timestamp"])

    fixed_raw = tariff.get("fixed_charges", [])
    if not isinstance(fixed_raw, list):
        raise BillingInputError("tariff.fixed_charges must be an array")
    fixed: list[tuple[str, float]] = []
    for index, item in enumerate(fixed_raw):
        path = f"tariff.fixed_charges[{index}]"
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("name"), str)
            or not item["name"].strip()
        ):
            raise BillingInputError(f"{path} must have a non-empty name")
        _reject_unknown(item, {"name", "amount"}, path)
        fixed.append(
            (item["name"].strip(), _number(item.get("amount"), f"{path}.amount"))
        )

    demand_raw = tariff.get("demand_charge")
    demand_rate = None
    demand_name = "demand charge"
    minimum_billable_demand = 0.0
    if demand_raw is not None:
        if not isinstance(demand_raw, dict):
            raise BillingInputError("tariff.demand_charge must be an object")
        _reject_unknown(
            demand_raw,
            {"name", "rate_per_kw", "minimum_billable_kw"},
            "tariff.demand_charge",
        )
        demand_rate = _number(
            demand_raw.get("rate_per_kw"), "tariff.demand_charge.rate_per_kw"
        )
        minimum_billable_demand = _number(
            demand_raw.get("minimum_billable_kw", 0),
            "tariff.demand_charge.minimum_billable_kw",
        )
        if "name" in demand_raw:
            if not isinstance(demand_raw["name"], str) or not demand_raw["name"].strip():
                raise BillingInputError(
                    "tariff.demand_charge.name must be a non-empty string"
                )
            demand_name = demand_raw["name"].strip()

    tax_rate = _number(tariff.get("tax_rate", 0), "tariff.tax_rate")
    if tax_rate > 1:
        raise BillingInputError("tariff.tax_rate must be between 0 and 1")

    line_items: list[dict[str, Any]] = []
    raw_amounts: list[tuple[str, float]] = []
    total_import = sum(point["import"] for point in points)
    total_export = sum(point["export"] for point in points)
    priced_import = 0.0
    priced_export = 0.0

    if tiers:
        lower = 0.0
        remaining = total_import
        for index, tier in enumerate(tiers):
            upper = tier["upper"]
            capacity = remaining if upper is None else max(float(upper) - lower, 0.0)
            quantity = min(remaining, capacity)
            if quantity > EPSILON:
                amount = quantity * float(tier["rate"])
                line_items.append(
                    _line_item(
                        "import_energy",
                        f"tier {index + 1}",
                        quantity,
                        "kWh",
                        float(tier["rate"]),
                        amount,
                    )
                )
                raw_amounts.append(("import_energy", amount))
                remaining -= quantity
            if upper is not None:
                lower = float(upper)
        priced_import = total_import
    else:
        grouped_import: dict[tuple[str, float], float] = {}
        grouped_export: dict[tuple[str, float], float] = {}
        for point in points:
            matching = next(
                (
                    window
                    for window in windows
                    if _window_matches(window, point["timestamp"])
                ),
                None,
            )
            import_rate = (
                matching["import_rate"]
                if matching and matching["import_rate"] is not None
                else default_import
            )
            export_rate = (
                matching["export_rate"]
                if matching and matching["export_rate"] is not None
                else default_export
            )
            if import_rate is not None:
                name = (
                    matching["name"]
                    if matching and matching["import_rate"] is not None
                    else "default import"
                )
                grouped_import[(name, import_rate)] = grouped_import.get(
                    (name, import_rate), 0.0
                ) + point["import"]
                priced_import += point["import"]
            if export_rate is not None:
                name = (
                    matching["name"]
                    if matching and matching["export_rate"] is not None
                    else "default export"
                )
                grouped_export[(name, export_rate)] = grouped_export.get(
                    (name, export_rate), 0.0
                ) + point["export"]
                priced_export += point["export"]
        for (name, rate), quantity in grouped_import.items():
            if quantity > EPSILON:
                amount = quantity * rate
                line_items.append(
                    _line_item("import_energy", name, quantity, "kWh", rate, amount)
                )
                raw_amounts.append(("import_energy", amount))
        for (name, rate), quantity in grouped_export.items():
            if quantity > EPSILON:
                amount = -quantity * rate
                line_items.append(
                    _line_item("export_credit", name, quantity, "kWh", rate, amount)
                )
                raw_amounts.append(("export_credit", amount))

    if tiers and total_export > EPSILON and default_export is not None:
        amount = -total_export * default_export
        line_items.append(
            _line_item(
                "export_credit",
                "default export",
                total_export,
                "kWh",
                default_export,
                amount,
            )
        )
        raw_amounts.append(("export_credit", amount))
        priced_export = total_export

    for name, amount in fixed:
        line_items.append(
            _line_item("fixed_charge", name, 1, "billing_period", amount, amount)
        )
        raw_amounts.append(("fixed_charge", amount))

    demand_values = [
        point["demand"] for point in points if point["demand"] is not None
    ]
    if demand_rate is not None and demand_values:
        billable_demand = max(max(demand_values), minimum_billable_demand)
        amount = billable_demand * demand_rate
        line_items.append(
            _line_item(
                "demand_charge",
                demand_name,
                billable_demand,
                "kW",
                demand_rate,
                amount,
            )
        )
        raw_amounts.append(("demand_charge", amount))

    taxable_categories = {"import_energy", "fixed_charge", "demand_charge"}
    taxable = sum(
        amount for category, amount in raw_amounts if category in taxable_categories
    )
    tax_amount = taxable * tax_rate
    if tax_rate > 0:
        line_items.append(
            _line_item("tax", "tax", taxable, currency, tax_rate, tax_amount)
        )
        raw_amounts.append(("tax", tax_amount))

    import_coverage = priced_import / total_import if total_import > EPSILON else 1.0
    export_coverage = priced_export / total_export if total_export > EPSILON else 1.0
    total_energy = total_import + total_export
    overall_coverage = (
        (priced_import + priced_export) / total_energy
        if total_energy > EPSILON
        else 1.0
    )
    warnings: list[str] = []
    if import_coverage < 1 - EPSILON:
        warnings.append("unpriced_import_energy")
    if export_coverage < 1 - EPSILON:
        warnings.append("unpriced_export_energy")
    if demand_rate is not None and not demand_values:
        warnings.append("demand_charge_omitted_no_demand_kw")
    if overall_coverage < 1 - EPSILON:
        warnings.append("bill_total_is_partial")

    subtotal = sum(amount for _, amount in raw_amounts if _ != "tax")
    return {
        "status": "ok",
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "input_schema_version": schema_version,
        "currency": currency,
        "period": {
            "start": points[0]["timestamp"].isoformat(),
            "end": points[-1]["timestamp"].isoformat(),
            "point_count": len(points),
        },
        "energy": {"import_kwh": _round(total_import), "export_kwh": _round(total_export)},
        "line_items": line_items,
        "subtotal": _round(subtotal),
        "tax": _round(tax_amount),
        "total": _round(subtotal + tax_amount),
        "coverage": {
            "import_energy": _round(import_coverage),
            "export_energy": _round(export_coverage),
            "overall_energy": _round(overall_coverage),
            "demand_samples": _round(len(demand_values) / len(points)),
        },
        "assumptions": [
            "each interval's kWh is assigned to the tariff active at its timestamp",
            "time-of-use matching uses the UTC offset and local clock encoded in each timestamp",
            "tax applies to import energy, fixed charges, and demand charges before export credits",
            "the bill covers exactly one billing period; fixed charges are applied once",
        ],
        "warnings": warnings,
    }
