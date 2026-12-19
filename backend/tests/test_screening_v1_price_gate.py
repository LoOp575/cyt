"""Gerbang LONG V1: harga turun tidak menambah lead/gap dan sell-dominant menolak LONG."""
import random

from backend import screening

DAY = 86_400_000


def _mk(n=150, seed=1, price_drift=0.0, vol_drift=0.012, buy=0.5):
    rng = random.Random(seed)
    price, volume, rows = 100.0, 10_000.0, []
    for i in range(n):
        price = max(1.0, price * (1.0 + price_drift + rng.gauss(0, 0.025)))
        volume = max(100.0, volume * (1.0 + vol_drift + rng.gauss(0, 0.09)))
        rows.append({
            "date": i * DAY, "open": price * 0.99, "high": price * 1.01,
            "low": price * 0.98, "close": price, "volume": volume,
            "quoteVolume": volume * price, "trades": volume / 3,
            "takerBuyBase": volume * buy, "takerBuyQuote": volume * buy * price,
        })
    return rows


def test_falling_price_never_long():
    result = screening.compute_features(_mk(price_drift=-0.012, buy=0.47))
    assert result["ok"]
    assert result["verdict"] != "LONG"
    assert result["filters"]["priceDowntrend"]


def test_sell_dominant_never_long():
    result = screening.compute_features(_mk(price_drift=0.01, buy=0.46))
    assert result["ok"]
    assert result["verdict"] != "LONG"
    assert result["filters"]["sellDominant"]


def test_falling_price_does_not_add_lead_bonus():
    flat = screening.compute_features(_mk(seed=3, price_drift=0.0))
    down = screening.compute_features(_mk(seed=3, price_drift=-0.02))
    assert flat["ok"] and down["ok"]
    assert down["features"]["leadVsPrice"] <= down["features"]["gOrganic"] + 1e-12
    assert flat["features"]["leadVsPrice"] <= flat["features"]["gOrganic"] + 1e-12
