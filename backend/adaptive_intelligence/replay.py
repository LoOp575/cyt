"""Causal, real-market replay for FP Live adaptive calibration.

Only persisted, closed exchange candles are used. Every forecast sees data ending
at its origin; the target candle is read separately after the forecast is built.
Candidates are returned for review and are never activated here.
"""
from __future__ import annotations

from datetime import datetime
from bisect import bisect_right
from typing import Any

import httpx

from backend.fp_live import forecast_fp_live
from .contract import DEFAULT_PARAMETERS, calibration_checksum
from .optimizer import search_candidates

TABLE = "fp_live_market_observations"
ORDERBOOK_TABLE = "fp_live_orderbook_observations"
PAGE_SIZE = 1000
MAX_5M_ROWS = 5000
MAX_1M_ROWS = 30000
MAX_ORDERBOOK_ROWS = 5000
MAX_ORDERBOOK_AGE_MS = 10 * 60_000
BAR_MS = 60_000


def _headers() -> dict[str, str]:
    import os
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    out = {"apikey": key, "Accept": "application/json", "Range-Unit": "items"}
    if not key.startswith("sb_secret_"):
        out["Authorization"] = f"Bearer {key}"
    return out


def _base() -> str:
    import os
    return os.getenv("SUPABASE_URL", "").rstrip("/") + "/rest/v1/" + TABLE


def _timestamp_ms(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


async def _load_interval(client: httpx.AsyncClient, symbol: str, interval: str,
                         max_rows: int, before: str | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for offset in range(0, max_rows, PAGE_SIZE):
        end = min(offset + PAGE_SIZE - 1, max_rows - 1)
        response = await client.get(
            _base(),
            params={
                "select": "candle_open_at,open,high,low,close,volume,quote_volume,trades,taker_buy_base,taker_buy_quote",
                "symbol": f"eq.{symbol.upper()}",
                "interval": f"eq.{interval}",
                "order": "candle_open_at.asc",
                "limit": str(PAGE_SIZE),
                **({"candle_open_at": f"lte.{before}"} if before else {}),
            },
            headers={**_headers(), "Range": f"{offset}-{end}"},
            timeout=25,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Replay history {interval}: Supabase HTTP {response.status_code}: {response.text[:250]}")
        page = response.json()
        if not isinstance(page, list) or not page:
            break
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            break
    return rows[-max_rows:]



async def _load_orderbooks(client: httpx.AsyncClient, symbol: str,
                           max_rows: int = MAX_ORDERBOOK_ROWS,
                           before: str | None = None) -> list[dict[str, Any]]:
    """Load timestamped real orderbook snapshots in chronological order."""
    rows: list[dict[str, Any]] = []
    for offset in range(0, max_rows, PAGE_SIZE):
        end = min(offset + PAGE_SIZE - 1, max_rows - 1)
        response = await client.get(
            _base().rsplit("/", 1)[0] + "/" + ORDERBOOK_TABLE,
            params={
                "select": "captured_at,snapshot,source",
                "symbol": f"eq.{symbol.upper()}",
                "order": "captured_at.asc", "limit": str(PAGE_SIZE),
                **({"captured_at": f"lte.{before}"} if before else {}),
            },
            headers={**_headers(), "Range": f"{offset}-{end}"}, timeout=25,
        )
        if response.status_code >= 400:
            if response.status_code == 404:
                return []
            raise RuntimeError(f"Replay orderbook: Supabase HTTP {response.status_code}: {response.text[:250]}")
        page = response.json()
        if not isinstance(page, list) or not page:
            break
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            break
    return rows[-max_rows:]


def _book_asof(orderbooks: list[dict[str, Any]], origin_ms: int,
               max_age_ms: int = MAX_ORDERBOOK_AGE_MS) -> dict[str, Any] | None:
    """Return newest live snapshot at/before origin, rejecting future or stale data."""
    if not orderbooks:
        return None
    valid_rows = sorted(
        (row for row in orderbooks if row.get("captured_at")),
        key=lambda row: _timestamp_ms(row["captured_at"]),
    )
    times = [_timestamp_ms(row["captured_at"]) for row in valid_rows]
    index = bisect_right(times, int(origin_ms)) - 1
    if index < 0:
        return None
    row = valid_rows[index]
    captured_ms = times[index]
    if int(origin_ms) - captured_ms > int(max_age_ms):
        return None
    snapshot = row.get("snapshot")
    if not isinstance(snapshot, dict) or snapshot.get("live") is not True:
        return None
    return snapshot


def _candles(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        close = float(row["close"])
        volume = float(row.get("volume") or 0.0)
        out.append({
            "date": _timestamp_ms(row["candle_open_at"]),
            "open": float(row["open"]), "high": float(row["high"]),
            "low": float(row["low"]), "close": close,
            "volume": volume,
            "quoteVolume": float(row.get("quote_volume") or close * volume),
            "trades": float(row.get("trades") or 0.0),
            "takerBuyBase": float(row.get("taker_buy_base") or 0.0),
            "takerBuyQuote": float(row.get("taker_buy_quote") or 0.0),
        })
    return out


def _calibration_payload(symbol: str, horizon_min: int,
                         parameters: dict[str, float]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": 1,
        "calibration_id": f"replay-{symbol.upper()}-{horizon_min}",
        "version": "replay-internal",
        # The adapter requires an approved contract to exercise the exact
        # production path. This object exists only in process memory and is
        # never written to the registry or exposed to live request handlers.
        "status": "approved",
        "asset": symbol.upper(),
        "horizon_min": int(horizon_min),
        "regime": "any",
        "parameters": dict(parameters),
    }
    payload["checksum"] = calibration_checksum(payload)
    return payload


def build_replay_rows(candles_5m: list[dict[str, Any]],
                      candles_1m: list[dict[str, Any]], *,
                      symbol: str, horizon_min: int,
                      parameters: dict[str, float] | None = None,
                      orderbooks: list[dict[str, Any]] | None = None,
                      max_windows: int = 180,
                      window_offset: int = 0,
                      window_limit: int | None = None) -> list[dict[str, float]]:
    """Build non-overlapping, strictly causal forecast/label pairs."""
    h = int(horizon_min)
    if h not in (5, 15, 30, 60):
        raise ValueError("horizon_min must be one of 5, 15, 30, 60")
    params = dict(parameters or DEFAULT_PARAMETERS)
    contract = _calibration_payload(symbol, h, params)
    one_by_open = {int(c["date"]): c for c in candles_1m}
    one_opens = [int(c["date"]) for c in candles_1m]
    books = sorted(
        (orderbooks or []),
        key=lambda row: _timestamp_ms(row["captured_at"]) if row.get("captured_at") else -1,
    )
    step = h // 5
    rows: list[dict[str, float]] = []
    start = 52
    last_origin = len(candles_5m) - 1
    indices = list(range(start, last_origin + 1, step))
    if len(indices) > max_windows:
        indices = indices[-max_windows:]
    offset = max(0, int(window_offset))
    indices = indices[offset: offset + max(1, int(window_limit))] if window_limit is not None else indices[offset:]

    for index in indices:
        history5 = candles_5m[max(0, index - 499):index + 1]
        # Require a contiguous 5m feature window; a missing bar must not be
        # silently interpreted as a normal five-minute interval.
        if len(history5) < 52 or any(
            int(history5[j]["date"]) - int(history5[j - 1]["date"]) != 5 * BAR_MS
            for j in range(max(1, len(history5) - 52), len(history5))
        ):
            continue
        origin_ms = int(history5[-1]["date"]) + 5 * BAR_MS
        # Binary-search the last fully closed 1m candle; do not scan the full
        # observation history for every replay origin/candidate.
        end1 = bisect_right(one_opens, origin_ms - BAR_MS)
        history1 = candles_1m[max(0, end1 - 90):end1]
        if len(history1) < 20:
            continue
        # Reject stale or discontinuous one-minute context. No synthetic 1m bars.
        tail1 = history1[-60:]
        if len(tail1) < 60 or origin_ms - (int(tail1[-1]["date"]) + BAR_MS) > BAR_MS:
            continue
        if any(
            int(tail1[j]["date"]) - int(tail1[j - 1]["date"]) != BAR_MS
            for j in range(1, len(tail1))
        ):
            continue
        target_open = origin_ms + h * BAR_MS - BAR_MS
        target = one_by_open.get(target_open)
        if target is None:
            continue
        book = _book_asof(books, origin_ms)
        forecast = forecast_fp_live(
            history5, symbol=symbol.upper(), horizon_min=float(h),
            candles_1m=tail1, book=book, btc_context=None,
            include_curve=False, include_first_passage=False,
            calibration=contract,
        )
        if not forecast.get("ok"):
            continue
        stats = forecast.get("stats") or {}
        p_up = stats.get("pUp")
        reference = float(tail1[-1]["close"])
        actual_price = float(target["close"])
        if p_up is None or reference <= 0 or actual_price <= 0:
            continue
        rows.append({
            "p_up": min(1.0, max(0.0, float(p_up))),
            "actual_up": 1.0 if actual_price > reference else 0.0,
            "origin_ms": float(origin_ms),
            "target_ms": float(origin_ms + h * BAR_MS),
            "book_available": bool(book),
        })
    return rows


async def run_calibration_replay(client: httpx.AsyncClient, *,
                                 symbol: str = "BTCUSDT",
                                 horizon_min: int = 30,
                                 min_samples: int = 100) -> dict[str, Any]:
    """Replay stored live observations and search bounded candidate parameters."""
    sym = symbol.upper().strip()
    if not sym.endswith("USDT") or not sym.isalnum() or len(sym) > 20:
        raise ValueError("Only a valid USDT symbol is accepted")
    if int(horizon_min) not in (5, 15, 30, 60):
        raise ValueError("horizon_min must be one of 5, 15, 30, 60")
    raw5, raw1, orderbooks = await __import__("asyncio").gather(
        _load_interval(client, sym, "5m", MAX_5M_ROWS),
        _load_interval(client, sym, "1m", MAX_1M_ROWS),
        _load_orderbooks(client, sym),
    )
    candles5, candles1 = _candles(raw5), _candles(raw1)
    if len(candles5) < 52 or len(candles1) < 60:
        return {
            "ok": False, "reason": "insufficient_market_history",
            "stored5m": len(candles5), "stored1m": len(candles1),
            "storedOrderbookSnapshots": len(orderbooks),
            "orderbookReplayCoverage": 0.0,
            "orderbookWeightTunable": False,
            "required5m": 52, "required1m": 60,
        }

    def replay(parameters: dict[str, float]) -> list[dict[str, float]]:
        return build_replay_rows(
            candles5, candles1, symbol=sym, horizon_min=int(horizon_min),
            parameters=parameters, orderbooks=orderbooks,
        )

    baseline_rows = replay(DEFAULT_PARAMETERS)
    book_coverage = (
        sum(bool(row.get("book_available")) for row in baseline_rows) / len(baseline_rows)
        if baseline_rows else 0.0
    )
    tunable = (
        "drift_scale", "diffusion_scale", "cvd_fast_weight",
        "cvd_medium_weight", "structure_weight", "mean_reversion_scale",
    )
    if book_coverage >= 0.80:
        tunable = (*tunable, "orderbook_weight")
    # The orderbook parameter is searched only when >=80% of identical replay
    # origins have a fresh, causal, real snapshot. Missing books are never seeded.
    result = search_candidates(
        replay, baseline=DEFAULT_PARAMETERS, min_samples=int(min_samples),
        tunable_parameters=tunable,
    )
    result.update({
        "symbol": sym, "horizonMin": int(horizon_min),
        "stored5m": len(candles5), "stored1m": len(candles1),
        "dataSource": "supabase_closed_exchange_observations",
        "replayMethod": "causal_non_overlapping_1m_target",
        "automaticApproval": False,
    })
    return result
