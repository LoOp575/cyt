"""Onset layer — kapan aktivitas volume tidak biasa MULAI, dan ke arah mana.

Melengkapi chart "volume vs taker buy" yang melihat permintaan organik, tapi
tidak menjawab *kapan* kenaikan dimulai. Skor Screener membandingkan window 30
hari vs 30 hari sebelumnya, sehingga lonjakan 3-4 hari baru tampak berhari-hari
kemudian. Modul ini bekerja per hari pada candle TERTUTUP.

Murni komputasi, tanpa I/O, deterministik, tanpa lookahead (hasil hari i hanya
memakai data sampai hari i). Tidak dipakai oleh skor, filter, verdict, maupun
neuron — hanya penanda tampilan. Semua ambang bersifat heuristik awal dan belum
tervalidasi; lihat scripts/backtest_onset.py.

Status harian:
  QUIET       volume normal
  EARLY       volume tidak biasa, arah tidak dominan jual, harga belum menembus VWAP-20
  CONFIRMED   volume tidak biasa, arah tidak dominan jual, harga di atas VWAP-20 dan naik 3 hari
  DISTRIBUSI  volume tidak biasa, taker buy < 0.45 (dominan jual)
  FADING      volume sudah normal lagi, tapi ada lonjakan dalam 5 hari terakhir

Pemicu volume (candle tertutup i):
  RVOL20 = volume_i / rata-rata volume 20 hari SEBELUM i (tidak memuat i)
  pemicu = RVOL20 >= 2.0  ATAU  (>= 2 dari 3 hari terakhir punya RVOL >= 1.5)

Hysteresis: status tampilan berganti hanya bila status mentah yang sama muncul
2 hari berturut-turut. Penanda di chart diberi tanggal hari PERTAMA dari
rentetan itu, jadi keterlambatan hysteresis tidak menggeser tanggal onset.

Dibuat sebagai lapisan terpisah; Pump Radar V2 dan radar.py tidak diubah.
Self-test:  python3 backend/onset.py
"""
from __future__ import annotations

from statistics import mean
from typing import Any, Optional

ONSET_VERSION = "onset-1.0-provisional"

BASE_DAYS = 20          # baseline = rata-rata volume 20 hari sebelum hari yang dinilai
SPIKE_RVOL = 2.0        # pemicu tunggal
CLUSTER_RVOL = 1.5      # pemicu cluster: RVOL >= 1.5 ...
CLUSTER_MIN = 2         # ... pada minimal 2 dari
CLUSTER_WINDOW = 3      # ... 3 hari terakhir
SELL_BELOW = 0.45       # taker buy 3 hari (berbobot volume) di bawah ini = dominan jual
FADE_DAYS = 5           # FADING bila ada pemicu dalam N hari terakhir
VWAP_WINDOW = 20
CONFIRM_DAYS = 2        # hysteresis: status mentah harus sama N hari berturut-turut

FIRST_INDEX = BASE_DAYS + CLUSTER_WINDOW - 1   # indeks pertama yang bisa dinilai penuh (22)
MIN_BARS = 30

DAY_MS = 86_400_000
ACTIVE = ("EARLY", "CONFIRMED", "DISTRIBUSI", "FADING")
MARKED = ("EARLY", "CONFIRMED", "DISTRIBUSI")

THRESHOLDS = {
    "baseDays": BASE_DAYS, "spikeRvol": SPIKE_RVOL, "clusterRvol": CLUSTER_RVOL,
    "clusterMin": CLUSTER_MIN, "clusterWindow": CLUSTER_WINDOW, "sellBelow": SELL_BELOW,
    "fadeDays": FADE_DAYS, "vwapWindow": VWAP_WINDOW, "confirmDays": CONFIRM_DAYS,
}


def _num(c: dict[str, Any], key: str, default: float = 0.0) -> float:
    try:
        v = float(c.get(key))
        return v if v == v else default  # NaN -> default
    except (TypeError, ValueError):
        return default


def _typical(c: dict[str, Any]) -> float:
    close = _num(c, "close")
    hi, lo = c.get("high"), c.get("low")
    if hi is None or lo is None:
        return close  # fixture/series tanpa high/low: pakai close
    return (_num(c, "high", close) + _num(c, "low", close) + close) / 3.0


def _closed(candles: list[dict[str, Any]], now_ms: Optional[float]) -> list[dict[str, Any]]:
    if now_ms is None:
        return list(candles)
    return [c for c in candles if int(c.get("date") or 0) + DAY_MS <= now_ms]


def _raw_days(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Status mentah + metrik per hari untuk indeks FIRST_INDEX..n-1."""
    n = len(bars)
    V = [_num(c, "volume") for c in bars]
    TB = [_num(c, "takerBuyBase") for c in bars]
    C = [_num(c, "close") for c in bars]
    rvol: list[Optional[float]] = [None] * n
    for j in range(BASE_DAYS, n):
        base = mean(V[j - BASE_DAYS:j])
        rvol[j] = (V[j] / base) if base > 0 else None

    out: list[dict[str, Any]] = []
    trig_seen: list[bool] = [False] * n
    for i in range(FIRST_INDEX, n):
        r = rvol[i]
        hits = sum(1 for j in range(i - CLUSTER_WINDOW + 1, i + 1)
                   if rvol[j] is not None and rvol[j] >= CLUSTER_RVOL)
        strong = sum(1 for j in range(i - CLUSTER_WINDOW + 1, i + 1)
                     if rvol[j] is not None and rvol[j] >= SPIKE_RVOL)
        trig = (r is not None and r >= SPIKE_RVOL) or hits >= CLUSTER_MIN
        trig_seen[i] = trig

        v3 = sum(V[i - 2:i + 1])
        buy3 = (sum(TB[i - 2:i + 1]) / v3) if v3 > 0 else 0.5
        vb = sum(V[i - BASE_DAYS - 2:i - 2])
        buy_base = (sum(TB[i - BASE_DAYS - 2:i - 2]) / vb) if vb > 0 else None
        ret3 = (C[i] / C[i - 3] - 1.0) if C[i - 3] > 0 else 0.0
        seg = bars[i - VWAP_WINDOW + 1:i + 1]
        den = sum(V[i - VWAP_WINDOW + 1:i + 1])
        vwap = (sum(_typical(c) * _num(c, "volume") for c in seg) / den) if den > 0 else C[i]
        vwap_dist = (C[i] / vwap - 1.0) if vwap > 0 else 0.0

        if trig:
            if buy3 < SELL_BELOW:
                state = "DISTRIBUSI"
            elif C[i] > vwap and ret3 > 0:
                state = "CONFIRMED"
            else:
                state = "EARLY"
        elif any(trig_seen[k] for k in range(max(FIRST_INDEX, i - FADE_DAYS), i)):
            state = "FADING"
        else:
            state = "QUIET"

        out.append({
            "i": i, "date": bars[i].get("date"), "raw": state, "trigger": trig,
            "rvol20": r, "hits3": hits, "buyShare3": buy3, "buyShareBase": buy_base,
            "ret3": ret3, "closeVsVwap20": vwap_dist,
            # SUSTAINED = >= 2 dari 3 hari terakhir benar-benar di atas ambang lonjakan (2x);
            # satu hari ekstrem dengan hari sebelumnya hanya sedikit naik tetap SINGLE_DAY.
            "pattern": (("SUSTAINED" if strong >= CLUSTER_MIN else "SINGLE_DAY") if trig else None),
        })
    return out


def _timeline(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Garis waktu harian: status mentah + status stabil (hysteresis)."""
    days = _raw_days(bars)
    prev_stable: Optional[str] = None
    for k, d in enumerate(days):
        if k == 0:
            stable = d["raw"]
        elif k + 1 >= CONFIRM_DAYS and all(days[k - m]["raw"] == d["raw"] for m in range(CONFIRM_DAYS)):
            stable = d["raw"]
        else:
            stable = prev_stable  # type: ignore[assignment]
        d["state"] = stable
        prev_stable = stable
    return days


def timeline(candles: list[dict[str, Any]], now_ms: Optional[float] = None) -> list[dict[str, Any]]:
    """Versi ringkas untuk backtest: [{t, raw, state, rvol20, buyShare3, ...}]."""
    bars = sorted(_closed(candles, now_ms), key=lambda c: int(c.get("date") or 0))
    if len(bars) < MIN_BARS:
        return []
    return [{"t": d["date"], "raw": d["raw"], "state": d["state"], "trigger": d["trigger"],
             "rvol20": d["rvol20"], "buyShare3": d["buyShare3"], "ret3": d["ret3"],
             "pattern": d["pattern"]} for d in _timeline(bars)]


def _markers(days: list[dict[str, Any]]) -> list[dict[str, Any]]:
    marks = []
    for k in range(1, len(days)):
        cur, prev = days[k]["state"], days[k - 1]["state"]
        if cur != prev and cur in MARKED:
            marks.append({
                "t": days[k - 1]["date"] if CONFIRM_DAYS >= 2 else days[k]["date"],
                "stableSince": days[k]["date"],
                "state": cur,
            })
    return marks


def evaluate(candles: list[dict[str, Any]], now_ms: Optional[float] = None) -> dict[str, Any]:
    """Status onset terbaru + penanda tanggal untuk chart.

    `candles`: dict harian {date(ms buka), close, volume, takerBuyBase, [high, low]}.
    Beri `now_ms` agar candle hari berjalan dibuang; atau kirim hanya candle tertutup.
    """
    bars = sorted(_closed(candles, now_ms), key=lambda c: int(c.get("date") or 0))
    if len(bars) < MIN_BARS:
        return {"ok": False, "model": ONSET_VERSION, "state": "INSUFFICIENT_DATA",
                "bars": len(bars), "minBars": MIN_BARS,
                "reason": f"Butuh minimal {MIN_BARS} candle harian tertutup, dapat {len(bars)}."}

    days = _timeline(bars)
    last = days[-1]
    marks = _markers(days)

    since: Optional[int] = None
    if last["state"] in ACTIVE:
        k = len(days) - 1
        while k > 0 and days[k - 1]["state"] in ACTIVE:
            k -= 1
        start_date = days[k]["date"]
        in_run = [m for m in marks if days[0]["date"] <= m["t"] <= last["date"]
                  and m["t"] >= (days[k - 1]["date"] if k > 0 else days[0]["date"])]
        since = in_run[0]["t"] if in_run else start_date

    last_trig = next((d["date"] for d in reversed(days) if d["trigger"]), None)
    return {
        "ok": True,
        "model": ONSET_VERSION,
        "asOf": last["date"],
        "bars": len(bars),
        "state": last["state"],
        "rawState": last["raw"],
        "since": since,
        "lastTriggerAt": last_trig,
        "pattern": last["pattern"],
        "metrics": {
            "rvol20": last["rvol20"],
            "hits3": last["hits3"],
            "buyShare3": last["buyShare3"],
            "buyShareBase": last["buyShareBase"],
            "ret3": last["ret3"],
            "closeVsVwap20": last["closeVsVwap20"],
        },
        "markers": marks,
        "thresholds": THRESHOLDS,
        "note": ("Penanda aktivitas volume tidak biasa pada candle harian tertutup — bukan bukti "
                 "akumulasi dan bukan sinyal beli. Ambang heuristik, belum tervalidasi."),
    }


# ---------------------------------------------------------------------------
# Self-test
# ---------------------------------------------------------------------------

def _synthetic(n: int = 60) -> list[dict[str, Any]]:
    bars = []
    price = 1.0
    for i in range(n):
        vol, buy, drift = 100.0, 0.5, 0.0
        if 40 <= i <= 42:          # lonjakan bertahan 3 hari, arah netral, harga mulai naik
            vol, drift = 450.0, 0.02
        bars.append({"date": 1_700_000_000_000 + i * DAY_MS, "close": price * (1 + drift),
                     "volume": vol, "takerBuyBase": vol * buy})
        price *= 1 + drift
    return bars


if __name__ == "__main__":
    bars = _synthetic()
    res = evaluate(bars[:39])
    assert res["ok"] and res["state"] == "QUIET", res["state"]
    tl = _timeline(bars)
    by_i = {d["i"]: d for d in tl}
    assert by_i[40]["raw"] in ("EARLY", "CONFIRMED") and by_i[40]["pattern"] == "SINGLE_DAY"
    assert by_i[41]["pattern"] == "SUSTAINED"
    # tanpa lookahead: memotong data di hari k tidak mengubah status hari k
    for k in (30, 40, 41, 45, 55):
        assert _timeline(bars[:k + 1])[-1]["state"] == by_i[k]["state"], k
    res = evaluate(bars)
    assert res["markers"], "harus ada penanda"
    assert res["markers"][0]["t"] == bars[40]["date"], "tanggal onset = hari pertama lonjakan"
    assert evaluate(bars[:10])["state"] == "INSUFFICIENT_DATA"
    print("onset self-test OK:", res["state"], "since", res["since"])