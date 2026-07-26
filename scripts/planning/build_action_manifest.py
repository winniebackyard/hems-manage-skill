#!/usr/bin/env python3
"""Build a plan-bound advisory action manifest without controlling devices."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from manifest_engine import ActionManifestInputError, build_action_manifest


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        required=True,
        help="Manifest request JSON file; use - for standard input",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write result JSON to this file instead of standard output",
    )
    return parser


def _read_request(source: str) -> Any:
    try:
        if source == "-":
            return json.load(sys.stdin)
        with Path(source).open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ActionManifestInputError(
            f"cannot read input JSON: {exc}"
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
        result = build_action_manifest(_read_request(args.input))
    except ActionManifestInputError as exc:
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
