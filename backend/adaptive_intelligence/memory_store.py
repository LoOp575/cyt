"""Append-only FP Live prediction memory and delayed outcome labeling.

Supabase is the durable store because serverless instances are ephemeral.
This module records live FP Live outputs; it does not synthesize market data
or mutate the production calibration registry.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any

import httpx

TABLE = "fp_live_prediction_memory"
MARKET_TABLE = "fp_live_market_observations"
ORDERBOOK_TABLE = "fp_live_orderbook_observations"
HORIZONS = (5, 15, 30, 60)
BAR_MS = 300_000
SYMBOL = "BTCUSDT"


def is_configured() -> bool:
    return bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_SERVICE_ROLE_KEY"))


def _headers() -> dict[str, str]:
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    headers = {"apikey": key, "Content-Type": "application/json", "Accept": "application/json"}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _base() -> str:
    return os.getenv("SUPABASE_URL", "").rstrip("/") + "/rest/v1"


async def _request(client: httpx.AsyncClient, method: str, params=None, payload=None, prefer=None, table: str = TABLE):
    headers = _headers()
    if prefer:
        headers["Prefer"] = prefer
    response = await client.request(
        method, f"{_base()}/{table}", params=params, json=payload,
        headers=headers, timeout=20,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Supabase {table}: HTTP {response.status_code} {response.text[:300]}")
    if not response.content:
        return []
    body = response.json()
    return body if isinstance(body, list) else [body]


def _iso(ms: int | float) -> str:
    return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).isoformat()


def _prediction_id(symbol: str, candle_open_ms: int, horizon_min: int) -> str:
    return f"{symbol.upper()}:{int(candle_open_ms)}:{int(horizon_min)}"


def _snapshot(forecast: dict[str, Any]) -> dict[str, Any]:
    # Keep the causal inputs that triggered this forecast, not just its direction.
    return {
        "regime": forecast.get("regime") or {},
        "signals": forecast.get("signals") or {},
        "components": forecast.get("components") or [],
        "absorption": forecast.get("absorption") or {},
        "btcGuard": forecast.get("btcGuard") or {},
        "wfBrake": forecast.get("wfBrake"),
        "calibration": forecast.get("calibration") or {},
        "targetBand": forecast.get("targetBand"),
        "fairPrice": forecast.get("fairPrice"),
        "vwapPrice": forecast.get("vwapPrice"),
        "microPrice": forecast.get("microPrice"),
    }


async def _closed_5m_candles(client: httpx.AsyncClient, symbol: str = SYMBOL):
    from backend.market_data import _parse_klines, _kline_hosts
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    errors = []
    for source, base, _params in _kline_hosts():
        if source not in {'binance-vision', 'binance-us', 'binance-spot'}:
            continue
        try:
            response = await client.get(
                base, params={"symbol": symbol, "interval": "5m", "limit": "500"},
                timeout=12,
            )
            response.raise_for_status()
            rows = _parse_klines(response.json())
            closed = [row for row in rows if int(row["date"]) + BAR_MS <= now_ms]
            if len(closed) >= 70:
                return closed
            errors.append(f"{source}: only {len(closed)} closed candles")
        except Exception as exc:
            errors.append(f"{source}: {exc}")
    raise RuntimeError("No reliable closed 5m market history: " + "; ".join(errors[-3:]))


async def _closed_1m_candles(client: httpx.AsyncClient, symbol: str = SYMBOL):
    """Fetch real closed 1m candles only; derived sub-bars are forbidden in replay."""
    from backend.market_data import _parse_klines, _kline_hosts
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    errors = []
    for source, base, _params in _kline_hosts():
        if source not in {'binance-vision', 'binance-us', 'binance-spot'}:
            continue
        try:
            response = await client.get(
                base, params={"symbol": symbol, "interval": "1m", "limit": "1000"},
                timeout=12,
            )
            response.raise_for_status()
            rows = _parse_klines(response.json())
            closed = [row for row in rows if int(row["date"]) + 60_000 <= now_ms]
            if len(closed) >= 60:
                return closed
            errors.append(f"{source}: only {len(closed)} closed 1m candles")
        except Exception as exc:
            errors.append(f"{source}: {exc}")
    raise RuntimeError("No reliable closed 1m market history: " + "; ".join(errors[-3:]))


async def label_matured(client: httpx.AsyncClient, symbol: str = SYMBOL) -> int:
    """Label pending predictions only after the matching target candle is closed."""
    candles = await _closed_5m_candles(client, symbol)
    by_open = {int(c["date"]): c for c in candles}
    pending = await _request(client, "GET", {
        "select": "id,target_at,reference_price,probability_up,direction",
        "symbol": f"eq.{symbol.upper()}", "status": "eq.pending",
        "order": "target_at.asc", "limit": "500",
    })
    now = datetime.now(timezone.utc)
    labeled = 0
    for row in pending:
        target_at = datetime.fromisoformat(row["target_at"].replace("Z", "+00:00"))
        if target_at > now:
            continue
        target_open_ms = int(target_at.timestamp() * 1000) - BAR_MS
        candle = by_open.get(target_open_ms)
        if candle is None or float(row.get("reference_price") or 0) <= 0:
            continue
        actual_price = float(candle["close"])
        actual_return = actual_price / float(row["reference_price"]) - 1.0
        actual_direction = "UP" if actual_return > 0 else "DOWN" if actual_return < 0 else "FLAT"
        actual_up = 1.0 if actual_return > 0 else 0.0
        p_up = float(row["probability_up"])
        patch = {
            "status": "labeled", "actual_price": actual_price,
            "actual_return": actual_return, "actual_direction": actual_direction,
            "is_correct": row["direction"] == actual_direction,
            "brier_score": (p_up - actual_up) ** 2,
            "labeled_at": now.isoformat(),
        }
        await _request(client, "PATCH", {"id": f"eq.{row['id']}", "status": "eq.pending"},
                       patch, "return=minimal")
        labeled += 1
    return labeled


async def _persist_new_market_candles(client: httpx.AsyncClient, symbol: str,
                                      candles: list[dict[str, Any]],
                                      interval: str = "5m") -> int:
    latest = await _request(client, "GET", {
        "select": "candle_open_at", "symbol": f"eq.{symbol.upper()}",
        "interval": f"eq.{interval}", "order": "candle_open_at.desc", "limit": "1",
    }, table=MARKET_TABLE)
    last_ms = -1
    if latest:
        last_ms = int(datetime.fromisoformat(
            latest[0]["candle_open_at"].replace("Z", "+00:00")
        ).timestamp() * 1000)
    fresh = [c for c in candles if int(c["date"]) > last_ms]
    if not fresh:
        return 0
    rows = [{
        "symbol": symbol.upper(), "interval": interval,
        "candle_open_at": _iso(int(c["date"])),
        "open": float(c["open"]), "high": float(c["high"]),
        "low": float(c["low"]), "close": float(c["close"]),
        "volume": float(c["volume"]),
        "quote_volume": float(c.get("quoteVolume") or float(c["close"]) * float(c["volume"])),
        "trades": float(c.get("trades") or 0.0),
        "taker_buy_base": float(c.get("takerBuyBase") or 0.0),
        "taker_buy_quote": float(c.get("takerBuyQuote") or 0.0),
        "source": f"binance-{interval}-closed",
    } for c in fresh]
    await _request(client, "POST", payload=rows,
                   prefer="resolution=ignore-duplicates,return=minimal",
                   table=MARKET_TABLE)
    return len(rows)


async def _persist_orderbook_snapshot(client: httpx.AsyncClient, symbol: str,
                                      snapshot: dict[str, Any], captured_at: datetime) -> int:
    """Persist only a real exchange orderbook snapshot, never a seed/fallback."""
    if not isinstance(snapshot, dict) or snapshot.get("live") is not True:
        return 0
    row = {
        "symbol": symbol.upper(),
        "captured_at": captured_at.astimezone(timezone.utc).isoformat(),
        "snapshot": snapshot,
        "source": str(snapshot.get("source") or "exchange-live"),
    }
    await _request(
        client, "POST", payload=row,
        prefer="resolution=ignore-duplicates,return=minimal",
        table=ORDERBOOK_TABLE,
    )
    return 1


def _one_minute_asof(candles: list[dict[str, Any]], origin_ms: int) -> list[dict[str, Any]]:
    """Return only 1m candles fully closed by the 5m forecast origin."""
    return [
        candle for candle in candles
        if int(candle["date"]) + 60_000 <= int(origin_ms)
    ]


async def record_cycle(client: httpx.AsyncClient, symbol: str = SYMBOL) -> dict[str, Any]:
    """Capture one closed 5m market snapshot and forecasts at 5/15/30/60m."""
    from backend.fp_live import fetch_live_orderbook_walls, forecast_fp_live

    candles = await _closed_5m_candles(client, symbol)
    candles_1m = await _closed_1m_candles(client, symbol)
    if len(candles) < 70 or len(candles_1m) < 60:
        raise RuntimeError(
            f"Insufficient closed market history: 5m={len(candles)}, 1m={len(candles_1m)}"
        )
    persisted_5m = await _persist_new_market_candles(client, symbol, candles, "5m")
    persisted_1m = await _persist_new_market_candles(client, symbol, candles_1m, "1m")
    latest = candles[-1]
    candle_open_ms = int(latest["date"])
    origin_ms = candle_open_ms + BAR_MS
    # Capture a genuine live book for subsequent causal replay origins. It is
    # deliberately NOT fed into this just-closed candle's forecast because the
    # network snapshot is captured after origin_ms and would be lookahead.
    orderbook_saved = 0
    try:
        book_snapshot = await fetch_live_orderbook_walls(
            client, symbol, anchor_price=float(latest["close"]),
            decay_lambda=280.0, prefer_seed=False,
        )
        captured_at = datetime.now(timezone.utc)
        orderbook_saved = await _persist_orderbook_snapshot(
            client, symbol, book_snapshot, captured_at,
        )
    except Exception:
        # Orderbook collection is additive and must not stop candle memory.
        orderbook_saved = 0
    feature_1m = _one_minute_asof(candles_1m, origin_ms)
    if len(feature_1m) < 60:
        raise RuntimeError("Insufficient 1m candles available at the 5m forecast origin.")
    inserted: list[dict[str, Any]] = []
    for horizon in HORIZONS:
        forecast = forecast_fp_live(
            candles, symbol=symbol, horizon_min=float(horizon),
            candles_1m=feature_1m[-90:],
            include_curve=False, include_first_passage=False,
        )
        if not forecast.get("ok"):
            continue
        stats = forecast.get("stats") or {}
        p_up = float(stats.get("pUp"))
        if not 0.0 <= p_up <= 1.0:
            continue
        call = (forecast.get("call") or {}).get("short", "NETRAL")
        direction = "UP" if call == "NAIK" else "DOWN" if call == "TURUN" else "FLAT"
        target_ms = candle_open_ms + BAR_MS + horizon * 60_000
        row = {
            "id": _prediction_id(symbol, candle_open_ms, horizon),
            "symbol": symbol.upper(), "horizon_min": horizon,
            "candle_open_at": _iso(candle_open_ms),
            "predicted_at": datetime.now(timezone.utc).isoformat(),
            "target_at": _iso(target_ms),
            "reference_price": float(latest["close"]),
            "probability_up": p_up, "direction": direction,
            "call": call, "forecast_stats": stats,
            "trigger_snapshot": _snapshot(forecast),
            "formula_version": "fp_live_existing_equations",
            "calibration_version": (forecast.get("calibration") or {}).get("version", "baseline"),
            "status": "pending", "source": "binance-spot-5m-closed",
        }
        result = await _request(
            client, "POST", payload=row,
            prefer="resolution=ignore-duplicates,return=representation",
        )
        if result:
            inserted.extend(result)
    labeled = await label_matured(client, symbol)
    return {
        "ok": True, "symbol": symbol.upper(), "horizons": list(HORIZONS),
        "created": len(inserted), "labeled": labeled,
        "persisted5m": persisted_5m, "persisted1m": persisted_1m,
        "persistedOrderbook": orderbook_saved,
        "candleOpenAt": _iso(candle_open_ms),
        "note": "Memory records are append-only; outcomes are labeled only after target candles close.",
    }


async def status(client: httpx.AsyncClient, symbol: str = SYMBOL) -> dict[str, Any]:
    rows = await _request(client, "GET", {
        "select": "id,status,horizon_min,predicted_at",
        "symbol": f"eq.{symbol.upper()}", "order": "predicted_at.desc", "limit": "1000",
    })
    pending = sum(r.get("status") == "pending" for r in rows)
    labeled = sum(r.get("status") == "labeled" for r in rows)
    return {
        "ok": True, "configured": True, "symbol": symbol.upper(),
        "recordsReturned": len(rows), "pending": pending, "labeled": labeled,
        "horizons": list(HORIZONS),
        "latest": rows[0] if rows else None,
    }


async def journal(client: httpx.AsyncClient, symbol: str = SYMBOL, limit: int = 50):
    return await _request(client, "GET", {
        "select": "*", "symbol": f"eq.{symbol.upper()}",
        "order": "predicted_at.desc", "limit": str(max(1, min(200, limit))),
    })


async def labeled_history(client: httpx.AsyncClient, symbol: str = SYMBOL,
                          horizon_min: int = 15, limit: int = 1000):
    return await _request(client, "GET", {
        "select": "*", "symbol": f"eq.{symbol.upper()}",
        "horizon_min": f"eq.{int(horizon_min)}", "status": "eq.labeled",
        "order": "predicted_at.asc", "limit": str(max(1, min(5000, limit))),
    })
