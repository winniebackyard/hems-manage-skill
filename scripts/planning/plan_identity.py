"""Deterministic identifiers for advisory plans and their constraint sets."""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

ALGORITHM = "sha256"
CANONICALIZATION = "json-sort-keys-v1"
IDENTITY_FIELDS = {
    "algorithm",
    "canonicalization",
    "input_fingerprint",
    "constraint_set_id",
    "plan_id",
}


def fingerprint(value: Any) -> str:
    """Return a stable SHA-256 identifier for JSON-compatible data."""
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"{ALGORITHM}:{hashlib.sha256(canonical).hexdigest()}"


def build_plan_identity(
    plan: dict[str, Any],
    input_payload: dict[str, Any],
    constraints: dict[str, Any],
) -> dict[str, str]:
    """Build an identity block whose plan ID covers the complete plan."""
    identity = {
        "algorithm": ALGORITHM,
        "canonicalization": CANONICALIZATION,
        "input_fingerprint": fingerprint(input_payload),
        "constraint_set_id": fingerprint(constraints),
    }
    material = copy.deepcopy(plan)
    material["plan_identity"] = identity
    return {
        **identity,
        "plan_id": fingerprint(material),
    }


def verify_plan_identity(plan: dict[str, Any]) -> list[str]:
    """Return integrity issue codes without treating hashes as authentication."""
    identity = plan.get("plan_identity")
    if not isinstance(identity, dict):
        return ["plan_identity_missing"]
    if set(identity) != IDENTITY_FIELDS:
        return ["plan_identity_fields_invalid"]
    if identity.get("algorithm") != ALGORITHM:
        return ["plan_identity_algorithm_invalid"]
    if identity.get("canonicalization") != CANONICALIZATION:
        return ["plan_identity_canonicalization_invalid"]
    for field in ("input_fingerprint", "constraint_set_id", "plan_id"):
        value = identity.get(field)
        if (
            not isinstance(value, str)
            or not value.startswith(f"{ALGORITHM}:")
            or len(value) != len(ALGORITHM) + 1 + 64
        ):
            return [f"plan_identity_{field}_invalid"]

    policy = plan.get("shared_policy")
    if not isinstance(policy, dict) or not isinstance(
        policy.get("constraints"),
        dict,
    ):
        return ["plan_identity_constraints_missing"]
    issues = []
    if identity["constraint_set_id"] != fingerprint(policy["constraints"]):
        issues.append("constraint_set_id_mismatch")

    material = copy.deepcopy(plan)
    claimed_plan_id = material["plan_identity"].pop("plan_id")
    if claimed_plan_id != fingerprint(material):
        issues.append("plan_id_mismatch")
    return issues
