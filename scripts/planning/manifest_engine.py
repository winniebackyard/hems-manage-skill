"""Build and update plan-bound, advisory-only household action manifests."""

from __future__ import annotations

import copy
import math
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from plan_identity import fingerprint, verify_plan_identity

BUILD_INPUT_SCHEMA_VERSION = "hems-action-manifest-v1"
BUILD_OUTPUT_SCHEMA_VERSION = "hems-action-manifest-result-v1"
UPDATE_INPUT_SCHEMA_VERSION = "hems-action-status-update-v1"
PLAN_SCHEMA_VERSION = "hems-robust-planning-result-v1"

BUILD_ROOT_FIELDS = {
    "schema_version",
    "plan",
    "generated_at",
    "policy",
}
UPDATE_ROOT_FIELDS = {
    "schema_version",
    "manifest",
    "update",
}
POLICY_FIELDS = {
    "home_mode",
    "confirmation_policy",
    "quiet_hours",
    "quiet_hour_exempt_targets",
    "vacation_exempt_targets",
    "action_expiry_minutes",
    "minimum_action_kwh",
}
QUIET_HOUR_FIELDS = {"start_hour", "end_hour"}
UPDATE_FIELDS = {"action_id", "status", "timestamp", "evidence"}
EVIDENCE_FIELDS = {"source", "reference", "observed_state", "note"}
MANIFEST_FIELDS = {
    "status",
    "schema_version",
    "input_schema_version",
    "mode",
    "generated_at",
    "last_updated_at",
    "parent_manifest_id",
    "source_plan",
    "policy",
    "actions",
    "summary",
    "safety_boundary",
    "evidence_contract",
    "warnings",
    "manifest_id",
}
SOURCE_PLAN_FIELDS = {
    "plan_id",
    "constraint_set_id",
    "certificate_status",
    "certificate_scope",
    "planning_start",
    "planning_timezone",
    "interval_minutes",
}
ACTION_FIELDS = {
    "action_id",
    "plan_id",
    "constraint_set_id",
    "target",
    "operation",
    "plan_hour_index",
    "duration_hours",
    "scheduled_for",
    "expires_at",
    "energy_kwh",
    "expected_site_power_delta_kw",
    "risk_level",
    "requires_confirmation",
    "blocked_reasons",
    "preconditions",
    "reversal_guidance",
    "status",
    "status_history",
}
TARGET_FIELDS = {"type", "id", "identifier_scope"}
HISTORY_FIELDS = {
    "status",
    "timestamp",
    "evidence_trust",
    "source",
    "reference",
    "observed_state",
    "note",
}
SUMMARY_FIELDS = {
    "action_count",
    "status_counts",
    "requires_confirmation_count",
    "blocked_action_ids",
    "expired_action_ids",
}
SAFETY_BOUNDARY_FIELDS = {
    "device_control_permitted",
    "execution_claims_verified",
    "local_protection_retained",
    "human_review_required_before_external_execution",
}
EVIDENCE_CONTRACT_FIELDS = {
    "status_updates_are_assertions_only",
    "caller_evidence_is_not_cryptographically_verified",
    "successful_execution_requires_observed_state",
}
PLAN_CONTEXT_FIELDS = {
    "start",
    "timezone",
    "currency",
    "interval_minutes",
    "horizon_hours",
    "timestamps",
}
HOME_MODES = {"home", "away", "night", "vacation"}
CONFIRMATION_POLICIES = {"always", "risky_only"}
TARGET_TYPES = {"battery", "shiftable_load"}
RISK_LEVELS = {"low", "medium", "high"}
BLOCK_REASONS = {"quiet_hours_conflict", "vacation_mode_not_exempt"}
ACTION_STATUSES = {
    "proposed",
    "blocked",
    "expired",
    "approved",
    "rejected",
    "revoked",
    "started",
    "succeeded",
    "aborted",
}
TERMINAL_STATUSES = {
    "blocked",
    "expired",
    "rejected",
    "revoked",
    "succeeded",
    "aborted",
}
EPSILON = 1e-9
SIX_DECIMAL_HALF_STEP = 0.0000005
PRECONDITIONS = [
    "plan_identity_still_matches",
    "target_is_available",
    "local_protection_is_active",
    "operator_has_reviewed_current_state",
]
REVERSAL_GUIDANCE = (
    "stop_manual_override_and_return_control_to_the_local_controller"
)
MANIFEST_WARNINGS = [
    "Logical target IDs are not hardware addresses.",
    "This manifest does not execute, authorize, or verify device control.",
    "SHA-256 identifiers detect accidental changes but are not signatures.",
]


class ActionManifestInputError(ValueError):
    """Raised when an action-manifest request violates its contract."""


def _reject_unknown(
    mapping: dict[str, Any],
    allowed: set[str],
    path: str,
) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ActionManifestInputError(
            f"{path} contains unknown field(s): {', '.join(unknown)}"
        )


def _require_fields(
    mapping: dict[str, Any],
    required: set[str],
    path: str,
) -> None:
    missing = sorted(required - set(mapping))
    if missing:
        raise ActionManifestInputError(
            f"{path} is missing required field: {missing[0]}"
        )


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ActionManifestInputError(f"{path} must be an object")
    return value


def _text(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ActionManifestInputError(f"{path} must be a non-empty string")
    return value.strip()


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        raise ActionManifestInputError(f"{path} must be a boolean")
    return value


def _finite_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActionManifestInputError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ActionManifestInputError(f"{path} must be a finite number")
    return result


def _number(
    value: Any,
    path: str,
    *,
    minimum: float = 0.0,
    strictly_positive: bool = False,
) -> float:
    result = _finite_number(value, path)
    if not math.isfinite(result) or result < minimum:
        raise ActionManifestInputError(
            f"{path} must be finite and >= {minimum}"
        )
    if strictly_positive and result <= 0:
        raise ActionManifestInputError(f"{path} must be > 0")
    return result


def _integer(
    value: Any,
    path: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    number = _number(value, path, minimum=float(minimum))
    if not number.is_integer():
        raise ActionManifestInputError(f"{path} must be an integer")
    result = int(number)
    if maximum is not None and result > maximum:
        raise ActionManifestInputError(f"{path} must be <= {maximum}")
    return result


def _timestamp(value: Any, path: str) -> datetime:
    text = _text(value, path)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ActionManifestInputError(
            f"{path} must be an offset-aware ISO 8601 timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ActionManifestInputError(f"{path} must include a UTC offset")
    return parsed


def _text_list(value: Any, path: str) -> list[str]:
    if not isinstance(value, list):
        raise ActionManifestInputError(f"{path} must be an array")
    result = [_text(item, f"{path}[{index}]") for index, item in enumerate(value)]
    if len(set(result)) != len(result):
        raise ActionManifestInputError(f"{path} values must be unique")
    return result


def _sha256_identifier(value: Any, path: str) -> str:
    text = _text(value, path)
    if not text.startswith("sha256:") or len(text) != len("sha256:") + 64:
        raise ActionManifestInputError(f"{path} must be a SHA-256 identifier")
    try:
        int(text.removeprefix("sha256:"), 16)
    except ValueError as exc:
        raise ActionManifestInputError(
            f"{path} must be a SHA-256 identifier"
        ) from exc
    return text


def _load_energy_matches(
    energy_kwh: float,
    power_kw: float,
    duration_hours: int,
) -> bool:
    tolerance = (
        SIX_DECIMAL_HALF_STEP * (duration_hours + 1)
        + EPSILON
    )
    return (
        abs(energy_kwh - power_kw * duration_hours)
        <= tolerance
    )


def _policy(raw: Any, interval_minutes: int) -> dict[str, Any]:
    if raw is None:
        value: dict[str, Any] = {}
    else:
        value = _object(raw, "policy")
        _reject_unknown(value, POLICY_FIELDS, "policy")

    home_mode = value.get("home_mode", "home")
    if home_mode not in HOME_MODES:
        raise ActionManifestInputError(
            "policy.home_mode must be home, away, night, or vacation"
        )
    confirmation_policy = value.get("confirmation_policy", "always")
    if confirmation_policy not in CONFIRMATION_POLICIES:
        raise ActionManifestInputError(
            "policy.confirmation_policy must be always or risky_only"
        )

    quiet_hours = value.get("quiet_hours")
    normalized_quiet_hours = None
    if quiet_hours is not None:
        quiet = _object(quiet_hours, "policy.quiet_hours")
        _reject_unknown(quiet, QUIET_HOUR_FIELDS, "policy.quiet_hours")
        missing = sorted(QUIET_HOUR_FIELDS - set(quiet))
        if missing:
            raise ActionManifestInputError(
                f"policy.quiet_hours is missing required field: {missing[0]}"
            )
        start = _integer(
            quiet["start_hour"],
            "policy.quiet_hours.start_hour",
            maximum=23,
        )
        end = _integer(
            quiet["end_hour"],
            "policy.quiet_hours.end_hour",
            maximum=23,
        )
        if start == end:
            raise ActionManifestInputError(
                "policy.quiet_hours must not span the complete day"
            )
        normalized_quiet_hours = {
            "start_hour": start,
            "end_hour": end,
        }

    expiry_minutes = _integer(
        value.get("action_expiry_minutes", interval_minutes),
        "policy.action_expiry_minutes",
        minimum=1,
        maximum=interval_minutes,
    )
    minimum_action = _number(
        value.get("minimum_action_kwh", 0.001),
        "policy.minimum_action_kwh",
        strictly_positive=True,
    )
    return {
        "home_mode": home_mode,
        "confirmation_policy": confirmation_policy,
        "quiet_hours": normalized_quiet_hours,
        "quiet_hour_exempt_targets": _text_list(
            value.get("quiet_hour_exempt_targets", []),
            "policy.quiet_hour_exempt_targets",
        ),
        "vacation_exempt_targets": _text_list(
            value.get("vacation_exempt_targets", []),
            "policy.vacation_exempt_targets",
        ),
        "action_expiry_minutes": expiry_minutes,
        "minimum_action_kwh": minimum_action,
    }


def _is_quiet_hour(hour: int, quiet_hours: dict[str, int] | None) -> bool:
    if quiet_hours is None:
        return False
    start = quiet_hours["start_hour"]
    end = quiet_hours["end_hour"]
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def _planning_axis(
    raw_context: Any,
) -> tuple[datetime, ZoneInfo, list[datetime]]:
    context = _object(raw_context, "plan.planning_context")
    _reject_unknown(
        context,
        PLAN_CONTEXT_FIELDS,
        "plan.planning_context",
    )
    _require_fields(
        context,
        PLAN_CONTEXT_FIELDS,
        "plan.planning_context",
    )
    interval_minutes = _integer(
        context.get("interval_minutes"),
        "plan.planning_context.interval_minutes",
        minimum=1,
    )
    if interval_minutes != 60:
        raise ActionManifestInputError(
            "plan.planning_context.interval_minutes must be 60"
        )
    horizon_hours = _integer(
        context.get("horizon_hours"),
        "plan.planning_context.horizon_hours",
        minimum=1,
    )
    if horizon_hours != 24:
        raise ActionManifestInputError(
            "plan.planning_context.horizon_hours must be 24"
        )
    timezone_name = _text(
        context.get("timezone"),
        "plan.planning_context.timezone",
    )
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ActionManifestInputError(
            "plan.planning_context.timezone must be a known IANA timezone"
        ) from exc
    start = _timestamp(
        context.get("start"),
        "plan.planning_context.start",
    )
    if start.minute or start.second or start.microsecond:
        raise ActionManifestInputError(
            "plan.planning_context.start must align to a whole hour"
        )
    localized_start = start.astimezone(zone)
    if (
        localized_start.utcoffset() != start.utcoffset()
        or localized_start.replace(tzinfo=None)
        != start.replace(tzinfo=None)
    ):
        raise ActionManifestInputError(
            "plan.planning_context.start must use the declared timezone"
        )

    raw_timestamps = context.get("timestamps")
    if not isinstance(raw_timestamps, list) or len(raw_timestamps) != 24:
        raise ActionManifestInputError(
            "plan.planning_context.timestamps must contain 24 values"
        )
    start_utc = localized_start.astimezone(timezone.utc)
    expected_timestamps = [
        (start_utc + timedelta(hours=hour)).astimezone(zone)
        for hour in range(24)
    ]
    for index, raw_timestamp in enumerate(raw_timestamps):
        parsed = _timestamp(
            raw_timestamp,
            f"plan.planning_context.timestamps[{index}]",
        )
        expected = expected_timestamps[index]
        if parsed.isoformat() != expected.isoformat():
            raise ActionManifestInputError(
                "plan.planning_context.timestamps must match start, "
                f"timezone, and hour index; invalid value at index {index}"
            )
    return localized_start, zone, expected_timestamps


def _expiry_for_action(
    scheduled_for: datetime,
    expiry_minutes: int,
) -> datetime:
    return (
        scheduled_for.astimezone(timezone.utc)
        + timedelta(minutes=expiry_minutes)
    ).astimezone(scheduled_for.tzinfo)


def _expected_blocked_reasons(
    *,
    policy: dict[str, Any],
    target_type: str,
    target_id: str,
    plan_hour_index: int,
    duration_hours: int,
    timestamps: list[datetime],
) -> list[str]:
    if target_type != "shiftable_load":
        return []
    blocked_reasons = []
    if (
        target_id not in policy["quiet_hour_exempt_targets"]
        and any(
            _is_quiet_hour(
                timestamps[hour].hour,
                policy["quiet_hours"],
            )
            for hour in range(
                plan_hour_index,
                plan_hour_index + duration_hours,
            )
        )
    ):
        blocked_reasons.append("quiet_hours_conflict")
    if (
        policy["home_mode"] == "vacation"
        and target_id not in policy["vacation_exempt_targets"]
    ):
        blocked_reasons.append("vacation_mode_not_exempt")
    return blocked_reasons


def _status_for_action(
    generated_at: datetime,
    expires_at: datetime,
    blocked_reasons: list[str],
) -> str:
    if generated_at >= expires_at:
        return "expired"
    if blocked_reasons:
        return "blocked"
    return "proposed"


def _action_identity_material(
    *,
    plan_id: str,
    constraint_set_id: str,
    target_type: str,
    target_id: str,
    operation: str,
    plan_hour_index: int,
    duration_hours: int,
    scheduled_for: datetime,
    energy_kwh: float,
) -> dict[str, Any]:
    return {
        "plan_id": plan_id,
        "constraint_set_id": constraint_set_id,
        "target_type": target_type,
        "target_id": target_id,
        "operation": operation,
        "plan_hour_index": plan_hour_index,
        "duration_hours": duration_hours,
        "scheduled_for": scheduled_for.isoformat(),
        "energy_kwh": round(energy_kwh, 6),
    }


def _action(
    *,
    plan_id: str,
    constraint_set_id: str,
    generated_at: datetime,
    target_type: str,
    target_id: str,
    operation: str,
    plan_hour_index: int,
    duration_hours: int,
    scheduled_for: datetime,
    expiry_minutes: int,
    energy_kwh: float,
    expected_site_power_delta_kw: float,
    blocked_reasons: list[str],
    risk_level: str,
    confirmation_policy: str,
) -> dict[str, Any]:
    expires_at = _expiry_for_action(scheduled_for, expiry_minutes)
    status = _status_for_action(
        generated_at,
        expires_at,
        blocked_reasons,
    )
    requires_confirmation = (
        confirmation_policy == "always"
        or risk_level != "low"
    )
    identity_material = _action_identity_material(
        plan_id=plan_id,
        constraint_set_id=constraint_set_id,
        target_type=target_type,
        target_id=target_id,
        operation=operation,
        plan_hour_index=plan_hour_index,
        duration_hours=duration_hours,
        scheduled_for=scheduled_for,
        energy_kwh=energy_kwh,
    )
    return {
        "action_id": fingerprint(identity_material),
        "plan_id": plan_id,
        "constraint_set_id": constraint_set_id,
        "target": {
            "type": target_type,
            "id": target_id,
            "identifier_scope": "logical_plan_identifier",
        },
        "operation": operation,
        "plan_hour_index": plan_hour_index,
        "duration_hours": duration_hours,
        "scheduled_for": scheduled_for.isoformat(),
        "expires_at": expires_at.isoformat(),
        "energy_kwh": round(energy_kwh, 6),
        "expected_site_power_delta_kw": round(
            expected_site_power_delta_kw,
            6,
        ),
        "risk_level": risk_level,
        "requires_confirmation": requires_confirmation,
        "blocked_reasons": blocked_reasons,
        "preconditions": list(PRECONDITIONS),
        "reversal_guidance": REVERSAL_GUIDANCE,
        "status": status,
        "status_history": [
            {
                "status": status,
                "timestamp": generated_at.isoformat(),
                "evidence_trust": "system_derived",
                "source": "manifest_builder",
                "reference": plan_id,
            }
        ],
    }


def _manifest_summary(actions: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {status: 0 for status in sorted(ACTION_STATUSES)}
    for action in actions:
        counts[action["status"]] += 1
    return {
        "action_count": len(actions),
        "status_counts": counts,
        "requires_confirmation_count": sum(
            bool(action["requires_confirmation"])
            for action in actions
            if action["status"] == "proposed"
        ),
        "blocked_action_ids": [
            action["action_id"]
            for action in actions
            if action["status"] == "blocked"
        ],
        "expired_action_ids": [
            action["action_id"]
            for action in actions
            if action["status"] == "expired"
        ],
    }


def _transition_allowed(
    current_status: str,
    requested_status: str,
    requires_confirmation: bool,
) -> bool:
    if current_status in TERMINAL_STATUSES:
        return False
    transitions = {
        "proposed": {
            "approved",
            "rejected",
            "revoked",
            "expired",
        },
        "approved": {"started", "revoked", "expired"},
        "started": {"succeeded", "aborted"},
    }
    if current_status == "proposed" and not requires_confirmation:
        transitions["proposed"].add("started")
    return requested_status in transitions.get(current_status, set())


def _manifest_material(
    manifest: dict[str, Any],
) -> dict[str, Any]:
    material = copy.deepcopy(manifest)
    material.pop("manifest_id", None)
    return material


def _verify_manifest_id(manifest: dict[str, Any]) -> None:
    claimed = _sha256_identifier(
        manifest.get("manifest_id"),
        "manifest.manifest_id",
    )
    if claimed != fingerprint(_manifest_material(manifest)):
        raise ActionManifestInputError("manifest_id does not match manifest")


def _validate_manifest_contract(manifest: dict[str, Any]) -> None:
    _reject_unknown(manifest, MANIFEST_FIELDS, "manifest")
    _require_fields(manifest, MANIFEST_FIELDS, "manifest")
    if manifest.get("status") != "ok":
        raise ActionManifestInputError("manifest.status must be ok")
    if manifest.get("schema_version") != BUILD_OUTPUT_SCHEMA_VERSION:
        raise ActionManifestInputError(
            f"manifest.schema_version must be {BUILD_OUTPUT_SCHEMA_VERSION}"
        )
    if manifest.get("input_schema_version") != BUILD_INPUT_SCHEMA_VERSION:
        raise ActionManifestInputError(
            "manifest.input_schema_version must be "
            f"{BUILD_INPUT_SCHEMA_VERSION}"
        )
    if manifest.get("mode") != "advisory_only":
        raise ActionManifestInputError(
            "manifest.mode must be advisory_only"
        )

    generated_at = _timestamp(
        manifest.get("generated_at"),
        "manifest.generated_at",
    )
    last_updated_at = _timestamp(
        manifest.get("last_updated_at"),
        "manifest.last_updated_at",
    )
    if last_updated_at.timestamp() < generated_at.timestamp():
        raise ActionManifestInputError(
            "manifest.last_updated_at must not precede generated_at"
        )
    parent_manifest_id = manifest.get("parent_manifest_id")
    if parent_manifest_id is not None:
        _sha256_identifier(
            parent_manifest_id,
            "manifest.parent_manifest_id",
        )

    source_plan = _object(
        manifest.get("source_plan"),
        "manifest.source_plan",
    )
    _reject_unknown(
        source_plan,
        SOURCE_PLAN_FIELDS,
        "manifest.source_plan",
    )
    _require_fields(
        source_plan,
        SOURCE_PLAN_FIELDS,
        "manifest.source_plan",
    )
    plan_id = _sha256_identifier(
        source_plan.get("plan_id"),
        "manifest.source_plan.plan_id",
    )
    constraint_set_id = _sha256_identifier(
        source_plan.get("constraint_set_id"),
        "manifest.source_plan.constraint_set_id",
    )
    if source_plan.get("certificate_status") != "passed":
        raise ActionManifestInputError(
            "manifest.source_plan.certificate_status must be passed"
        )
    if source_plan.get("certificate_scope") != "declared_scenarios_only":
        raise ActionManifestInputError(
            "manifest.source_plan.certificate_scope must be "
            "declared_scenarios_only"
        )
    source_interval_minutes = _integer(
        source_plan.get("interval_minutes"),
        "manifest.source_plan.interval_minutes",
        minimum=1,
    )
    if source_interval_minutes != 60:
        raise ActionManifestInputError(
            "manifest.source_plan.interval_minutes must be 60"
        )
    source_timezone_name = _text(
        source_plan.get("planning_timezone"),
        "manifest.source_plan.planning_timezone",
    )
    try:
        source_zone = ZoneInfo(source_timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ActionManifestInputError(
            "manifest.source_plan.planning_timezone must be a known "
            "IANA timezone"
        ) from exc
    source_start = _timestamp(
        source_plan.get("planning_start"),
        "manifest.source_plan.planning_start",
    )
    if source_start.minute or source_start.second or source_start.microsecond:
        raise ActionManifestInputError(
            "manifest.source_plan.planning_start must align to a whole hour"
        )
    localized_source_start = source_start.astimezone(source_zone)
    if (
        localized_source_start.utcoffset() != source_start.utcoffset()
        or localized_source_start.replace(tzinfo=None)
        != source_start.replace(tzinfo=None)
    ):
        raise ActionManifestInputError(
            "manifest.source_plan.planning_start must use "
            "planning_timezone"
        )
    source_start_utc = localized_source_start.astimezone(timezone.utc)
    plan_timestamps = [
        (source_start_utc + timedelta(hours=hour)).astimezone(source_zone)
        for hour in range(24)
    ]

    policy = _policy(manifest.get("policy"), 60)
    if manifest["policy"] != policy:
        raise ActionManifestInputError(
            "manifest.policy is not in normalized contract form"
        )

    raw_actions = manifest.get("actions")
    if not isinstance(raw_actions, list):
        raise ActionManifestInputError("manifest.actions must be an array")
    actions: list[dict[str, Any]] = []
    action_ids: list[str] = []
    latest_history_timestamp = generated_at.timestamp()
    for index, raw_action in enumerate(raw_actions):
        path = f"manifest.actions[{index}]"
        action = _object(raw_action, path)
        _reject_unknown(action, ACTION_FIELDS, path)
        _require_fields(action, ACTION_FIELDS, path)
        action_id = _sha256_identifier(
            action.get("action_id"),
            f"{path}.action_id",
        )
        action_ids.append(action_id)
        if action.get("plan_id") != plan_id:
            raise ActionManifestInputError(
                f"{path}.plan_id must match manifest.source_plan.plan_id"
            )
        if action.get("constraint_set_id") != constraint_set_id:
            raise ActionManifestInputError(
                f"{path}.constraint_set_id must match "
                "manifest.source_plan.constraint_set_id"
            )

        target = _object(action.get("target"), f"{path}.target")
        _reject_unknown(target, TARGET_FIELDS, f"{path}.target")
        _require_fields(target, TARGET_FIELDS, f"{path}.target")
        target_type = target.get("type")
        if target_type not in TARGET_TYPES:
            raise ActionManifestInputError(
                f"{path}.target.type is not supported"
            )
        target_id = _text(target.get("id"), f"{path}.target.id")
        if (
            target.get("identifier_scope")
            != "logical_plan_identifier"
        ):
            raise ActionManifestInputError(
                f"{path}.target.identifier_scope must be "
                "logical_plan_identifier"
            )

        operation = action.get("operation")
        allowed_operations = {
            "battery": {"charge", "discharge"},
            "shiftable_load": {"start"},
        }
        if operation not in allowed_operations[target_type]:
            raise ActionManifestInputError(
                f"{path}.operation is invalid for {target_type}"
            )
        if target_type == "battery" and target_id != "battery":
            raise ActionManifestInputError(
                f"{path}.target.id must be battery for battery actions"
            )

        plan_hour_index = _integer(
            action.get("plan_hour_index"),
            f"{path}.plan_hour_index",
            maximum=23,
        )
        duration_hours = _integer(
            action.get("duration_hours"),
            f"{path}.duration_hours",
            minimum=1,
            maximum=24,
        )
        if plan_hour_index + duration_hours > 24:
            raise ActionManifestInputError(
                f"{path} extends beyond the source plan horizon"
            )
        if target_type == "battery" and duration_hours != 1:
            raise ActionManifestInputError(
                f"{path}.duration_hours must be 1 for battery actions"
            )
        scheduled_for = _timestamp(
            action.get("scheduled_for"),
            f"{path}.scheduled_for",
        )
        expected_schedule = plan_timestamps[plan_hour_index]
        if scheduled_for.isoformat() != expected_schedule.isoformat():
            raise ActionManifestInputError(
                f"{path}.scheduled_for does not match the source plan "
                "hour index and timezone"
            )
        expires_at = _timestamp(
            action.get("expires_at"),
            f"{path}.expires_at",
        )
        expected_expiry = _expiry_for_action(
            expected_schedule,
            policy["action_expiry_minutes"],
        )
        if expires_at.isoformat() != expected_expiry.isoformat():
            raise ActionManifestInputError(
                f"{path}.expires_at does not match the policy"
            )
        energy_kwh = _number(
            action.get("energy_kwh"),
            f"{path}.energy_kwh",
            strictly_positive=True,
        )
        if abs(energy_kwh - round(energy_kwh, 6)) > EPSILON:
            raise ActionManifestInputError(
                f"{path}.energy_kwh must have at most 6 decimal places"
            )
        site_delta_kw = _finite_number(
            action.get("expected_site_power_delta_kw"),
            f"{path}.expected_site_power_delta_kw",
        )
        if abs(site_delta_kw - round(site_delta_kw, 6)) > EPSILON:
            raise ActionManifestInputError(
                f"{path}.expected_site_power_delta_kw must have at most "
                "6 decimal places"
            )
        if (
            operation == "charge"
            and abs(site_delta_kw - energy_kwh) > EPSILON
        ):
            raise ActionManifestInputError(
                f"{path}.expected_site_power_delta_kw must equal "
                "energy_kwh for hourly charging"
            )
        if (
            operation == "discharge"
            and abs(site_delta_kw + energy_kwh) > EPSILON
        ):
            raise ActionManifestInputError(
                f"{path}.expected_site_power_delta_kw must equal negative "
                "energy_kwh for hourly discharging"
            )
        if operation == "start" and site_delta_kw <= 0:
            raise ActionManifestInputError(
                f"{path}.expected_site_power_delta_kw must be positive "
                "for load starts"
            )
        if (
            operation == "start"
            and not _load_energy_matches(
                energy_kwh,
                site_delta_kw,
                duration_hours,
            )
        ):
            raise ActionManifestInputError(
                f"{path}.energy_kwh must equal load power times duration"
            )

        blocked_reasons = _text_list(
            action.get("blocked_reasons"),
            f"{path}.blocked_reasons",
        )
        unknown_reasons = sorted(set(blocked_reasons) - BLOCK_REASONS)
        if unknown_reasons:
            raise ActionManifestInputError(
                f"{path}.blocked_reasons contains unsupported value: "
                f"{unknown_reasons[0]}"
            )
        expected_blocked_reasons = _expected_blocked_reasons(
            policy=policy,
            target_type=target_type,
            target_id=target_id,
            plan_hour_index=plan_hour_index,
            duration_hours=duration_hours,
            timestamps=plan_timestamps,
        )
        if blocked_reasons != expected_blocked_reasons:
            raise ActionManifestInputError(
                f"{path}.blocked_reasons do not match policy, local "
                "time, and duration"
            )
        risk_level = action.get("risk_level")
        if risk_level not in RISK_LEVELS:
            raise ActionManifestInputError(
                f"{path}.risk_level is not supported"
            )
        expected_risk = (
            "low"
            if operation == "charge"
            else "high"
            if blocked_reasons
            else "medium"
        )
        if risk_level != expected_risk:
            raise ActionManifestInputError(
                f"{path}.risk_level does not match action semantics"
            )
        requires_confirmation = _boolean(
            action.get("requires_confirmation"),
            f"{path}.requires_confirmation",
        )
        expected_confirmation = (
            policy["confirmation_policy"] == "always"
            or risk_level != "low"
        )
        if requires_confirmation != expected_confirmation:
            raise ActionManifestInputError(
                f"{path}.requires_confirmation does not match policy"
            )
        if action.get("preconditions") != PRECONDITIONS:
            raise ActionManifestInputError(
                f"{path}.preconditions do not match the safety contract"
            )
        if action.get("reversal_guidance") != REVERSAL_GUIDANCE:
            raise ActionManifestInputError(
                f"{path}.reversal_guidance does not match the "
                "safety contract"
            )

        expected_action_id = fingerprint(
            _action_identity_material(
                plan_id=plan_id,
                constraint_set_id=constraint_set_id,
                target_type=target_type,
                target_id=target_id,
                operation=operation,
                plan_hour_index=plan_hour_index,
                duration_hours=duration_hours,
                scheduled_for=scheduled_for,
                energy_kwh=energy_kwh,
            )
        )
        if action_id != expected_action_id:
            raise ActionManifestInputError(
                f"{path}.action_id does not match the action"
            )

        current_status = action.get("status")
        if current_status not in ACTION_STATUSES:
            raise ActionManifestInputError(
                f"{path}.status is not supported"
            )
        history = action.get("status_history")
        if not isinstance(history, list) or not history:
            raise ActionManifestInputError(
                f"{path}.status_history must be a non-empty array"
            )
        first = _object(history[0], f"{path}.status_history[0]")
        initial_fields = {
            "status",
            "timestamp",
            "evidence_trust",
            "source",
            "reference",
        }
        _reject_unknown(first, initial_fields, f"{path}.status_history[0]")
        _require_fields(first, initial_fields, f"{path}.status_history[0]")
        initial_status = _status_for_action(
            generated_at,
            expires_at,
            blocked_reasons,
        )
        if first.get("status") != initial_status:
            raise ActionManifestInputError(
                f"{path}.status_history[0].status does not match "
                "generation conditions"
            )
        first_timestamp = _timestamp(
            first.get("timestamp"),
            f"{path}.status_history[0].timestamp",
        )
        if (
            abs(first_timestamp.timestamp() - generated_at.timestamp())
            > EPSILON
        ):
            raise ActionManifestInputError(
                f"{path}.status_history[0].timestamp must match "
                "manifest.generated_at"
            )
        if (
            first.get("evidence_trust") != "system_derived"
            or first.get("source") != "manifest_builder"
            or first.get("reference") != plan_id
        ):
            raise ActionManifestInputError(
                f"{path}.status_history[0] must preserve builder evidence"
            )

        previous_status = initial_status
        previous_timestamp = first_timestamp
        for history_index, raw_entry in enumerate(history[1:], start=1):
            history_path = f"{path}.status_history[{history_index}]"
            entry = _object(raw_entry, history_path)
            _reject_unknown(entry, HISTORY_FIELDS, history_path)
            _require_fields(entry, initial_fields, history_path)
            next_status = entry.get("status")
            if next_status not in ACTION_STATUSES:
                raise ActionManifestInputError(
                    f"{history_path}.status is not supported"
                )
            entry_timestamp = _timestamp(
                entry.get("timestamp"),
                f"{history_path}.timestamp",
            )
            if entry_timestamp.timestamp() < previous_timestamp.timestamp():
                raise ActionManifestInputError(
                    f"{history_path}.timestamp precedes the prior status"
                )
            if entry.get("evidence_trust") != "caller_supplied_unverified":
                raise ActionManifestInputError(
                    f"{history_path}.evidence_trust must be "
                    "caller_supplied_unverified"
                )
            _text(entry.get("source"), f"{history_path}.source")
            _text(entry.get("reference"), f"{history_path}.reference")
            observed_state = entry.get("observed_state")
            if observed_state is not None:
                _text(
                    observed_state,
                    f"{history_path}.observed_state",
                )
            if next_status == "succeeded" and observed_state is None:
                raise ActionManifestInputError(
                    f"{history_path}.observed_state is required for "
                    "succeeded"
                )
            note = entry.get("note")
            if note is not None:
                _text(note, f"{history_path}.note")
            if (
                entry_timestamp.timestamp() >= expires_at.timestamp()
                and previous_status in {"proposed", "approved"}
                and next_status != "expired"
            ):
                raise ActionManifestInputError(
                    f"{history_path} must record expired after action expiry"
                )
            if (
                next_status == "expired"
                and entry_timestamp.timestamp() < expires_at.timestamp()
            ):
                raise ActionManifestInputError(
                    f"{history_path} cannot record expired before "
                    "action expiry"
                )
            if (
                next_status == "started"
                and entry_timestamp.timestamp() < scheduled_for.timestamp()
            ):
                raise ActionManifestInputError(
                    f"{history_path} starts before the scheduled time"
                )
            if not _transition_allowed(
                previous_status,
                next_status,
                requires_confirmation,
            ):
                raise ActionManifestInputError(
                    f"{history_path} contains an invalid transition"
                )
            previous_status = next_status
            previous_timestamp = entry_timestamp

        if current_status != previous_status:
            raise ActionManifestInputError(
                f"{path}.status must match the final status history entry"
            )
        if current_status == "blocked" and not blocked_reasons:
            raise ActionManifestInputError(
                f"{path}.blocked status requires a blocked reason"
            )
        latest_history_timestamp = max(
            latest_history_timestamp,
            previous_timestamp.timestamp(),
        )
        actions.append(action)

    if len(set(action_ids)) != len(action_ids):
        raise ActionManifestInputError(
            "manifest action identifiers must be unique"
        )
    summary = _object(manifest.get("summary"), "manifest.summary")
    _reject_unknown(summary, SUMMARY_FIELDS, "manifest.summary")
    _require_fields(summary, SUMMARY_FIELDS, "manifest.summary")
    if summary != _manifest_summary(actions):
        raise ActionManifestInputError(
            "manifest.summary does not match manifest.actions"
        )

    safety_boundary = _object(
        manifest.get("safety_boundary"),
        "manifest.safety_boundary",
    )
    _reject_unknown(
        safety_boundary,
        SAFETY_BOUNDARY_FIELDS,
        "manifest.safety_boundary",
    )
    _require_fields(
        safety_boundary,
        SAFETY_BOUNDARY_FIELDS,
        "manifest.safety_boundary",
    )
    expected_safety_boundary = {
        "device_control_permitted": False,
        "execution_claims_verified": False,
        "local_protection_retained": True,
        "human_review_required_before_external_execution": True,
    }
    if safety_boundary != expected_safety_boundary:
        raise ActionManifestInputError(
            "manifest.safety_boundary violates the advisory contract"
        )

    evidence_contract = _object(
        manifest.get("evidence_contract"),
        "manifest.evidence_contract",
    )
    _reject_unknown(
        evidence_contract,
        EVIDENCE_CONTRACT_FIELDS,
        "manifest.evidence_contract",
    )
    _require_fields(
        evidence_contract,
        EVIDENCE_CONTRACT_FIELDS,
        "manifest.evidence_contract",
    )
    expected_evidence_contract = {
        "status_updates_are_assertions_only": True,
        "caller_evidence_is_not_cryptographically_verified": True,
        "successful_execution_requires_observed_state": True,
    }
    if evidence_contract != expected_evidence_contract:
        raise ActionManifestInputError(
            "manifest.evidence_contract violates the evidence boundary"
        )
    if manifest.get("warnings") != MANIFEST_WARNINGS:
        raise ActionManifestInputError(
            "manifest.warnings must preserve the safety warnings"
        )
    if abs(last_updated_at.timestamp() - latest_history_timestamp) > EPSILON:
        raise ActionManifestInputError(
            "manifest.last_updated_at must match the latest status history"
        )
    _verify_manifest_id(manifest)


def _validate_certificate_details(
    plan: dict[str, Any],
    certificate: dict[str, Any],
) -> None:
    if certificate.get("scope") != "declared_scenarios_only":
        raise ActionManifestInputError(
            "plan robustness certificate scope must be "
            "declared_scenarios_only"
        )
    if certificate.get("envelope_dominance_verified") is not True:
        raise ActionManifestInputError(
            "plan robustness certificate must verify envelope dominance"
        )
    if certificate.get("grid_power_limits_satisfied_all") is not True:
        raise ActionManifestInputError(
            "plan robustness certificate details must pass grid limits"
        )
    if certificate.get("target_final_soc_satisfied_all") is not True:
        raise ActionManifestInputError(
            "plan robustness certificate details must pass final SOC"
        )
    import_all = certificate.get("import_limit_satisfied_all")
    export_all = certificate.get("export_limit_satisfied_all")
    if import_all is not None and import_all is not True:
        raise ActionManifestInputError(
            "plan robustness certificate details must pass import limits"
        )
    if export_all is not None and export_all is not True:
        raise ActionManifestInputError(
            "plan robustness certificate details must pass export limits"
        )
    if certificate.get("peak_limit_satisfied_all") != import_all:
        raise ActionManifestInputError(
            "plan robustness certificate peak and import summaries "
            "must agree"
        )

    raw_scenarios = plan.get("scenario_results")
    if not isinstance(raw_scenarios, list) or len(raw_scenarios) < 2:
        raise ActionManifestInputError(
            "plan.scenario_results must contain at least two scenarios"
        )
    scenario_ids = []
    for index, raw_scenario in enumerate(raw_scenarios):
        path = f"plan.scenario_results[{index}]"
        scenario = _object(raw_scenario, path)
        scenario_ids.append(_text(scenario.get("id"), f"{path}.id"))
        for field in (
            "import_limit_satisfied",
            "export_limit_satisfied",
            "grid_power_limits_satisfied",
            "target_final_soc_satisfied",
        ):
            if scenario.get(field) is not True:
                raise ActionManifestInputError(
                    f"{path}.{field} must be true before actions "
                    "are generated"
                )
        for field in (
            "maximum_import_violation_kw",
            "maximum_export_violation_kw",
        ):
            violation = _number(
                scenario.get(field),
                f"{path}.{field}",
            )
            if violation > EPSILON:
                raise ActionManifestInputError(
                    f"{path}.{field} must be zero before actions "
                    "are generated"
                )
    if len(set(scenario_ids)) != len(scenario_ids):
        raise ActionManifestInputError(
            "plan.scenario_results identifiers must be unique"
        )
    if plan.get("scenario_count") != len(scenario_ids):
        raise ActionManifestInputError(
            "plan.scenario_count must match plan.scenario_results"
        )
    if certificate.get("scenario_ids") != scenario_ids:
        raise ActionManifestInputError(
            "plan robustness certificate scenario IDs must match results"
        )


def build_action_manifest(payload: Any) -> dict[str, Any]:
    """Build an advisory action manifest from a verified robust plan."""
    request = _object(payload, "request")
    _reject_unknown(request, BUILD_ROOT_FIELDS, "request")
    schema_version = request.get(
        "schema_version",
        BUILD_INPUT_SCHEMA_VERSION,
    )
    if schema_version != BUILD_INPUT_SCHEMA_VERSION:
        raise ActionManifestInputError(
            f"schema_version must be {BUILD_INPUT_SCHEMA_VERSION}"
        )
    plan = _object(request.get("plan"), "plan")
    if plan.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise ActionManifestInputError(
            f"plan.schema_version must be {PLAN_SCHEMA_VERSION}"
        )
    if plan.get("status") != "ok" or plan.get("mode") != "advisory_only":
        raise ActionManifestInputError(
            "plan must be an ok advisory_only robust plan"
        )
    identity_issues = verify_plan_identity(plan)
    if identity_issues:
        raise ActionManifestInputError(
            "plan identity verification failed: "
            + ", ".join(identity_issues)
        )
    certificate = _object(
        plan.get("robustness_certificate"),
        "plan.robustness_certificate",
    )
    if certificate.get("constraint_status") != "passed":
        raise ActionManifestInputError(
            "plan robustness constraints must be passed"
        )
    if (
        certificate.get("status") != "passed"
        or certificate.get("evidence_warnings_present") is not False
        or certificate.get("evidence_warnings") != []
    ):
        raise ActionManifestInputError(
            "plan evidence must pass without warnings before actions "
            "are generated"
        )
    _validate_certificate_details(plan, certificate)

    planning_start, planning_zone, timestamps = _planning_axis(
        plan.get("planning_context")
    )
    interval_minutes = 60
    generated_at = _timestamp(request.get("generated_at"), "generated_at")
    policy = _policy(request.get("policy"), interval_minutes)
    identity = _object(plan.get("plan_identity"), "plan.plan_identity")
    plan_id = _sha256_identifier(
        identity.get("plan_id"),
        "plan.plan_identity.plan_id",
    )
    constraint_set_id = _sha256_identifier(
        identity.get("constraint_set_id"),
        "plan.plan_identity.constraint_set_id",
    )
    shared_policy = _object(plan.get("shared_policy"), "plan.shared_policy")
    raw_hourly = shared_policy.get("hourly")
    if not isinstance(raw_hourly, list) or len(raw_hourly) != 24:
        raise ActionManifestInputError(
            "plan.shared_policy.hourly must contain 24 values"
        )

    actions: list[dict[str, Any]] = []
    minimum_action = policy["minimum_action_kwh"]
    for hour, raw_row in enumerate(raw_hourly):
        row = _object(raw_row, f"plan.shared_policy.hourly[{hour}]")
        declared_hour = _integer(
            row.get("hour"),
            f"plan.shared_policy.hourly[{hour}].hour",
            maximum=23,
        )
        if declared_hour != hour:
            raise ActionManifestInputError(
                f"plan.shared_policy.hourly[{hour}].hour must equal "
                "its list index"
            )
        charge = _number(
            row.get("battery_charge_kwh"),
            f"plan.shared_policy.hourly[{hour}].battery_charge_kwh",
        )
        discharge = _number(
            row.get("battery_discharge_kwh"),
            f"plan.shared_policy.hourly[{hour}].battery_discharge_kwh",
        )
        if charge >= minimum_action and discharge >= minimum_action:
            raise ActionManifestInputError(
                f"plan.shared_policy.hourly[{hour}] cannot charge and "
                "discharge together"
            )
        if charge >= minimum_action:
            actions.append(
                _action(
                    plan_id=plan_id,
                    constraint_set_id=constraint_set_id,
                    generated_at=generated_at,
                    target_type="battery",
                    target_id="battery",
                    operation="charge",
                    plan_hour_index=hour,
                    duration_hours=1,
                    scheduled_for=timestamps[hour],
                    expiry_minutes=policy["action_expiry_minutes"],
                    energy_kwh=charge,
                    expected_site_power_delta_kw=charge,
                    blocked_reasons=[],
                    risk_level="low",
                    confirmation_policy=policy["confirmation_policy"],
                )
            )
        if discharge >= minimum_action:
            actions.append(
                _action(
                    plan_id=plan_id,
                    constraint_set_id=constraint_set_id,
                    generated_at=generated_at,
                    target_type="battery",
                    target_id="battery",
                    operation="discharge",
                    plan_hour_index=hour,
                    duration_hours=1,
                    scheduled_for=timestamps[hour],
                    expiry_minutes=policy["action_expiry_minutes"],
                    energy_kwh=discharge,
                    expected_site_power_delta_kw=-discharge,
                    blocked_reasons=[],
                    risk_level="medium",
                    confirmation_policy=policy["confirmation_policy"],
                )
            )

    recommendations = shared_policy.get("load_shift_recommendations", [])
    if not isinstance(recommendations, list):
        raise ActionManifestInputError(
            "plan.shared_policy.load_shift_recommendations must be an array"
        )
    for index, raw in enumerate(recommendations):
        recommendation = _object(
            raw,
            f"plan.shared_policy.load_shift_recommendations[{index}]",
        )
        if recommendation.get("shifted") is not True:
            continue
        target_id = _text(
            recommendation.get("id"),
            f"plan.shared_policy.load_shift_recommendations[{index}].id",
        )
        start = _integer(
            recommendation.get("recommended_start"),
            "plan.shared_policy.load_shift_recommendations"
            f"[{index}].recommended_start",
            maximum=23,
        )
        duration = _integer(
            recommendation.get("duration_hours"),
            "plan.shared_policy.load_shift_recommendations"
            f"[{index}].duration_hours",
            minimum=1,
            maximum=24,
        )
        if start + duration > 24:
            raise ActionManifestInputError(
                "shiftable-load recommendation exceeds the plan horizon"
            )
        energy = _number(
            recommendation.get("energy_kwh"),
            "plan.shared_policy.load_shift_recommendations"
            f"[{index}].energy_kwh",
            strictly_positive=True,
        )
        power = _number(
            recommendation.get("power_kw"),
            "plan.shared_policy.load_shift_recommendations"
            f"[{index}].power_kw",
            strictly_positive=True,
        )
        if not _load_energy_matches(energy, power, duration):
            raise ActionManifestInputError(
                "shiftable-load recommendation energy_kwh must equal "
                "power_kw times duration_hours"
            )
        blocked_reasons = _expected_blocked_reasons(
            policy=policy,
            target_type="shiftable_load",
            target_id=target_id,
            plan_hour_index=start,
            duration_hours=duration,
            timestamps=timestamps,
        )
        actions.append(
            _action(
                plan_id=plan_id,
                constraint_set_id=constraint_set_id,
                generated_at=generated_at,
                target_type="shiftable_load",
                target_id=target_id,
                operation="start",
                plan_hour_index=start,
                duration_hours=duration,
                scheduled_for=timestamps[start],
                expiry_minutes=policy["action_expiry_minutes"],
                energy_kwh=energy,
                expected_site_power_delta_kw=power,
                blocked_reasons=blocked_reasons,
                risk_level=(
                    "high" if blocked_reasons else "medium"
                ),
                confirmation_policy=policy["confirmation_policy"],
            )
        )

    actions.sort(
        key=lambda action: (
            action["plan_hour_index"],
            action["target"]["id"],
            action["operation"],
        )
    )
    action_ids = [action["action_id"] for action in actions]
    if len(set(action_ids)) != len(action_ids):
        raise ActionManifestInputError(
            "generated action identifiers must be unique"
        )
    result = {
        "status": "ok",
        "schema_version": BUILD_OUTPUT_SCHEMA_VERSION,
        "input_schema_version": schema_version,
        "mode": "advisory_only",
        "generated_at": generated_at.isoformat(),
        "last_updated_at": generated_at.isoformat(),
        "parent_manifest_id": None,
        "source_plan": {
            "plan_id": plan_id,
            "constraint_set_id": constraint_set_id,
            "certificate_status": certificate.get("status"),
            "certificate_scope": certificate.get("scope"),
            "planning_start": planning_start.isoformat(),
            "planning_timezone": planning_zone.key,
            "interval_minutes": interval_minutes,
        },
        "policy": policy,
        "actions": actions,
        "summary": _manifest_summary(actions),
        "safety_boundary": {
            "device_control_permitted": False,
            "execution_claims_verified": False,
            "local_protection_retained": True,
            "human_review_required_before_external_execution": True,
        },
        "evidence_contract": {
            "status_updates_are_assertions_only": True,
            "caller_evidence_is_not_cryptographically_verified": True,
            "successful_execution_requires_observed_state": True,
        },
        "warnings": list(MANIFEST_WARNINGS),
    }
    result["manifest_id"] = fingerprint(_manifest_material(result))
    _validate_manifest_contract(result)
    return result


def update_action_status(payload: Any) -> dict[str, Any]:
    """Apply one evidence-bearing status transition to a manifest copy."""
    request = _object(payload, "request")
    _reject_unknown(request, UPDATE_ROOT_FIELDS, "request")
    schema_version = request.get(
        "schema_version",
        UPDATE_INPUT_SCHEMA_VERSION,
    )
    if schema_version != UPDATE_INPUT_SCHEMA_VERSION:
        raise ActionManifestInputError(
            f"schema_version must be {UPDATE_INPUT_SCHEMA_VERSION}"
        )
    manifest = copy.deepcopy(_object(request.get("manifest"), "manifest"))
    _validate_manifest_contract(manifest)
    update = _object(request.get("update"), "update")
    _reject_unknown(update, UPDATE_FIELDS, "update")
    action_id = _text(update.get("action_id"), "update.action_id")
    requested_status = update.get("status")
    if requested_status not in ACTION_STATUSES:
        raise ActionManifestInputError(
            "update.status is not a supported action status"
        )
    timestamp = _timestamp(update.get("timestamp"), "update.timestamp")
    manifest_last_updated = _timestamp(
        manifest.get("last_updated_at"),
        "manifest.last_updated_at",
    )
    if timestamp.timestamp() < manifest_last_updated.timestamp():
        raise ActionManifestInputError(
            "update.timestamp must not precede manifest.last_updated_at"
        )
    evidence = _object(update.get("evidence"), "update.evidence")
    _reject_unknown(evidence, EVIDENCE_FIELDS, "update.evidence")
    source = _text(evidence.get("source"), "update.evidence.source")
    reference = _text(
        evidence.get("reference"),
        "update.evidence.reference",
    )
    observed_state = evidence.get("observed_state")
    if observed_state is not None:
        observed_state = _text(
            observed_state,
            "update.evidence.observed_state",
        )
    if requested_status == "succeeded" and observed_state is None:
        raise ActionManifestInputError(
            "update.evidence.observed_state is required for succeeded"
        )

    actions = manifest.get("actions")
    if not isinstance(actions, list):
        raise ActionManifestInputError("manifest.actions must be an array")
    matches = [
        action
        for action in actions
        if isinstance(action, dict)
        and action.get("action_id") == action_id
    ]
    if len(matches) != 1:
        raise ActionManifestInputError(
            "update.action_id must match exactly one manifest action"
        )
    action = matches[0]
    current_status = action.get("status")
    if current_status not in ACTION_STATUSES:
        raise ActionManifestInputError(
            "manifest action has an invalid current status"
        )
    history = action.get("status_history")
    if not isinstance(history, list) or not history:
        raise ActionManifestInputError(
            "manifest action status_history must be non-empty"
        )
    last = _object(history[-1], "manifest action last status")
    last_timestamp = _timestamp(
        last.get("timestamp"),
        "manifest action last status.timestamp",
    )
    if timestamp < last_timestamp:
        raise ActionManifestInputError(
            "update.timestamp must not precede the last status timestamp"
        )
    expires_at = _timestamp(
        action.get("expires_at"),
        "manifest action expires_at",
    )
    scheduled_for = _timestamp(
        action.get("scheduled_for"),
        "manifest action scheduled_for",
    )
    if (
        timestamp >= expires_at
        and current_status in {"proposed", "approved"}
        and requested_status != "expired"
    ):
        raise ActionManifestInputError(
            "action has expired; only an expired transition is allowed"
        )
    if requested_status == "expired" and timestamp < expires_at:
        raise ActionManifestInputError(
            "an action cannot expire before its expiry time"
        )
    if requested_status == "started" and timestamp < scheduled_for:
        raise ActionManifestInputError(
            "an action cannot start before its scheduled time"
        )
    if not _transition_allowed(
        current_status,
        requested_status,
        action.get("requires_confirmation") is True,
    ):
        raise ActionManifestInputError(
            f"status transition {current_status} -> "
            f"{requested_status} is not allowed"
        )

    action["status"] = requested_status
    history_entry = {
        "status": requested_status,
        "timestamp": timestamp.isoformat(),
        "evidence_trust": "caller_supplied_unverified",
        "source": source,
        "reference": reference,
    }
    if observed_state is not None:
        history_entry["observed_state"] = observed_state
    note = evidence.get("note")
    if note is not None:
        history_entry["note"] = _text(note, "update.evidence.note")
    history.append(history_entry)

    parent_manifest_id = manifest["manifest_id"]
    manifest.pop("manifest_id")
    manifest["parent_manifest_id"] = parent_manifest_id
    manifest["last_updated_at"] = timestamp.isoformat()
    manifest["summary"] = _manifest_summary(actions)
    manifest["manifest_id"] = fingerprint(_manifest_material(manifest))
    _validate_manifest_contract(manifest)
    return manifest
