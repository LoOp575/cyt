"""Incremental, resumable FP Live calibration worker.

Each HTTP invocation evaluates at most a small batch of replay origins. Dataset
cutoff and per-origin results are persisted so Vercel requests can safely resume.
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import httpx

from . import memory_store, registry, replay
from .contract import DEFAULT_PARAMETERS, PARAMETER_BOUNDS, calibration_checksum

JOBS_TABLE = "fp_live_calibration_jobs"
HORIZON_MIN = 5
MIN_SAMPLES = 100
MAX_WINDOWS = 100
WINDOWS_PER_STEP = 20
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
    train = [i for i in range(split) if float(rows[i].get("target_ms", 0.0)) <= holdout_start]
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
    import asyncio
    raw5, raw1, books = await asyncio.gather(
        replay._load_interval(client, symbol, "5m", replay.MAX_5M_ROWS, before=cutoff),
        replay._load_interval(client, symbol, "1m", replay.MAX_1M_ROWS, before=cutoff),
        replay._load_orderbooks(client, symbol, before=cutoff),
    )
    return replay._candles(raw5), replay._candles(raw1), books, raw5


def _window_count(candles5: list[dict[str, Any]], horizon_min: int) -> int:
    step = int(horizon_min) // 5
    count = len(range(52, len(candles5), step))
    return min(MAX_WINDOWS, count)


async def _start_job(client: httpx.AsyncClient) -> dict[str, Any]:
    symbol = "BTCUSDT"
    candles5, candles1, _books, raw5 = await _load_dataset(client, symbol)
    if len(candles5) < 52 or len(candles1) < 60 or not raw5:
        return {
            "ok": True, "state": "waiting_for_history",
            "stored5m": len(candles5), "stored1m": len(candles1),
            "requiredSamples": MIN_SAMPLES,
        }
    latest_open = _parse_time(raw5[-1]["candle_open_at"])
    cutoff = (latest_open + timedelta(minutes=5)).isoformat()
    windows = _window_count(candles5, HORIZON_MIN)
    now = _now().isoformat()
    job = {
        "id": f"neuron-{uuid4().hex}", "symbol": symbol,
        "horizon_min": HORIZON_MIN, "status": "running",
        "phase": "baseline", "dataset_cutoff": cutoff,
        "samples": 0, "stored_5m": len(candles5), "stored_1m": len(candles1),
        "window_count": windows, "baseline_cursor": 0,
        "baseline_rows": [], "train_indices": [], "holdout_indices": [],
        "baseline_train_brier": None, "baseline_holdout_brier": None,
        "orderbook_coverage": 0.0, "candidate_specs": [],
        "candidate_results": [], "next_candidate_index": 0,
        "candidate_cursor": 0, "candidate_partial_rows": [],
        "created_at": now, "updated_at": now,
    }
    inserted = await memory_store._request(
        client, "POST", payload=job, prefer="return=representation", table=JOBS_TABLE,
    )
    saved = inserted[0] if inserted else job
    return {
        "ok": True, "state": "job_started", "jobId": saved.get("id"),
        "phase": "baseline", "windowCount": windows,
        "batchSize": WINDOWS_PER_STEP, "datasetCutoff": cutoff,
    }


async def _load_job_dataset(client: httpx.AsyncClient, job: dict[str, Any]):
    return await _load_dataset(client, job["symbol"], job["dataset_cutoff"])


async def _patch_job(client: httpx.AsyncClient, job_id: str, patch: dict[str, Any]):
    patch["updated_at"] = _now().isoformat()
    await memory_store._request(
        client, "PATCH", {"id": f"eq.{job_id}"},
        patch, "return=minimal", table=JOBS_TABLE,
    )


async def _finish_baseline(client: httpx.AsyncClient, job: dict[str, Any],
                           rows: list[dict[str, Any]]) -> dict[str, Any]:
    split = _split_indices(rows)
    if split is None:
        await _patch_job(client, job["id"], {
            "status": "failed", "phase": "failed",
            "last_error": f"insufficient_replay_samples:{len(rows)}",
            "samples": len(rows),
        })
        return {
            "ok": False, "state": "insufficient_samples", "jobId": job["id"],
            "samples": len(rows), "requiredSamples": MIN_SAMPLES,
        }
    train, holdout = split
    coverage = sum(bool(row.get("book_available")) for row in rows) / len(rows)
    specs = _candidate_specs(coverage)
    await _patch_job(client, job["id"], {
        "phase": "candidates", "samples": len(rows),
        "baseline_rows": rows, "train_indices": train, "holdout_indices": holdout,
        "baseline_train_brier": round(_brier([rows[i] for i in train]), 8),
        "baseline_holdout_brier": round(_brier([rows[i] for i in holdout]), 8),
        "orderbook_coverage": round(coverage, 6),
        "candidate_specs": specs, "candidate_results": [],
        "next_candidate_index": 0, "candidate_cursor": 0,
        "candidate_partial_rows": [],
    })
    return {
        "ok": True, "state": "baseline_ready", "jobId": job["id"],
        "samples": len(rows), "candidateCount": len(specs),
        "baselineTrainBrier": round(_brier([rows[i] for i in train]), 8),
        "baselineHoldoutBrier": round(_brier([rows[i] for i in holdout]), 8),
        "orderbookCoverage": round(coverage, 6),
    }


async def _finish_job(client: httpx.AsyncClient, job: dict[str, Any]) -> dict[str, Any]:
    results = list(job.get("candidate_results") or [])
    passing = [item for item in results if item.get("status") == "candidate"]
    stored = None
    if passing:
        best = min(passing, key=lambda item: item["holdoutBrier"])
        payload = {
            "contract_version": 1,
            "calibration_id": f"candidate-{job['id']}",
            "version": f"neuron-{job['id']}", "status": "candidate",
            "asset": job["symbol"], "horizon_min": int(job["horizon_min"]),
            "regime": "any", "parameters": best["parameters"],
            "validation": {
                "baselineTrainBrier": job["baseline_train_brier"],
                "baselineHoldoutBrier": job["baseline_holdout_brier"],
                "candidateTrainBrier": best["trainBrier"],
                "candidateHoldoutBrier": best["holdoutBrier"],
                "trainSamples": len(job["train_indices"]),
                "holdoutSamples": len(job["holdout_indices"]),
                "samples": job["samples"], "orderbookCoverage": job["orderbook_coverage"],
                "dataCutoff": job["dataset_cutoff"],
                "method": "incremental_causal_non_overlapping_replay",
            },
        }
        payload["checksum"] = calibration_checksum(payload)
        stored = await registry.store_candidate(client, payload)
    await _patch_job(client, job["id"], {
        "status": "completed", "phase": "completed",
        "completed_at": _now().isoformat(),
        "stored_candidate_id": (stored or {}).get("calibration_id"),
        "summary": {
            "candidateCount": len(results), "passingCount": len(passing),
            "bestCandidate": min(passing, key=lambda item: item["holdoutBrier"]) if passing else None,
        },
    })
    return {
        "ok": True, "state": "completed", "jobId": job["id"],
        "testedCandidates": len(results), "passingCandidates": len(passing),
        "storedCandidateId": (stored or {}).get("calibration_id"),
        "promotion": "manual_approval_required" if stored else "no_candidate_passed",
    }


async def run_worker_step(client: httpx.AsyncClient) -> dict[str, Any]:
    """Advance one bounded batch; no invocation runs a full replay."""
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
                return {"ok": True, "state": "cooldown", "lastJobStatus": "completed"}
        return await _start_job(client)

    job = active[0]
    updated = _parse_time(job.get("updated_at") or job["created_at"])
    if _now() - updated > JOB_STALE_AFTER:
        await _patch_job(client, job["id"], {
            "status": "failed", "phase": "failed", "last_error": "worker_lease_expired",
        })
        return {"ok": False, "state": "failed", "jobId": job["id"], "reason": "worker_lease_expired"}

    candles5, candles1, books, _raw5 = await _load_job_dataset(client, job)
    phase = job.get("phase") or "baseline"
    if phase == "baseline":
        cursor = int(job.get("baseline_cursor") or 0)
        rows = replay.build_replay_rows(
            candles5, candles1, symbol=job["symbol"], horizon_min=int(job["horizon_min"]),
            parameters=DEFAULT_PARAMETERS, orderbooks=books, max_windows=MAX_WINDOWS,
            window_offset=cursor, window_limit=WINDOWS_PER_STEP,
        )
        accumulated = list(job.get("baseline_rows") or []) + rows
        next_cursor = min(int(job.get("window_count") or MAX_WINDOWS), cursor + WINDOWS_PER_STEP)
        await _patch_job(client, job["id"], {
            "baseline_rows": accumulated, "baseline_cursor": next_cursor,
            "samples": len(accumulated),
        })
        if next_cursor >= int(job.get("window_count") or MAX_WINDOWS):
            job.update({"baseline_rows": accumulated, "baseline_cursor": next_cursor})
            return await _finish_baseline(client, job, accumulated)
        return {
            "ok": True, "state": "baseline_progress", "jobId": job["id"],
            "processedWindows": next_cursor, "totalWindows": job.get("window_count"),
            "samples": len(accumulated), "batchSize": WINDOWS_PER_STEP,
        }

    specs = job.get("candidate_specs") or []
    index = int(job.get("next_candidate_index") or 0)
    if index >= len(specs):
        return await _finish_job(client, job)
    cursor = int(job.get("candidate_cursor") or 0)
    spec = specs[index]
    rows = replay.build_replay_rows(
        candles5, candles1, symbol=job["symbol"], horizon_min=int(job["horizon_min"]),
        parameters=spec["parameters"], orderbooks=books, max_windows=MAX_WINDOWS,
        window_offset=cursor, window_limit=WINDOWS_PER_STEP,
    )
    partial = list(job.get("candidate_partial_rows") or []) + rows
    next_cursor = min(int(job.get("window_count") or MAX_WINDOWS), cursor + WINDOWS_PER_STEP)
    if next_cursor < int(job.get("window_count") or MAX_WINDOWS):
        await _patch_job(client, job["id"], {
            "candidate_cursor": next_cursor, "candidate_partial_rows": partial,
        })
        return {
            "ok": True, "state": "candidate_progress", "jobId": job["id"],
            "candidate": spec["parameter"], "candidateIndex": index + 1,
            "candidateCount": len(specs), "processedWindows": next_cursor,
            "totalWindows": job.get("window_count"), "samples": len(partial),
            "batchSize": WINDOWS_PER_STEP,
        }

    baseline_rows = job.get("baseline_rows") or []
    same_samples = len(partial) == len(baseline_rows) and all(
        partial[i].get("origin_ms") == baseline_rows[i].get("origin_ms")
        and partial[i].get("target_ms") == baseline_rows[i].get("target_ms")
        and partial[i].get("actual_up") == baseline_rows[i].get("actual_up")
        for i in range(min(len(partial), len(baseline_rows)))
    )
    result = {
        "parameter": spec["parameter"], "value": spec["value"],
        "parameters": spec["parameters"], "sameSamples": same_samples,
        "samples": len(partial), "status": "rejected",
    }
    if same_samples:
        train = _brier([partial[i] for i in job["train_indices"]])
        holdout = _brier([partial[i] for i in job["holdout_indices"]])
        beats_train = train <= float(job["baseline_train_brier"]) * 0.995
        beats_hold = holdout <= float(job["baseline_holdout_brier"]) * 0.995
        result.update({
            "trainBrier": round(train, 8), "holdoutBrier": round(holdout, 8),
            "trainSamples": len(job["train_indices"]),
            "holdoutSamples": len(job["holdout_indices"]),
            "beatsBaselineTrain": beats_train, "beatsBaselineHoldout": beats_hold,
            "status": "candidate" if beats_train and beats_hold else "rejected",
        })
    results = list(job.get("candidate_results") or []) + [result]
    next_index = index + 1
    await _patch_job(client, job["id"], {
        "candidate_results": results, "next_candidate_index": next_index,
        "candidate_cursor": 0, "candidate_partial_rows": [],
    })
    if next_index >= len(specs):
        job.update({"candidate_results": results, "next_candidate_index": next_index})
        return await _finish_job(client, job)
    return {
        "ok": True, "state": "candidate_evaluated", "jobId": job["id"],
        "candidate": spec["parameter"], "candidateIndex": next_index,
        "candidateCount": len(specs), "candidateStatus": result["status"],
        "sameSamples": same_samples, "trainBrier": result.get("trainBrier"),
        "holdoutBrier": result.get("holdoutBrier"),
    }


async def worker_status(client: httpx.AsyncClient) -> dict[str, Any]:
    rows = await memory_store._request(
        client, "GET",
        {"select": "id,symbol,horizon_min,status,phase,samples,stored_5m,stored_1m,orderbook_coverage,baseline_train_brier,baseline_holdout_brier,baseline_cursor,window_count,candidate_cursor,next_candidate_index,candidate_specs,candidate_results,summary,created_at,updated_at,completed_at,stored_candidate_id,last_error",
         "order": "created_at.desc", "limit": "1"},
        table=JOBS_TABLE,
    )
    if not rows:
        return {"ok": True, "state": "not_started", "job": None}
    job = rows[0]
    return {
        "ok": True, "state": job["status"], "phase": job.get("phase"),
        "job": {
            "id": job["id"], "symbol": job["symbol"],
            "horizonMin": job["horizon_min"], "phase": job.get("phase"), "samples": job.get("samples"),
            "stored5m": job.get("stored_5m"), "stored1m": job.get("stored_1m"),
            "orderbookCoverage": job.get("orderbook_coverage"),
            "baselineTrainBrier": job.get("baseline_train_brier"),
            "baselineHoldoutBrier": job.get("baseline_holdout_brier"),
            "baselineProgress": {
                "completedWindows": int(job.get("baseline_cursor") or 0),
                "totalWindows": int(job.get("window_count") or 0),
            },
            "candidateProgress": {
                "completed": int(job.get("next_candidate_index") or 0),
                "total": len(job.get("candidate_specs") or []),
                "currentWindows": int(job.get("candidate_cursor") or 0),
                "totalWindows": int(job.get("window_count") or 0),
            },
            "candidateResults": job.get("candidate_results") or [],
            "summary": job.get("summary"), "storedCandidateId": job.get("stored_candidate_id"),
            "lastError": job.get("last_error"), "createdAt": job.get("created_at"),
            "updatedAt": job.get("updated_at"), "completedAt": job.get("completed_at"),
        },
    }
