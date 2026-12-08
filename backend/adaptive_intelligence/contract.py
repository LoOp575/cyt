"""Versioned, bounded parameter contract shared with FP Live."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

CONTRACT_VERSION = 1

# These are multipliers around the existing FP Live equations, not a second model.
DEFAULT_PARAMETERS: dict[str, float] = {
    "drift_scale": 1.0,
    "diffusion_scale": 1.0,
    "cvd_fast_weight": 1.0,
    "cvd_medium_weight": 1.0,
    "structure_weight": 1.0,
    "orderbook_weight": 1.0,
    "mean_reversion_scale": 1.0,
}

PARAMETER_BOUNDS = {
    "drift_scale": (0.50, 1.50),
    "diffusion_scale": (0.70, 1.50),
    "cvd_fast_weight": (0.50, 1.50),
    "cvd_medium_weight": (0.50, 1.50),
    "structure_weight": (0.50, 1.50),
    "orderbook_weight": (0.50, 1.50),
    "mean_reversion_scale": (0.50, 1.50),
}


def calibration_checksum(payload: dict[str, Any]) -> str:
    """Hash the contract payload excluding its checksum field."""
    # Validation metrics are audit metadata, not executable contract fields.
    # Excluding them keeps the same checksum verifiable after registry reads.
    body = {k: v for k, v in payload.items() if k not in {"checksum", "validation"}}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_calibration_contract(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if payload.get("contract_version") != CONTRACT_VERSION:
        errors.append("unsupported_contract_version")
    for key in ("calibration_id", "version", "status", "parameters", "checksum"):
        if key not in payload:
            errors.append(f"missing_{key}")
    params = payload.get("parameters")
    if not isinstance(params, dict):
        errors.append("parameters_must_be_object")
        return errors
    unknown = sorted(set(params) - set(PARAMETER_BOUNDS))
    missing = sorted(set(PARAMETER_BOUNDS) - set(params))
    if unknown:
        errors.append("unknown_parameters:" + ",".join(unknown))
    if missing:
        errors.append("missing_parameters:" + ",".join(missing))
    for key, bounds in PARAMETER_BOUNDS.items():
        if key not in params:
            continue
        value = params[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            errors.append(f"non_finite_parameter:{key}")
        elif not bounds[0] <= float(value) <= bounds[1]:
            errors.append(f"parameter_out_of_bounds:{key}")
    if payload.get("status") not in {"candidate", "approved", "rejected"}:
        errors.append("invalid_status")
    if not errors and payload.get("checksum") != calibration_checksum(payload):
        errors.append("checksum_mismatch")
    return errors
