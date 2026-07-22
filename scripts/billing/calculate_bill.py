#!/usr/bin/env python3
"""根据 JSON 输入计算家庭分项电费。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from billing_engine import BillingInputError, calculate_bill


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="请求 JSON 文件，使用 - 表示标准输入")
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入文件，而不是标准输出")
    return parser


def _read_request(source: str) -> Any:
    try:
        if source == "-":
            return json.load(sys.stdin)
        with Path(source).open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise BillingInputError(f"cannot read input JSON: {exc}") from exc


def _render(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"


def main() -> int:
    args = _parser().parse_args()
    try:
        result = calculate_bill(_read_request(args.input))
    except BillingInputError as exc:
        rendered = _render({"status": "error", "error": str(exc)})
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 2
    rendered = _render(result)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
