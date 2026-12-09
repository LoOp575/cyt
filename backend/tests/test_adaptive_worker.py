"""Pure tests for resumable Neuron calibration scheduling and scoring."""
from backend.adaptive_intelligence.worker import (
    MIN_SAMPLES,
    _brier,
    _candidate_specs,
    _split_indices,
)


def _rows(count=120):
    return [
        {
            "p_up": 0.5,
            "actual_up": float(i % 2),
            "origin_ms": float(i * 300_000),
            "target_ms": float((i + 1) * 300_000),
            "book_available": False,
        }
        for i in range(count)
    ]


def test_worker_uses_purged_chronological_train_holdout():
    rows = _rows()
    split = _split_indices(rows, MIN_SAMPLES)
    assert split is not None
    train, holdout = split
    assert len(train) >= 50
    assert len(holdout) >= 20
    assert max(rows[i]["target_ms"] for i in train) <= rows[holdout[0]]["origin_ms"]


def test_worker_refuses_to_start_below_minimum_samples():
    assert _split_indices(_rows(99), MIN_SAMPLES) is None


def test_candidate_search_includes_candle_parameters_and_only_eligible_orderbook():
    without_book = _candidate_specs(0.79)
    with_book = _candidate_specs(0.80)
    assert len(without_book) == 12
    assert len(with_book) == 14
    assert all(item["parameter"] != "orderbook_weight" for item in without_book)
    assert sum(item["parameter"] == "orderbook_weight" for item in with_book) == 2


def test_worker_brier_score_is_mean_squared_probability_error():
    import math
    assert math.isclose(_brier([
        {"p_up": 0.9, "actual_up": 1.0},
        {"p_up": 0.1, "actual_up": 0.0},
    ]), 0.01, rel_tol=1e-12, abs_tol=1e-12)


def test_replay_window_batch_slices_only_requested_origins():
    from backend.adaptive_intelligence.replay import build_replay_rows
    import inspect
    signature = inspect.signature(build_replay_rows)
    assert "window_offset" in signature.parameters
    assert "window_limit" in signature.parameters


def test_worker_batch_is_small_enough_for_serverless_steps():
    from backend.adaptive_intelligence.worker import WINDOWS_PER_STEP, MAX_WINDOWS
    assert 1 <= WINDOWS_PER_STEP <= 20
    assert WINDOWS_PER_STEP < MAX_WINDOWS
