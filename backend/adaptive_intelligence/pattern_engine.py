"""Historical pattern retrieval using causal trigger snapshots."""

from __future__ import annotations

import math
from typing import Any

FEATURE_PATHS = {
    "cvd5m": ("signals", "cvd5m", 0.35),
    "cvd15m": ("signals", "cvd15m", 0.35),
    "cvd30m": ("signals", "cvd30m", 0.35),
    "cvdAccel": ("signals", "cvdAccel", 0.50),
    "participationRatio": ("signals", "participationRatio", 2.0),
    "sigma1mBps": ("signals", "sigma1mBps", 30.0),
    "vr": ("regime", "vr", 0.8),
    "volRatioFastSlow": ("regime", "volRatioFastSlow", 1.0),
    "absorptionIndex": ("absorption", "index", 1.0),
}


def _value(row: dict[str, Any], key: str) -> float | None:
    group, field, _scale = FEATURE_PATHS[key]
    try:
        value = float((row.get("trigger_snapshot") or {}).get(group, {}).get(field))
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, AttributeError):
        return None


def find_similar_patterns(current_snapshot: dict[str, Any],
                          history: list[dict[str, Any]], *,
                          limit: int = 25) -> dict[str, Any]:
    """Rank labeled historical memories by scaled Euclidean trigger distance."""
    ranked = []
    for row in history:
        if row.get("status") != "labeled":
            continue
        snapshot = row.get("trigger_snapshot") or {}
        squared, used = 0.0, 0
        for key, (group, field, scale) in FEATURE_PATHS.items():
            try:
                a = float(current_snapshot.get(group, {}).get(field))
                b = float(snapshot.get(group, {}).get(field))
                if not (math.isfinite(a) and math.isfinite(b)):
                    continue
            except (TypeError, ValueError, AttributeError):
                continue
            squared += ((a - b) / scale) ** 2
            used += 1
        if used < 3:
            continue
        distance = math.sqrt(squared / used)
        similarity = math.exp(-0.5 * distance * distance)
        ranked.append({
            "id": row.get("id"), "similarity": round(similarity, 6),
            "distance": round(distance, 6),
            "actual_direction": row.get("actual_direction"),
            "actual_return": row.get("actual_return"),
            "brier_score": row.get("brier_score"),
            "horizon_min": row.get("horizon_min"),
            "predicted_at": row.get("predicted_at"),
        })
    ranked.sort(key=lambda item: (-item["similarity"], item["distance"]))
    selected = ranked[:max(1, min(100, limit))]
    return {
        "matches": selected,
        "matchedCount": len(selected),
        "effectiveSampleSize": round(sum(x["similarity"] for x in selected), 4),
        "meanHistoricalBrier": (
            round(sum(float(x["brier_score"]) for x in selected) / len(selected), 6)
            if selected else None
        ),
        "note": "Similarity is not a prediction probability; it only ranks historical context.",
    }
