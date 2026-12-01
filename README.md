# Meridian cyt — filtered & simplified build

Screener kualitas koin crypto: demand-quality model + neuron adaptif online +
CryptoRank tokenomics. Repo ini adalah **build terkurasi** — dari 3 repo
(Test, meri) hanya modul yang lolos filter akurasi yang dibawa, commit
satu-per-satu sesuai layer.

## Hasil filter (kena / tidak)

| Layer | Yang dipilih | Alasan |
|---|---|---|
| Screener | `screening_v2.py` | v2 dengan 7 fix akurasi (multicollinearity d_pos dihapus, dead zone koin 61-89 hari dihapus, z-score standardisasi, dsb). v1 TIDAK dibawa. |
| Market data | `market_data.py` (Test) | Punya `fetch_symbol_klines` + deteksi `SymbolNotListed` + `search_binance_symbols` (versi meri tidak). |
| Fokker-Planck | `fokker_planck.py` (Test) | Superset: candles + orderbook + simulate + backtest. Versi meri hanya subset. |
| CryptoRank | `cryptorank.py` (v3) + `cryptorank_vesting.py` (v2) | Endpoint plan berbeda & saling melengkapi: v3 = market table/unlocks/funding-investor, v2 = search/detail/vesting. |
| Neuron | `neuron_core` + `neuron_memory` + `neuron_logistic` + `weight_lab` | Self-test lulus semua: RMSProp + surprise gate + regime switch + Wilson pattern trust + gerbang Brier/AUC/precision. |
| Server | `server.py` lean (15 routes) | 38 route disederhanakan: layer eksperimental (fp-v2 compare, fp-live, calibrate v1) dibuang. |
| Unlock information | `cryptorank.py` + `cryptorank_vesting.py` | Hanya metadata pasokan/jadwal untuk tampilan; tidak masuk ke scoring atau verdict. |

## Cara jalan (lokal)

```bash
pip install -r requirements.txt
uvicorn backend.server:app --port 8000
# probe:
#   curl localhost:8000/api/health
#   curl "localhost:8000/api/screen-v2/BTCUSDT"
#   curl -X POST localhost:8000/api/neuron/predict -H 'Content-Type: application/json' -d '{"symbol":"BTCUSDT"}'
```

## Review Koin — satu pintu untuk semua scanner

Masalah lama: dari Screener klik koin -> `/token/:symbol`, lalu untuk melihat FP /
FP v2 / FP Live / Pump Radar / Neuron harus keluar ke menu utama dan mengetik
ulang simbol.

Sekarang ada hub **Review Koin** di `/review/:symbol`:

- Header sticky: verdict + harga live + `Prev/Next` koin (panah kiri/kanan) +
  ganti koin cepat + daftar pantau (localStorage) + tombol layar penuh.
- Menu alternatif antar-scanner (komponen `ScannerSwitcher`): `Screener | Pump |
  FP | FP v2 | FP Live | Neuron`. Klik tab = panel berganti **di dalam Review**,
  simbol tetap sama, tanpa keluar menu. Tiap panel punya tombol **Buka penuh**.
- Panel ringkas per scanner (komponen `ReviewPanels.jsx`) memakai endpoint
  per-simbol yang sudah ada — **tidak ada endpoint backend baru**:
  `/api/screen-v2/{sym}`, `/api/pump-radar/v2/{sym}`,
  `/api/fokker-planck/asset/{sym}`, `/api/fokker-planck-v2/compare/asset/{sym}`,
  `/api/fp-live/{sym}`, `/api/v2/predict/{sym}`.
- Lab berat (spoofing order book, simulasi PDE, walk-forward, akumulator WS,
  weight lab) **tidak** di-embed; tetap di halaman penuh scanner, dan tiap
  halaman penuh sekarang punya bar `ScannerSwitcher` + tombol balik ke Review.
- `?tab=fplive` (dst.) bisa di-share. Route lama tetap hidup: `/token/:symbol`
  masih render TokenPage (deep-dive screener v1 + CryptoRank).

Catatan implementasi: `frontend/src/lib/api.js` punya mode pratinjau
`REACT_APP_FIXTURES=1` (hanya aktif di dev, tidak pernah di build production)
yang membaca `frontend/src/fixtures/*.json` — dipakai untuk mengembangkan UI
tanpa backend hidup.

## Deploy Vercel

1. Import repo ini di Vercel (region `sin1` sudah diset di `vercel.json`
   — Binance geo-block US, jadi JANGAN pindah ke region US).
2. Environment variables:
   - `PYTHON_VERSION` = `3.12.x` (wajib)
   - `CRYPTORANK_API_KEY` = key dari https://cryptorank.io/public-api/dashboard
   - `SCREEN_SOURCE` = `auto` (opsional)
3. Deploy. Verifikasi: `/api/health` -> `cryptorank.configured: true`.

## Arsitektur stateless (penting)

Neuron & memory state **disimpan di client** (localStorage) dan dikirim balik
di body tiap request `/api/neuron/*`. Server Vercel ephemeral tidak menyimpan
state antar-request — flow: `predict` -> simpan state -> (nanti) `episode/close`
dengan realized return -> state baru -> `refit` (usulan) -> `validate`
(gerbang) -> baru bobot dipakai. Bobot ACCEPT pun tetap PROVISIONAL.

## Alur belajar neuron

```
predict (dendrite dari screen-v2 + fp)  ->  episode PENDING
episode/close (+4% misal)                        ->  episode CLOSED, RMSProp update
episode >= 30 CLOSED                             ->  refit = usulan bobot baru
episode >= 50 CLOSED                             ->  weight_lab: Brier/AUC/precision
LOLOS gerbang                                    ->  bobot baru boleh dipasang (tetap PROVISIONAL)
```

## Modul

```
backend/
├── market_data.py          Binance mirror→US→spot→MEXC→futures→CoinGecko→seed (label jujur)
├── screening_v2.py         Screener demand-quality v2 (7 fix) — satu-satunya screener
├── cryptorank.py           CR v3: market table, unlocks 30d, funding/investor (self-gating)
├── cryptorank_vesting.py   CR v2: search, detail, vesting/allocations (tanpa fallback palsu)
├── neuron_core.py          Neuron 10 dendrite, tanh, RMSProp, surprise gate
├── neuron_memory.py        Hippocampus episode + cortex pattern trust (Wilson LB)
├── neuron_logistic.py      Guru offline refit (split temporal 75/25)
├── weight_lab.py           Gerbang validasi bobot (Brier/AUC/precision + relatif)
├── fokker_planck.py        PDE solver (isolated, sumber dendrite fp)
├── gates.py                VERDICT_META (label dan urutan verdict saja)
└── server.py               FastAPI lean, 15 routes, stateless
```

Setiap modul punya self-test bawaan: `python3 backend/<modul>.py`
