"""Gerbang LONG V2: harga jatuh tidak menambah lead/gap dan sell-dominant menolak LONG."""
import random

import pytest

from backend import screening_v2

DAY = 86_400_000


def _mk(n=150, seed=1, price_drift=0.0, vol_drift=0.012, buy=0.5, bounce=False):
    rng = random.Random(seed)
    price, volume, rows = 100.0, 10_000.0, []
    for i in range(n):
        drift = 0.04 if bounce and i >= n - 3 else price_drift
        price = max(1.0, price * (1.0 + drift + rng.gauss(0, 0.025)))
        volume = max(100.0, volume * (1.0 + vol_drift + rng.gauss(0, 0.09)))
        rows.append({
            "date": i * DAY, "open": price * 0.99, "high": price * 1.01,
            "low": price * 0.98, "close": price, "volume": volume,
            "quoteVolume": volume * price, "trades": volume / 3,
            "takerBuyBase": volume * buy, "takerBuyQuote": volume * buy * price,
        })
    return rows


@pytest.mark.parametrize("seed", range(60))
def test_falling_price_never_long(seed):
    result = screening_v2.compute_features_v2(
        _mk(seed=seed, price_drift=-0.012, buy=0.47, bounce=True)
    )
    assert result["ok"]
    assert result["verdict"] != "LONG"
    assert result["filters"]["priceDowntrend"]


@pytest.mark.parametrize("seed", range(60))
def test_sell_dominant_never_long(seed):
    result = screening_v2.compute_features_v2(
        _mk(seed=seed, price_drift=0.01, buy=0.46)
    )
    assert result["ok"]
    assert result["verdict"] != "LONG"
    assert result["filters"]["sellDominant"]


def test_falling_price_does_not_add_lead_bonus():
    flat = screening_v2.compute_features_v2(_mk(seed=3, price_drift=0.0))
    down = screening_v2.compute_features_v2(_mk(seed=3, price_drift=-0.02))
    assert flat["ok"] and down["ok"]
    assert down["features"]["leadVsPrice"] <= down["features"]["gOrganic"] + 1e-12
    assert flat["features"]["leadVsPrice"] <= flat["features"]["gOrganic"] + 1e-12


def test_healthy_uptrend_still_reaches_long():
    closes = [100.0 + i * 0.04 for i in range(120)]
    volumes = [1000.0] * 90 + [1500.0] * 30
    rows = []
    for i, (close, volume) in enumerate(zip(closes, volumes)):
        prev = closes[i - 1] if i else close
        buy = volume * 0.55
        rows.append({
            "date": f"d{i:03d}", "open": prev, "high": max(prev, close) * 1.001,
            "low": min(prev, close) * 0.999, "close": close, "volume": volume,
            "quoteVolume": volume * close, "trades": int(volume * 0.5) + 1,
            "takerBuyBase": buy, "takerBuyQuote": buy * close,
        })
    result = screening_v2.compute_features_v2(rows)
    assert result["ok"]
    assert result["verdict"] == "LONG"
