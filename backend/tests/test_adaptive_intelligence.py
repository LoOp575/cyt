"""Tests for the independent Adaptive Intelligence -> FP Live parameter bridge."""

import math

from backend import fp_live
from backend.adaptive_intelligence import (
    DEFAULT_PARAMETERS,
    calibration_checksum,
    resolve_fp_live_calibration,
    validate_calibration_contract,
)


def _approved(**overrides):
    payload = {
        "contract_version": 1,
        "calibration_id": "cal-test-001",
        "version": "candidate-2",
        "status": "approved",
        "asset": "BTCUSDT",
        "horizon_min": 30,
        "regime": "TREN_LANJUT",
        "parameters": {**DEFAULT_PARAMETERS, "drift_scale": 1.15, "diffusion_scale": 0.92},
    }
    payload.update(overrides)
    payload["checksum"] = calibration_checksum(payload)
    return payload


def test_approved_calibration_is_resolved_for_matching_context():
    params, meta = resolve_fp_live_calibration(
        _approved(), symbol="BTCUSDT", horizon_min=30
    )
    assert params["drift_scale"] == 1.15
    assert params["diffusion_scale"] == 0.92
    assert meta["applied"] is True
    assert meta["source"] == "adaptive_intelligence"


def test_unapproved_or_mismatched_calibration_falls_back_to_baseline():
    for payload, symbol, horizon in (
        (_approved(status="candidate"), "BTCUSDT", 30),
        (_approved(), "ETHUSDT", 30),
        (_approved(), "BTCUSDT", 60),
    ):
        params, meta = resolve_fp_live_calibration(
            payload, symbol=symbol, horizon_min=horizon
        )
        assert params == DEFAULT_PARAMETERS
        assert meta["applied"] is False


def test_bad_checksum_and_out_of_range_parameters_are_rejected():
    bad_hash = _approved()
    bad_hash["parameters"]["drift_scale"] = 1.2
    params, meta = resolve_fp_live_calibration(
        bad_hash, symbol="BTCUSDT", horizon_min=30
    )
    assert params == DEFAULT_PARAMETERS
    assert "checksum_mismatch" in meta["errors"]

    out_of_range = _approved()
    out_of_range["parameters"]["drift_scale"] = 9.0
    out_of_range["checksum"] = calibration_checksum(out_of_range)
    params, meta = resolve_fp_live_calibration(
        out_of_range, symbol="BTCUSDT", horizon_min=30
    )
    assert params == DEFAULT_PARAMETERS
    assert meta["reason"] == "invalid_contract"


def test_forecast_accepts_calibration_without_creating_a_second_solver():
    candles = []
    px = 100.0
    for i in range(100):
        close = px * math.exp(0.0002 if i % 3 else -0.0001)
        candles.append({
            "date": 1_700_000_000_000 + i * 300_000,
            "open": px, "high": max(px, close) * 1.001,
            "low": min(px, close) * 0.999, "close": close,
            "volume": 100.0, "quoteVolume": close * 100.0,
            "trades": 500.0, "takerBuyBase": 55.0,
        })
        px = close

    baseline = fp_live.forecast_fp_live(
        candles, symbol="BTCUSDT", horizon_min=30,
        include_curve=False, include_first_passage=False,
    )
    calibrated = fp_live.forecast_fp_live(
        candles, symbol="BTCUSDT", horizon_min=30,
        calibration=_approved(), include_curve=False, include_first_passage=False,
    )
    assert baseline["ok"] and calibrated["ok"]
    assert calibrated["calibration"]["applied"] is True
    assert calibrated["calibration"]["version"] == "candidate-2"
    assert calibrated["solver"] == baseline["solver"]
    assert calibrated["calibration"]["formula"] == "existing_fp_live_equations"



def test_calibration_checksum_is_stable_when_validation_metadata_is_added():
    from backend.adaptive_intelligence.contract import calibration_checksum

    payload = {
        "contract_version": 1, "calibration_id": "candidate-1",
        "version": "v1", "status": "candidate", "asset": "BTCUSDT",
        "horizon_min": 30, "regime": "any",
        "parameters": dict(DEFAULT_PARAMETERS),
    }
    checksum = calibration_checksum(payload)
    payload["validation"] = {"candidateHoldoutBrier": 0.2, "holdoutSamples": 100}
    payload["checksum"] = checksum
    assert calibration_checksum(payload) == checksum
    assert validate_calibration_contract(payload) == []
