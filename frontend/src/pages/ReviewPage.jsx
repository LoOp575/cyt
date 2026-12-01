import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Maximize2,
  Minimize2,
  Search,
  Star,
  X,
} from "lucide-react";
import { fetchScreen, fetchScreenV2 } from "../lib/api";
import { fmtPrice, fmtUsdCompact } from "../lib/format";
import { useLiveTickers } from "../lib/useLiveTickers";
import ScannerSwitcher, { SCANNERS, baseAsset, cleanSymbol, scannerById } from "../components/ScannerSwitcher";
import {
  FpLivePanel,
  FpPanel,
  FpV2Panel,
  NeuronPanel,
  NotConnectedPanel,
  PumpPanel,
  ScreenerPanel,
} from "../components/ReviewPanels";

const ORIGIN_LABEL = {
  screener: { label: "Screener", to: "/" },
  pump: { label: "Pump Radar", to: "/pump-radar" },
  fp: { label: "Fokker–Planck", to: "/fokker-planck" },
  fpv2: { label: "FP v2 · Banding", to: "/fokker-planck-v2" },
  fplive: { label: "FP Live", to: "/fp-live" },
  neuron: { label: "Neuron", to: "/neuron" },
};

const PANELS = {
  screener: ScreenerPanel,
  pump: PumpPanel,
  fp: FpPanel,
  fpv2: FpV2Panel,
  fplive: FpLivePanel,
  neuron: NeuronPanel,
};

const STORE_KEY = "meridian.review.watchlist";

function readWatchlist() {
  try {
    const raw = window.localStorage.getItem(STORE_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr.filter((s) => typeof s === "string") : [];
  } catch {
    return [];
  }
}

function writeWatchlist(arr) {
  try {
    window.localStorage.setItem(STORE_KEY, JSON.stringify(arr.slice(0, 40)));
  } catch {
    /* storage penuh / diblokir: abaikan, fitur ini hanya kenyamanan */
  }
}

const TONE_TEXT = {
  long: "text-pine-700",
  watch: "text-gold-600",
  neutral: "text-muted",
  avoid: "text-down",
};

const VERDICT_CHIP = {
  long: "bg-pine-700 text-paper border-pine-700",
  watch: "bg-gold-100 text-gold-700 border-gold-300",
  neutral: "bg-paper text-muted border-lineStrong",
  avoid: "bg-[#F6E4E0] text-[#8A3324] border-[#E3B7AC]",
};

export default function ReviewPage() {
  const { symbol: routeSymbol } = useParams();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const symbol = cleanSymbol(routeSymbol);
  const tab = params.get("tab") && PANELS[params.get("tab")] ? params.get("tab") : "screener";
  const from = params.get("from") || "screener";

  const shellRef = useRef(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [verdict, setVerdict] = useState({ data: null, error: "", busy: true });
  const [coins, setCoins] = useState([]);
  const [watchlist, setWatchlist] = useState(() => readWatchlist());
  const [jump, setJump] = useState("");
  const [jumpOpen, setJumpOpen] = useState(false);

  const { ticks, live } = useLiveTickers(symbol ? [symbol] : []);
  const tick = ticks[symbol];

  /* --- verdict ringkas untuk header (sekali per koin) --- */
  const loadVerdict = useCallback(() => {
    let alive = true;
    setVerdict((s) => ({ ...s, busy: true, error: "" }));
    fetchScreenV2(symbol)
      .then((data) => alive && setVerdict({ data, error: "", busy: false }))
      .catch(
        (err) =>
          alive && setVerdict({ data: null, error: err?.message || "Gagal memuat verdict.", busy: false })
      );
    return () => {
      alive = false;
    };
  }, [symbol]);

  useEffect(() => {
    setVerdict({ data: null, error: "", busy: true });
    return loadVerdict();
  }, [loadVerdict]);

  /* --- daftar koin untuk prev/next (murah: 1 request daftar screener) --- */
  useEffect(() => {
    let alive = true;
    fetchScreen(18)
      .then((payload) => {
        if (!alive) return;
        const rows = payload?.data || [];
        setCoins(rows.map((r) => cleanSymbol(r.symbol || r.baseAsset)).filter(Boolean));
      })
      .catch(() => {
        if (alive) setCoins([]);
      });
    return () => {
      alive = false;
    };
  }, []);

  /* --- sinkron status fullscreen (termasuk keluar via Esc) --- */
  useEffect(() => {
    const onFsChange = () => setFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  const toggleFullscreen = useCallback(async () => {
    const el = shellRef.current;
    if (!el) return;
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await el.requestFullscreen?.();
    } catch {
      /* browser menolak (iframe / izin): abaikan, tampilan tetap bisa dipakai */
    }
  }, []);

  const selectTab = useCallback(
    (id) => {
      const next = new URLSearchParams(params);
      if (id === "screener") next.delete("tab");
      else next.set("tab", id);
      setParams(next, { replace: true });
      if (shellRef.current) shellRef.current.scrollTop = 0;
      window.scrollTo({ top: 0, behavior: "smooth" });
    },
    [params, setParams]
  );

  const cycle = useCallback(
    (dir) => {
      if (!coins.length) return;
      const idx = coins.indexOf(symbol);
      const nextIdx = idx === -1 ? 0 : (idx + dir + coins.length) % coins.length;
      const target = coins[nextIdx];
      if (!target || target === symbol) return;
      const next = new URLSearchParams(params);
      navigate(`/review/${target}${next.toString() ? `?${next.toString()}` : ""}`);
    },
    [coins, symbol, navigate, params]
  );

  // Panah kiri/kanan untuk pindah koin (tidak aktif saat mengetik di input)
  useEffect(() => {
    const onKey = (e) => {
      const tag = (e.target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (e.key === "ArrowRight") cycle(1);
      if (e.key === "ArrowLeft") cycle(-1);
      if (e.key === "f" && (e.metaKey || e.ctrlKey)) {
        e.preventDefault();
        toggleFullscreen();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cycle, toggleFullscreen]);

  const inWatchlist = watchlist.includes(symbol);
  const toggleWatch = () => {
    const next = inWatchlist ? watchlist.filter((s) => s !== symbol) : [symbol, ...watchlist];
    setWatchlist(next);
    writeWatchlist(next);
  };

  const submitJump = (e) => {
    e.preventDefault();
    const target = cleanSymbol(jump);
    if (!target) return;
    setJump("");
    setJumpOpen(false);
    const next = new URLSearchParams(params);
    navigate(`/review/${target}${next.toString() ? `?${next.toString()}` : ""}`);
  };

  const v = verdict.data;
  const tone = v?.verdictTone || "neutral";
  const Panel = PANELS[tab] || ScreenerPanel;
  const origin = ORIGIN_LABEL[from] || ORIGIN_LABEL.screener;

  const price = tick?.price ?? v?.price;
  const change = tick?.changePercent ?? v?.market?.priceChangePercent ?? 0;

  const tabDef = scannerById(tab);

  return (
    <div
      ref={shellRef}
      className={`${
        fullscreen ? "h-screen overflow-y-auto bg-paper" : ""
      } mx-auto w-full max-w-7xl px-4 pb-16 sm:px-6`}
    >
      {/* ---------------- sticky header ---------------- */}
      <div className="sticky top-0 z-30 -mx-4 mb-5 border-b border-line bg-paper/95 px-4 pb-3 pt-4 backdrop-blur sm:-mx-6 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Link
              to={origin.to}
              className="focus-ring inline-flex items-center gap-1.5 rounded-full border border-line bg-card px-2.5 py-1.5 text-[11.5px] font-medium text-muted transition-colors hover:border-pine-400 hover:text-ink"
              title={`Kembali ke ${origin.label}`}
            >
              <ArrowLeft size={13} />
              {origin.label}
            </Link>
            <span className="chip">Review Koin</span>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => setJumpOpen((s) => !s)}
              className="focus-ring inline-flex items-center gap-1.5 rounded-full border border-line bg-card px-2.5 py-1.5 text-[11.5px] font-medium text-muted transition-colors hover:border-pine-400 hover:text-ink"
              title="Lompat ke koin lain (tanda / )"
            >
              <Search size={13} />
              Ganti koin
            </button>
            <div className="inline-flex overflow-hidden rounded-full border border-line">
              <button
                type="button"
                onClick={() => cycle(-1)}
                disabled={!coins.length}
                className="px-2 py-1.5 text-muted transition-colors hover:bg-pine-50 hover:text-ink disabled:opacity-40"
                title="Koin sebelumnya (←)"
              >
                <ChevronLeft size={14} />
              </button>
              <button
                type="button"
                onClick={() => cycle(1)}
                disabled={!coins.length}
                className="border-l border-line px-2 py-1.5 text-muted transition-colors hover:bg-pine-50 hover:text-ink disabled:opacity-40"
                title="Koin berikutnya (→)"
              >
                <ChevronRight size={14} />
              </button>
            </div>
            <button
              type="button"
              onClick={toggleWatch}
              className={`focus-ring inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1.5 text-[11.5px] font-medium transition-colors ${
                inWatchlist
                  ? "border-gold-300 bg-gold-100 text-gold-700"
                  : "border-line bg-card text-muted hover:border-pine-400 hover:text-ink"
              }`}
              title="Simpan koin ke daftar pantau"
            >
              <Star size={13} fill={inWatchlist ? "currentColor" : "none"} />
              {inWatchlist ? "Dipantau" : "Pantau"}
            </button>
            <button
              type="button"
              onClick={toggleFullscreen}
              className="focus-ring inline-flex items-center gap-1.5 rounded-full border border-line bg-card px-2.5 py-1.5 text-[11.5px] font-medium text-muted transition-colors hover:border-pine-400 hover:text-ink"
              title="Layar penuh (Ctrl/Cmd + F)"
            >
              {fullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
              <span className="hidden sm:inline">{fullscreen ? "Keluar" : "Layar penuh"}</span>
            </button>
          </div>
        </div>

        {jumpOpen ? (
          <form onSubmit={submitJump} className="mt-2 flex items-center gap-2">
            <input
              autoFocus
              value={jump}
              onChange={(e) => setJump(e.target.value)}
              placeholder="Simbol koin, mis. ARB / PEPEUSDT"
              className="w-full max-w-xs rounded-full border border-lineStrong bg-card px-3 py-1.5 font-mono text-[12px] text-ink focus:border-pine-500 focus:outline-none"
            />
            <button type="submit" className="btn-primary !px-3 !py-1.5 text-[11.5px]">
              Buka
            </button>
            <button
              type="button"
              onClick={() => setJumpOpen(false)}
              className="rounded-full p-1.5 text-muted hover:text-ink"
            >
              <X size={14} />
            </button>
          </form>
        ) : null}

        <div className="mt-2 flex flex-wrap items-end justify-between gap-3">
          <div className="min-w-0">
            <h1 className="font-display text-3xl font-semibold tracking-tight text-ink sm:text-4xl">
              {baseAsset(symbol)}
              <span className="align-top text-xl text-faint sm:text-2xl">/USDT</span>
            </h1>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <span
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[10px] uppercase tracking-micro ${
                  VERDICT_CHIP[tone] || VERDICT_CHIP.neutral
                }`}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-current" />
                {v ? v.verdictLabel || v.verdict : verdict.error ? "verdict gagal" : "memuat…"}
              </span>
              {price != null ? (
                <span className="font-mono text-[13px] font-semibold tabular-nums text-ink">
                  ${fmtPrice(price)}
                  <span
                    className={`ml-1.5 text-[11px] font-medium ${
                      change > 0 ? "text-up" : change < 0 ? "text-down" : "text-muted"
                    }`}
                  >
                    {change > 0 ? "+" : ""}
                    {Number(change || 0).toFixed(2)}%
                  </span>
                </span>
              ) : null}
              {live ? <span className="chip-live">live</span> : null}
              {v?.market?.quoteVolume ? (
                <span className="font-mono text-[10.5px] text-muted">
                  vol 24h {fmtUsdCompact(v.market.quoteVolume)}
                </span>
              ) : null}
            </div>
          </div>

          <div className="text-right">
            <p className="micro-label !text-[9px]">Panel aktif</p>
            <p className={`font-display text-[15px] font-semibold ${TONE_TEXT.long}`}>{tabDef.label}</p>
          </div>
        </div>

        {/* menu alternatif antar-scanner */}
        <ScannerSwitcher
          symbol={symbol}
          active={tab}
          onSelectTab={selectTab}
          mode="both"
          currentPath="/review"
          className="mt-3 !shadow-none"
        />
      </div>

      {/* ---------------- panel ---------------- */}
      <Panel
        symbol={symbol}
        {...(tab === "screener"
          ? { prefetched: { shared: true, ...verdict, reload: loadVerdict } }
          : {})}
      />

      {/* ---------------- daftar pantau + koin lain ---------------- */}
      <div className="mt-8 grid gap-4 md:grid-cols-2">
        <div className="card p-5">
          <p className="micro-label">Daftar Pantau</p>
          {watchlist.length ? (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {watchlist.map((s) => (
                <Link
                  key={s}
                  to={`/review/${s}`}
                  className={`focus-ring inline-flex items-center gap-1 rounded-full border px-2.5 py-1 font-mono text-[11px] transition-colors ${
                    s === symbol
                      ? "border-pine-800 bg-pine-800 text-paper"
                      : "border-line bg-paper text-muted hover:border-pine-300 hover:text-ink"
                  }`}
                >
                  {baseAsset(s)}
                </Link>
              ))}
            </div>
          ) : (
            <p className="mt-2 text-[11.5px] leading-5 text-faint">
              Belum ada. Klik <strong>Pantau</strong> di header untuk menyimpan koin yang sering dicek —
              daftar ini tersimpan di browser kamu.
            </p>
          )}
        </div>

        <div className="card p-5">
          <p className="micro-label">Koin Lain di Screener</p>
          {coins.length ? (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {coins.map((s) => (
                <Link
                  key={s}
                  to={`/review/${s}`}
                  className={`focus-ring inline-flex items-center rounded-full border px-2.5 py-1 font-mono text-[11px] transition-colors ${
                    s === symbol
                      ? "border-pine-800 bg-pine-800 text-paper"
                      : "border-line bg-paper text-muted hover:border-pine-300 hover:text-ink"
                  }`}
                >
                  {baseAsset(s)}
                </Link>
              ))}
            </div>
          ) : (
            <p className="mt-2 text-[11.5px] text-faint">Daftar koin tidak tersedia saat ini.</p>
          )}
        </div>
      </div>

      <p className="mt-4 text-[10.5px] leading-4 text-faint">
        Review Koin menggabungkan panel ringkas tiap scanner untuk satu koin. Lab berat (spoofing order
        book, simulasi PDE, backtest walk-forward, akumulator WebSocket, weight lab) tetap dijalankan di
        halaman penuh masing-masing scanner — tombol <strong>Buka penuh</strong> di tiap panel sudah
        membawa simbol ini serta jalan kembali ke Review.
      </p>
    </div>
  );
}
