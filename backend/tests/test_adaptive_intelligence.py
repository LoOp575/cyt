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


def test_optimizer_searches_all_candle_derived_parameters_without_orderbook():
    from backend.adaptive_intelligence.optimizer import search_candidates

    expected = {
        "drift_scale", "diffusion_scale", "cvd_fast_weight",
        "cvd_medium_weight", "structure_weight", "mean_reversion_scale",
    }
    seen = set()

    def replay(parameters):
        changed = {key for key, value in parameters.items() if value != 1.0}
        seen.update(changed)
        rows = []
        for i in range(120):
            # Stable chronological labels and origins; candidate variants are
            # deliberately scored on identical observations.
            p = 0.55 if changed else 0.50
            rows.append({
                "p_up": p, "actual_up": 1.0 if i % 2 else 0.0,
                "origin_ms": float(i * 300_000),
                "target_ms": float((i + 1) * 300_000),
            })
        return rows

    result = search_candidates(
        replay, min_samples=100,
        tunable_parameters=tuple(expected),
    )
    assert result["ok"] is True
    assert seen == expected
    assert len(result["candidates"]) == len(expected) * 2
    assert "orderbook_weight" not in seen


def test_optimizer_rejects_unknown_parameter_names():
    from backend.adaptive_intelligence.optimizer import search_candidates

    def replay(_parameters):
        return [
            {"p_up": 0.5, "actual_up": float(i % 2)}
            for i in range(120)
        ]

    try:
        search_candidates(replay, min_samples=100, tunable_parameters=("not_a_parameter",))
    except ValueError as exc:
        assert "not_a_parameter" in str(exc)
    else:
        raise AssertionError("unknown parameter should be rejected")



def test_orderbook_asof_never_uses_future_or_stale_snapshot():
    from backend.adaptive_intelligence.replay import _book_asof

    books = [
        {
            "captured_at": "2026-12-08T10:00:00+00:00",
            "snapshot": {"live": True, "weightedObi": 0.2},
        },
        {
            "captured_at": "2026-12-08T10:05:00+00:00",
            "snapshot": {"live": True, "weightedObi": 0.7},
        },
    ]
    from datetime import datetime, timezone
    origin_1003 = int(datetime(2026, 12, 8, 10, 3, tzinfo=timezone.utc).timestamp() * 1000)
    origin_1006 = int(datetime(2026, 12, 8, 10, 6, tzinfo=timezone.utc).timestamp() * 1000)
    origin_1020 = int(datetime(2026, 12, 8, 10, 20, tzinfo=timezone.utc).timestamp() * 1000)

    assert _book_asof(books, origin_1003)["weightedObi"] == 0.2
    assert _book_asof(books, origin_1006)["weightedObi"] == 0.7
    assert _book_asof(books, origin_1020) is None


def test_memory_persists_only_real_live_orderbook(monkeypatch):
    import asyncio
    from datetime import datetime, timezone
    from backend.adaptive_intelligence import memory_store

    calls = []

    async def fake_request(client, method, params=None, payload=None, prefer=None, table=None):
        calls.append({"method": method, "payload": payload, "table": table})
        return []

    monkeypatch.setattr(memory_store, "_request", fake_request)

    async def run():
        captured = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        assert await memory_store._persist_orderbook_snapshot(
            object(), "BTCUSDT", {"live": False, "source": "seed"}, captured
        ) == 0
        assert calls == []
        assert await memory_store._persist_orderbook_snapshot(
            object(), "BTCUSDT", {"live": True, "weightedObi": 0.3, "source": "binance"},
            captured,
        ) == 1

    asyncio.run(run())
    assert len(calls) == 1
    assert calls[0]["table"] == "fp_live_orderbook_observations"
    assert calls[0]["payload"]["snapshot"]["live"] is True



def test_orderbook_asof_sorts_timestamps_by_utc_not_string_order():
    from datetime import datetime, timezone
    from backend.adaptive_intelligence.replay import _book_asof

    # 11:05 at +02:00 is 09:05 UTC and must be newer than 09:00 UTC.
    books = [
        {"captured_at": "2026-12-08T09:00:00+00:00",
         "snapshot": {"live": True, "weightedObi": 0.1}},
        {"captured_at": "2026-12-08T11:05:00+02:00",
         "snapshot": {"live": True, "weightedObi": 0.9}},
    ]
    origin = int(datetime(2026, 12, 8, 9, 6, tzinfo=timezone.utc).timestamp() * 1000)
    assert _book_asof(books, origin)["weightedObi"] == 0.9


def test_replay_insufficient_history_returns_clean_diagnostics():
    import asyncio
    from backend.adaptive_intelligence.replay import run_calibration_replay

    class EmptyResponse:
        status_code = 200

        @staticmethod
        def json():
            return []

    class EmptyClient:
        async def get(self, *args, **kwargs):
            return EmptyResponse()

    result = asyncio.run(run_calibration_replay(
        EmptyClient(), symbol="BTCUSDT", horizon_min=5, min_samples=100,
    ))
    assert result["ok"] is False
    assert result["reason"] == "insufficient_market_history"
    assert result["storedOrderbookSnapshots"] == 0
    assert result["orderbookReplayCoverage"] == 0.0
    assert result["orderbookWeightTunable"] is False
