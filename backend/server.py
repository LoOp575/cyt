"""
Meridian — Crypto Quality Screener API
======================================
Adapts the deferred-revenue quality / filing-instability models from the
reference slides to public crypto market data (Binance / MEXC / CoinGecko).

Routes:
  GET  /api/health                    service status
  GET  /api/screen                    ranked screener (query: limit, source)
  GET  /api/screen/{symbol}           single-asset deep dive (query: source)
  GET  /api/markets                   raw 24h universe snapshot (fallback chain)
  GET  /api/cryptorank/coins          CryptoRank market table (query: limit) — optional, additive
  GET  /api/cryptorank/coin/{id}      CryptoRank coin profile — optional, additive
  GET  /api/cryptorank/stats          CryptoRank usage/credits/cache stats
  GET  /api/cryptorank/plan           Plan tier/RPM/credits/allowed endpoints (free /v3/status)
  GET  /api/cryptorank/unlocks        Upcoming token unlocks, market-wide (Pro tier; 6h cache)
  POST /api/calibrate/run              walk-forward p^acc calibration vs heuristic (live Binance klines)
  POST /api/calibrate/sweep            auto-sweep label variants on one fetch (ranked candidates)
  GET  /api/calibrate/formulas         current heuristic formula metadata (single source of truth)
  GET  /api/calibrate/history          last 25 calibration runs recorded on this instance

Static note: Vercel serves frontend/build and forwards /api/* here. Locally,
uvicorn serves the same app; if frontend/build exists it is mounted at /.
"""

from __future__ import annotations
import os
import asyncio
from collections import deque
from contextlib import asynccontextmanager
from uuid import uuid4
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
import hmac

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from backend.radar import radar_summary
from backend.pump_radar_v2 import evaluate_daily_base_volume

from backend import (
    calibration_lab,
    cryptorank,
    cryptorank_vesting,
    fokker_planck,
    fokker_planck_v2,
    fp_live,
    market_data,
    neuron_core,
    neuron_logistic,
    neuron_memory,
    onset,
    screening,
    screening_v2,
    weight_lab,
)
from backend.market_data import screen_cache
from backend.adaptive_intelligence import memory_store as fp_live_memory_store
from backend.adaptive_intelligence import registry as fp_live_registry
from backend.screening import VERDICT_META, compute_features, enrich_with_ticker
from backend.neuron_core import Neuron, build_dendrites
from backend.neuron_memory import NeuronMemory
from backend.neuron_live import (
    collect_signals as v2_collect_signals,
    decide_with_vetoes as v2_decide_with_vetoes,
    load_active_weights as v2_load_active_weights,
)
from backend.neuron_dashboard import collect_state as v2_collect_state, render as v2_render

load_dotenv()

FRONTEND_BUILD = Path(__file__).resolve().parent.parent / "frontend" / "build"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _app.state.http = httpx.AsyncClient()
    try:
        yield
    finally:
        await _app.state.http.aclose()


# Serverless-safe client accessor. Vercel's Python runtime does not guarantee
# that FastAPI lifespan hooks run on a cold start, so every route must be able
# to fall back to a lazily-created client instead of crashing with
# AttributeError on app.state.http. Locally (uvicorn) the lifespan path wins
# and the lazy path is a no-op.
_HTTP_CLIENT: Optional[httpx.AsyncClient] = None


def _http_client() -> httpx.AsyncClient:
    global _HTTP_CLIENT
    client = getattr(app.state, "http", None) if "app" in globals() else None
    if client is not None:
        return client
    if _HTTP_CLIENT is None:
        _HTTP_CLIENT = httpx.AsyncClient(follow_redirects=True)
    return _HTTP_CLIENT


app = FastAPI(title="Meridian — Crypto Quality Screener", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# In-memory ring buffer of recent calibration runs (per server instance; empty
# after every redeploy — the frontend also persists runs to localStorage).
_CAL_HISTORY: deque[dict[str, Any]] = deque(maxlen=25)


class CalibrateRequest(BaseModel):
    """Request body for /api/calibrate/run and /api/calibrate/sweep."""

    lookbackDays: int = Field(730, ge=150, le=1000, description="Trading days of history to fetch (<= 1000)")
    stepDays: int = Field(7, ge=3, le=28, description="Anchor stride in days")
    label: str = Field("pos", pattern="^(pos|strong)$", description="pos: fwd 30d organic growth > 0 · strong: >= +15%")


def _history_entry(rep: dict[str, Any], req: CalibrateRequest) -> dict[str, Any]:
    v = rep.get("validation", {})
    h = rep.get("currentHeuristic", {})
    return {
        "id": uuid4().hex[:10],
        "ts": rep.get("generatedAt"),
        "label": rep.get("params", {}).get("label"),
        "lookbackDays": rep.get("params", {}).get("lookbackDays"),
        "stepDays": rep.get("params", {}).get("stepDays"),
        "samples": rep.get("samples"),
        "baseRateValidation": rep.get("baseRateValidation"),
        "l2": rep.get("l2"),
        "fitted": {"brier": v.get("brier"), "auc": v.get("auc"), "logloss": v.get("logloss")},
        "heuristic": {"brier": h.get("validationBrier"), "auc": h.get("validationAuc")},
        "verdict": (rep.get("verdict") or {}).get("status"),
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _preferred_source() -> Optional[str]:
    src = os.getenv("SCREEN_SOURCE", "auto").strip().lower()
    if src in {"live", "seed"}:
        return src
    return None


async def _universe_rows(
    client: httpx.AsyncClient,
    limit: int,
    source_pref: Optional[str],
    min_quote_volume: float = 0.0,
) -> dict[str, Any]:
    if source_pref == "seed":
        from backend import sample_data

        rows = sample_data.seed_universe(limit)
        if min_quote_volume > 0:
            rows = [r for r in rows if r["quoteVolume"] >= min_quote_volume]
        return {
            "source": "seed-fallback",
            "live": False,
            "data": rows,
            "universeTotal": len(rows),
            "minQuoteVolume": min_quote_volume,
            "debug": ["SCREEN_SOURCE=seed"],
        }
    uni = await market_data.fetch_universe(client, limit=limit, min_quote_volume=min_quote_volume)
    if source_pref == "live" and not uni.get("live"):
        # Caller explicitly demanded live data and none is reachable
        uni = {
            **uni,
            "warning": "SCREEN_SOURCE=live but all live sources failed. Serving seed data instead.",
        }
    return uni


async def _screen_symbol(
    client: httpx.AsyncClient,
    symbol: str,
    ticker: Optional[dict[str, Any]],
    kline_payload: dict[str, Any],
) -> dict[str, Any]:
    candles = kline_payload["candles"]
    result = compute_features(market_data.closed_candles(candles))
    result = enrich_with_ticker(result, ticker)
    sym_clean = symbol.upper().strip()
    result["symbol"] = sym_clean
    kline_live = bool(kline_payload.get("live"))
    result["sources"] = {
        "market": kline_payload["source"],
        "klines": kline_payload["source"],
        "live": kline_live,
    }
    if kline_payload.get("warning"):
        result["warning"] = kline_payload["warning"]
    if result.get("ok"):
        meta = VERDICT_META.get(result["verdict"], VERDICT_META["NEUTRAL"])
        result["verdictLabel"] = meta["label"]
        result["verdictTone"] = meta["tone"]
    return result


async def _attach_cryptorank(client: httpx.AsyncClient, rows: list[dict[str, Any]]) -> None:
    """Attach CryptoRank profile and unlock context as informational metadata only.

    Unlock availability, size, and timing never modify model features, scores,
    filters, ranking, or verdicts. Missing unlock data also has no scoring effect.
    """
    cr_map = await cryptorank.symbol_map(client)

    unlock_allowed = await cryptorank.plan_allows(client, "upcoming-token-unlocks")
    unlock_map: dict[str, dict[str, Any]] = {}
    if unlock_allowed is not False:
        try:
            unlock_map = await cryptorank.unlocks_by_symbol(client)
        except Exception:  # noqa: BLE001 - optional information must never break screening
            unlock_map = {}

    for r in rows:
        r["cryptorank"] = cryptorank.block_for(r.get("symbol"), cr_map)
        r["unlock"] = cryptorank.unlock_block(r.get("symbol"), unlock_map)
        r.setdefault("sources", {})["cryptorank"] = bool(cr_map)
        r["sources"]["unlock"] = unlock_allowed is not False


# How many volume-qualified pairs to probe for history when we need `limit`
# scorable ones. Coins younger than MIN_HISTORY can't be scored, so a pure
# volume cut would spend slots on rows that come back INSUFFICIENT_DATA.
KLINE_CANDIDATE_MULTIPLIER = int(os.getenv("KLINE_CANDIDATE_MULTIPLIER", "3"))
KLINE_CANDIDATE_CAP = int(os.getenv("KLINE_CANDIDATE_CAP", "60"))


def _candidate_count(limit: int) -> int:
    """Worst case we must probe to fill `limit` scorable slots (bounded)."""
    return max(limit, min(limit * KLINE_CANDIDATE_MULTIPLIER, KLINE_CANDIDATE_CAP))


def _rank_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows.sort(
        key=lambda r: (            VERDICT_META.get(r.get("verdict", "NEUTRAL"), {}).get("rank", 9),
            -(r.get("scores", {}).get("signal") or 0.0),
        )
    )
    return rows


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "service": "meridian-crypto-screen",
        "version": "1.0.0",
        "cryptorank": cryptorank.stats(),
    }


@app.get("/api/markets")
async def markets(limit: int = Query(40, ge=1, le=100)):
    client = _http_client()
    return await _universe_rows(client, limit, _preferred_source())


# ---------------------------------------------------------------------------
# CryptoRank (optional quality/context layer — additive, never fatal)
# ---------------------------------------------------------------------------

@app.get("/api/cryptorank/coins")
async def cryptorank_coins(limit: int = Query(50, ge=1, le=100)):
    client = _http_client()
    result = await cryptorank.list_coins(client, limit=limit)
    if not result.get("ok"):
        raise HTTPException(status_code=503, detail=result)
    return {**result, "creditsUsed": cryptorank.stats()["creditsUsed"]}


@app.get("/api/cryptorank/coin/{coin_id}")
async def cryptorank_coin(coin_id: int):
    client = _http_client()
    result = await cryptorank.coin_profile(client, coin_id)
    if not result.get("ok"):
        raise HTTPException(status_code=503, detail=result)
    return {**result, "creditsUsed": cryptorank.stats()["creditsUsed"]}


@app.get("/api/cryptorank/stats")
async def cryptorank_stats():
    return cryptorank.stats()


@app.get("/api/cryptorank/plan")
async def cryptorank_plan():
    """Free (/v3/status): plan tier, rate limit, credits used, endpoints allowed."""
    client = _http_client()
    return await cryptorank.plan_status(client)


@app.get("/api/cryptorank/unlocks")
async def cryptorank_unlocks(days_ahead: int = Query(30, ge=1, le=365)):
    """Market-wide upcoming token unlocks (Pro tier). 1 credit per page; cached 6h."""
    client = _http_client()
    result = await cryptorank.upcoming_unlocks(client, days_ahead=days_ahead, min_percent_mcap=0.5)
    if not result.get("ok"):
        raise HTTPException(status_code=503, detail=result)
    return result


@app.get("/api/cryptorank/coin/{coin_id}/funding")
async def cryptorank_funding(coin_id: int):
    """Funding rounds + investors for one coin (Pro tier). 1 credit; cached 6h.

    Degrades honestly: plan-denied / missing key / network failure are returned
    as {ok: False, ...} with HTTP 200 so the UI can show a per-block reason
    instead of breaking the token page.
    """
    client = _http_client()
    return await cryptorank.coin_funding(client, coin_id)


@app.get("/api/token-intel/{symbol}")
async def token_intel(symbol: str):
    """One-stop CryptoRank context for the token page: profile + unlock + funding + plan.

    Every sub-block carries its own ok/reason (plan tier is probed via /v3/status,
    so Sandbox keys get explicit 'butuh Pro' notes instead of hard errors).
    """
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Invalid symbol.")
    client = _http_client()
    return await cryptorank.intel_for_symbol(client, sym)


@app.post("/api/calibrate/run")
async def calibrate_run(req: CalibrateRequest):
    """Walk-forward calibration of p^acc on live Binance daily klines.

    Returns the fitted L2-logistic coefficients + Brier/AUC/log-loss vs the
    production heuristic, a reliability table and an explicit lulus/kurang
    verdict. Never mutates production constants.
    """
    client = _http_client()
    rep = await calibration_lab.run_calibration(
        client,
        lookback_days=req.lookbackDays,
        step_days=req.stepDays,
        label=req.label,
    )
    if rep.get("ok"):
        _CAL_HISTORY.append(_history_entry(rep, req))
    return rep


@app.post("/api/calibrate/sweep")
async def calibrate_sweep(req: CalibrateRequest):
    """Fetch once, fit both label variants, rank by validation log-loss.

    Answers "kalau kurang, kalibrasi ulang untuk menemukan rumus yang sesuai":
    returns every candidate with its verdict; nothing is auto-applied.
    """
    client = _http_client()
    rep = await calibration_lab.sweep_calibration(
        client,
        lookback_days=req.lookbackDays,
        step_days=req.stepDays,
    )
    if rep.get("ok") and rep.get("bestLabel"):
        best = next((c for c in rep["candidates"] if c.get("label") == rep["bestLabel"]), None)
        if best:
            synthetic = {
                "generatedAt": rep["generatedAt"],
                "params": {**rep["params"], "label": best["label"]},
                "samples": best.get("samples"),
                "baseRateValidation": None,
                "l2": best.get("l2"),
                "validation": best.get("validation", {}),
                "currentHeuristic": best.get("currentHeuristic", {}),
                "verdict": best.get("verdict", {}),
            }
            _CAL_HISTORY.append(_history_entry(synthetic, req))
    return rep


@app.get("/api/calibrate/formulas")
async def calibrate_formulas():
    """Current p^acc heuristic formula metadata (weights are the live ones)."""
    return calibration_lab.formula_meta()


@app.get("/api/calibrate/history")
async def calibrate_history(limit: int = Query(25, ge=1, le=25)):
    """Recent calibration runs recorded on this instance (newest first).

    Empty after redeploy by design; the frontend also persists runs locally.
    """
    return {
        "ok": True,
        "count": min(limit, len(_CAL_HISTORY)),
        "volatile": True,
        "note": "In-memory per instance; hilang saat redeploy. Frontend menyimpan riwayat di browser (localStorage).",
        "runs": list(_CAL_HISTORY)[::-1][:limit],
    }


# ---------------------------------------------------------------------------
# Pump Radar V2: daily Base Volume anomaly scan (isolated/additive)
# ---------------------------------------------------------------------------

def _closed_daily_candles(candles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only score completed UTC daily candles."""
    now = datetime.now(timezone.utc)
    utc_day_start_ms = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    return [c for c in candles if int(c.get("date") or 0) < utc_day_start_ms]


@app.get("/api/pump-radar/v2/scan")
async def pump_radar_v2_scan(
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=50),
):
    """Scan one page of the complete Binance USD-M USDT perpetual universe.

    The frontend walks pages until nextOffset is null. Batching keeps each
    serverless invocation bounded instead of firing hundreds of kline calls
    in one request.
    """
    client = _http_client()
    try:
        universe = await market_data.fetch_futures_usdt_perpetual_universe(client)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Binance Futures universe unavailable: {exc}")

    rows = universe.get("data") or []
    page = rows[offset:offset + limit]
    semaphore = asyncio.Semaphore(8)

    async def inspect(row: dict[str, Any]) -> dict[str, Any]:
        symbol = row["symbol"]
        async with semaphore:
            try:
                raw = await market_data.fetch_futures_daily_klines(client, symbol, 16)
                candles = _closed_daily_candles(raw)
                result = evaluate_daily_base_volume(candles, symbol=symbol)
                if not result.get("ok"):
                    return {
                        "symbol": symbol,
                        "ok": False,
                        "status": result.get("status"),
                        "bars": result.get("bars", len(candles)),
                        "quoteVolume24h": row.get("quoteVolume"),
                        "priceChange24hPct": row.get("priceChangePercent"),
                    }
                return {
                    **result,
                    "quoteVolume24h": row.get("quoteVolume"),
                    "tickerPriceChange24hPct": row.get("priceChangePercent"),
                }
            except Exception as exc:  # noqa: BLE001 - one pair must not fail the batch
                return {"symbol": symbol, "ok": False, "status": "FETCH_ERROR", "error": str(exc)}

    results = await asyncio.gather(*(inspect(row) for row in page))
    rank = {
        "EXTREME_ANOMALY": 0,
        "STRONG_ANOMALY": 1,
        "ANOMALY": 2,
        "INCREASING": 3,
        "NORMAL": 4,
    }
    results.sort(key=lambda item: (
        rank.get(item.get("category"), 9),
        -(item.get("metrics", {}).get("baseRvolDaily") or 0),
    ))
    next_offset = offset + len(page)
    return {
        "ok": True,
        "source": universe.get("source"),
        "market": "BINANCE_USDM_USDT_PERPETUAL",
        "universeTotal": len(rows),
        "offset": offset,
        "scanned": len(results),
        "nextOffset": next_offset if next_offset < len(rows) else None,
        "results": results,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "note": "Daily signals use the latest fully closed UTC candle. Batch scan is not a background scheduler; the page can refresh the full universe after daily close.",
    }


@app.get("/api/pump-radar/v2/{symbol}")
async def pump_radar_v2_asset(symbol: str):
    """Single-pair inspection using real Binance USD-M Futures daily candles."""
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Invalid symbol.")
    if not sym.endswith("USDT"):
        sym = f"{sym}USDT"
    client = _http_client()
    try:
        raw = await market_data.fetch_futures_daily_klines(client, sym, 16)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Futures candles unavailable: {exc}")
    candles = _closed_daily_candles(raw)
    result = evaluate_daily_base_volume(candles, symbol=sym)
    return {
        **result,
        "source": "binance-usdm-futures",
        "market": "BINANCE_USDM_USDT_PERPETUAL",
        "bars": len(candles),
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/screen")
async def screen(
    limit: int = Query(18, ge=4, le=150),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
    minQuote: Optional[float] = Query(None, ge=0.0, description="Override 24h quote-volume floor (USD)"),
):
    pref = source if source != "auto" else _preferred_source()
    floor = minQuote if minQuote is not None else market_data.DEFAULT_MIN_QUOTE_VOLUME
    cache_key = f"screen:{limit}:{pref or 'auto'}:{floor:.0f}"
    cached = screen_cache.get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    client = _http_client()
    # Probe more volume-qualified pairs than we display, so the ">=61 daily
    # candles" criterion is applied BEFORE the slice. Without this a young coin
    # could occupy a slot and render as INSUFFICIENT_DATA while a scorable coin
    # further down the volume ranking was never fetched.
    candidates = _candidate_count(limit)
    uni = await _universe_rows(client, candidates, pref, floor)
    rows = uni["data"]
    symbols = [r["symbol"] for r in rows]
    tickers = {r["symbol"]: r for r in rows}
    klines = await market_data.gather_klines(client, symbols, 120)

    scored_rows = []
    unscorable = 0
    for sym in symbols:                      # volume order from the exchange
        payload = klines.get(sym)
        if not payload:
            continue
        row = await _screen_symbol(client, sym, tickers.get(sym), payload)
        if row.get("shortHistory") or (not row.get("ok") and row.get("verdict") == "INSUFFICIENT_DATA"):
            unscorable += 1
        scored_rows.append(row)

    # The slice happens here: real, long-enough candles only, in volume order.
    usable_rows = [r for r in scored_rows if r.get("ok")]
    out_rows = (usable_rows or scored_rows)[:limit]

    await _attach_cryptorank(client, out_rows)
    ok_rows = [r for r in out_rows if r.get("ok")]
    _rank_rows(out_rows)

    counts = {v: 0 for v in VERDICT_META}
    for r in out_rows:
        counts[r.get("verdict", "NEUTRAL")] = counts.get(r.get("verdict", "NEUTRAL"), 0) + 1

    signal_scores = [r["scores"]["signal"] for r in ok_rows]
    summary = {
        "universe": len(out_rows),
        "longCandidates": counts.get("LONG", 0),
        "watchlist": counts.get("WATCH", 0),
        "avoid": counts.get("AVOID", 0),
        "noSignal": counts.get("NO_SIGNAL", 0),
        "avgSignal": round(sum(signal_scores) / len(signal_scores), 1) if signal_scores else 0.0,
    }

    klines_total = len(klines)
    klines_live = sum(1 for k in klines.values() if k.get("live"))
    klines_usable = sum(
        1 for k in klines.values() if k.get("live") and not k.get("shortHistory")
    )
    klines_short = sum(1 for k in klines.values() if k.get("shortHistory"))
    # Pairs that pass the volume/stable filters BEFORE any history check.
    volume_qualified = uni.get("universeTotal") or klines_total
    # `live` means: universe is real AND every row we actually show is real and
    # scorable. Unscorable candidates that were skipped are reported separately
    # via criteria.tooShort instead of dragging the whole screen down.
    displayed_scorable = sum(
        1 for r in out_rows if r.get("ok") and (r.get("sources") or {}).get("live")
    )
    live = bool(uni.get("live")) and bool(out_rows) and displayed_scorable == len(out_rows)
    # Surface WHY live failed: merge universe-chain reasons with per-symbol kline
    # reasons (deduped, capped) so the UI can show them instead of hiding them.
    combined_debug = list(uni.get("debug") or [])
    seen_reasons = set(combined_debug)
    for kpayload in klines.values():
        for reason in (kpayload.get("debug") or [])[:3]:
            if reason not in seen_reasons:
                combined_debug.append(reason)
                seen_reasons.add(reason)       
            if len(combined_debug) >= 15:
                break
    result = {
        "ok": True,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "source": uni.get("source"),
        "live": live,
        "liveCoverage": {
            "universeLive": bool(uni.get("live")),
            # Klines answered by a real exchange (even if history is short).
            "klinesLive": klines_live,
            # Klines real AND long enough to be scored by the model.
            "klinesUsable": klines_usable,
            # Real exchanges answered but the coin is too young (real data, not demo).
            "klinesShort": klines_short,
            "klinesTotal": klines_total,
        },
        "criteria": {
            "minQuoteVolume": floor,
            # Pairs passing the volume/stablecoin filters, i.e. the raw pool.
            "universeTotal": volume_qualified,
            "returned": len(out_rows),
            # How many pairs were actually probed for history in this request.
            "examined": klines_total,
            # ... and how many of those carried enough history to be scored.
            "scorable": klines_usable,
            # Probed but too young to score (real data, just not enough of it).
            "tooShort": unscorable,
            "limit": limit,
            # The history criterion is verified for `examined`, not `universeTotal`.
            "filters": ["USDT pair", "bukan stablecoin/fiat", f"volume 24h ≥ ${floor:,.0f}"],
            "historyFilter": f"≥{screening.MIN_HISTORY} candle harian (diperiksa pada {klines_total} pair teratas)",
        },
        "warning": uni.get("warning"),
        "summary": summary,
        "data": out_rows,
        "count": len(out_rows),
        "debug": combined_debug,
        "cryptorank": {
            "configured": cryptorank.cr_configured(),
            "creditsUsed": cryptorank.stats()["creditsUsed"],
            "attached": sum(1 for r in out_rows if r.get("cryptorank")),
            "unlockInfoAttached": sum(1 for r in out_rows if r.get("unlock")),
        },
    }
    screen_cache.set(cache_key, result)
    return result


@app.get("/api/search")
async def search_symbols(
    q: str = Query("", min_length=0, max_length=20, description="Ticker or prefix, e.g. SOL"),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
):
    """Cari pair USDT di SELURUH daftar bursa, bukan hanya yang sudah dimuat.

    Kotak pencarian di Screener dulu hanya menyaring baris yang sudah diambil
    (Top 18), sehingga koin yang ada di Binance tidak bisa ditemukan. Endpoint
    ini membaca satu kali daftar ticker 24h lalu menyaring secara lokal, jadi
    semua pair Binance bisa dicari tanpa perlu memuat candle-nya.
    """
    probe = (q or "").strip()
    if not probe:
        return {"query": q, "matches": [], "universeSize": 0}

    client = _http_client()
    try:
        found = await market_data.search_binance_symbols(client, probe)
    except Exception as exc:  # noqa: BLE001 - search must never 500
        return {
            "query": q,
            "matches": [],
            "universeSize": 0,
            "error": f"Daftar bursa tidak bisa dibaca: {exc}",
            "debug": [f"binance-vision: {exc}"],
        }
    return {"ok": True, **found}


@app.get("/api/screen/{symbol}")
async def screen_symbol(symbol: str, source: str = Query("auto", pattern="^(auto|live|seed)$")):
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Invalid symbol.")

    pref = source if source != "auto" else _preferred_source()
    client = _http_client()
    uni = await _universe_rows(client, 40, pref)
    ticker = next((r for r in uni["data"] if r["symbol"] == sym), None)
    # Binance-only lookup so a real coin is never substituted with seed candles
    # and a misspelled ticker is never analysed as if it existed.
    kline_payload = await market_data.fetch_symbol_klines(client, sym, 120)

    if kline_payload.get("exists") is False:
        raise HTTPException(
            status_code=404,
            detail=f"{sym} tidak terdaftar sebagai pair USDT di Binance.",
        )
    if kline_payload.get("unavailable"):
        raise HTTPException(
            status_code=503,
            detail=(
                "Bursa tidak bisa dihubungi dari server ini, jadi data {sym} belum bisa "
                "dipastikan. Ini bukan berarti koinnya tidak ada — coba lagi sebentar."
            ).format(sym=sym),
        )

    candles = kline_payload.get("candles") or []
    result = await _screen_symbol(client, sym, ticker, kline_payload)
    await _attach_cryptorank(client, [result])

    # Koin ASLI tetapi riwayatnya belum cukup: jangan 404, tampilkan apa adanya.
    if not result.get("ok") and result.get("verdict") == "INSUFFICIENT_DATA":
        result.update({
            "ok": True,
            "symbol": sym,
            "insufficient": True,
            "bars": result.get("bars", len(candles)),
            "minBars": result.get("minBars", screening.MIN_HISTORY),
            "series": [
                {
                    "t": c["date"],
                    "close": c["close"],
                    "baseVolume": c["volume"],
                    "quoteVolume": c["quoteVolume"],
                    "takerBuyRatio": round(
                        (c["takerBuyBase"] / c["volume"]) if c["volume"] > 0 else 0.5, 4
                    ),
                }
                for c in candles[-90:]
            ],
            "marketSource": uni.get("source"),
        })
        return {"ok": True, **result}

    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("reason", f"No data for {sym}."))

    series = [
        {
            "t": c["date"],
            "close": c["close"],
            "baseVolume": c["volume"],
            "quoteVolume": c["quoteVolume"],
            "takerBuyRatio": round(
                (c["takerBuyBase"] / c["volume"]) if c["volume"] > 0 else 0.5, 4
            ),
        }
        for c in candles[-90:]
    ]
    result["series"] = series
    result["marketSource"] = uni.get("source")
    # Lapisan Onset: penanda tampilan saja (tidak memengaruhi skor/verdict) dan tidak
    # boleh menggagalkan screening bila gagal.
    try:
        result["onset"] = onset.evaluate(market_data.closed_candles(candles))
    except Exception as exc:  # noqa: BLE001 - informasi opsional
        result["onset"] = {"ok": False, "state": "UNAVAILABLE", "reason": f"onset gagal: {exc}"}
    return {"ok": True, **result}


# ---------------------------------------------------------------------------
# Fokker–Planck distribution & microstructure lab (isolated, additive)
# ---------------------------------------------------------------------------

class FpSimulateRequest(BaseModel):
    """Request body for POST /api/fokker-planck/simulate."""

    mode: str = Field("orderbook", pattern="^(orderbook|direct)$")
    # Order-book & spoofing mode
    bidDepth: float = Field(100.0, ge=0.0, le=1e12)
    askDepth: float = Field(100.0, ge=0.0, le=1e12)
    takerBuyVol: float = Field(40.0, ge=0.0, le=1e12)
    takerSellVol: float = Field(40.0, ge=0.0, le=1e12)
    canceledBidVol: float = Field(10.0, ge=0.0, le=1e12)
    canceledAskVol: float = Field(10.0, ge=0.0, le=1e12)
    sigmaPerSec: float = Field(0.0007, ge=1e-5, le=0.05)
    horizonSec: float = Field(30.0, ge=1.0, le=600.0)
    tauSpoofSec: float = Field(6.0, ge=1.0, le=120.0)
    midPrice: Optional[float] = Field(None, gt=0.0, le=1e9)
    # Shared zone threshold
    stableBand: float = Field(0.004, ge=0.0005, le=0.50)
    # Direct PDE sandbox mode
    mu: float = Field(-0.02, ge=-2.0, le=2.0)
    diffusion: float = Field(0.0025, ge=1e-7, le=2.0)
    kappa: float = Field(0.05, ge=0.0, le=5.0)
    tailEta: float = Field(0.20, ge=0.0, le=1.5)
    downsideAsym: float = Field(0.25, ge=0.0, le=1.5)
    horizon: float = Field(1.0, ge=0.05, le=120.0)
    naiveP0: float = Field(0.80, ge=0.01, le=0.99)


class FpBacktestRequest(BaseModel):
    """Request body for POST /api/fokker-planck/backtest."""

    horizonDays: int = Field(7, ge=1, le=30)
    stableBand: float = Field(0.05, ge=0.01, le=0.25)
    stepDays: int = Field(7, ge=3, le=21)
    lookbackDays: int = Field(240, ge=100, le=500)
    limit: int = Field(16, ge=4, le=40)
    source: str = Field("auto", pattern="^(auto|live|seed)$")


async def _fp_klines_map(
    client: httpx.AsyncClient,
    symbols: list[str],
    limit: int,
    pref: Optional[str],
) -> dict[str, dict[str, Any]]:
    if pref == "seed":
        from backend import sample_data

        return {
            sym: {
                "source": "seed-fallback",
                "live": False,
                "candles": sample_data.seed_klines(sym, limit),
            }
            for sym in symbols
        }
    return await market_data.gather_klines(client, symbols, limit)


@app.get("/api/fokker-planck/spec")
async def fp_spec():
    """Governing PDE metadata, zone definitions, and microstructure presets."""
    return {"ok": True, **fokker_planck.formula_spec()}


@app.get("/api/fokker-planck/universe")
async def fp_universe(
    limit: int = Query(18, ge=4, le=60),
    horizonDays: float = Query(7.0, ge=1.0, le=60.0),
    stableBand: float = Query(0.05, ge=0.01, le=0.30),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
    minQuote: Optional[float] = Query(None, ge=0.0),
):
    """Run the 1D Fokker–Planck distribution engine across the existing market universe."""
    pref = source if source != "auto" else _preferred_source()
    floor = minQuote if minQuote is not None else market_data.DEFAULT_MIN_QUOTE_VOLUME
    cache_key = f"fp_uni:{limit}:{horizonDays:.2f}:{stableBand:.4f}:{pref or 'auto'}:{floor:.0f}"
    cached = fokker_planck.fp_cache.get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    client = _http_client()
    uni = await _universe_rows(client, limit, pref, floor)
    rows = uni["data"]
    symbols = [r["symbol"] for r in rows]
    tickers = {r["symbol"]: r for r in rows}
    klines = await _fp_klines_map(client, symbols, 120, pref)

    cr_map: dict[str, Any] = {}
    try:
        cr_map = await cryptorank.symbol_map(client)
    except Exception:  # noqa: BLE001 - optional enrichment never blocks 
        cr_map = {}    

    out_rows: list[dict[str, Any]] = []
    for sym in symbols:
        payload = klines.get(sym)
        if not payload:
            continue
        candles = payload.get("candles") or []
        fp_res = fokker_planck.analyze_candles_fp(
            candles,
            horizon_days=horizonDays,
            stable_band=stableBand,
            include_curve=False,
        )
        if not fp_res.get("ok"):
            continue
        screen_res = compute_features(market_data.closed_candles(candles))
        verdict = screen_res.get("verdict", "NEUTRAL") if screen_res.get("ok") else "INSUFFICIENT_DATA"
        v_meta = VERDICT_META.get(verdict, VERDICT_META["NEUTRAL"])
        tk = tickers.get(sym) or {}
        out_rows.append(
            {
                "symbol": sym,
                "baseAsset": sym[:-4] if sym.endswith("USDT") else sym,
                "price": tk.get("lastPrice") or fp_res["price"],
                "priceChange24h": tk.get("priceChangePercent"),
                "quoteVolume24h": tk.get("quoteVolume"),
                "regime": fp_res["regime"],
                "regimeLabel": fp_res["regimeLabel"],
                "regimeTone": fp_res["regimeTone"],
                "regimeRank": fp_res["regimeRank"],
                "metrics": fp_res["metrics"],
                "parameters": fp_res["parameters"],
                "priceBands": fp_res["priceBands"],
                "screening": {
                    "verdict": verdict,
                    "verdictLabel": v_meta["label"],
                    "verdictTone": v_meta["tone"],
                    "signal": round(screen_res.get("scores", {}).get("signal", 0.0), 1)
                    if screen_res.get("ok")
                    else None,
                },
                "cryptorank": cryptorank.block_for(sym, cr_map) if cr_map else None,
                "klineSource": payload.get("source"),
                "live": bool(payload.get("live")),
            }
        )

    out_rows.sort(
        key=lambda r: (
            r["regimeRank"],
            -r["metrics"]["pStable"],
            r["metrics"]["pTailCrash"],
        )
    )

    n_ok = len(out_rows)
    summary = {
        "universe": n_ok,
        "avgPStable": round(sum(r["metrics"]["pStable"] for r in out_rows) / n_ok, 4) if n_ok else 0.0,
        "avgPDownside": round(sum(r["metrics"]["pDownside"] for r in out_rows) / n_ok, 4) if n_ok else 0.0,
        "avgPUpside": round(sum(r["metrics"]["pUpside"] for r in out_rows) / n_ok, 4) if n_ok else 0.0,
        "stableAccumCount": sum(
            1 for r in out_rows if r["regime"] in {"ACCUMULATION_STABLE", "BULLISH_EXPANSION"}
        ),
        "calmCount": sum(1 for r in out_rows if r["regime"] == "SIDEWAYS_CALM"),
        "tailRiskCount": sum(
            1 for r in out_rows if r["regime"] in {"DOWNSIDE_SKEW", "TAIL_CRASH_RISK"}
        ),
        "dispersedCount": sum(1 for r in out_rows if r["regime"] == "HIGH_VOL_DISPERSED"),
    }

    klines_live = sum(1 for k in klines.values() if k.get("live"))
    live_all = bool(uni.get("live")) and klines_live == len(klines) and len(klines) > 0
    result = {
        "ok": True,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "source": uni.get("source"),
        "live": live_all,
        "warning": uni.get("warning"),
        "params": {
            "horizonDays": horizonDays,
            "stableBand": stableBand,
            "minQuoteVolume": floor,
        },
        "summary": summary,
        "count": n_ok,
        "data": out_rows,
    }
    fokker_planck.fp_cache.set(cache_key, result)
    return result


@app.get("/api/fokker-planck/asset/{symbol}")
async def fp_asset(
    symbol: str,
    horizonDays: float = Query(7.0, ge=1.0, le=60.0),
    stableBand: float = Query(0.05, ge=0.01, le=0.30),
    microHorizonSec: float = Query(30.0, ge=5.0, le=300.0),
    microBand: float = Query(0.004, ge=0.0005, le=0.05),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
):
    """Single-asset Fokker–Planck PDF curve, horizon timeline, and order-book spoof snapshot."""
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Simbol tidak valid.")
    if not sym.endswith("USDT") and len(sym) <= 10:
        sym = f"{sym}USDT"

    pref = source if source != "auto" else _preferred_source()
    client = _http_client()
    if pref == "seed":
        from backend import sample_data

        kline_payload = {
            "source": "seed-fallback",
            "live": False,
            "candles": sample_data.seed_klines(sym, 120),
            "warning": "Mode data demo (seed) aktif.",
        }
    else:
        kline_payload = await market_data.fetch_klines(client, sym, 120)

    candles = kline_payload.get("candles") or []
    fp_res = fokker_planck.analyze_candles_fp(
        candles,
        horizon_days=horizonDays,
        stable_band=stableBand,
        include_curve=True,
    )
    if not fp_res.get("ok"):
        raise HTTPException(status_code=404, detail=fp_res.get("reason", f"Data {sym} tidak cukup."))

    micro = await fokker_planck.fetch_microstructure_snapshot(
        client,
        sym,
        fallback_candles=candles,
        horizon_sec=microHorizonSec,
        stable_band=microBand,
        prefer_seed=(pref == "seed"),
    )

    screen_res = compute_features(market_data.closed_candles(candles))
    screening_block: Optional[dict[str, Any]] = None
    if screen_res.get("ok"):
        v = screen_res["verdict"]
        v_meta = VERDICT_META.get(v, VERDICT_META["NEUTRAL"])
        screening_block = {
            "verdict": v,
            "verdictLabel": v_meta["label"],
            "verdictTone": v_meta["tone"],
            "scores": screen_res.get("scores"),
            "probabilities": screen_res.get("probabilities"),
        }

    cr_block = None
    try:
        cr_map = await cryptorank.symbol_map(client)
        if cr_map:
            cr_block = cryptorank.block_for(sym, cr_map)
    except Exception:  # noqa: BLE001
        cr_block = None

    price_series = [
        {
            "t": c["date"],
            "close": c["close"],
            "high": c["high"],
            "low": c["low"],
            "takerBuyShare": round((c["takerBuyBase"] / c["volume"]) if c["volume"] > 0 else 0.5, 4),
        }
        for c in candles[-60:]
    ]

    return {
        "ok": True,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "symbol": sym,
        "baseAsset": sym[:-4] if sym.endswith("USDT") else sym,
        "source": kline_payload.get("source"),
        "live": bool(kline_payload.get("live")),
        "warning": kline_payload.get("warning"),
        "candleAnalysis": fp_res,
        "microstructure": micro,
        "screening": screening_block,
        "cryptorank": cr_block,
        "priceSeries": price_series,
    }


@app.post("/api/fokker-planck/simulate")
async def fp_simulate(req: FpSimulateRequest):
    """Interactive simulation for order-book spoofing scenarios or direct (μ, D, t) inputs."""
    if req.mode == "direct":
        return fokker_planck.simulate_direct_pde(
            mu=req.mu,
            diffusion=req.diffusion,
            kappa=req.kappa,
            tail_eta=req.tailEta,
            downside_asym=req.downsideAsym,
            horizon=req.horizon,
            stable_band=req.stableBand,
            naive_p0=req.naiveP0,
        )
    return fokker_planck.analyze_orderbook_fp(
        bid_depth=req.bidDepth,
        ask_depth=req.askDepth,
        taker_buy_vol=req.takerBuyVol,
        taker_sell_vol=req.takerSellVol,
        canceled_bid_vol=req.canceledBidVol,
        canceled_ask_vol=req.canceledAskVol,
        sigma_per_sec=req.sigmaPerSec,
        horizon_sec=req.horizonSec,
        stable_band=req.stableBand,
        tau_spoof_sec=req.tauSpoofSec,
        mid_price=req.midPrice,
    )


@app.post("/api/fokker-planck/backtest")
async def fp_backtest(req: FpBacktestRequest):
    """Chronological walk-forward validation of Fokker–Planck zone probabilities."""
    pref = req.source if req.source != "auto" else _preferred_source()
    client = _http_client()
    uni = await _universe_rows(client, req.limit, pref, market_data.DEFAULT_MIN_QUOTE_VOLUME)
    symbols = [r["symbol"] for r in uni["data"]]
    klines = await _fp_klines_map(client, symbols, req.lookbackDays, pref)
    candles_by_sym = {s: p["candles"] for s, p in klines.items() if p and p.get("candles")}
    live_count = sum(1 for p in klines.values() if p and p.get("live"))
    is_live = bool(uni.get("live")) and live_count == len(klines) and len(klines) > 0
    return fokker_planck.backtest_candles_fp(
        candles_by_sym,
        horizon_days=req.horizonDays,
        stable_band=req.stableBand,
        step_days=req.stepDays,
        source_label=str(uni.get("source") or "unknown"),
        live=is_live,
    )


# ---------------------------------------------------------------------------
# Fokker–Planck Model v2 & Side-by-Side v1 vs v2 Comparison (strictly isolated;
# v1 module, routes, caches, and UI above remain 100% untouched)
# ---------------------------------------------------------------------------

class FpV2CompareSimRequest(BaseModel):
    """Request body for POST /api/fokker-planck-v2/compare/simulate."""

    bidDepth: float = Field(100.0, ge=0.0, le=1e12)
    askDepth: float = Field(100.0, ge=0.0, le=1e12)    
    farBidDepth: float = Field(0.0, ge=0.0, le=1e12)
    farAskDepth: float = Field(0.0, ge=0.0, le=1e12)
    wallDistancePct: float = Field(0.008, ge=0.003, le=0.05)
    decayLambda: Optional[float] = Field(None, ge=100.0, le=2000.0)
    takerBuyVol: float = Field(40.0, ge=0.0, le=1e12)
    takerSellVol: float = Field(40.0, ge=0.0, le=1e12)
    canceledBidVol: float = Field(10.0, ge=0.0, le=1e12)
    canceledAskVol: float = Field(10.0, ge=0.0, le=1e12)
    rawBidForV1: Optional[float] = Field(None, ge=0.0, le=1e12)
    rawAskForV1: Optional[float] = Field(None, ge=0.0, le=1e12)
    rawCancelBidForV1: Optional[float] = Field(None, ge=0.0, le=1e12)
    rawCancelAskForV1: Optional[float] = Field(None, ge=0.0, le=1e12)
    spreadBps: float = Field(8.0, ge=0.1, le=500.0)
    priceChangeBps: Optional[float] = Field(None, ge=-5000.0, le=5000.0)
    tradeWindowSec: float = Field(15.0, ge=1.0, le=300.0)
    bestBid: Optional[float] = Field(None, gt=0.0, le=1e9)
    bestAsk: Optional[float] = Field(None, gt=0.0, le=1e9)
    bestBidQty: Optional[float] = Field(None, ge=0.0, le=1e12)
    bestAskQty: Optional[float] = Field(None, ge=0.0, le=1e12)
    sigmaPerSec: float = Field(0.0007, ge=1e-5, le=0.05)
    horizonSec: float = Field(30.0, ge=1.0, le=600.0)
    tauSpoofSec: float = Field(6.0, ge=1.0, le=120.0)
    stableBand: float = Field(0.004, ge=0.0005, le=0.50)
    midPrice: Optional[float] = Field(None, gt=0.0, le=1e9)


@app.get("/api/fokker-planck-v2/spec")
async def fp_v2_spec():
    """Model v2 formula translation diff table and v1-vs-v2 scenario presets."""
    return {"ok": True, **fokker_planck_v2.formula_spec_v2()}


@app.get("/api/fokker-planck-v2/compare/universe")
async def fp_v2_compare_universe(
    limit: int = Query(18, ge=4, le=60),
    horizonDays: float = Query(7.0, ge=1.0, le=60.0),
    stableBand: float = Query(0.05, ge=0.01, le=0.30),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
    minQuote: Optional[float] = Query(None, ge=0.0),
):
    """Side-by-side universe scan comparing untouched Model v1 vs 3-Pillar Model v2."""
    pref = source if source != "auto" else _preferred_source()
    floor = minQuote if minQuote is not None else market_data.DEFAULT_MIN_QUOTE_VOLUME
    cache_key = f"fp_v2_cmp_uni:{limit}:{horizonDays:.2f}:{stableBand:.4f}:{pref or 'auto'}:{floor:.0f}"
    cached = fokker_planck_v2.fp_v2_cache.get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    client = _http_client()
    uni = await _universe_rows(client, limit, pref, floor)
    rows = uni["data"]
    symbols = [r["symbol"] for r in rows]
    tickers = {r["symbol"]: r for r in rows}
    klines = await _fp_klines_map(client, symbols, 120, pref)

    out_rows: list[dict[str, Any]] = []
    for sym in symbols:
        payload = klines.get(sym)
        if not payload:
            continue
        candles = payload.get("candles") or []
        cmp_res = fokker_planck_v2.compare_candles_v1_v2(
            candles,
            horizon_days=horizonDays,
            stable_band=stableBand,
            include_curve=False,
        )
        if not cmp_res.get("ok"):
            continue
        r1, r2, cmp_m = cmp_res["v1"], cmp_res["v2"], cmp_res["comparison"]
        tk = tickers.get(sym) or {}
        out_rows.append(
            {
                "symbol": sym,
                "baseAsset": sym[:-4] if sym.endswith("USDT") else sym,
                "price": tk.get("lastPrice") or r2["price"],
                "priceChange24h": tk.get("priceChangePercent"),
                "quoteVolume24h": tk.get("quoteVolume"),
                "v1": {
                    "regime": r1["regime"],
                    "regimeLabel": r1["regimeLabel"],
                    "regimeTone": r1["regimeTone"],
                    "metrics": r1["metrics"],
                    "parameters": r1["parameters"],
                },
                "v2": {
                    "regime": r2["regime"],
                    "regimeLabel": r2["regimeLabel"],
                    "regimeTone": r2["regimeTone"],
                    "metrics": r2["metrics"],
                    "parameters": r2["parameters"],
                },
                "comparison": cmp_m,
            }
        )

    out_rows.sort(
        key=lambda r: (
            0 if r["comparison"]["sameRegime"] else 1,
            -r["comparison"]["pdfOverlap"],
            -r["v2"]["metrics"]["pStable"],
        )
    )

    n_ok = len(out_rows)
    same_reg = sum(1 for r in out_rows if r["comparison"]["sameRegime"])
    strong_cnt = sum(1 for r in out_rows if r["comparison"]["status"] == "SEPAKAT_KUAT")
    dir_cnt = sum(1 for r in out_rows if r["comparison"]["sameDirection"])
    div_cnt = sum(
        1 for r in out_rows if r["comparison"]["status"] in {"DIVERGENSI", "FILTER_V2_AKTIF"}
    )
    summary = {
        "universe": n_ok,
        "sameRegimeCount": same_reg,
        "strongConsensusCount": strong_cnt,
        "sameDirectionCount": dir_cnt,
        "divergenceCount": div_cnt,
        "agreementRate": round(same_reg / n_ok, 4) if n_ok else 0.0,
        "avgOverlap": round(
            sum(r["comparison"]["pdfOverlap"] for r in out_rows) / n_ok, 4
        )
        if n_ok
        else 0.0,
        "avgPStableV1": round(
            sum(r["v1"]["metrics"]["pStable"] for r in out_rows) / n_ok, 4
        )
        if n_ok
        else 0.0,
        "avgPStableV2": round(
            sum(r["v2"]["metrics"]["pStable"] for r in out_rows) / n_ok, 4
        )
        if n_ok
        else 0.0,
    }

    klines_live = sum(1 for k in klines.values() if k.get("live"))
    live_all = bool(uni.get("live")) and klines_live == len(klines) and len(klines) > 0
    result = {
        "ok": True,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "source": uni.get("source"),
        "live": live_all,
        "warning": uni.get("warning"),
        "params": {
            "horizonDays": horizonDays,
            "stableBand": stableBand,
            "minQuoteVolume": floor,
        },
        "summary": summary,
        "count": n_ok,
        "data": out_rows,
    }
    fokker_planck_v2.fp_v2_cache.set(cache_key, result)
    return result


@app.get("/api/fokker-planck-v2/compare/asset/{symbol}")
async def fp_v2_compare_asset(
    symbol: str,
    horizonDays: float = Query(7.0, ge=1.0, le=60.0),
    stableBand: float = Query(0.05, ge=0.01, le=0.30),
    microHorizonSec: float = Query(30.0, ge=5.0, le=300.0),
    microBand: float = Query(0.004, ge=0.0005, le=0.05),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
):
    """Side-by-side single-asset comparison: candle PDF overlay + order-book v1 vs v2."""
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Simbol tidak valid.")
    if not sym.endswith("USDT") and len(sym) <= 10:
        sym = f"{sym}USDT"

    pref = source if source != "auto" else _preferred_source()
    client = _http_client()
    if pref == "seed":
        from backend import sample_data

        kline_payload = {
            "source": "seed-fallback",
            "live": False,
            "candles": sample_data.seed_klines(sym, 120),
            "warning": "Mode data demo (seed) aktif.",
        }
    else:
        kline_payload = await market_data.fetch_klines(client, sym, 120)

    candles = kline_payload.get("candles") or []
    candle_cmp = fokker_planck_v2.compare_candles_v1_v2(
        candles,
        horizon_days=horizonDays,
        stable_band=stableBand,
        include_curve=True,
    )
    if not candle_cmp.get("ok"):
        raise HTTPException(status_code=404, detail=candle_cmp.get("reason", f"Data {sym} tidak cukup."))

    micro_cmp = await fokker_planck_v2.compare_microstructure_snapshot_v1_v2(
        client,
        sym,
        fallback_candles=candles,
        horizon_sec=microHorizonSec,
        stable_band=microBand,
        prefer_seed=(pref == "seed"),
    )

    return {
        "ok": True,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "symbol": sym,
        "baseAsset": sym[:-4] if sym.endswith("USDT") else sym,
        "source": kline_payload.get("source"),
        "live": bool(kline_payload.get("live")),
        "warning": kline_payload.get("warning"),
        "candleCompare": candle_cmp,
        "microCompare": micro_cmp,
    }


@app.post("/api/fokker-planck-v2/compare/simulate")
async def fp_v2_compare_simulate(req: FpV2CompareSimRequest):
    """Side-by-side interactive order-book & anti-spoofing simulation (v1 vs v2)."""
    return fokker_planck_v2.compare_orderbook_v1_v2(
        bid_depth=req.bidDepth,
        ask_depth=req.askDepth,
        far_bid_depth=req.farBidDepth,
        far_ask_depth=req.farAskDepth,
        wall_distance_pct=req.wallDistancePct,
        decay_lambda=req.decayLambda,
        taker_buy_vol=req.takerBuyVol,
        taker_sell_vol=req.takerSellVol,
        canceled_bid_vol=req.canceledBidVol,
        canceled_ask_vol=req.canceledAskVol,
        raw_bid_for_v1=req.rawBidForV1,
        raw_ask_for_v1=req.rawAskForV1,
        raw_cancel_bid_for_v1=req.rawCancelBidForV1,
        raw_cancel_ask_for_v1=req.rawCancelAskForV1,
        spread_bps=req.spreadBps,
        price_change_bps=req.priceChangeBps,
        trade_window_sec=req.tradeWindowSec,
        best_bid=req.bestBid,
        best_ask=req.bestAsk,
        best_bid_qty=req.bestBidQty,
        best_ask_qty=req.bestAskQty,
        sigma_per_sec=req.sigmaPerSec,
        horizon_sec=req.horizonSec,
        tau_spoof_sec=req.tauSpoofSec,
        stable_band=req.stableBand,
        mid_price=req.midPrice,
    )

@app.post("/api/fokker-planck-v2/compare/backtest")
async def fp_v2_compare_backtest(req: FpBacktestRequest):
    """Chronological walk-forward accuracy showdown: untouched v1 vs v2 vs v1∩v2 ensemble."""
    pref = req.source if req.source != "auto" else _preferred_source()
    client = _http_client()
    uni = await _universe_rows(client, req.limit, pref, market_data.DEFAULT_MIN_QUOTE_VOLUME)
    symbols = [r["symbol"] for r in uni["data"]]
    klines = await _fp_klines_map(client, symbols, req.lookbackDays, pref)
    candles_by_sym = {s: p["candles"] for s, p in klines.items() if p and p.get("candles")}
    live_count = sum(1 for p in klines.values() if p and p.get("live"))
    is_live = bool(uni.get("live")) and live_count == len(klines) and len(klines) > 0
    return fokker_planck_v2.compare_backtest_v1_v2(
        candles_by_sym,
        horizon_days=req.horizonDays,
        stable_band=req.stableBand,
        step_days=req.stepDays,
        source_label=str(uni.get("source") or "unknown"),
        live=is_live,
    )


class FpV2IntradayWsRequest(BaseModel):
    """Optional browser-accumulated live WS memory fused into 15m/30m/60m forecast."""

    horizonMin: int = Field(30, ge=5, le=120)
    targetBand: Optional[float] = Field(None, ge=0.001, le=0.10)
    source: str = Field("auto", pattern="^(auto|live|seed)$")
    tfi: float = Field(0.0, ge=-1.0, le=1.0)
    obi: float = Field(0.0, ge=-1.0, le=1.0)
    spoofIndex: float = Field(0.0, ge=0.0, le=1.0)
    absorptionIndex: float = Field(0.0, ge=0.0, le=1.0)
    midPrice: Optional[float] = Field(None, gt=0.0, le=1e9)
    microPrice: Optional[float] = Field(None, gt=0.0, le=1e9)
    accumulatedMin: float = Field(1.0, ge=0.1, le=60.0)


def _clean_intraday_sym(symbol: str) -> str:
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Simbol tidak valid.")
    if not sym.endswith("USDT") and len(sym) <= 10:
        sym = f"{sym}USDT"
    return sym


@app.get("/api/fokker-planck-v2/intraday/{symbol}")
async def fp_v2_intraday_get(
    symbol: str,
    horizonMin: int = Query(30, ge=5, le=120),
    targetBand: Optional[float] = Query(None, ge=0.001, le=0.10),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
):
    """Intraday 15m/30m/60m Fokker–Planck directional forecast + walk-forward win-rate."""
    sym = _clean_intraday_sym(symbol)
    pref = source if source != "auto" else _preferred_source()
    band_key = f"{targetBand:.5f}" if targetBand is not None else "auto"
    cache_key = f"fp_v2_intra:{sym}:{horizonMin}:{band_key}:{pref or 'auto'}"
    cached = fokker_planck_v2.INTRADAY_CACHE.get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    client = _http_client()
    res = await fokker_planck_v2.build_intraday_forecast_bundle(
        client,
        sym,
        horizon_min=horizonMin,
        target_band=targetBand,
        prefer_seed=(pref == "seed"),
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("reason", "Data intraday tidak cukup."))
    payload = {"generatedAt": datetime.now(timezone.utc).isoformat(), **res}
    fokker_planck_v2.INTRADAY_CACHE.set(cache_key, payload)
    return payload


@app.post("/api/fokker-planck-v2/intraday/{symbol}")
async def fp_v2_intraday_post(symbol: str, req: FpV2IntradayWsRequest):
    """Intraday 15m/30m/60m forecast enriched with rolling multi-minute browser WS memory."""
    sym = _clean_intraday_sym(symbol)
    pref = req.source if req.source != "auto" else _preferred_source()
    client = _http_client()
    res = await fokker_planck_v2.build_intraday_forecast_bundle(
        client,
        sym,
        horizon_min=req.horizonMin,
        target_band=req.targetBand,
        prefer_seed=(pref == "seed"),
        ws_override={
            "tfi": req.tfi,
            "obi": req.obi,
            "spoofIndex": req.spoofIndex,
            "absorptionIndex": req.absorptionIndex,
            "midPrice": req.midPrice,
            "microPrice": req.microPrice,
            "accumulatedMin": req.accumulatedMin,
        },
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("reason", "Data intraday tidak cukup."))
    return {"generatedAt": datetime.now(timezone.utc).isoformat(), **res}


# ---------------------------------------------------------------------------
# Isolated FP Live (5 · 15 · 30 · 60 Min) Multi-Timescale & Order-Book Walls
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# FP Live Adaptive Intelligence memory — service-role Supabase persistence
# ---------------------------------------------------------------------------

@app.get("/api/fp-live/memory/status")
async def fp_live_memory_status(symbol: str = Query("BTCUSDT", min_length=3, max_length=20)):
    if not fp_live_memory_store.is_configured():
        return {"ok": True, "configured": False, "live": False, "reason": "supabase_not_configured"}
    try:
        return await fp_live_memory_store.status(_http_client(), symbol.upper())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"FP Live memory unavailable: {exc}")


@app.get("/api/fp-live/memory/journal")
async def fp_live_memory_journal(
    symbol: str = Query("BTCUSDT", min_length=3, max_length=20),
    limit: int = Query(50, ge=1, le=200),
):
    if not fp_live_memory_store.is_configured():
        return {"ok": True, "configured": False, "rows": []}
    try:
        rows = await fp_live_memory_store.journal(_http_client(), symbol.upper(), limit)
        return {"ok": True, "configured": True, "rows": rows}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"FP Live memory journal unavailable: {exc}")


@app.post("/api/fp-live/memory/calibrate")
async def fp_live_memory_calibrate(
    request: Request,
    symbol: str = Query("BTCUSDT", min_length=5, max_length=20),
    horizonMin: int = Query(30, ge=5, le=60),
    minSamples: int = Query(100, ge=100, le=500),
):
    """Authenticated causal replay. Stores the best candidate as inactive only."""
    secret = os.getenv("FP_LIVE_CALIBRATION_SECRET")
    supplied = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(supplied, f"Bearer {secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized calibration request.")
    if not fp_live_memory_store.is_configured():
        raise HTTPException(status_code=503, detail="Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    if horizonMin not in (5, 15, 30, 60):
        raise HTTPException(status_code=400, detail="horizonMin must be 5, 15, 30, or 60.")
    try:
        from backend.adaptive_intelligence import replay as fp_live_replay
        from backend.adaptive_intelligence.contract import calibration_checksum

        result = await fp_live_replay.run_calibration_replay(
            _http_client(), symbol=symbol.upper(),
            horizon_min=horizonMin, min_samples=minSamples,
        )
        accepted = next(
            (item for item in result.get("candidates", [])
             if item.get("status") == "candidate"),
            None,
        )
        if accepted:
            payload = {
                "contract_version": 1,
                "calibration_id": f"candidate-{symbol.upper()}-{horizonMin}-{uuid4().hex[:12]}",
                "version": f"replay-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
                "status": "candidate",
                "asset": symbol.upper(),
                "horizon_min": horizonMin,
                "regime": "any",
                "parameters": accepted["parameters"],
                "validation": {
                    "baselineTrainBrier": result.get("baselineTrainBrier"),
                    "baselineHoldoutBrier": result.get("baselineHoldoutBrier"),
                    "candidateTrainBrier": accepted.get("trainBrier"),
                    "candidateHoldoutBrier": accepted.get("holdoutBrier"),
                    "trainSamples": accepted.get("trainSamples"),
                    "holdoutSamples": accepted.get("holdoutSamples"),
                    "beatsBaselineTrain": accepted.get("beatsBaselineTrain"),
                    "beatsBaselineHoldout": accepted.get("beatsBaselineHoldout"),
                    "dataSource": result.get("dataSource"),
                    "replayMethod": result.get("replayMethod"),
                },
            }
            payload["checksum"] = calibration_checksum(payload)
            result["storedCandidate"] = await fp_live_registry.store_candidate(
                _http_client(), payload
            )
            result["promotion"] = "manual_approval_required"
        else:
            result["storedCandidate"] = None
            result["promotion"] = "no_candidate_passed_both_train_and_holdout"
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"FP Live calibration replay failed: {exc}")


@app.post("/api/fp-live/memory/approve/{calibration_id}")
async def fp_live_memory_approve(calibration_id: str, request: Request):
    """Explicit admin-only approval; atomically replaces the active context."""
    secret = os.getenv("FP_LIVE_CALIBRATION_ADMIN_SECRET")
    supplied = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(supplied, f"Bearer {secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized calibration approval.")
    if not fp_live_memory_store.is_configured():
        raise HTTPException(status_code=503, detail="Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    try:
        approved = await fp_live_registry.approve_candidate(_http_client(), calibration_id)
        return {"ok": True, "approved": approved}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"FP Live approval failed: {exc}")


@app.get("/api/fp-live/memory/cron")
async def fp_live_memory_cron(request: Request):
    """Authenticated Vercel Cron: capture BTC 5/15/30/60m predictions and mature outcomes."""
    secret = os.getenv("FP_LIVE_MEMORY_CRON_SECRET") or os.getenv("CRON_SECRET")
    supplied = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(supplied, f"Bearer {secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized cron request.")
    if not fp_live_memory_store.is_configured():
        raise HTTPException(status_code=503, detail="Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    try:
        return await fp_live_memory_store.record_cycle(_http_client(), "BTCUSDT")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"FP Live memory cycle failed: {exc}")


@app.get("/api/fp-live/memory/calibration/status")
async def fp_live_memory_calibration_status():
    """Read-only progress for the resumable Neuron calibration worker."""
    try:
        from backend.adaptive_intelligence.worker import worker_status
        return await worker_status(_http_client())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neuron calibration status unavailable: {exc}")


@app.get("/api/fp-live/memory/worker")
async def fp_live_memory_worker(request: Request):
    """One bounded Neuron worker step, authenticated for Supabase pg_cron."""
    secret = os.getenv("FP_LIVE_MEMORY_CRON_SECRET") or os.getenv("CRON_SECRET")
    supplied = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(supplied, f"Bearer {secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized Neuron worker request.")
    if not fp_live_memory_store.is_configured():
        raise HTTPException(status_code=503, detail="Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    try:
        from backend.adaptive_intelligence.worker import run_worker_step
        return await run_worker_step(_http_client())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neuron worker step failed: {exc}")


@app.get("/api/fp-live/{symbol}")
async def fp_live_get(
    symbol: str,
    horizonMin: int = Query(30, ge=5, le=120),
    targetBand: Optional[float] = Query(None, ge=0.001, le=0.10),
    source: str = Query("auto", pattern="^(auto|live|seed)$"),
):
    """Upgraded FP Live 5–60m forecast: 1m+5m CVD, VR filter, absorbing PDE, walls & narrative."""
    sym = _clean_intraday_sym(symbol)
    pref = source if source != "auto" else _preferred_source()
    client = _http_client()
    calibration = await fp_live_registry.load_active_calibration(
        client, symbol=sym, horizon_min=horizonMin
    )
    cal_version = (calibration or {}).get("version", "baseline")
    band_key = f"{targetBand:.5f}" if targetBand is not None else "auto"
    cache_key = f"fplive:{sym}:{horizonMin}:{band_key}:{pref or 'auto'}:{cal_version}"
    cached = fp_live.FP_LIVE_CACHE.get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    res = await fp_live.build_fp_live_bundle(
        client,
        sym,
        horizon_min=horizonMin,
        target_band=targetBand,
        prefer_seed=(pref == "seed"),
        calibration=calibration,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("reason", "Data FP Live tidak cukup."))
    payload = {"generatedAt": datetime.now(timezone.utc).isoformat(), **res}
    fp_live.FP_LIVE_CACHE.set(cache_key, payload)
    return payload


@app.post("/api/fp-live/{symbol}")
async def fp_live_post(symbol: str, req: FpV2IntradayWsRequest):
    """FP Live 5–60m forecast fused with rolling multi-minute browser WS accumulator."""
    sym = _clean_intraday_sym(symbol)
    pref = req.source if req.source != "auto" else _preferred_source()
    client = _http_client()
    calibration = await fp_live_registry.load_active_calibration(
        client, symbol=sym, horizon_min=req.horizonMin
    )
    res = await fp_live.build_fp_live_bundle(
        client,
        sym,
        horizon_min=req.horizonMin,
        target_band=req.targetBand,
        prefer_seed=(pref == "seed"),
        calibration=calibration,
        ws_override={
            "tfi": req.tfi,
            "obi": req.obi,
            "spoofIndex": req.spoofIndex,
            "absorptionIndex": req.absorptionIndex,
            "midPrice": req.midPrice,
            "microPrice": req.microPrice,
            "accumulatedMin": req.accumulatedMin,
        },
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("reason", "Data FP Live tidak cukup."))
    return {"generatedAt": datetime.now(timezone.utc).isoformat(), **res}


# ---------------------------------------------------------------------------
# Screener v2 + Neuron + Tokenomics (integrasi repo `meri`, pola STATELESS)
# ---------------------------------------------------------------------------
# Desain dari Backend/Server.py (Flask) diadaptasi ke FastAPI. Neuron & memory
# state disimpan CLIENT (localStorage) dan dikirim ulang di body setiap request
# — server Vercel ephemeral tidak menyimpan state antar-request. Semua modul
# neuron_* / weight_lab / screening_v2 murni komputasi, tanpa I/O.

async def _btc_regime(client: httpx.AsyncClient) -> float:
    """FIX #7 screening_v2: regime = sat(return 30d BTC). Netral 0.0 saat gagal."""
    try:
        payload = await market_data.fetch_symbol_klines(client, "BTCUSDT", 40)
        closes = [c["close"] for c in payload.get("candles") or []]
        if len(closes) >= 31 and closes[-31] > 0:
            r = closes[-1] / closes[-31] - 1.0
            return r / (1.0 + abs(r))  # sat -> [-1, 1]
    except Exception:  # noqa: BLE001 — regime gagal = netral, bukan error
        pass
    return 0.0


async def _screen_v2_result(client: httpx.AsyncClient, symbol: str) -> dict[str, Any]:
    """Candle -> compute_features_v2 (screening_v2) dengan regime BTC."""
    payload = await market_data.fetch_symbol_klines(client, symbol, 120)
    if payload.get("exists") is False:
        raise HTTPException(status_code=404, detail=f"{symbol} tidak terdaftar sebagai pair USDT di Binance.")
    if payload.get("unavailable"):
        raise HTTPException(status_code=503, detail="Bursa tidak bisa dihubungi dari server ini — coba lagi sebentar.")
    regime = await _btc_regime(client)
    result = screening_v2.compute_features_v2(
        market_data.closed_candles(payload.get("candles") or []), regime=regime)
    result["symbol"] = symbol.upper().strip()
    result["sources"] = {"market": payload.get("source"), "klines": payload.get("source"),
                         "live": bool(payload.get("live"))}
    return result


class NeuronPredictRequest(BaseModel):
    """Body stateless: client kirim state-nya sendiri; server balas state terbaru."""
    symbol: Optional[str] = Field(None, description="Bare/pair symbol, mis. BTCUSDT")
    dendrites: Optional[dict[str, float]] = None
    neuronState: Optional[dict[str, Any]] = None
    memoryState: Optional[dict[str, Any]] = None


class NeuronCloseRequest(BaseModel):
    episode: dict[str, Any]
    realizedReturn: float
    neuronState: Optional[dict[str, Any]] = None
    memoryState: Optional[dict[str, Any]] = None


class NeuronRefitRequest(BaseModel):
    memoryState: dict[str, Any]
    neuronState: Optional[dict[str, Any]] = None


class NeuronValidateRequest(BaseModel):
    memoryState: dict[str, Any]
    neuronState: Optional[dict[str, Any]] = None
    candidateWeights: Optional[dict[str, float]] = None
    baselineWeights: Optional[dict[str, float]] = None


class NeuronStatsRequest(BaseModel):
    memoryState: Optional[dict[str, Any]] = None


@app.get("/api/screen-v2/spec")
async def screen_v2_spec():
    """Metadata rumus v2: peta 7 fix + bobot provisional + aturan adopsi."""
    return screening_v2.formula_spec_v2()


@app.get("/api/screen-v2/{symbol}")
async def screen_v2(symbol: str):
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Invalid symbol.")
    client = _http_client()
    result = await _screen_v2_result(client, sym)
    result["verdictLabel"] = VERDICT_META.get(result.get("verdict", "NEUTRAL"), VERDICT_META["NEUTRAL"])["label"]
    result["verdictTone"] = VERDICT_META.get(result.get("verdict", "NEUTRAL"), VERDICT_META["NEUTRAL"])["tone"]
    await _attach_cryptorank(client, [result])
    return result


@app.post("/api/neuron/predict")
async def neuron_predict(req: NeuronPredictRequest):
    """Prediksi neuron tunggal + catat episode. Prioritas dendrites client >
    hitung screen dari symbol > dendrite netral. State dikembalikan untuk
    disimpan ulang client (Vercel-safe, serverless stateless)."""
    neuron = Neuron.from_dict(req.neuronState)
    memory = NeuronMemory.from_dict(req.memoryState)

    screen = None
    dendrites = req.dendrites
    client = _http_client()
    if not dendrites and req.symbol:
        sym = req.symbol.upper().strip()
        if not sym.isalnum() or len(sym) > 20:
            raise HTTPException(status_code=400, detail="Invalid symbol.")
        screen = await _screen_v2_result(client, sym)
        dendrites = build_dendrites(screen=screen)
    dendrites = dendrites or {}

    pred = neuron.predict(dendrites)
    ep = memory.record_episode(req.symbol or "?", dendrites, pred["y"], pred["verdict"])

    v2_out = None
    if req.symbol:
        sym = req.symbol.upper().strip()
        try:
            sigs = v2_collect_signals(sym)
            w_v2, w_ver = v2_load_active_weights()
            fd = v2_decide_with_vetoes(sym, sigs, w_v2)
            v2_out = {
                "signals": sigs,
                "p_fused": fd.d.p_fused,
                "sat": fd.d.sat,
                "score": fd.d.score,
                "direction": fd.d.direction,
                "trade": fd.trade,
                "size_frac": fd.size_frac,
                "vetoes": fd.vetoes,
                "used_sources": fd.d.used_sources,
                "reasons": fd.reasons,
                "weights_ver": w_ver,
            }
        except Exception:
            v2_out = None

    return {
        "ok": True,
        "prediction": pred,
        "episode": ep,
        "trust": memory.pattern_trust(dendrites),
        "screen": screen,
        "v2": v2_out,
        "neuronState": neuron.to_dict(),
        "memoryState": memory.to_dict(),
    }


@app.get("/api/v2/predict/{symbol}")
async def v2_predict_symbol(symbol: str):
    """Meridian v2: 5 sinyal (fp, trend, micro, mem, log) + fusion + veto."""
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Invalid symbol.")
    sigs = v2_collect_signals(sym)
    w_v2, w_ver = v2_load_active_weights()
    fd = v2_decide_with_vetoes(sym, sigs, w_v2)
    return {
        "ok": True,
        "symbol": sym,
        "signals": sigs,
        "p_fused": fd.d.p_fused,
        "sat": fd.d.sat,
        "score": fd.d.score,
        "direction": fd.d.direction,
        "trade": fd.trade,
        "size_frac": fd.size_frac,
        "vetoes": fd.vetoes,
        "used_sources": fd.d.used_sources,
        "reasons": fd.reasons,
        "weights_ver": w_ver,
    }


@app.get("/api/v2/dashboard")
async def v2_dashboard(fmt: str = "json"):
    """Meridian v2: state saraf lengkap sebagai JSON atau frame teks (?fmt=text)."""
    st = v2_collect_state()
    if fmt == "text":
        return PlainTextResponse(v2_render(st, 0))
    return st


@app.post("/api/neuron/episode/close")
async def neuron_episode_close(req: NeuronCloseRequest):
    """Tutup episode + belajar online (RMSProp + surprise gate) saat outcome datang."""
    ep_in = req.episode or {}
    if not ep_in.get("id"):
        raise HTTPException(status_code=400, detail="body wajib: {episode: {id, dendrites, ...}, realizedReturn}")
    memory = NeuronMemory.from_dict(req.memoryState)
    try:
        ep = memory.close_episode(str(ep_in["id"]), float(req.realizedReturn))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    learn, neuron_state = None, None
    if req.neuronState is not None and ep_in.get("dendrites"):
        neuron = Neuron.from_dict(req.neuronState)
        learn = neuron.update(ep_in["dendrites"], float(req.realizedReturn))
        neuron_state = neuron.to_dict()

    return {
        "ok": True, "episode": ep, "learning": learn,
        "stats": memory.stats(),
        "neuronState": neuron_state,
        "memoryState": memory.to_dict(),
    }


@app.post("/api/neuron/refit")
async def neuron_refit(req: NeuronRefitRequest):
    """Guru offline: refit bobot dari episode CLOSED. Hasil = USULAN
    ACCEPT/REJECT — TIDAK otomatis dipasang (keputusan di weight_lab)."""
    memory = NeuronMemory.from_dict(req.memoryState)
    neuron = Neuron.from_dict(req.neuronState)
    proposal = neuron_logistic.propose(neuron.weights, memory.closed_episodes())
    return {"ok": True, "proposal": proposal}


@app.post("/api/neuron/validate")
async def neuron_validate(req: NeuronValidateRequest):
    """Weight lab: gerbang Brier/AUC/precision + gerbang relatif vs baseline.
    ACCEPT tetap PROVISIONAL — wajib monitoring live."""
    memory = NeuronMemory.from_dict(req.memoryState)
    candidate = req.candidateWeights or Neuron.from_dict(req.neuronState).weights
    # NB: `episodes` adalah ATRIBUT list di NeuronMemory (bukan method) —
    # weight_lab._build_data menyaring CLOSED sendiri. Bug ini ikut dari
    # Backend/Server.py repo meri (memory.episodes() -> TypeError).
    result = weight_lab.evaluate(candidate, memory.episodes, baseline_weights=req.baselineWeights)
    return {"ok": True, "evaluation": result}


@app.post("/api/neuron/stats")
async def neuron_stats(req: NeuronStatsRequest):
    """Statistik hippocampus + cortex pattern trust (stateless)."""
    memory = NeuronMemory.from_dict(req.memoryState)
    return {"ok": True, "stats": memory.stats(), "trustedPatterns": memory.trusted_patterns()}


@app.get("/api/tokenomics/{symbol}")
async def tokenomics(symbol: str):
    """Layer tokenomics CryptoRank v2 (repo `meri`): identitas + supply +
    unlock/locked/alokasi vesting. TANPA fallback palsu — gagal = jujur."""
    sym = symbol.upper().strip()
    if not sym.isalnum() or len(sym) > 20:
        raise HTTPException(status_code=400, detail="Invalid symbol.")
    client = _http_client()
    bundle = await cryptorank_vesting.fetch_tokenomics_bundle(client, sym)
    return bundle




# ---------------------------------------------------------------------------
# Neuron Live Core — persistent BTCUSDT 5m prediction journal + audit
# ---------------------------------------------------------------------------
from backend import neuron_live_store

@app.get("/api/neuron/live/status")
async def neuron_live_status():
    if not neuron_live_store.is_configured():
        return {"ok": True, "configured": False, "live": False, "cronReady": bool(os.getenv("NEURON_CRON_SECRET") or os.getenv("CRON_SECRET"))}
    try:
        return await neuron_live_store.status(_http_client())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neuron storage unavailable: {exc}")

@app.get("/api/neuron/live/journal")
async def neuron_live_journal(limit: int = Query(40, ge=1, le=100)):
    if not neuron_live_store.is_configured():
        return {"ok": True, "configured": False, "rows": []}
    try:
        return {"ok": True, "configured": True, "rows": await neuron_live_store.journal(_http_client(), limit)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neuron journal unavailable: {exc}")

@app.get("/api/neuron/live/audit")
async def neuron_live_audit():
    if not neuron_live_store.is_configured():
        return {"ok": True, "configured": False, "metrics": {"samples": 0}}
    try:
        return await neuron_live_store.audit(_http_client())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neuron audit unavailable: {exc}")

@app.get("/api/neuron/cron")
async def neuron_live_cron(request: Request):
    """Vercel Cron entry. Requires NEURON_CRON_SECRET (or CRON_SECRET)."""
    secret = os.getenv("NEURON_CRON_SECRET") or os.getenv("CRON_SECRET")
    supplied = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(supplied, f"Bearer {secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized cron request.")
    if not neuron_live_store.is_configured():
        raise HTTPException(status_code=503, detail="Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    try:
        return await neuron_live_store.run_cycle(_http_client())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Neuron cycle failed: {exc}")

# Radar route must be registered before the catch-all SPA fallback.
@app.get("/api/radar/{symbol}")
def get_radar(symbol: str):
    try:
        return radar_summary(symbol.upper())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# Static frontend (local preview / non-Vercel serving). Registered last so
# /api/* always wins.
# ---------------------------------------------------------------------------

if FRONTEND_BUILD.is_dir():
    assets_dir = FRONTEND_BUILD / "static"
    if assets_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(assets_dir)), name="static")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        candidate = (FRONTEND_BUILD / full_path).resolve()
        if full_path and candidate.is_file() and str(candidate).startswith(str(FRONTEND_BUILD.resolve())):
            return FileResponse(str(candidate))
        return FileResponse(str(FRONTEND_BUILD / "index.html"))
