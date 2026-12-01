import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowUpRight,
  Crosshair,
  Info,
  Layers,
  Radar,
  RefreshCw,
  ScanLine,
  ShieldCheck,
  Waves,
  Zap,
} from "lucide-react";
import {
  fetchFpAsset,
  fetchFpLive,
  fetchFpV2Asset,
  fetchPumpRadarV2,
  fetchScreenV2,
  fetchV2Predict,
} from "../lib/api";
import { fmtPct, fmtPrice, fmtUsdCompact } from "../lib/format";
import { scannerById } from "./ScannerSwitcher";

/* ===================================================================== */
/*  Primitives                                                           */
/* ===================================================================== */

const TONE = {
  long: { chip: "bg-pine-700 text-paper border-pine-700", text: "text-pine-700", bar: "bg-pine-600" },
  watch: { chip: "bg-gold-100 text-gold-700 border-gold-300", text: "text-gold-600", bar: "bg-gold-500" },
  neutral: { chip: "bg-paper text-muted border-lineStrong", text: "text-muted", bar: "bg-lineStrong" },
  avoid: {
    chip: "bg-[#F6E4E0] text-[#8A3324] border-[#E3B7AC]",
    text: "text-down",
    bar: "bg-[#B4523C]",
  },
};

function toneOf(t) {
  return TONE[t] || TONE.neutral;
}

export function nf(v, digits = 2) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return Number(v).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function signedPct(v, digits = 2) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  return `${n > 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

function Chip({ children, tone = "neutral", className = "" }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[10px] uppercase tracking-micro ${toneOf(
        tone
      ).chip} ${className}`}
    >
      {children}
    </span>
  );
}

function Row({ label, value, sub, mono = true }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-line/60 py-1.5 last:border-0">
      <span className="shrink-0 text-[11px] text-muted">{label}</span>
      <span className="text-right">
        <span className={`text-[12.5px] font-semibold text-ink tabular-nums ${mono ? "font-mono" : ""}`}>
          {value}
        </span>
        {sub ? <span className="block text-[9.5px] text-faint">{sub}</span> : null}
      </span>
    </div>
  );
}

function MiniBar({ value, tone = "neutral", label }) {
  const pct = Math.max(0, Math.min(100, Number(value) || 0));
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <span className="text-[10.5px] text-muted">{label}</span>
        <span className="font-mono text-[11px] font-semibold tabular-nums text-ink">{nf(pct, 1)}%</span>
      </div>
      <div className="score-track">
        <div className={`score-fill ${toneOf(tone).bar}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function Tile({ label, value, sub, tone = "neutral" }) {
  return (
    <div className="rounded-xl border border-line bg-paper px-4 py-3">
      <p className="micro-label !text-[9px]">{label}</p>
      <p className={`mt-1 font-mono text-[15px] font-semibold tabular-nums ${toneOf(tone).text}`}>
        {value}
      </p>
      {sub ? <p className="mt-0.5 text-[10px] leading-4 text-faint">{sub}</p> : null}
    </div>
  );
}

function PanelShell({ scannerId, symbol, children, onRefresh, busy, error, footer }) {
  const def = scannerById(scannerId);
  const Icon = def.icon;
  return (
    <section className="animate-fade-up space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="grid h-7 w-7 place-items-center rounded-lg bg-pine-50 text-pine-700">
            <Icon size={15} strokeWidth={2} />
          </span>
          <div>
            <p className="font-display text-[15px] font-semibold leading-tight text-ink">{def.label}</p>
            <p className="text-[10.5px] leading-4 text-faint">{def.blurb}</p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {onRefresh ? (
            <button type="button" onClick={onRefresh} className="btn-ghost !px-3 !py-1.5 text-[11.5px]">
              <RefreshCw size={12} className={busy ? "animate-spin" : ""} />
              Muat ulang
            </button>
          ) : null}
          <Link to={def.path(symbol)} className="btn-primary !px-3.5 !py-1.5 text-[11.5px]">
            Buka penuh
            <ArrowUpRight size={12} />
          </Link>
        </div>
      </div>

      {error ? (
        <div className="rounded-xl border border-[#E3B7AC] bg-[#F6E4E0] px-4 py-3 text-[12px] text-[#8A3324]">
          {error}
        </div>
      ) : null}

      {busy && !children ? (
        <div className="card space-y-3 p-6">
          <div className="skeleton h-6 w-48" />
          <div className="skeleton h-24 w-full" />
        </div>
      ) : null}

      {children}

      {footer ? <div className="text-[10.5px] leading-4 text-faint">{footer}</div> : null}
    </section>
  );
}

/** Fetcher sederhana: data + loading + error, dibatalkan saat unmount. */
function usePanelData(loader, deps, enabled = true) {
  const [state, setState] = useState({ data: null, error: "", busy: enabled });
  const run = useCallback(() => {
    let alive = true;
    setState((s) => ({ ...s, busy: true, error: "" }));
    loader()
      .then((data) => alive && setState({ data, error: "", busy: false }))
      .catch((err) =>
        alive
          ? setState({ data: null, error: err?.message || "Gagal memuat data.", busy: false })
          : undefined
      );
    return () => {
      alive = false;
    };
  }, deps);

  useEffect(() => {
    if (!enabled) return undefined;
    return run();
  }, [run, enabled]);
  return { ...state, reload: enabled ? run : () => {} };
}

const HORIZONS = [
  { v: 7, l: "7 hari" },
  { v: 14, l: "14 hari" },
  { v: 30, l: "30 hari" },
];
const BANDS = [
  { v: 0.03, l: "±3%" },
  { v: 0.05, l: "±5%" },
  { v: 0.1, l: "±10%" },
];
const LIVE_HORIZONS = [
  { v: 5, l: "5m" },
  { v: 15, l: "15m" },
  { v: 30, l: "30m" },
  { v: 60, l: "60m" },
];

function Segment({ label, options, value, onChange }) {
  return (
    <div className="flex items-center gap-2">
      <span className="micro-label">{label}</span>
      <div className="inline-flex rounded-full border border-lineStrong bg-paper p-0.5">
        {options.map((o) => (
          <button
            key={o.v}
            type="button"
            onClick={() => onChange(o.v)}
            className={`rounded-full px-2.5 py-1 font-mono text-[10.5px] transition-colors ${
              value === o.v ? "bg-pine-800 text-paper" : "text-muted hover:text-ink"
            }`}
          >
            {o.l}
          </button>
        ))}
      </div>
    </div>
  );
}

/* ===================================================================== */
/*  1. SCREENER                                                          */
/* ===================================================================== */

export function ScreenerPanel({ symbol, prefetched }) {
  // `prefetched` (dari header Review) menghindari request ganda untuk koin yang sama.
  const external = Boolean(prefetched) && prefetched.shared === true;
  const local = usePanelData(() => fetchScreenV2(symbol), [symbol], !external);
  const data = external ? prefetched.data : local.data;
  const error = external ? prefetched.error : local.error;
  const busy = external ? Boolean(prefetched.busy) : local.busy;
  const reload = external ? prefetched.reload || (() => {}) : local.reload;
  const d = data;
  const scores = d?.scores || {};
  const filters = d?.filters || {};

  return (
    <PanelShell
      scannerId="screener"
      symbol={symbol}
      onRefresh={reload}
      busy={busy}
      error={error}
      footer={
        d
          ? `Sumber: screen-v2 · model ${d.model || "—"}${d.sources?.live ? " · live" : " · seed/demo"}`
          : null
      }
    >
      {d ? (
        <div className="space-y-4">
          <div className="card p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <Chip tone={d.verdictTone || "neutral"}>{d.verdictLabel || d.verdict || "—"}</Chip>
                <Chip>Harga ${fmtPrice(d.price)}</Chip>
                {d.market?.quoteVolume ? (
                  <Chip>Vol 24h {fmtUsdCompact(d.market.quoteVolume)}</Chip>
                ) : null}
              </div>
              <p className="text-[11px] text-faint">
                Skor 0–100. Verdict dari model screening v2 (provisional).
              </p>
            </div>

            <div className="mt-4 grid gap-4 sm:grid-cols-3">
              <MiniBar
                label="Kualitas Permintaan"
                value={scores.demandQuality}
                tone={scores.demandQuality >= 60 ? "long" : "watch"}
              />
              <MiniBar
                label="Kekuatan Sinyal"
                value={scores.signal}
                tone={scores.signal >= 70 ? "long" : "watch"}
              />
              <MiniBar
                label="Ketidakstabilan"
                value={scores.instability}
                tone={scores.instability >= 40 ? "avoid" : "long"}
              />
            </div>
          </div>

          <div className="grid gap-4 md:grid-cols-3">
            <Tile
              label="Peluang Akselerasi"
              value={fmtPct(scores.pAcceleration, { digits: 1 })}
              sub="pAcceleration dari model"
              tone="long"
            />
            <Tile
              label="Peluang Adverse"
              value={fmtPct(scores.pAdverse, { digits: 1 })}
              sub="risiko pergerakan merugikan"
              tone="avoid"
            />
            <Tile
              label="Filter Aktif"
              value={String(Object.values(filters).filter(Boolean).length)}
              sub={
                Object.entries(filters)
                  .filter(([, v]) => v)
                  .map(([k]) => k)
                  .join(", ") || "tidak ada filter menyala"
              }
            />
          </div>

          {(d.reasons || []).length ? (
            <div className="card p-5">
              <p className="micro-label">Alasan Verdict</p>
              <ul className="mt-2 space-y-1.5">
                {(d.reasons || []).slice(0, 6).map((r, i) => (
                  <li key={i} className="flex items-start gap-2 text-[12px] leading-5 text-ink/90">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-pine-600" />
                    <span>{r}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {(d.exitTriggers || []).length ? (
            <div className="card border-gold-300 bg-gold-100 p-4">
              <p className="micro-label !text-gold-700">Exit Trigger</p>
              <ul className="mt-1.5 space-y-1">
                {(d.exitTriggers || []).slice(0, 4).map((r, i) => (
                  <li key={i} className="text-[11.5px] leading-5 text-gold-700">
                    • {r}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
    </PanelShell>
  );
}

/* ===================================================================== */
/*  2. PUMP RADAR                                                        */
/* ===================================================================== */

const PUMP_TONE = {
  EXTREME_ANOMALY: "avoid",
  STRONG_ANOMALY: "long",
  ANOMALY: "long",
  INCREASING: "watch",
  NORMAL: "neutral",
  UNAVAILABLE: "neutral",
};

export function PumpPanel({ symbol }) {
  const { data, error, busy, reload } = usePanelData(() => fetchPumpRadarV2(symbol), [symbol]);
  const m = data?.metrics || {};
  const cat = data?.category || "—";

  return (
    <PanelShell
      scannerId="pump"
      symbol={symbol}
      onRefresh={reload}
      busy={busy}
      error={error}
      footer="RVOL = volume candle harian tertutup terakhir dibanding rata-rata 7 candle sebelumnya. Sumber: Binance USD-M futures."
    >
      {data ? (
        <div className="space-y-4">
          <div className="card p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <Chip tone={PUMP_TONE[cat] || "neutral"}>{cat.replace(/_/g, " ")}</Chip>
                <Chip tone={data.signal ? "long" : "neutral"}>
                  {data.signal ? "Sinyal volume AKTIF" : "Tidak ada sinyal"}
                </Chip>
              </div>
              <span className="font-mono text-[11px] text-muted">
                {data.bars ?? "—"} candle · {data.source || "—"}
              </span>
            </div>

            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              <Tile
                label="RVOL Harian (base)"
                value={`${nf(m.baseRvolDaily, 2)}x`}
                sub="ambang: 1.5 naik · 2.0 anomali · 3.0 kuat"
                tone={m.baseRvolDaily >= 2 ? "long" : m.baseRvolDaily >= 1.5 ? "watch" : "neutral"}
              />
              <Tile
                label="RVOL 7 Hari (base)"
                value={`${nf(m.baseRvol7d, 2)}x`}
                sub="perbandingan volume mingguan"
                tone={m.baseRvol7d >= 2 ? "long" : "neutral"}
              />
            </div>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="card p-5">
              <p className="micro-label">Volume & Flow</p>
              <div className="mt-2">
                <Row label="Quote Volume (24 jam)" value={fmtUsdCompact(m.quoteVolume)} />
                <Row label="Quote RVOL harian" value={`${nf(m.quoteRvolDaily, 2)}x`} />
                <Row label="Quote RVOL 7 hari" value={`${nf(m.quoteRvol7d, 2)}x`} />
                <Row
                  label="Taker buy share"
                  value={m.buyShareQuotePct == null ? "—" : `${nf(m.buyShareQuotePct, 1)}%`}
                />
              </div>
            </div>
            <div className="card p-5">
              <p className="micro-label">Harga</p>
              <div className="mt-2">
                <Row label="Close" value={`$${fmtPrice(m.close)}`} />
                <Row label="Perubahan 24 jam" value={signedPct(m.priceChange24hPct)} />
                <Row label="Perubahan 7 hari" value={signedPct(m.priceChange7dPct)} />
                <Row
                  label="Candle dievaluasi"
                  value={m.evaluatedDate ? new Date(Number(m.evaluatedDate)).toISOString().slice(0, 10) : "—"}
                />
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </PanelShell>
  );
}

/* ===================================================================== */
/*  3. FOKKER–PLANCK (v1)                                                */
/* ===================================================================== */

function FpMetrics({ metrics, band }) {
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Tile
        label={`P(Stabil ±${Math.round((band || 0.05) * 100)}%)`}
        value={fmtPct(metrics.pStable, { digits: 1 })}
        tone="long"
      />
      <Tile
        label={`P(Upside >+${Math.round((band || 0.05) * 100)}%)`}
        value={fmtPct(metrics.pUpside, { digits: 1 })}
        tone="watch"
      />
      <Tile
        label={`P(Downside <−${Math.round((band || 0.05) * 100)}%)`}
        value={fmtPct(metrics.pDownside, { digits: 1 })}
        tone="avoid"
      />
      <Tile
        label="Ekor Crash"
        value={fmtPct(metrics.pTailCrash, { digits: 1 })}
        sub={`kurtosis ${nf(metrics.kurtosis, 2)}`}
        tone="avoid"
      />
    </div>
  );
}

export function FpPanel({ symbol }) {
  const [horizonDays, setHorizonDays] = useState(7);
  const [stableBand, setStableBand] = useState(0.05);
  const { data, error, busy, reload } = usePanelData(
    () => fetchFpAsset(symbol, { horizonDays, stableBand }),
    [symbol, horizonDays, stableBand]
  );
  const ca = data?.candleAnalysis;

  return (
    <PanelShell
      scannerId="fp"
      symbol={symbol}
      onRefresh={reload}
      busy={busy}
      error={error}
      footer="Lab lengkap (spoofing order book, simulasi PDE, walk-forward backtest) tetap ada di halaman penuh Fokker–Planck."
    >
      <div className="flex flex-wrap items-center gap-3">
        <Segment label="Horizon" options={HORIZONS} value={horizonDays} onChange={setHorizonDays} />
        <Segment label="Zona" options={BANDS} value={stableBand} onChange={setStableBand} />
      </div>

      {ca ? (
        <div className="space-y-4">
          <div className="card p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <Chip tone={ca.regimeTone || "neutral"}>{ca.regimeLabel || ca.regime}</Chip>
                <Chip>Harga ${fmtPrice(ca.price)}</Chip>
                <Chip>{ca.horizonDays} hari</Chip>
              </div>
              <span className="font-mono text-[11px] text-muted">
                {ca.candlesUsed} candle · {data?.source || "—"}
              </span>
            </div>
            {ca.regimeSummary ? (
              <p className="mt-2 max-w-3xl text-[12.5px] leading-6 text-muted">{ca.regimeSummary}</p>
            ) : null}
          </div>

          <FpMetrics metrics={ca.metrics} band={ca.stableBand} />

          <div className="grid gap-4 md:grid-cols-2">
            <div className="card p-5">
              <p className="micro-label">Ekspektasi & Sebaran</p>
              <div className="mt-2">
                <Row label="Ekspektasi return" value={signedPct(ca.metrics.expectedReturnPct)} />
                <Row label="Simpangan (σ log-return)" value={nf(ca.metrics.stdLogReturn, 4)} />
                <Row label="Skewness" value={nf(ca.metrics.skewness, 2)} />
                <Row label="Entropi Shannon" value={nf(ca.metrics.shannonEntropy, 2)} />
                <Row label="P(±1σ adaptif)" value={fmtPct(ca.metrics.pAdaptive1Sigma, { digits: 1 })} />
              </div>
            </div>
            <div className="card p-5">
              <p className="micro-label">Batas Harga</p>
              <div className="mt-2">
                <Row label="Zona stabil bawah" value={`$${fmtPrice(ca.priceBands.lowerStable)}`} />
                <Row label="Zona stabil atas" value={`$${fmtPrice(ca.priceBands.upperStable)}`} />
                <Row label="Harga ekspektasi" value={`$${fmtPrice(ca.priceBands.expectedPrice)}`} />
                <Row label="Ambang crash" value={`$${fmtPrice(ca.priceBands.crashPrice)}`} />
                <Row label="VWAP-20" value={`$${fmtPrice(ca.vwap20)}`} />
              </div>
            </div>
          </div>

          {(ca.notes || []).length ? (
            <div className="card p-5">
              <p className="micro-label">Catatan Analis</p>
              <ul className="mt-2 space-y-1.5">
                {(ca.notes || []).slice(0, 4).map((note, i) => (
                  <li key={i} className="flex items-start gap-2 text-[12px] leading-5 text-ink/90">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-pine-600" />
                    <span>{note}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
    </PanelShell>
  );
}

/* ===================================================================== */
/*  4. FOKKER–PLANCK v2 (banding v1 vs v2)                               */
/* ===================================================================== */

export function FpV2Panel({ symbol }) {
  const [horizonDays, setHorizonDays] = useState(7);
  const [stableBand, setStableBand] = useState(0.05);
  const { data, error, busy, reload } = usePanelData(
    () => fetchFpV2Asset(symbol, { horizonDays, stableBand }),
    [symbol, horizonDays, stableBand]
  );
  const cmp = data?.candleCompare;
  const micro = data?.microCompare;
  const consensus = cmp?.comparison;

  return (
    <PanelShell
      scannerId="fpv2"
      symbol={symbol}
      onRefresh={reload}
      busy={busy}
      error={error}
      footer="Adu akurasi walk-forward & simulasi v1 vs v2 pada order book yang sama tetap ada di halaman penuh FP v2."
    >
      <div className="flex flex-wrap items-center gap-3">
        <Segment label="Horizon" options={HORIZONS} value={horizonDays} onChange={setHorizonDays} />
        <Segment label="Zona" options={BANDS} value={stableBand} onChange={setStableBand} />
      </div>

      {cmp ? (
        <div className="space-y-4">
          <div className="card p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <Chip tone={consensus?.tone || "neutral"}>{consensus?.label || "—"}</Chip>
                <Chip tone={consensus?.sameDirection ? "long" : "watch"}>
                  {consensus?.sameDirection ? "arah sama" : "arah beda"}
                </Chip>
                <Chip>irisan PDF {fmtPct(consensus?.pdfOverlap, { digits: 1 })}</Chip>
              </div>
              <span className="font-mono text-[11px] text-muted">
                {cmp.v1?.candlesUsed} candle · {data?.source || "—"}
              </span>
            </div>
            {consensus?.reason ? (
              <p className="mt-2 max-w-3xl text-[12.5px] leading-6 text-muted">{consensus.reason}</p>
            ) : null}
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            {[
              { key: "v1", title: "Model v1 (asli)", v: cmp.v1 },
              { key: "v2", title: "Model v2 (3 pilar anti-spoof)", v: cmp.v2 },
            ].map(({ key, title, v }) => (
              <div key={key} className="card p-5">
                <div className="flex items-center justify-between gap-2">
                  <p className="micro-label">{title}</p>
                  <Chip tone={v?.regimeTone || "neutral"}>{v?.regimeLabel || v?.regime || "—"}</Chip>
                </div>
                <div className="mt-3 grid grid-cols-2 gap-2">
                  <Tile label="P(Stabil)" value={fmtPct(v?.metrics?.pStable, { digits: 1 })} tone="long" />
                  <Tile label="P(Upside)" value={fmtPct(v?.metrics?.pUpside, { digits: 1 })} tone="watch" />
                  <Tile label="P(Downside)" value={fmtPct(v?.metrics?.pDownside, { digits: 1 })} tone="avoid" />
                  <Tile
                    label="E[r]"
                    value={signedPct(v?.metrics?.expectedReturnPct)}
                    tone={(v?.metrics?.expectedReturnPct || 0) >= 0 ? "long" : "avoid"}
                  />
                </div>
              </div>
            ))}
          </div>

          {cmp.comparison ? (
            <div className="card p-5">
              <p className="micro-label">Kesamaan Distribusi</p>
              <div className="mt-3 grid gap-4 sm:grid-cols-3">
                <MiniBar label="Irisan PDF" value={(consensus?.pdfOverlap || 0) * 100} tone="long" />
                <MiniBar label="Kesamaan Zona" value={(consensus?.zoneSimilarity || 0) * 100} tone="long" />
                <MiniBar
                  label="Bhattacharyya"
                  value={(consensus?.bhattacharyya || 0) * 100}
                  tone="long"
                />
              </div>
            </div>
          ) : null}

          {micro?.comparison ? (
            <div className="card p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="micro-label">Order Book Mikro (snapshot)</p>
                <Chip tone={micro.comparison.tone || "neutral"}>{micro.comparison.label}</Chip>
              </div>
              <div className="mt-2">
                <Row label="Mid price" value={`$${fmtPrice(micro.midPrice)}`} />
                <Row label="Bid / Ask depth" value={`${nf(micro.inputs?.bidDepth, 3)} / ${nf(micro.inputs?.askDepth, 3)}`} />
                <Row label="Spread" value={`${nf(micro.inputs?.spreadBps, 2)} bps`} />
                <Row
                  label="Taker buy / sell"
                  value={`${nf(micro.inputs?.takerBuyVol, 3)} / ${nf(micro.inputs?.takerSellVol, 3)}`}
                />
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </PanelShell>
  );
}

/* ===================================================================== */
/*  5. FP LIVE                                                           */
/* ===================================================================== */

export function FpLivePanel({ symbol }) {
  const [horizonMin, setHorizonMin] = useState(30);
  const { data, error, busy, reload } = usePanelData(
    () => fetchFpLive(symbol, { horizonMin }),
    [symbol, horizonMin]
  );
  const fc = data?.forecast;
  const nar = fc?.narrative;
  const matrix = data?.horizonMatrix || [];

  const toneFromCall = (call) => {
    const t = String(call?.tone || "");
    if (t.includes("up")) return "long";
    if (t.includes("down")) return "avoid";
    return "neutral";
  };

  return (
    <PanelShell
      scannerId="fplive"
      symbol={symbol}
      onRefresh={reload}
      busy={busy}
      error={error}
      footer="Akumulator WebSocket live, peta tembok order book, dan kunci sinyal (grading otomatis) tersedia di halaman penuh FP Live."
    >
      <div className="flex flex-wrap items-center gap-3">
        <Segment label="Jangka" options={LIVE_HORIZONS} value={horizonMin} onChange={setHorizonMin} />
      </div>

      {fc ? (
        <div className="space-y-4">
          <div className="card p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Chip tone={toneFromCall(fc.call)}>{fc.call?.label || "—"}</Chip>
                  <Chip tone={fc.consensus?.bothActiveAgree ? "long" : "neutral"}>
                    <ShieldCheck size={11} /> {fc.consensus?.label || "—"}
                  </Chip>
                  <Chip>Spot ${fmtPrice(fc.price)}</Chip>
                  <Chip>{fc.horizonMin} menit</Chip>
                </div>
                <h3 className="max-w-2xl font-display text-[17px] font-semibold leading-snug text-ink">
                  {nar?.headline}
                </h3>
              </div>
              <div className="text-right">
                <p className="micro-label !text-[9px]">Peluang Naik</p>
                <p className="font-mono text-2xl font-bold tabular-nums text-pine-700">
                  {fmtPct(fc.stats?.pUp, { digits: 1 })}
                </p>
                <p className="font-mono text-[10.5px] text-muted">
                  net edge {fmtPct(fc.stats?.netEdge, { signed: true, digits: 1 })}
                </p>
              </div>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line pt-2.5 font-mono text-[10.5px] text-muted">
              <span>Rezim: {fc.regime?.label || "—"}</span>
              <span>VR {fc.regime?.vr ?? "—"}</span>
              <span>Ekspektasi gerak {nf(fc.stats?.expectedMovePct, 2)}%</span>
              <span>
                Feed 5m {data.source5m} · book {data.sourceBook} {data.live ? "· live" : ""}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Tile label="P(Target naik kena)" value={fmtPct(fc.stats?.pTargetUp, { digits: 1 })} tone="long" />
            <Tile label="P(Stop turun kena)" value={fmtPct(fc.stats?.pStopDown, { digits: 1 })} tone="avoid" />
            <Tile label="P(Tetap di band)" value={fmtPct(fc.stats?.pStayBand, { digits: 1 })} />
            <Tile label="P(Ekor crash)" value={fmtPct(fc.stats?.pTailCrash, { digits: 1 })} tone="avoid" />
          </div>

          {matrix.length ? (
            <div className="card overflow-hidden">
              <div className="border-b border-line px-5 py-3">
                <p className="micro-label">Matriks 5 · 15 · 30 · 60 Menit</p>
              </div>
              <div className="divide-y divide-line">
                {matrix.map((row) => (
                  <button
                    key={row.horizonMin}
                    type="button"
                    onClick={() => setHorizonMin(row.horizonMin)}
                    className={`flex w-full flex-wrap items-center justify-between gap-2 px-5 py-2.5 text-left transition-colors hover:bg-pine-50 ${
                      row.horizonMin === horizonMin ? "bg-pine-50/60" : ""
                    }`}
                  >
                    <span className="inline-flex items-center gap-2">
                      <span className="font-mono text-[11.5px] font-semibold text-ink">
                        {row.horizonMin}m
                      </span>
                      <Chip tone={toneFromCall(row.call)}>{row.call?.short || row.call?.label}</Chip>
                    </span>
                    <span className="font-mono text-[11px] tabular-nums text-muted">
                      naik {fmtPct(row.pUp, { digits: 1 })} · median $
                      {fmtPrice(row.medianPrice)} · {row.consensusLabel || "—"}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          {nar?.keyLevels ? (
            <div className="card p-5">
              <p className="micro-label">Level Kunci</p>
              <div className="mt-2">
                <Row
                  label={nar.keyLevels.targetLabel || "Area target naik"}
                  value={nar.keyLevels.targetRange || "—"}
                />
                <Row
                  label={nar.keyLevels.waitLabel || "Area tunggu"}
                  value={nar.keyLevels.waitRange || "—"}
                />
                <Row
                  label={nar.keyLevels.triggerLabel || "Hambatan tembus atas"}
                  value={nar.keyLevels.triggerPrice || "—"}
                />
                <Row
                  label={nar.keyLevels.invalidationLabel || "Titik balik"}
                  value={nar.keyLevels.invalidationPrice || "—"}
                />
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </PanelShell>
  );
}

/* ===================================================================== */
/*  6. NEURON (Meridian v2 engine)                                       */
/* ===================================================================== */

export function NeuronPanel({ symbol }) {
  const { data, error, busy, reload } = usePanelData(() => fetchV2Predict(symbol), [symbol]);
  const signals = data?.signals || {};
  const entries = Object.entries(signals);

  return (
    <PanelShell
      scannerId="neuron"
      symbol={symbol}
      onRefresh={reload}
      busy={busy}
      error={error}
      footer="Neuron adalah saraf tunggal (guru offline + weight lab) — halaman penuhnya ada di menu Neuron. Panel ini menampilkan mesin gabungan Meridian v2 untuk koin ini."
    >
      {data ? (
        <div className="space-y-4">
          <div className="card p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <Chip tone={data.direction === "NAIK" ? "long" : data.direction === "TURUN" ? "avoid" : "neutral"}>
                  <Crosshair size={11} /> {data.direction || "NETRAL"}
                </Chip>
                <Chip tone={data.trade ? "long" : "neutral"}>
                  {data.trade ? "TRADE ON" : "NO TRADE"}
                </Chip>
                <Chip>p_fused {nf(data.p_fused, 3)}</Chip>
                <Chip>bobot {data.weights_ver || "—"}</Chip>
              </div>
              <div className="text-right">
                <p className="micro-label !text-[9px]">Score</p>
                <p className="font-mono text-2xl font-bold tabular-nums text-ink">{nf(data.score, 2)}</p>
                <p className="font-mono text-[10.5px] text-muted">
                  size {(Number(data.size_frac) * 100).toFixed(1)}%
                </p>
              </div>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            {entries.map(([k, v]) => {
              const val = typeof v === "number" ? v : null;
              return (
                <div key={k} className="rounded-xl border border-line bg-paper px-4 py-3">
                  <p className="micro-label !text-[9px]">{k.toUpperCase()}</p>
                  <p
                    className={`mt-1 font-mono text-[15px] font-semibold tabular-nums ${
                      val == null ? "text-faint" : val > 0 ? "text-pine-700" : val < 0 ? "text-down" : "text-muted"
                    }`}
                  >
                    {val == null ? "—" : nf(val, 3)}
                  </p>
                  <p className="mt-0.5 text-[9.5px] text-faint">
                    {val == null ? "tidak tersedia" : val > 0 ? "condong naik" : val < 0 ? "condong turun" : "netral"}
                  </p>
                </div>
              );
            })}
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="card p-5">
              <p className="micro-label">Veto & Sumber</p>
              <div className="mt-2">
                <Row
                  label="Veto aktif"
                  value={(data.vetoes || []).length ? String((data.vetoes || []).length) : "tidak ada"}
                  sub={(data.vetoes || []).join(", ")}
                />
                <Row
                  label="Sumber terpakai"
                  value={(data.used_sources || []).length ? String((data.used_sources || []).length) : "—"}
                  sub={(data.used_sources || []).join(", ")}
                />
                <Row label="Saturasi" value={nf(data.sat, 3)} />
              </div>
            </div>
            <div className="card p-5">
              <p className="micro-label">Alasan Mesin</p>
              <ul className="mt-2 space-y-1.5">
                {(data.reasons || []).slice(0, 6).map((r, i) => (
                  <li key={i} className="flex items-start gap-2 text-[12px] leading-5 text-ink/90">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-pine-600" />
                    <span>{r}</span>
                  </li>
                ))}
                {!(data.reasons || []).length ? (
                  <li className="text-[12px] text-faint">Tidak ada alasan dikembalikan.</li>
                ) : null}
              </ul>
            </div>
          </div>
        </div>
      ) : null}
    </PanelShell>
  );
}

/* ===================================================================== */
/*  7. Fallback untuk scanner yang belum punya panel per-koin ringkas    */
/* ===================================================================== */

export function NotConnectedPanel({ scannerId, symbol }) {
  const def = scannerById(scannerId);
  const Icon = def.icon;
  return (
    <section className="animate-fade-up card p-6">
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-gold-100 text-gold-700">
          <Info size={17} />
        </span>
        <div className="space-y-2">
          <p className="font-display text-[15px] font-semibold text-ink">
            {def.label} belum punya tampilan per koin
          </p>
          <p className="max-w-2xl text-[12.5px] leading-6 text-muted">
            Scanner ini bekerja pada universe (banyak koin sekaligus), bukan satu koin. Buka halaman
            penuhnya untuk melihat seluruh universe; simbol yang sedang kamu buka tetap tersimpan di
            header Review.
          </p>
          <Link to={def.path(symbol)} className="btn-primary !px-4 !py-2 text-[12px]">
            <Icon size={13} />
            Buka {def.short}
            <ArrowUpRight size={12} />
          </Link>
        </div>
      </div>
    </section>
  );
}

/* Ikon diekspor agar ReviewPage bisa memakainya di tab. */
export const PANEL_ICONS = { ScanLine, Radar, Waves, Layers, Zap, Crosshair };
