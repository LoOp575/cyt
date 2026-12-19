#!/usr/bin/env python3
"""Bandingkan screening_v2 pada data sama: baseline branch vs branch yang diperbaiki.

Pemakaian:
  python3 scripts/compare_long_gate.py
  python3 scripts/compare_long_gate.py data.json
  python3 scripts/compare_long_gate.py data.json --base-ref main

JSON dapat berupa list candle atau object {"candles": [...]}.
"""
import argparse
import collections
import importlib.util
import json
import pathlib
import random
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend import screening_v2 as NEW  # noqa: E402

DAY = 86_400_000


def load_baseline(ref):
    source = subprocess.check_output(
        ["git", "show", f"{ref}:backend/screening_v2.py"], cwd=ROOT, text=True
    )
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cyt-screen-old-"))
    module_path = tmp / "screening_v2_old.py"
    module_path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("backend.screening_v2_old", module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_candles(n, seed, price_drift, vol_drift, buy, spike=False, bounce=False):
    rng = random.Random(seed)
    price, volume, rows = 100.0, 10_000.0, []
    for i in range(n):
        drift = 0.04 if bounce and i >= n - 3 else price_drift
        price = max(1.0, price * (1.0 + drift + rng.gauss(0, 0.025)))
        volume = max(100.0, volume * (1.0 + vol_drift + rng.gauss(0, 0.09)))
        v = volume * (4 if spike and i in (n - 5, n - 20, n - 40) else 1)
        taker = max(0.0, min(1.0, buy + rng.gauss(0, 0.03)))
        rows.append({
            "date": i * DAY, "open": price * 0.99, "high": price * 1.01,
            "low": price * 0.98, "close": price, "volume": v,
            "quoteVolume": v * price, "trades": v / 3,
            "takerBuyBase": v * taker, "takerBuyQuote": v * taker * price,
        })
    return rows


CASES = {
    "A harga jatuh + volume naik + taker-buy 0.47": dict(
        price_drift=-0.012, vol_drift=0.012, buy=0.47, spike=True, bounce=True
    ),
    "B uptrend sehat + volume naik + taker-buy 0.55": dict(
        price_drift=0.010, vol_drift=0.010, buy=0.55
    ),
    "C sideways + volume naik + taker-buy 0.52": dict(
        price_drift=0.0, vol_drift=0.010, buy=0.52
    ),
    "D uptrend + penjual dominan 0.46": dict(
        price_drift=0.010, vol_drift=0.010, buy=0.46
    ),
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("json_file", nargs="?")
    parser.add_argument("--base-ref", default="main")
    args = parser.parse_args()
    old = load_baseline(args.base_ref)

    if args.json_file:
        raw = json.loads(pathlib.Path(args.json_file).read_text(encoding="utf-8"))
        candles = raw["candles"] if isinstance(raw, dict) else raw
        before = old.compute_features_v2(candles)
        after = NEW.compute_features_v2(candles)
        print("LAMA:", before["verdict"], before.get("scores"))
        print("BARU:", after["verdict"], after.get("scores"))
        return

    count = collections.Counter
    for name, params in CASES.items():
        old_verdicts, new_verdicts = count(), count()
        old_score = new_score = 0.0
        for seed in range(300):
            candles = make_candles(150, seed, **params)
            before = old.compute_features_v2(candles)
            after = NEW.compute_features_v2(candles)
            old_verdicts[before["verdict"]] += 1
            new_verdicts[after["verdict"]] += 1
            old_score += before["scores"]["signal"]
            new_score += after["scores"]["signal"]
        print(f"\n{name}")
        print(f"  Signal rata-rata lama {old_score/300:.1f} -> baru {new_score/300:.1f}")
        print(f"  LONG lama {old_verdicts['LONG']} -> baru {new_verdicts['LONG']}")
        print(f"  Verdict lama {dict(old_verdicts)}")
        print(f"  Verdict baru {dict(new_verdicts)}")


if __name__ == "__main__":
    main()
