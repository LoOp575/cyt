"""Walk-forward candidate search over replayed FP Live historical windows.

A replay callback must re-run the unchanged FP Live equations on each historical
window with the supplied parameter set. This module never uses synthetic labels
and never approves or deploys candidates by itself.
"""
from __future__ import annotations

import math
from typing import Any, Callable

from .contract import DEFAULT_PARAMETERS, PARAMETER_BOUNDS

ReplayFn = Callable[[dict[str, float]], list[dict[str, float]]]


def _brier(rows: list[dict[str, float]]) -> float:
    if not rows:
        return math.inf
    return sum((float(r["p_up"]) - float(r["actual_up"])) ** 2 for r in rows) / len(rows)


def search_candidates(replay: ReplayFn, *,
                      baseline: dict[str, float] | None = None,
                      min_samples: int = 100,
                      tunable_parameters: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Select on earlier replay windows, report untouched chronological holdout.

    The replay callback is responsible for strict no-lookahead feature windows.
    Only a candidate that beats baseline on both train and holdout is marked
    'candidate'; no candidate is ever auto-approved.
    """
    base = dict(baseline or DEFAULT_PARAMETERS)
    base_rows = replay(base)
    if len(base_rows) < min_samples:
        return {"ok": False, "reason": "insufficient_samples",
                "samples": len(base_rows), "required": min_samples}
    split = max(1, min(len(base_rows) - 1, int(len(base_rows) * 0.70)))
    hold_idx = list(range(split, len(base_rows)))
    # Purge training labels whose outcome window reaches into the holdout era.
    # Replay rows carry origin_ms/target_ms; generic unit fixtures may omit them.
    if "origin_ms" in base_rows[split] and "target_ms" in base_rows[0]:
        holdout_start = float(base_rows[split]["origin_ms"])
        train_idx = [
            i for i in range(split)
            if float(base_rows[i].get("target_ms", 0.0)) <= holdout_start
        ]
    else:
        train_idx = list(range(split))
    if len(train_idx) < max(30, min_samples // 2) or len(hold_idx) < 20:
        return {
            "ok": False, "reason": "insufficient_purged_train_or_holdout",
            "samples": len(base_rows), "trainSamples": len(train_idx),
            "holdoutSamples": len(hold_idx),
        }
    baseline_train = _brier([base_rows[i] for i in train_idx])
    baseline_hold = _brier([base_rows[i] for i in hold_idx])

    candidates = []
    # Bounded one-factor-at-a-time search avoids an explosive Cartesian grid.
    # Reject unknown names rather than silently reporting an incomplete search.
    tunable = set(tunable_parameters) if tunable_parameters is not None else set(PARAMETER_BOUNDS)
    unknown = sorted(tunable - set(PARAMETER_BOUNDS))
    if unknown:
        raise ValueError("Unknown tunable parameters: " + ", ".join(unknown))
    for key, (lo, hi) in PARAMETER_BOUNDS.items():
        if key not in tunable:
            continue
        center = float(base.get(key, 1.0))
        for factor in (0.90, 1.10):
            value = min(hi, max(lo, center * factor))
            if abs(value - center) < 1e-12:
                continue
            params = dict(base)
            params[key] = round(value, 6)
            rows = replay(params)
            if len(rows) != len(base_rows):
                continue
            # Equal row counts are insufficient: candidates must be scored on
            # exactly the same forecast origins and realized outcomes.
            if any(
                rows[i].get("origin_ms") != base_rows[i].get("origin_ms")
                or rows[i].get("target_ms") != base_rows[i].get("target_ms")
                or rows[i].get("actual_up") != base_rows[i].get("actual_up")
                for i in range(len(base_rows))
            ):
                continue
            train = _brier([rows[i] for i in train_idx])
            hold = _brier([rows[i] for i in hold_idx])
            # Require a small material improvement on both partitions rather
            # than promoting candidates that win only by numerical noise.
            beats_train = train <= baseline_train * 0.995
            beats_hold = hold <= baseline_hold * 0.995
            candidates.append({
                "parameter": key, "value": params[key], "parameters": params,
                "trainBrier": round(train, 8), "holdoutBrier": round(hold, 8),
                "trainSamples": len(train_idx), "holdoutSamples": len(hold_idx),
                "beatsBaselineTrain": beats_train,
                "beatsBaselineHoldout": beats_hold,
                "status": "candidate" if beats_train and beats_hold else "rejected",
            })
    candidates.sort(key=lambda c: (c["status"] != "candidate", c["holdoutBrier"]))
    return {
        "ok": True, "baseline": base,
        "baselineTrainBrier": round(baseline_train, 8),
        "baselineHoldoutBrier": round(baseline_hold, 8),
        "samples": len(base_rows), "trainSamples": len(train_idx),
        "holdoutSamples": len(hold_idx), "candidates": candidates,
        "promotion": "manual_validation_required",
        "note": "Replay-only candidate search; no live deployment or automatic approval.",
    }
