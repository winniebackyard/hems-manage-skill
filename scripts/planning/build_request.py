#!/usr/bin/env python3
"""Build robust-planning scenarios from HEMS load and PV forecast results."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scenario_builder import ForecastScenarioInputError, build_robust_request


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--load-forecast", required=True, type=Path)
    parser.add_argument("--pv-forecast", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    return parser


def _read(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ForecastScenarioInputError(
            f"cannot read {label} JSON: {exc}"
        ) from exc


def _render(payload: dict[str, Any]) -> str:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        request = build_robust_request(
            _read(args.load_forecast, "load forecast"),
            _read(args.pv_forecast, "PV forecast"),
            _read(args.config, "planning config"),
        )
    except ForecastScenarioInputError as exc:
        rendered = _render({"status": "error", "error": str(exc)})
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 2

    rendered = _render(request)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
