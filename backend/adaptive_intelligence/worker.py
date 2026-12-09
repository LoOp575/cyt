"""Resumable, scheduled FP Live calibration worker.

One invocation prepares a fixed causal replay dataset; later invocations evaluate
one parameter candidate each. This keeps work below Vercel's request-duration
limit and makes every candidate share identical origins and labels.
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import httpx

from . import memory_store, registry
from .contract import DEFAULT_PARAMETERS, PARAMETER_BOUNDS, calibration_checksum
from . import replay

JOBS_TABLE = "fp_live_calibration_jobs"
HORIZON_MIN = 5
MIN_SAMPLES = 100
MAX_WINDOWS = 100
JOB_COOLDOWN = timedelta(hours=6)
JOB_STALE_AFTER = timedelta(minutes=30)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _brier(rows: list[dict[str, Any]]) -> float:
    if not rows:
        return math.inf
    return sum((float(row["p_up"]) - float(row["actual_up"])) ** 2 for row in rows) / len(rows)


def _split_indices(rows: list[dict[str, Any]], min_samples: int = MIN_SAMPLES):
    if len(rows) < min_samples:
        return None
    split = max(1, min(len(rows) - 1, int(len(rows) * 0.70)))
    holdout_start = float(rows[split]["origin_ms"])
    train = [
        i for i in range(split)
        if float(rows[i].get("target_ms", 0.0)) <= holdout_start
    ]
    holdout = list(range(split, len(rows)))
    if len(train) < max(30, min_samples // 2) or len(holdout) < 20:
        return None
    return train, holdout


def _candidate_specs(book_coverage: float) -> list[dict[str, Any]]:
    tunable = [
        "drift_scale", "diffusion_scale", "cvd_fast_weight",
        "cvd_medium_weight", "structure_weight", "mean_reversion_scale",
    ]
    if book_coverage >= 0.80:
        tunable.append("orderbook_weight")
    specs = []
    for key in tunable:
        lo, hi = PARAMETER_BOUNDS[key]
        center = float(DEFAULT_PARAMETERS[key])
        for factor in (0.90, 1.10):
            value = round(min(hi, max(lo, center * factor)), 6)
            if abs(value - center) < 1e-12:
                continue
            params = dict(DEFAULT_PARAMETERS)
            params[key] = value
            specs.append({"parameter": key, "value": value, "parameters": params})
    return specs


async def _load_dataset(client: httpx.AsyncClient, symbol: str, cutoff: str | None = None):
    raw5, raw1, books = await __import__("asyncio").gather(
        replay._load_interval(client, symbol, "5m", replay.MAX_5M_ROWS, before=cutoff),
        replay._load_interval(client, symbol, "1m", replay.MAX_1M_ROWS, before=cutoff),
        replay._load_orderbooks(client, symbol, before=cutoff),
    )
    return replay._candles(raw5), replay._candles(raw1), books, raw5


async def _prepare_job(client: httpx.AsyncClient) -> dict[str, Any]:
    symbol = "BTCUSDT"
    candles5, candles1, books, raw5 = await _load_dataset(client, symbol)
    if len(candles5) < 52 or len(candles1) < 60:
        return {
            "ok": True, "state": "waiting_for_history",
            "stored5m": len(candles5), "stored1m": len(candles1),
            "requiredSamples": MIN_SAMPLES,
        }
    latest_open = _parse_time(raw5[-1]["candle_open_at"])
    cutoff = (latest_open + timedelta(minutes=5)).isoformat()
    baseline_rows = replay.build_replay_rows(
        candles5, candles1, symbol=symbol, horizon_min=HORIZON_MIN,
        parameters=DEFAULT_PARAMETERS, orderbooks=books, max_windows=MAX_WINDOWS,
    )
    split = _split_indices(baseline_rows)
    if split is None:
        return {
            "ok": True, "state": "waiting_for_samples",
            "samples": len(baseline_rows), "requiredSamples": MIN_SAMPLES,
            "stored5m": len(candles5), "stored1m": len(candles1),
            "maxWindows": MAX_WINDOWS,
        }
    train, holdout = split
    coverage = (
        sum(bool(row.get("book_available")) for row in baseline_rows) / len(baseline_rows)
        if baseline_rows else 0.0
    )
    specs = _candidate_specs(coverage)
    now = _now().isoformat()
    job = {
        "id": f"neuron-{uuid4().hex}",
        "symbol": symbol,
        "horizon_min": HORIZON_MIN,
        "status": "running",
        "dataset_cutoff": cutoff,
        "samples": len(baseline_rows),
        "stored_5m": len(candles5),
        "stored_1m": len(candles1),
        "orderbook_coverage": round(coverage, 6),
        "baseline_rows": baseline_rows,
        "train_indices": train,
        "holdout_indices": holdout,
        "baseline_train_brier": round(_brier([baseline_rows[i] for i in train]), 8),
        "baseline_holdout_brier": round(_brier([baseline_rows[i] for i in holdout]), 8),
        "candidate_specs": specs,
        "candidate_results": [],
        "next_candidate_index": 0,
        "created_at": now,
        "updated_at": now,
    }
    inserted = await memory_store._request(
        client, "POST", payload=job,
        prefer="return=representation", table=JOBS_TABLE,
    )
    return {
        "ok": True, "state": "baseline_prepared",
        "jobId": (inserted[0] if inserted else job).get("id"),
        "samples": len(baseline_rows), "candidateCount": len(specs),
        "baselineTrainBrier": job["baseline_train_brier"],
        "baselineHoldoutBrier": job["baseline_holdout_brier"],
        "orderbookCoverage": job["orderbook_coverage"],
    }


async def _finish_job(client: httpx.AsyncClient, job: dict[str, Any]) -> dict[str, Any]:
    results = list(job.get("candidate_results") or [])
    passing = [item for item in results if item.get("status") == "candidate"]
    stored = None
    if passing:
        best = min(passing, key=lambda item: item["holdoutBrier"])
        now = _now()
        payload = {
            "contract_version": 1,
            "calibration_id": f"candidate-{job['id']}",
            "version": f"neuron-{job['id']}",
            "status": "candidate",
            "asset": job["symbol"],
            "horizon_min": int(job["horizon_min"]),
            "regime": "any",
            "parameters": best["parameters"],
            "validation": {
                "baselineTrainBrier": job["baseline_train_brier"],
                "baselineHoldoutBrier": job["baseline_holdout_brier"],
                "candidateTrainBrier": best["trainBrier"],
                "candidateHoldoutBrier": best["holdoutBrier"],
                "trainSamples": len(job["train_indices"]),
                "holdoutSamples": len(job["holdout_indices"]),
                "samples": job["samples"],
                "orderbookCoverage": job["orderbook_coverage"],
                "dataCutoff": job["dataset_cutoff"],
                "method": "resumable_causal_non_overlapping_replay",
            },
        }
        payload["checksum"] = calibration_checksum(payload)
        stored = await registry.store_candidate(client, payload)
    patch = {
        "status": "completed",
        "completed_at": _now().isoformat(),
        "updated_at": _now().isoformat(),
        "stored_candidate_id": (stored or {}).get("calibration_id"),
        "summary": {
            "candidateCount": len(results),
            "passingCount": len(passing),
            "bestCandidate": (
                min(passing, key=lambda item: item["holdoutBrier"])
                if passing else None
            ),
        },
    }
    await memory_store._request(
        client, "PATCH", {"id": f"eq.{job['id']}"},
        patch, "return=minimal", table=JOBS_TABLE,
    )
    return {
        "ok": True, "state": "completed",
        "jobId": job["id"], "testedCandidates": len(results),
        "passingCandidates": len(passing),
        "storedCandidateId": (stored or {}).get("calibration_id"),
        "promotion": "manual_approval_required" if stored else "no_candidate_passed",
    }


async def run_worker_step(client: httpx.AsyncClient) -> dict[str, Any]:
    """Prepare baseline once, then evaluate exactly one candidate per invocation."""
    active = await memory_store._request(
        client, "GET",
        {"select": "*", "status": "eq.running", "order": "created_at.asc", "limit": "1"},
        table=JOBS_TABLE,
    )
    if not active:
        latest = await memory_store._request(
            client, "GET",
            {"select": "id,status,created_at", "order": "created_at.desc", "limit": "1"},
            table=JOBS_TABLE,
        )
        if latest:
            created = _parse_time(latest[0]["created_at"])
            if latest[0]["status"] == "completed" and _now() - created < JOB_COOLDOWN:
                return {"ok": True, "state": "cooldown", "lastJobStatus": latest[0]["status"]}
        return await _prepare_job(client)

    job = active[0]
    updated = _parse_time(job.get("updated_at") or job["created_at"])
    if _now() - updated > JOB_STALE_AFTER:
        await memory_store._request(
            client, "PATCH", {"id": f"eq.{job['id']}"},
            {"status": "failed", "last_error": "worker_lease_expired", "updated_at": _now().isoformat()},
            "return=minimal", table=JOBS_TABLE,
        )
        return {"ok": False, "state": "failed", "jobId": job["id"], "reason": "worker_lease_expired"}

    index = int(job.get("next_candidate_index") or 0)
    specs = job.get("candidate_specs") or []
    if index >= len(specs):
        return await _finish_job(client, job)

    candles5, candles1, books, _raw5 = await _load_dataset(
        client, job["symbol"], job["dataset_cutoff"]
    )
    spec = specs[index]
    rows = replay.build_replay_rows(
        candles5, candles1, symbol=job["symbol"],
        horizon_min=int(job["horizon_min"]),
        parameters=spec["parameters"], orderbooks=books,
        max_windows=MAX_WINDOWS,
    )
    baseline_rows = job["baseline_rows"]
    same_samples = len(rows) == len(baseline_rows) and all(
        rows[i].get("origin_ms") == baseline_rows[i].get("origin_ms")
        and rows[i].get("target_ms") == baseline_rows[i].get("target_ms")
        and rows[i].get("actual_up") == baseline_rows[i].get("actual_up")
        for i in range(min(len(rows), len(baseline_rows)))
    )
    result = {
        "parameter": spec["parameter"], "value": spec["value"],
        "parameters": spec["parameters"], "sameSamples": same_samples,
        "samples": len(rows), "status": "rejected",
    }
    if same_samples:
        train = _brier([rows[i] for i in job["train_indices"]])
        holdout = _brier([rows[i] for i in job["holdout_indices"]])
        beats_train = train <= float(job["baseline_train_brier"]) * 0.995
        beats_hold = holdout <= float(job["baseline_holdout_brier"]) * 0.995
        result.update({
            "trainBrier": round(train, 8), "holdoutBrier": round(holdout, 8),
            "trainSamples": len(job["train_indices"]),
            "holdoutSamples": len(job["holdout_indices"]),
            "beatsBaselineTrain": beats_train,
            "beatsBaselineHoldout": beats_hold,
            "status": "candidate" if beats_train and beats_hold else "rejected",
        })
    results = list(job.get("candidate_results") or [])
    results.append(result)
    next_index = index + 1
    patch = {
        "candidate_results": results,
        "next_candidate_index": next_index,
        "updated_at": _now().isoformat(),
    }
    await memory_store._request(
        client, "PATCH", {"id": f"eq.{job['id']}"},
        patch, "return=minimal", table=JOBS_TABLE,
    )
    if next_index >= len(specs):
        job.update(patch)
        return await _finish_job(client, job)
    return {
        "ok": True, "state": "candidate_evaluated",
        "jobId": job["id"], "candidate": spec["parameter"],
        "candidateIndex": next_index, "candidateCount": len(specs),
        "candidateStatus": result["status"],
        "trainBrier": result.get("trainBrier"),
        "holdoutBrier": result.get("holdoutBrier"),
    }


async def worker_status(client: httpx.AsyncClient) -> dict[str, Any]:
    rows = await memory_store._request(
        client, "GET",
        {"select": "id,symbol,horizon_min,status,samples,stored_5m,stored_1m,orderbook_coverage,baseline_train_brier,baseline_holdout_brier,next_candidate_index,candidate_specs,candidate_results,summary,created_at,updated_at,completed_at,stored_candidate_id,last_error",
         "order": "created_at.desc", "limit": "1"},
        table=JOBS_TABLE,
    )
    if not rows:
        return {"ok": True, "state": "not_started", "job": None}
    job = rows[0]
    return {
        "ok": True, "state": job["status"],
        "job": {
            "id": job["id"], "symbol": job["symbol"],
            "horizonMin": job["horizon_min"], "samples": job.get("samples"),
            "stored5m": job.get("stored_5m"), "stored1m": job.get("stored_1m"),
            "orderbookCoverage": job.get("orderbook_coverage"),
            "baselineTrainBrier": job.get("baseline_train_brier"),
            "baselineHoldoutBrier": job.get("baseline_holdout_brier"),
            "candidateProgress": {
                "completed": int(job.get("next_candidate_index") or 0),
                "total": len(job.get("candidate_specs") or []),
            },
            "candidateResults": job.get("candidate_results") or [],
            "summary": job.get("summary"),
            "storedCandidateId": job.get("stored_candidate_id"),
            "lastError": job.get("last_error"),
            "createdAt": job.get("created_at"),
            "updatedAt": job.get("updated_at"),
            "completedAt": job.get("completed_at"),
        },
    }
