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
