"""Safe adapter for approved Adaptive Intelligence parameters into FP Live."""

from __future__ import annotations

from typing import Any

from .contract import DEFAULT_PARAMETERS, validate_calibration_contract


def resolve_fp_live_calibration(
    calibration: dict[str, Any] | None,
    *,
    symbol: str,
    horizon_min: int,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Return bounded parameters only for an approved, matching calibration.

    Missing, rejected, malformed, stale-context or mismatched payloads fall back
    to the single FP Live baseline. This module never executes supplied code.
    """
    if not isinstance(calibration, dict):
        return dict(DEFAULT_PARAMETERS), {
            "applied": False, "source": "baseline", "reason": "no_calibration"
        }

    errors = validate_calibration_contract(calibration)
    if errors:
        return dict(DEFAULT_PARAMETERS), {
            "applied": False, "source": "baseline", "reason": "invalid_contract",
            "errors": errors,
        }
    if calibration["status"] != "approved":
        return dict(DEFAULT_PARAMETERS), {
            "applied": False, "source": "baseline", "reason": "not_approved"
        }

    asset = calibration.get("asset")
    horizon = calibration.get("horizon_min")
    if asset not in (None, "*", symbol.upper()):
        return dict(DEFAULT_PARAMETERS), {
            "applied": False, "source": "baseline", "reason": "asset_mismatch"
        }
    if horizon not in (None, 0, int(horizon_min)):
        return dict(DEFAULT_PARAMETERS), {
            "applied": False, "source": "baseline", "reason": "horizon_mismatch"
        }

    return dict(calibration["parameters"]), {
        "applied": True,
        "source": "adaptive_intelligence",
        "calibration_id": calibration["calibration_id"],
        "version": calibration["version"],
        "asset": asset or "*",
        "horizon_min": horizon or 0,
        "regime": calibration.get("regime", "any"),
        "checksum": calibration["checksum"],
    }
