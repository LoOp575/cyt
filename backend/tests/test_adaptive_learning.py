from backend.adaptive_intelligence.optimizer import search_candidates
from backend.adaptive_intelligence.pattern_engine import find_similar_patterns


def test_pattern_engine_ranks_matching_labeled_memory():
    current = {
        "signals": {"cvd5m": 0.2, "cvd15m": 0.1, "cvd30m": 0.05,
                    "cvdAccel": 0.02, "participationRatio": 1.2, "sigma1mBps": 12},
        "regime": {"vr": 1.1, "volRatioFastSlow": 1.0},
        "absorption": {"index": 0.2},
    }
    history = [{
        "id": "close", "status": "labeled", "horizon_min": 15,
        "trigger_snapshot": current, "actual_direction": "UP",
        "actual_return": 0.01, "brier_score": 0.1,
    }, {
        "id": "far", "status": "labeled", "horizon_min": 15,
        "trigger_snapshot": {"signals": {"cvd5m": -0.3, "cvd15m": -0.2, "cvd30m": -0.1,
            "cvdAccel": -0.2, "participationRatio": 0.1, "sigma1mBps": 70},
            "regime": {"vr": 0.3, "volRatioFastSlow": 2.2}, "absorption": {"index": 0.9}},
        "actual_direction": "DOWN", "actual_return": -0.02, "brier_score": 0.3,
    }]
    result = find_similar_patterns(current, history)
    assert result["matches"][0]["id"] == "close"
    assert result["matches"][0]["similarity"] > result["matches"][1]["similarity"]


def test_optimizer_requires_minimum_samples_and_never_auto_approves():
    assert not search_candidates(lambda p: [], min_samples=10)["ok"]

    def replay(params):
        # Deterministic test fixture only, not market data.
        adjustment = (params["drift_scale"] - 1.1) ** 2
        return [{"p_up": min(0.99, max(0.01, 0.55 + adjustment)),
                 "actual_up": 1.0 if i % 2 else 0.0} for i in range(120)]

    result = search_candidates(replay, min_samples=100)
    assert result["ok"]
    assert result["promotion"] == "manual_validation_required"
    assert all(c["status"] != "approved" for c in result["candidates"])



def test_optimizer_purges_training_labels_that_cross_holdout_boundary():
    def replay(_params):
        return [
            {"p_up": 0.55, "actual_up": float(i % 2),
             "origin_ms": float(i), "target_ms": float(i + 10)}
            for i in range(120)
        ]

    result = search_candidates(replay, min_samples=100)
    assert result["ok"]
    assert result["trainSamples"] == 75
    assert result["holdoutSamples"] == 36


def test_replay_uses_only_past_candles_and_non_overlapping_targets(monkeypatch):
    from backend.adaptive_intelligence import replay

    candles5 = []
    price = 100.0
    for i in range(80):
        candles5.append({
            "date": i * 300_000, "open": price, "high": price * 1.002,
            "low": price * 0.998, "close": price * 1.0005,
            "volume": 10.0, "quoteVolume": 1000.0, "trades": 20,
            "takerBuyBase": 5.5, "takerBuyQuote": 550.0,
        })
        price *= 1.0005

    candles1 = []
    price = 100.0
    for i in range(500):
        candles1.append({
            "date": i * 60_000, "open": price, "high": price * 1.001,
            "low": price * 0.999, "close": price * 1.0001,
            "volume": 2.0, "quoteVolume": 200.0, "trades": 4,
            "takerBuyBase": 1.1, "takerBuyQuote": 110.0,
        })
        price *= 1.0001

    seen = []
    def fake_forecast(history5, **kwargs):
        seen.append((history5[-1]["date"], kwargs["candles_1m"][-1]["date"]))
        return {"ok": True, "stats": {"pUp": 0.6}}

    monkeypatch.setattr(replay, "forecast_fp_live", fake_forecast)
    rows = replay.build_replay_rows(
        candles5, candles1, symbol="BTCUSDT", horizon_min=5
    )
    assert len(rows) == len(seen)
    assert len(rows) > 10
    # Every forecast's last 5m bar ends at its origin; no future 1m candle is passed.
    for last5_open, last1_open in seen:
        origin_ms = last5_open + 300_000
        assert last1_open + 60_000 <= origin_ms
    # 5m targets are spaced one full horizon apart, never overlapping.
    assert all(
        rows[i + 1]["origin_ms"] - rows[i]["origin_ms"] >= 5 * 60_000
        for i in range(len(rows) - 1)
    )



def test_optimizer_rejects_candidates_with_different_replay_origins():
    calls = {"count": 0}
    def replay(params):
        calls["count"] += 1
        rows = [
            {"p_up": 0.55, "actual_up": float(i % 2),
             "origin_ms": float(i), "target_ms": float(i + 1)}
            for i in range(120)
        ]
        if params["drift_scale"] != 1.0:
            rows[0]["origin_ms"] = -1.0
        return rows

    result = search_candidates(replay, min_samples=100)
    assert result["ok"]
    assert all(c["parameter"] != "drift_scale" for c in result["candidates"])



def test_memory_forecast_minute_context_is_asof_5m_origin():
    from backend.adaptive_intelligence.memory_store import _one_minute_asof

    candles = [{"date": i * 60_000, "close": 100 + i} for i in range(100)]
    # 5m candle closes at minute 50. The 10:50-10:51 candle is not closed yet.
    selected = _one_minute_asof(candles, 50 * 60_000)
    assert selected
    assert selected[-1]["date"] == 49 * 60_000
    assert all(c["date"] + 60_000 <= 50 * 60_000 for c in selected)
