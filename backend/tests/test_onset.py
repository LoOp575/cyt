"""Tes lapisan Onset (murni komputasi) + helper candle tertutup + diagnostik spike.

Fixture ACEUSDT = 90 candle harian ASLI (series /api/screen/ACEUSDT, diambil
2026-12-02 ~04:41 UTC). Candle terakhir (2 Des) belum tutup saat itu.
"""
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend import market_data, onset, volume_robust  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ace_series_2026-12-02.json"
NOW_MS = dt.datetime(2026, 12, 2, 4, 41, tzinfo=dt.timezone.utc).timestamp() * 1000


def _ms(y, m, d):
    return int(dt.datetime(y, m, d, tzinfo=dt.timezone.utc).timestamp() * 1000)


def _ace():
    return json.loads(FIXTURE.read_text())["candles"]


def _flat(n=60, vol=100.0, buy=0.5):
    return [{"date": 1_700_000_000_000 + i * onset.DAY_MS, "close": 1.0,
             "volume": vol, "takerBuyBase": vol * buy} for i in range(n)]


# ---------------------------------------------------------------- closed candles

def test_closed_candles_drops_only_running_day():
    day = market_data.DAY_MS
    now = 10 * day + 5_000
    cs = [{"date": 8 * day}, {"date": 9 * day}, {"date": 10 * day}]
    out = market_data.closed_candles(cs, now_ms=now)
    assert [c["date"] for c in out] == [8 * day, 9 * day]
    assert len(cs) == 3  # input tidak diubah


def test_fixture_last_candle_is_open_at_fetch_time():
    cs = _ace()
    assert len(cs) == 90
    closed = market_data.closed_candles(cs, now_ms=NOW_MS)
    assert len(closed) == 89
    assert closed[-1]["date"] == _ms(2026, 12, 1)


# ---------------------------------------------------------------- onset: sintetis

def test_quiet_market_stays_quiet():
    res = onset.evaluate(_flat())
    assert res["ok"] and res["state"] == "QUIET" and res["markers"] == []


def test_insufficient_history():
    res = onset.evaluate(_flat(10))
    assert res["ok"] is False and res["state"] == "INSUFFICIENT_DATA"


def test_sell_dominant_spike_is_distribution_not_onset():
    bars = _flat(60)
    for i in (40, 41, 42):
        bars[i]["volume"] = 500.0
        bars[i]["takerBuyBase"] = 500.0 * 0.30
    res = onset.evaluate(bars)
    assert [m["state"] for m in res["markers"]] == ["DISTRIBUSI"]


def test_marker_date_is_first_spike_day_despite_hysteresis():
    bars = _flat(60)
    for i in (40, 41, 42):
        bars[i]["volume"] = 450.0
    res = onset.evaluate(bars)
    first = res["markers"][0]
    assert first["t"] == bars[40]["date"]
    assert first["stableSince"] == bars[41]["date"]  # hysteresis 2 hari


def test_no_lookahead_on_synthetic():
    bars = _flat(60)
    for i in (40, 41, 42):
        bars[i]["volume"] = 450.0
    full = {d["i"]: d["state"] for d in onset._timeline(bars)}
    for k in range(30, 60, 3):
        assert onset._timeline(bars[:k + 1])[-1]["state"] == full[k], k


def test_baseline_excludes_the_evaluated_day():
    bars = _flat(40)
    bars[39]["volume"] = 300.0
    d = onset._timeline(bars)[-1]
    assert abs(d["rvol20"] - 3.0) < 1e-9  # 300 / rata-rata 20 hari sebelumnya (100), bukan memuat dirinya


# ---------------------------------------------------------------- onset: ACE asli

def test_ace_real_episodes():
    res = onset.evaluate(_ace(), now_ms=NOW_MS)
    assert res["ok"] and res["asOf"] == _ms(2026, 12, 1)  # candle 2 Des tidak ikut
    marks = {(m["state"], m["t"]) for m in res["markers"]}
    assert ("DISTRIBUSI", _ms(2026, 10, 5)) in marks   # taker buy ~0,28 pada lonjakan 5 Okt
    assert ("EARLY", _ms(2026, 11, 22)) in marks       # 219,5M, ~59x baseline 20 hari
    assert ("CONFIRMED", _ms(2026, 11, 27)) in marks


def test_ace_spike_day_vs_sustained_pattern():
    by_t = {d["t"]: d for d in onset.timeline(_ace(), now_ms=NOW_MS)}
    assert by_t[_ms(2026, 11, 22)]["pattern"] == "SINGLE_DAY"
    assert by_t[_ms(2026, 11, 23)]["pattern"] == "SUSTAINED"
    assert by_t[_ms(2026, 11, 22)]["rvol20"] > 50


def test_ace_hysteresis_reduces_flicker():
    tl = onset.timeline(_ace(), now_ms=NOW_MS)
    raw_changes = sum(1 for a, b in zip(tl, tl[1:]) if a["raw"] != b["raw"])
    stable_changes = sum(1 for a, b in zip(tl, tl[1:]) if a["state"] != b["state"])
    assert stable_changes < raw_changes


def test_ace_no_lookahead():
    cs = market_data.closed_candles(_ace(), now_ms=NOW_MS)
    full = {d["t"]: d["state"] for d in onset.timeline(cs)}
    for k in range(40, len(cs), 7):
        assert onset.timeline(cs[:k + 1])[-1]["state"] == full[cs[k]["date"]], k


# ---------------------------------------------------------------- volume_robust

def test_spike_driven_when_single_day_carries_growth():
    prev = [10.0] * 30
    cur = [8.0] * 29 + [300.0]
    d = volume_robust.spike_diagnostics(cur, prev)
    assert d["gOrganic"] > 0 and d["gOrganicRobust"] <= 0 and d["spikeDriven"] is True


def test_not_spike_driven_for_gradual_growth():
    prev = [10.0] * 30
    cur = [14.0] * 30
    d = volume_robust.spike_diagnostics(cur, prev)
    assert d["spikeDriven"] is False and d["gOrganicRobust"] > 0.3


def test_ace_organic_growth_is_one_day():
    vols = [c["volume"] for c in _ace()]
    d = volume_robust.spike_diagnostics(vols[-30:], vols[-60:-30])  # window persis seperti yang dihitung server
    assert abs(d["gOrganic"] - 0.19106) < 1e-3                       # cocok dengan gOrganic dari server
    assert d["spikeDriven"] is True
    assert d["topDayShare30"] > 0.25