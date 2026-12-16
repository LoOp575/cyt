import React, { useEffect, useState } from "react";
import { Activity, AlertCircle, RefreshCw } from "lucide-react";
import { fetchScreenV2 } from "../lib/api";

const pct = (value) =>
  Number.isFinite(Number(value)) ? `${(Number(value) * 100).toFixed(1)}%` : "—";

const number = (value, digits = 2) =>
  Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "—";

export default function QdrCompanionPanel() {
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [activeSymbol, setActiveSymbol] = useState("BTCUSDT");
  const [refreshKey, setRefreshKey] = useState(0);
  const [state, setState] = useState({
    loading: true,
    error: null,
    data: null,
    updatedAt: null,
  });

  useEffect(() => {
    let alive = true;
    setState((current) => ({ ...current, loading: true, error: null }));

    fetchScreenV2(activeSymbol)
      .then((data) => {
        if (!alive) return;
        if (!data?.ok) {
          throw new Error(data?.reason || "Data QDR belum memenuhi syarat candle.");
        }
        setState({
          loading: false,
          error: null,
          data,
          updatedAt: new Date(),
        });
      })
      .catch((error) => {
        if (!alive) return;
        setState((current) => ({
          ...current,
          loading: false,
          error: error?.message || "Gagal mengambil data QDR.",
        }));
      });

    return () => {
      alive = false;
    };
  }, [activeSymbol, refreshKey]);

  const submit = (event) => {
    event.preventDefault();
    const normalized = symbol.toUpperCase().replace(/[^A-Z0-9]/g, "");
    if (!normalized || normalized.length > 20) return;
    setSymbol(normalized);
    if (normalized === activeSymbol) setRefreshKey((value) => value + 1);
    else setActiveSymbol(normalized);
  };

  const data = state.data;
  const score = Number(data?.scores?.demandQuality);
  const features = data?.features || {};
  const live = data?.sources?.live === true;
  const source = data?.sources?.klines || data?.sources?.market || "unknown";

  return (
    <section className="py-5">
      <div className="card overflow-hidden">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 px-5 py-4 border-b border-line">
          <div className="flex items-center gap-3">
            <span className="grid place-items-center w-9 h-9 rounded-xl bg-pine-50 text-pine-800">
              <Activity size={17} strokeWidth={1.8} />
            </span>
            <div>
              <p className="micro-label !text-[9px] text-gold-600">CYT · Backend calculation</p>
              <h2 className="font-display text-lg font-semibold tracking-tight">QDR Companion</h2>
              <p className="text-[11px] text-muted">Demand Quality dari Binance Kline, termasuk taker-buy dan jumlah transaksi.</p>
            </div>
          </div>

          <form onSubmit={submit} className="flex items-center gap-2">
            <input
              value={symbol}
              onChange={(event) => setSymbol(event.target.value.toUpperCase())}
              aria-label="Simbol aset QDR"
              placeholder="BTCUSDT"
              maxLength={20}
              className="focus-ring w-32 rounded-full border border-lineStrong bg-paper px-3 py-2 text-[12px] font-mono uppercase"
            />
            <button
              type="submit"
              disabled={state.loading}
              className="btn-primary focus-ring disabled:opacity-60"
            >
              <RefreshCw size={13} className={state.loading ? "animate-spin" : ""} />
              {state.loading ? "Loading" : "Load QDR"}
            </button>
          </form>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,2fr)]">
          <div className="px-5 py-5 lg:border-r border-line">
            <div className="flex items-center justify-between gap-2">
              <span className="micro-label !text-[9px]">Demand Quality Score</span>
              {data && (
                <span className={live ? "chip-live" : "chip border-gold-300 text-gold-700"}>
                  {live ? <><span className="live-dot" /> LIVE</> : "NON-LIVE SOURCE"}
                </span>
              )}
            </div>
            {state.loading && !data ? (
              <div className="skeleton mt-4 h-12 w-36" />
            ) : Number.isFinite(score) ? (
              <>
                <div className="mt-2 flex items-end gap-2">
                  <span className="font-display text-5xl font-semibold tracking-tight text-ink">{score.toFixed(1)}</span>
                  <span className="pb-1.5 text-sm text-muted">/ 100</span>
                </div>
                <div className="mt-3 h-2 overflow-hidden rounded-full bg-line">
                  <div className="h-full rounded-full bg-pine-700 transition-all" style={{ width: `${Math.max(0, Math.min(100, score))}%` }} />
                </div>
                <p className="mt-3 text-[11px] leading-5 text-muted">
                  {data.symbol || activeSymbol} · {data.approx ? "Perbandingan historis terbatas" : "Riwayat 90 candle tersedia"}
                </p>
              </>
            ) : (
              <p className="mt-4 text-sm text-muted">Skor belum tersedia.</p>
            )}
            {state.error && (
              <div className="mt-4 flex items-start gap-2 rounded-lg border border-[#E3B7AC] bg-[#F6E4E0] px-3 py-2 text-[11px] leading-5 text-[#8A3324]">
                <AlertCircle size={14} className="mt-0.5 shrink-0" />
                <span>{state.error}</span>
              </div>
            )}
            <p className="mt-4 text-[10px] leading-4 text-faint">
              Sumber: {source}
              {state.updatedAt ? ` · Diperbarui ${state.updatedAt.toLocaleTimeString()}` : ""}
            </p>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-px bg-line">
            {[
              ["Taker-buy conversion", pct(features.cashConversion)],
              ["Buyer participation", pct(features.grrAnalog)],
              ["Flow stability", number(features.flowStability, 3)],
              ["Trade growth", pct(features.participationGrowth)],
              ["Churn", pct(features.churn)],
              ["Retention quality", number(features.retentionQuality, 3)],
            ].map(([label, value]) => (
              <div key={label} className="bg-card px-4 py-4">
                <p className="text-[10px] leading-4 text-muted">{label}</p>
                <p className="mt-1 font-mono text-lg font-semibold text-ink">{value}</p>
              </div>
            ))}
          </div>
        </div>

        <div className="border-t border-line bg-paper px-5 py-3">
          <p className="text-[10.5px] leading-5 text-muted">
            QDR dihitung backend dari pertumbuhan volume organik, stabilitas transaksi, churn,
            buyer participation, dan rasio taker-buy. Skor ini tidak disamakan dengan SDR dan
            tidak dihitung ulang oleh Pine Script.
            {data?.approx ? " Data historis belum mencakup tiga blok 30 hari penuh." : ""}
            {!live && data ? " Perhatian: respons saat ini bukan sumber live, jadi jangan anggap sebagai kondisi pasar real-time." : ""}
          </p>
        </div>
      </div>
    </section>
  );
}
