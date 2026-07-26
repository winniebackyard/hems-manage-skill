#!/usr/bin/env python3
"""重算并核验只有汇总数据的家庭电费账单。"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any


class BillSummaryInputError(ValueError):
    """账单汇总输入不符合契约。"""


def _number(
    value: Any,
    path: str,
    *,
    minimum: float = 0.0,
    required: bool = True,
) -> float | None:
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BillSummaryInputError(f"{path} 必须是有限数值")
    result = float(value)
    if not math.isfinite(result):
        raise BillSummaryInputError(f"{path} 必须是有限数值")
    if result < minimum:
        raise BillSummaryInputError(f"{path} 必须大于或等于 {minimum}")
    return result


def _round(value: float) -> float:
    rounded = round(value, 6)
    return 0.0 if abs(rounded) < 0.0000005 else rounded


def _named_amounts(raw: Any, path: str) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise BillSummaryInputError(f"{path} 必须是数组")
    result = []
    for index, item in enumerate(raw):
        item_path = f"{path}[{index}]"
        if not isinstance(item, dict):
            raise BillSummaryInputError(f"{item_path} 必须是对象")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise BillSummaryInputError(f"{item_path}.name 必须是非空字符串")
        amount = _number(item.get("amount"), f"{item_path}.amount")
        result.append({"name": name.strip(), "amount": float(amount)})
    return result


def _period(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise BillSummaryInputError("billing_period 必须是对象")
    parsed: dict[str, date] = {}
    for field in ("start", "end"):
        value = raw.get(field)
        if not isinstance(value, str):
            raise BillSummaryInputError(
                f"billing_period.{field} 必须是 YYYY-MM-DD 日期"
            )
        try:
            parsed[field] = date.fromisoformat(value)
        except ValueError as exc:
            raise BillSummaryInputError(
                f"billing_period.{field} 必须是 YYYY-MM-DD 日期"
            ) from exc
    if parsed["end"] < parsed["start"]:
        raise BillSummaryInputError("billing_period.end 不得早于 start")
    return {field: parsed[field].isoformat() for field in ("start", "end")}


def _check(
    code: str,
    expected: float | None,
    observed: float | None,
    tolerance: float,
    unit: str,
) -> dict[str, Any]:
    if observed is None:
        return {
            "code": code,
            "status": "not_provided",
            "expected": None if expected is None else _round(expected),
            "observed": None,
            "difference": None,
            "tolerance": _round(tolerance),
            "unit": unit,
        }
    difference = float(observed) - float(expected or 0.0)
    return {
        "code": code,
        "status": "pass" if abs(difference) <= tolerance else "mismatch",
        "expected": _round(float(expected or 0.0)),
        "observed": _round(float(observed)),
        "difference": _round(difference),
        "tolerance": _round(tolerance),
        "unit": unit,
    }


def audit_bill_summary(payload: Any) -> dict[str, Any]:
    """重算汇总账单并返回逐项核验结果。"""
    if not isinstance(payload, dict):
        raise BillSummaryInputError("请求必须是 JSON 对象")

    currency = payload.get("currency")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise BillSummaryInputError("currency 必须是三个大写字母")
    period = _period(payload.get("billing_period"))

    tolerances = payload.get("tolerances", {})
    if not isinstance(tolerances, dict):
        raise BillSummaryInputError("tolerances 必须是对象")
    energy_tolerance = float(
        _number(tolerances.get("energy_kwh", 0.01), "tolerances.energy_kwh")
    )
    amount_tolerance = float(
        _number(tolerances.get("amount", 0.01), "tolerances.amount")
    )

    raw_bands = payload.get("energy_bands")
    if not isinstance(raw_bands, list) or not raw_bands:
        raise BillSummaryInputError("energy_bands 必须是非空数组")

    names: set[str] = set()
    bands: list[dict[str, Any]] = []
    line_items: list[dict[str, Any]] = []
    total_import = total_export = 0.0
    priced_import = priced_export = 0.0
    import_charge = export_credit = 0.0
    for index, item in enumerate(raw_bands):
        path = f"energy_bands[{index}]"
        if not isinstance(item, dict):
            raise BillSummaryInputError(f"{path} 必须是对象")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise BillSummaryInputError(f"{path}.name 必须是非空字符串")
        name = name.strip()
        if name in names:
            raise BillSummaryInputError("energy_bands.name 必须唯一")
        names.add(name)

        import_kwh = float(_number(item.get("import_kwh", 0), f"{path}.import_kwh"))
        export_kwh = float(_number(item.get("export_kwh", 0), f"{path}.export_kwh"))
        import_rate = _number(
            item.get("import_rate_per_kwh"),
            f"{path}.import_rate_per_kwh",
            required=False,
        )
        export_rate = _number(
            item.get("export_rate_per_kwh"),
            f"{path}.export_rate_per_kwh",
            required=False,
        )
        total_import += import_kwh
        total_export += export_kwh

        band = {
            "name": name,
            "import_kwh": _round(import_kwh),
            "export_kwh": _round(export_kwh),
            "import_rate_per_kwh": (
                None if import_rate is None else _round(float(import_rate))
            ),
            "export_rate_per_kwh": (
                None if export_rate is None else _round(float(export_rate))
            ),
        }
        bands.append(band)
        if import_rate is not None:
            amount = import_kwh * float(import_rate)
            import_charge += amount
            priced_import += import_kwh
            if import_kwh:
                line_items.append(
                    {
                        "category": "import_energy",
                        "name": name,
                        "quantity": _round(import_kwh),
                        "unit": "kWh",
                        "rate": _round(float(import_rate)),
                        "amount": _round(amount),
                    }
                )
        if export_rate is not None:
            amount = export_kwh * float(export_rate)
            export_credit += amount
            priced_export += export_kwh
            if export_kwh:
                line_items.append(
                    {
                        "category": "export_credit",
                        "name": name,
                        "quantity": _round(export_kwh),
                        "unit": "kWh",
                        "rate": _round(float(export_rate)),
                        "amount": _round(-amount),
                    }
                )

    fixed_charges = _named_amounts(payload.get("fixed_charges"), "fixed_charges")
    fixed_total = sum(item["amount"] for item in fixed_charges)
    for item in fixed_charges:
        line_items.append(
            {
                "category": "fixed_charge",
                "name": item["name"],
                "quantity": 1.0,
                "unit": "billing_period",
                "rate": _round(item["amount"]),
                "amount": _round(item["amount"]),
            }
        )

    demand_charge = payload.get("demand_charge")
    demand_total = 0.0
    if demand_charge is not None:
        if not isinstance(demand_charge, dict):
            raise BillSummaryInputError("demand_charge 必须是对象")
        demand_kw = float(
            _number(demand_charge.get("demand_kw"), "demand_charge.demand_kw")
        )
        rate = float(
            _number(
                demand_charge.get("rate_per_kw"), "demand_charge.rate_per_kw"
            )
        )
        name = demand_charge.get("name", "demand charge")
        if not isinstance(name, str) or not name.strip():
            raise BillSummaryInputError("demand_charge.name 必须是非空字符串")
        demand_total = demand_kw * rate
        line_items.append(
            {
                "category": "demand_charge",
                "name": name.strip(),
                "quantity": _round(demand_kw),
                "unit": "kW",
                "rate": _round(rate),
                "amount": _round(demand_total),
            }
        )

    tax_rate = float(_number(payload.get("tax_rate", 0), "tax_rate"))
    if tax_rate > 1:
        raise BillSummaryInputError("tax_rate 必须在 0 到 1 之间")
    taxable = import_charge + fixed_total + demand_total
    tax = taxable * tax_rate
    subtotal = import_charge - export_credit + fixed_total + demand_total
    total = subtotal + tax
    if tax_rate:
        line_items.append(
            {
                "category": "tax",
                "name": "tax",
                "quantity": _round(taxable),
                "unit": currency,
                "rate": _round(tax_rate),
                "amount": _round(tax),
            }
        )

    declared = payload.get("declared", {})
    if not isinstance(declared, dict):
        raise BillSummaryInputError("declared 必须是对象")
    declared_values = {
        field: _number(declared.get(field), f"declared.{field}", required=False)
        for field in (
            "import_kwh",
            "export_kwh",
            "import_charge",
            "export_credit",
            "subtotal",
            "tax",
            "total",
        )
    }

    checks = [
        _check(
            "import_energy_sum",
            total_import,
            declared_values["import_kwh"],
            energy_tolerance,
            "kWh",
        ),
        _check(
            "export_energy_sum",
            total_export,
            declared_values["export_kwh"],
            energy_tolerance,
            "kWh",
        ),
        _check(
            "import_charge",
            import_charge,
            declared_values["import_charge"],
            amount_tolerance,
            currency,
        ),
        _check(
            "export_credit",
            export_credit,
            declared_values["export_credit"],
            amount_tolerance,
            currency,
        ),
        _check(
            "subtotal",
            subtotal,
            declared_values["subtotal"],
            amount_tolerance,
            currency,
        ),
        _check("tax", tax, declared_values["tax"], amount_tolerance, currency),
        _check("total", total, declared_values["total"], amount_tolerance, currency),
    ]

    meter = payload.get("meter")
    meter_usage = None
    if meter is not None:
        if not isinstance(meter, dict):
            raise BillSummaryInputError("meter 必须是对象")
        start_kwh = float(_number(meter.get("start_kwh"), "meter.start_kwh"))
        end_kwh = float(_number(meter.get("end_kwh"), "meter.end_kwh"))
        multiplier = float(
            _number(meter.get("multiplier", 1), "meter.multiplier", minimum=0.000001)
        )
        if end_kwh < start_kwh:
            raise BillSummaryInputError("meter.end_kwh 不得小于 start_kwh")
        meter_usage = (end_kwh - start_kwh) * multiplier
        observed_import = (
            declared_values["import_kwh"]
            if declared_values["import_kwh"] is not None
            else total_import
        )
        checks.insert(
            2,
            _check(
                "meter_usage",
                meter_usage,
                observed_import,
                energy_tolerance,
                "kWh",
            ),
        )

    warnings = []
    if total_import and priced_import < total_import:
        warnings.append("unpriced_import_energy")
    if total_export and priced_export < total_export:
        warnings.append("unpriced_export_energy")
    mismatch_codes = [
        check["code"] for check in checks if check["status"] == "mismatch"
    ]
    warnings.extend(f"declared_mismatch:{code}" for code in mismatch_codes)
    provided_checks = [
        check for check in checks if check["status"] != "not_provided"
    ]
    audit_status = (
        "mismatch"
        if mismatch_codes
        else "matched"
        if provided_checks
        else "recalculated_only"
    )

    return {
        "status": "ok",
        "audit_status": audit_status,
        "currency": currency,
        "billing_period": period,
        "energy_bands": bands,
        "energy": {
            "import_kwh": _round(total_import),
            "export_kwh": _round(total_export),
            "meter_usage_kwh": (
                None if meter_usage is None else _round(meter_usage)
            ),
        },
        "line_items": line_items,
        "recalculated": {
            "import_charge": _round(import_charge),
            "export_credit": _round(export_credit),
            "fixed_charges": _round(fixed_total),
            "demand_charge": _round(demand_total),
            "subtotal": _round(subtotal),
            "tax": _round(tax),
            "total": _round(total),
        },
        "coverage": {
            "import_energy": _round(
                priced_import / total_import if total_import else 1.0
            ),
            "export_energy": _round(
                priced_export / total_export if total_export else 1.0
            ),
        },
        "checks": checks,
        "warnings": warnings,
        "assumptions": [
            "energy_bands 是账单已经汇总的电量，不会伪造逐时数据",
            "税费作用于购电费、固定费和需量费，不扣减上网抵扣",
            "图片或 PDF 字段应由宿主 VLM/OCR 提取并由用户确认低置信度内容",
        ],
    }


def _read_request(source: str) -> Any:
    try:
        if source == "-":
            return json.load(sys.stdin)
        return json.loads(Path(source).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BillSummaryInputError(f"无法读取输入 JSON：{exc}") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="请求 JSON，使用 - 表示标准输入")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件")
    return parser


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = _parser().parse_args()
    try:
        result = audit_bill_summary(_read_request(args.input))
        exit_code = 0
    except BillSummaryInputError as exc:
        result = {"status": "error", "error": str(exc)}
        exit_code = 2
    rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n", encoding="utf-8")
        except OSError as exc:
            print(
                json.dumps(
                    {"status": "error", "error": str(exc)}, ensure_ascii=False
                )
            )
            return 2
    else:
        print(rendered)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
