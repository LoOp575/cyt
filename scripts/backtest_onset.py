#!/usr/bin/env python3
"""Backtest lapisan Onset (backend/onset.py) pada banyak koin.

Pertanyaan yang dijawab: setelah status EARLY / CONFIRMED / DISTRIBUSI muncul,
apakah return maju 3/7/14 hari berbeda dari hari acak pada koin yang sama?

Jalankan DI KOMPUTERMU (butuh akses ke data-api.binance.vision):
    python3 scripts/backtest_onset.py --top 150
    python3 scripts/backtest_onset.py --symbols ACEUSDT,SEIUSDT,WIFUSDT
Uji offline (tanpa jaringan):
    python3 scripts/backtest_onset.py --fixture backend/tests/fixtures/ace_series_2026-12-02.json
    python3 scripts/backtest_onset.py --selftest

Aturan anti-lookahead:
  * Entry = close hari status menjadi STABIL (`stableSince`, hysteresis 2 hari),
    BUKAN hari lonjakan pertama — status baru diketahui pada hari itu.
  * Hanya candle tertutup (candle UTC berjalan dibuang).
  * Event pada koin yang sama dipisah minimal --gap hari (default 10) agar tidak
    saling tumpang tindih / berkorelasi.
Kelemahan yang diketahui (jangan diabaikan):
  * Survivorship bias: hanya koin yang MASIH listing sekarang. Koin yang mati tidak ada.
  * Return maju antar-koin berkorelasi (pasar naik/turun bersamaan) -> n efektif < n.
  * Tanpa biaya trading/slippage. Lonjakan sering terjadi di koin kecil dengan spread besar.
  * Ambang onset diset sebelum backtest ini; jangan di-tune di data yang sama lalu
    mengklaim hasilnya valid (pisahkan periode in-sample dan out-of-sample).
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from statistics import mean, median

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import onset  # noqa: E402

BASE = "https://data-api.binance.vision/api/v3"
HORIZONS = (3, 7, 14)
MIN_EVENTS = 30  # di bawah ini hasil ditandai "tidak cukup data"
SKIP_BASES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "AEUR", "USDE", "BUSD", "PAXG", "XUSD", "USD1"}


def _get(path: str, params: dict | None = None):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": "cyt-onset-backtest"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def top_symbols(n: int) -> list[str]:
    rows = _get("/ticker/24hr")
    out = []
    for r in rows:
        s = r.get("symbol", "")
        if not s.endswith("USDT"):
            continue
        base = s[:-4]
        if base in SKIP_BASES or base.endswith(("UP", "DOWN", "BULL", "BEAR")):
            continue
        out.append((float(r.get("quoteVolume") or 0.0), s))
    out.sort(reverse=True)
    return [s for _, s in out[:n]]


def fetch_candles(symbol: str, limit: int = 1000) -> list[dict]:
    rows = _get("/klines", {"symbol": symbol, "interval": "1d", "limit": limit})
    return [{
        "date": int(k[0]), "open": float(k[1]), "high": float(k[2]), "low": float(k[3]),
        "close": float(k[4]), "volume": float(k[5]), "quoteVolume": float(k[7]),
        "takerBuyBase": float(k[9]),
    } for k in rows]


def events_for(candles: list[dict], gap: int):
    """-> (events, baseline_idx, bars) untuk satu koin. events: dict(state, pattern, entry_i)."""
    bars = sorted(onset._closed(candles, time.time() * 1000), key=lambda c: int(c["date"]))
    if len(bars) < onset.MIN_BARS + max(HORIZONS):
        return [], [], bars
    idx = {b["date"]: i for i, b in enumerate(bars)}
    tl = {d["t"]: d for d in onset.timeline(bars)}
    res = onset.evaluate(bars)
    events, last_entry = [], -10**9
    for m in res["markers"]:
        e = idx.get(m["stableSince"])
        if e is None or e - last_entry < gap:
            continue
        last_entry = e
        day = tl.get(m["t"], {})
        events.append({"state": m["state"], "pattern": day.get("pattern"), "entry_i": e})
    base_idx = list(range(onset.FIRST_INDEX, len(bars)))
    return events, base_idx, bars


def fwd(bars: list[dict], i: int, h: int):
    if i + h >= len(bars) or bars[i]["close"] <= 0:
        return None
    return bars[i + h]["close"] / bars[i]["close"] - 1.0


def summarize(rets: list[float]) -> dict:
    if not rets:
        return {"n": 0}
    return {"n": len(rets), "median": median(rets), "mean": mean(rets),
            "pos": sum(1 for r in rets if r > 0) / len(rets)}


def run(universe: dict[str, list[dict]], gap: int) -> dict:
    groups: dict[str, dict[int, list[float]]] = {}
    base: dict[int, list[float]] = {h: [] for h in HORIZONS}
    used = 0
    for sym, candles in universe.items():
        events, base_idx, bars = events_for(candles, gap)
        if not bars or not base_idx:
            continue
        used += 1
        for h in HORIZONS:
            base[h] += [r for r in (fwd(bars, i, h) for i in base_idx) if r is not None]
        for ev in events:
            keys = [ev["state"], f'{ev["state"]}/{ev["pattern"]}' if ev["pattern"] else None]
            for k in keys:
                if not k:
                    continue
                g = groups.setdefault(k, {h: [] for h in HORIZONS})
                for h in HORIZONS:
                    r = fwd(bars, ev["entry_i"], h)
                    if r is not None:
                        g[h].append(r)
    return {"symbols": used, "baseline": {h: summarize(base[h]) for h in HORIZONS},
            "groups": {k: {h: summarize(v[h]) for h in HORIZONS} for k, v in sorted(groups.items())}}


def report(out: dict) -> str:
    L = [f"Koin dipakai: {out['symbols']}  |  Entry = close hari status stabil  |  Horizon hari: {HORIZONS}", ""]
    b = out["baseline"]
    L.append("BASELINE (semua hari pada koin yang sama)")
    L.append("  " + "   ".join(f"{h}d: med {b[h].get('median', 0)*100:+.1f}% pos {b[h].get('pos', 0)*100:.0f}% (n={b[h]['n']})" for h in HORIZONS))
    L.append("")
    L.append(f"{'kelompok':<24}{'n':>5}  " + "  ".join(f"{h}d med / Δbase / pos" .rjust(26) for h in HORIZONS))
    for k, g in out["groups"].items():
        n = g[HORIZONS[0]].get("n", 0)
        cells = []
        for h in HORIZONS:
            s = g[h]
            if s["n"] == 0:
                cells.append("-".rjust(26)); continue
            d = (s["median"] - b[h].get("median", 0)) * 100
            cells.append(f"{s['median']*100:+6.1f}% / {d:+6.1f}pp / {s['pos']*100:3.0f}%".rjust(26))
        flag = "  <-- n kecil, jangan dipercaya" if n < MIN_EVENTS else ""
        L.append(f"{k:<24}{n:>5}  " + "  ".join(cells) + flag)
    L += ["", "Δbase = median kelompok dikurangi median baseline (poin persen). Bukan bukti kausal;",
          "lihat daftar kelemahan di docstring skrip ini (survivorship, korelasi antar-koin, tanpa biaya)."]
    return "\n".join(L)


def _synthetic_universe(n_sym: int = 8, n: int = 420) -> dict[str, list[dict]]:
    rnd = random.Random(1)
    uni = {}
    day = onset.DAY_MS
    t0 = int(time.time() * 1000) - (n + 2) * day
    t0 -= t0 % day
    for s in range(n_sym):
        p, bars = 1.0, []
        for i in range(n):
            v, buy = rnd.uniform(80, 120), rnd.uniform(0.46, 0.54)
            if rnd.random() < 0.04:
                v *= rnd.uniform(3, 8)
            r = rnd.gauss(0, 0.03)  # acak murni: tidak boleh ada "edge" yang ditemukan
            p *= 1 + r
            bars.append({"date": t0 + i * day, "open": p, "high": p * 1.01, "low": p * 0.99, "close": p,
                         "volume": v, "quoteVolume": v * p, "takerBuyBase": v * buy})
        uni[f"SYN{s}USDT"] = bars
    return uni


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top", type=int, default=100, help="ambil N koin USDT dengan volume 24h terbesar")
    ap.add_argument("--symbols", help="daftar koin dipisah koma (menimpa --top)")
    ap.add_argument("--fixture", help="JSON fixture repo (offline), format {candles:[...]}")
    ap.add_argument("--gap", type=int, default=10, help="jarak minimal antar-event pada koin yang sama (hari)")
    ap.add_argument("--json", help="simpan hasil mentah ke file JSON")
    ap.add_argument("--selftest", action="store_true", help="jalankan pada data acak (tidak boleh menemukan edge besar)")
    a = ap.parse_args()

    if a.selftest:
        uni = _synthetic_universe()
    elif a.fixture:
        d = json.loads(Path(a.fixture).read_text())
        uni = {d.get("symbol", "FIXTURE"): d["candles"]}
    else:
        syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else top_symbols(a.top)
        uni = {}
        for i, s in enumerate(syms, 1):
            try:
                uni[s] = fetch_candles(s)
            except Exception as exc:  # noqa: BLE001
                print(f"[lewati] {s}: {exc}", file=sys.stderr)
            if i % 10 == 0:
                print(f"  diambil {i}/{len(syms)}", file=sys.stderr)
            time.sleep(0.15)
    out = run(uni, a.gap)
    print(report(out))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())