# Onset layer — kapan aktivitas volume tidak biasa mulai

Melengkapi chart "Unit volume vs buy-side share". Skor Screener membandingkan window
30 hari vs 30 hari sebelumnya, jadi lonjakan 3-4 hari baru terasa berhari-hari kemudian.
Onset bekerja per hari pada **candle harian tertutup** dan memberi tanggal mulai.

**Hanya penanda tampilan.** Tidak dipakai skor, filter, verdict, ranking, maupun neuron.
Kode: `backend/onset.py` (murni komputasi, `python3 backend/onset.py` = self-test).
Tampil di `/api/screen/{symbol}` sebagai `onset` dan di TokenPage (strip status + garis vertikal).

## Status harian
| Status | Arti |
|---|---|
| QUIET | volume normal |
| EARLY | volume tidak biasa, taker buy ≥ 0,45, harga belum di atas VWAP-20 / belum naik 3 hari |
| CONFIRMED | seperti EARLY, tetapi close > VWAP-20 dan return 3 hari > 0 |
| DISTRIBUSI | volume tidak biasa, taker buy 3 hari < 0,45 (dominan jual) |
| FADING | volume sudah normal, tetapi ada lonjakan dalam 5 hari terakhir |

Pemicu volume: `RVOL20 ≥ 2,0` atau `≥ 2 dari 3 hari terakhir RVOL ≥ 1,5`.
`RVOL20` = volume hari itu / rata-rata 20 hari **sebelumnya** (tidak memuat dirinya).
Pola: `SUSTAINED` bila ≥ 2 dari 3 hari terakhir ≥ 2×, selain itu `SINGLE_DAY`.

Hysteresis: status tampilan berganti hanya setelah status mentah yang sama muncul 2 hari
berturut-turut. Penanda di chart memakai tanggal hari **pertama** rentetan itu.

## Yang BUKAN
Bukan bukti akumulasi, bukan sinyal beli, bukan prediksi harga. Pada ACEUSDT, EARLY 22 Nov
2026 diikuti harga turun beberapa hari. Semua ambang heuristik awal dan **belum tervalidasi**.
Validasi: `python3 scripts/backtest_onset.py --top 150` (jalankan di komputer dengan akses Binance).

## Perbaikan Screener yang menyertai
1. `market_data.closed_candles`: candle UTC berjalan dibuang sebelum scoring (sebelumnya volume
   parsial ikut masuk window dan `rvol`). Grafik tetap menampilkan candle berjalan.
2. `diagnostics` (informasional): `gOrganicRobust` (tiap hari dipotong 3× median) dan
   `spikeDriven` — memberi tahu bila pertumbuhan organik positif hanya karena 1-2 hari ekstrem.
3. Tooltip chart: base volume tidak lagi diberi awalan `$` (itu jumlah token).