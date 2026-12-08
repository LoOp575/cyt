#!/usr/bin/env python3
"""Deterministic, synthetic walk-forward calibration audit for FP Live.

This is an evaluation harness, not production code. It calls the real
forecast_fp_live implementation using only the 5m candle input path. The
synthetic scenarios are controlled stress tests, not substitutes for exchange
data or evidence of live-market performance.
"""
from __future__ import annotations

import json
import math
import random
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.fp_live import forecast_fp_live, _classify_call

SEEDS = (11, 29, 47, 83, 131, 197)
SCENARIOS = ("random", "flow_edge", "trend_persist", "mean_revert")
WARMUP = 240
EVAL_WINDOWS = 30
HORIZON_BARS = 6
START_PRICE = 100.0


def make_candles(scenario: str, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    total = WARMUP + EVAL_WINDOWS * HORIZON_BARS + HORIZON_BARS
    px = START_PRICE
    rows: list[dict[str, Any]] = []
    latent = 1.0
    equilibrium = START_PRICE
    for i in range(total):
        if scenario == "random":
            drift = 0.0
            buy_share = 0.5 + rng.uniform(-0.10, 0.10)
            sigma = 0.0018
        elif scenario == "flow_edge":
            if i % 18 == 0 and rng.random() < 0.55:
                latent *= -1.0
            drift = latent * 0.00022
            buy_share = 0.5 + latent * 0.20 + rng.uniform(-0.035, 0.035)
            sigma = 0.0015
        elif scenario == "trend_persist":
            if i % 100 == 0 and i > 0:
                latent *= -1.0
            drift = latent * 0.00025
            buy_share = 0.5 + latent * 0.16 + rng.uniform(-0.04, 0.04)
            sigma = 0.00135
        elif scenario == "mean_revert":
            equilibrium = START_PRICE
            displacement = math.log(px / equilibrium)
            drift = -0.12 * displacement
            buy_share = 0.5 + max(-0.12, min(0.12, -displacement * 5.0)) + rng.uniform(-0.06, 0.06)
            sigma = 0.00145
        else:
            raise ValueError(scenario)

        lr = drift + rng.gauss(0.0, sigma)
        op = px
        cl = op * math.exp(lr)
        wick = max(0.00035, abs(rng.gauss(0.00055, 0.00020)))
        hi = max(op, cl) * (1.0 + wick)
        lo = min(op, cl) * (1.0 - wick)
        vol = 90.0 * math.exp(rng.gauss(0.0, 0.12))
        share = max(0.05, min(0.95, buy_share))
        rows.append({
            "date": 1_700_000_000_000 + i * 300_000,
            "open": op,
            "high": hi,
            "low": lo,
            "close": cl,
            "volume": vol,
            "quoteVolume": vol * cl,
            "trades": 450.0 * math.exp(rng.gauss(0.0, 0.08)),
            "takerBuyBase": vol * share,
        })
        px = cl
    return rows


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    pos = (len(xs) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    return xs[lo] * (hi - pos) + xs[hi] * (pos - lo)


def audit(scenario: str, seed: int) -> dict[str, Any]:
    candles = make_candles(scenario, seed)
    records: list[dict[str, Any]] = []
    for window in range(EVAL_WINDOWS):
        anchor = WARMUP + window * HORIZON_BARS
        history = candles[:anchor]
        entry = history[-1]["close"]
        future = candles[anchor : anchor + HORIZON_BARS]
        exit_price = future[-1]["close"]
        fc = forecast_fp_live(
            history,
            symbol="BTCUSDT",
            horizon_min=30,
            include_curve=False,
            include_first_passage=True,
            n_grid=101,
        )
        if not fc.get("ok"):
            continue
        realized = math.log(exit_price / entry)
        y_up = 1.0 if realized > 0 else (0.0 if realized < 0 else 0.5)
        p_up = float(fc["stats"]["pUp"])
        call = fc["call"]["short"]
        quantiles = fc["stats"]["priceQuantiles"]
        fp = fc["firstPassage"]
        records.append({
            "scenario": scenario,
            "seed": seed,
            "pUp": p_up,
            "p50": float(quantiles["median"]),
            "p10": float(quantiles["p10"]),
            "p90": float(quantiles["p90"]),
            "exitPrice": float(exit_price),
            "yUp": y_up,
            "brier": (p_up - y_up) ** 2,
            "call": call,
            "hit": (call == "NAIK" and realized > 0) or (call == "TURUN" and realized < 0)
                if call != "NETRAL" and abs(realized) > 1e-12 else None,
            "covered": float(quantiles["p10"] <= exit_price <= quantiles["p90"]),
            "realizedAbs": abs(realized),
            "pNeitherYet": float(fp["pNeitherYet"]),
            "pHitTargetFirst": float(fp["pHitTargetFirst"]),
            "pHitStopFirst": float(fp["pHitStopFirst"]),
        })

    active = [r for r in records if r["hit"] is not None]
    brier = statistics.mean(r["brier"] for r in records) if records else None
    bins = []
    for lo, hi in ((0.0, 0.45), (0.45, 0.50), (0.50, 0.55), (0.55, 0.60), (0.60, 1.0)):
        group = [r for r in records if lo <= r["pUp"] < hi or (hi == 1.0 and r["pUp"] == 1.0)]
        if group:
            bins.append({
                "range": f"{lo:.2f}-{hi:.2f}",
                "n": len(group),
                "meanPredictedUp": round(statistics.mean(r["pUp"] for r in group), 4),
                "realizedUpRate": round(statistics.mean(r["yUp"] for r in group), 4),
            })
    return {
        "scenario": scenario,
        "seed": seed,
        "samples": len(records),
        "activeSignals": len(active),
        "neutralRate": round(1.0 - len(active) / len(records), 4) if records else None,
        "directionalHitRate": round(statistics.mean(1.0 if r["hit"] else 0.0 for r in active), 4) if active else None,
        "brier": round(brier, 5) if brier is not None else None,
        "brierSkillVsCoinFlip": round(1.0 - brier / 0.25, 5) if brier is not None else None,
        "p10p90Coverage": round(statistics.mean(r["covered"] for r in records), 4) if records else None,
        "meanPNeitherYet": round(statistics.mean(r["pNeitherYet"] for r in records), 4) if records else None,
        "meanPHitTargetFirst": round(statistics.mean(r["pHitTargetFirst"] for r in records), 4) if records else None,
        "meanPHitStopFirst": round(statistics.mean(r["pHitStopFirst"] for r in records), 4) if records else None,
        "calibrationBins": bins,
        "records": records,
    }


def _temperature(p: float, temperature: float) -> float:
    p = min(1.0 - 1e-8, max(1e-8, p))
    logit = math.log(p / (1.0 - p))
    z = logit / temperature
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _evaluate(records: list[dict[str, Any]], temperature: float, width_scale: float) -> dict[str, Any]:
    if not records:
        return {"samples": 0, "brier": None, "coverage": None, "hitRate": None}
    briers = []
    covered = []
    hits = []
    active = 0
    for r in records:
        p = _temperature(r["pUp"], temperature)
        briers.append((p - r["yUp"]) ** 2)
        low = r["p50"] - (r["p50"] - r["p10"]) * width_scale
        high = r["p50"] + (r["p90"] - r["p50"]) * width_scale
        covered.append(float(low <= r["exitPrice"] <= high))
        call = _classify_call(p)["short"]
        if call != "NETRAL":
            active += 1
            if abs(r["yUp"] - 0.5) > 1e-12:
                hits.append(float((call == "NAIK" and r["yUp"] == 1.0) or (call == "TURUN" and r["yUp"] == 0.0)))
    return {
        "samples": len(records),
        "activeSignals": active,
        "brier": round(statistics.mean(briers), 5),
        "brierSkillVsCoinFlip": round(1.0 - statistics.mean(briers) / 0.25, 5),
        "coverage": round(statistics.mean(covered), 5),
        "hitRate": round(statistics.mean(hits), 5) if hits else None,
    }


def calibration_experiment(results: list[dict[str, Any]]) -> dict[str, Any]:
    # Fit only on the first three seeds; the remaining seeds are untouched holdout.
    train_seeds = set(SEEDS[:3])
    samples = [sample for run in results for sample in run["records"]]
    train = [r for r in samples if r["seed"] in train_seeds]
    holdout = [r for r in samples if r["seed"] not in train_seeds]
    temp_grid = [0.80, 0.90, 1.00, 1.10, 1.20, 1.30, 1.40, 1.50, 1.70, 2.00]
    width_grid = [1.00, 1.10, 1.20, 1.30, 1.40, 1.50, 1.60, 1.80, 2.00]
    best_temp = min(temp_grid, key=lambda t: _evaluate(train, t, 1.0)["brier"])
    # Select the smallest widening that reaches at least 80% train coverage.
    best_width = next((w for w in width_grid if _evaluate(train, 1.0, w)["coverage"] >= 0.80), width_grid[-1])
    return {
        "method": "single global temperature and symmetric quantile-width scaling",
        "fitSeeds": sorted(train_seeds),
        "holdoutSeeds": sorted(set(SEEDS) - train_seeds),
        "selectedTemperature": best_temp,
        "selectedWidthScale": best_width,
        "temperatureGridHoldout": {
            str(t): _evaluate(holdout, t, best_width)
            for t in temp_grid
        },
        "widthGridHoldout": {
            str(w): _evaluate(holdout, best_temp, w)
            for w in width_grid
        },
        "trainBaseline": _evaluate(train, 1.0, 1.0),
        "trainCandidate": _evaluate(train, best_temp, best_width),
        "holdoutBaseline": _evaluate(holdout, 1.0, 1.0),
        "holdoutCandidate": _evaluate(holdout, best_temp, best_width),
        "perScenarioHoldout": {
            scenario: {
                "baseline": _evaluate([r for r in holdout if r["scenario"] == scenario], 1.0, 1.0),
                "candidate": _evaluate([r for r in holdout if r["scenario"] == scenario], best_temp, best_width),
            }
            for scenario in SCENARIOS
        },
        "warning": "Exploratory synthetic-only candidate. Do not deploy unless held-out Brier and coverage improve without unacceptable scenario regressions.",
    }


def main() -> None:
    results = [audit(s, seed) for s in SCENARIOS for seed in SEEDS]
    summary: dict[str, Any] = {}
    for scenario in SCENARIOS:
        group = [r for r in results if r["scenario"] == scenario]
        for key in ("directionalHitRate", "brier", "p10p90Coverage", "meanPNeitherYet"):
            vals = [float(r[key]) for r in group if r[key] is not None]
            summary.setdefault(scenario, {})[key] = round(statistics.mean(vals), 5) if vals else None
        summary[scenario]["samples"] = sum(int(r["samples"]) for r in group)
        summary[scenario]["activeSignals"] = sum(int(r["activeSignals"]) for r in group)
    print(json.dumps({
        "auditType": "synthetic_controlled_stress_test",
        "productionCalibrationApplied": False,
        "forecastPath": "forecast_fp_live, 5m candles only",
        "horizonMin": 30,
        "warmupBars": WARMUP,
        "evaluationWindowsPerSeed": EVAL_WINDOWS,
        "nonOverlappingFutureWindows": True,
        "seeds": list(SEEDS),
        "limitations": [
            "Synthetic scenarios are not real-market calibration.",
            "5m-only inputs omit live 1m, order book, WebSocket and BTC leader context.",
            "No parameter tuning is performed by this script.",
        ],
        "scenarioSummary": summary,
        "calibrationExperiment": calibration_experiment(results),
        "runs": [{k: v for k, v in run.items() if k != "records"} for run in results],
    }, indent=2))


if __name__ == "__main__":
    main()
