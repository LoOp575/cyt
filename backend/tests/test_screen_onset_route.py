"""Route /api/screen/{symbol}: candle belum tutup tidak dihitung, blok onset & diagnostik ada.

Data = 90 candle ACEUSDT asli (fixture). Tanggalnya digeser agar candle terakhir
selalu menjadi candle UTC hari ini (yang belum tutup), supaya tes tidak bergantung tanggal.
"""
import asyncio
import json
import time
from pathlib import Path

import httpx

from backend.market_data import DAY_MS, screen_cache
from backend.server import app

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ace_series_2026-12-02.json"
SYMBOL = "ACEUSDT"


def _rows():
    candles = json.loads(FIXTURE.read_text())["candles"]
    today_ms = int(time.time() // 86400) * DAY_MS
    n = len(candles)
    return [
        {**c, "date": today_ms - (n - 1 - i) * DAY_MS}  # candle terakhir = hari UTC ini (belum tutup)
        for i, c in enumerate(candles)
    ]


def _klines(rows):
    return [
        [r["date"], str(r["close"]), str(r["close"]), str(r["close"]), str(r["close"]),
         str(r["volume"]), r["date"] + DAY_MS - 1, str(r["quoteVolume"]), 1000,
         str(r["takerBuyBase"]), "0"]
        for r in rows
    ]


class _Exchange(httpx.AsyncBaseTransport):
    def __init__(self, rows):
        self.rows = rows

    async def handle_async_request(self, request):
        if "ticker" in request.url.path:
            return httpx.Response(200, json=[{
                "symbol": SYMBOL, "lastPrice": "0.0875", "priceChangePercent": "1.0",
                "highPrice": "0.09", "lowPrice": "0.08", "volume": "1000", "quoteVolume": "50000000"}])
        return httpx.Response(200, json=_klines(self.rows))


def _get(path, rows):
    screen_cache._store.clear()

    async def go():
        async with app.router.lifespan_context(app):
            app.state.http = httpx.AsyncClient(transport=_Exchange(rows))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                r = await c.get(path)
                return r.status_code, r.json()

    return asyncio.run(go())


def test_screen_excludes_open_candle_from_scoring_and_adds_onset():
    rows = _rows()
    code, body = _get(f"/api/screen/{SYMBOL}", rows)
    assert code == 200 and body["ok"]

    # skor dihitung dari 89 candle tertutup: window cur = closed[-30:], prev = closed[-60:-30]
    closed = rows[:-1]
    cur = sum(r["volume"] for r in closed[-30:])
    prev = sum(r["volume"] for r in closed[-60:-30])
    assert abs(body["features"]["gOrganic"] - (cur / prev - 1)) < 1e-9

    # grafik tetap menampilkan seluruh 90 candle (termasuk yang berjalan)
    assert len(body["series"]) == 90

    on = body["onset"]
    assert on["ok"] and on["asOf"] == closed[-1]["date"]   # onset berhenti di candle tertutup terakhir
    assert any(m["state"] == "EARLY" for m in on["markers"])

    diag = body["diagnostics"]
    assert set(diag) >= {"gOrganic", "gOrganicRobust", "topDayShare30", "spikeDriven"}


def test_onset_and_diagnostics_do_not_change_verdict_or_scores():
    """Diagnostik informasional: verdict/skor sama dengan hasil compute_features langsung."""
    from backend import market_data, screening

    rows = _rows()
    code, body = _get(f"/api/screen/{SYMBOL}", rows)
    direct = screening.compute_features(market_data.closed_candles(
        [{"date": r["date"], "open": r["close"], "high": r["close"], "low": r["close"],
          "close": r["close"], "volume": r["volume"], "quoteVolume": r["quoteVolume"],
          "trades": 1000.0, "takerBuyBase": r["takerBuyBase"], "takerBuyQuote": 0.0} for r in rows]))
    assert body["verdict"] == direct["verdict"]
    assert body["scores"]["signal"] == direct["scores"]["signal"]
    assert body["scores"]["pAcceleration"] == direct["scores"]["pAcceleration"]