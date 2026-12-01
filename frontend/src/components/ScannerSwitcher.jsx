import React from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { ArrowUpRight, Crosshair, Layers, Radar, ScanLine, Waves, Zap } from "lucide-react";

/**
 * Menu alternatif antar-scanner untuk SATU koin.
 *
 * Dipakai di Review Koin (/review/:symbol) dan disuntikkan ke tiap halaman
 * scanner (Screener, Pump Radar, FP, FP v2, FP Live). Tujuannya: dari koin
 * yang sedang dibuka, pindah scanner tanpa keluar ke menu utama dan tanpa
 * mengetik ulang simbol.
 *
 * `mode="review"`  → tab: tukar panel DI DALAM Review (tanpa muat ulang halaman).
 * `mode="page"`    → tautan halaman penuh scanner (lab berat tetap di sana).
 * `mode="both"`    → tab + tautan halaman penuh (dipakai di Review).
 */

export function cleanSymbol(raw) {
  const up = String(raw || "")
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, "");
  if (!up) return "";
  return up.endsWith("USDT") ? up : `${up}USDT`;
}

export function baseAsset(sym) {
  return String(sym || "").replace(/USDT$/, "");
}

export const SCANNERS = [
  {
    id: "screener",
    label: "Screener",
    short: "Screener",
    path: (sym) => `/token/${sym}`,
    icon: ScanLine,
    blurb: "Kualitas permintaan: verdict, skor, filter, exit trigger.",
  },
  {
    id: "pump",
    label: "Pump Radar",
    short: "Pump",
    path: (sym) => `/pump-radar?symbol=${sym}`,
    icon: Radar,
    blurb: "Anomali volume harian & mingguan di futures.",
  },
  {
    id: "fp",
    label: "Fokker–Planck",
    short: "FP",
    path: (sym) => `/fokker-planck/${sym}?tab=asset`,
    icon: Waves,
    blurb: "Distribusi harga 7 hari: P(stabil), P(upside), ekor crash.",
  },
  {
    id: "fpv2",
    label: "FP v2 · Banding",
    short: "FP v2",
    path: (sym) => `/fokker-planck-v2/${sym}?tab=asset`,
    icon: Layers,
    blurb: "v1 vs v2 berdampingan: kesepakatan rezim & irisan kurva.",
  },
  {
    id: "fplive",
    label: "FP Live",
    short: "FP Live",
    path: (sym) => `/fp-live/${sym}`,
    icon: Zap,
    blurb: "Kecenderungan 5–60 menit: PDE intraday + order book anti-spoof.",
  },
  {
    id: "neuron",
    label: "Neuron",
    short: "Neuron",
    path: () => "/neuron",
    icon: Crosshair,
    blurb: "Saraf tunggal + mesin Meridian v2 (5 sinyal + veto).",
  },
];

export function scannerById(id) {
  return SCANNERS.find((s) => s.id === id) || SCANNERS[0];
}

export function reviewPath(sym, tab) {
  const clean = cleanSymbol(sym);
  const q = tab && tab !== "screener" ? `?tab=${tab}` : "";
  return `/review/${clean}${q}`;
}

/** Hitung scanner yang sedang aktif dari pathname halaman. */
export function activeScannerFromPath(pathname) {
  const p = String(pathname || "");
  if (p.startsWith("/pump-radar")) return "pump";
  if (p.startsWith("/fokker-planck-v2")) return "fpv2";
  if (p.startsWith("/fokker-planck")) return "fp";
  if (p.startsWith("/fp-live")) return "fplive";
  if (p.startsWith("/neuron")) return "neuron";
  return "screener";
}

/**
 * Bar menu alternatif.
 *
 * Props:
 * - symbol: simbol koin (boleh "btc" / "BTC" / "BTCUSDT")
 * - active: id scanner aktif
 * - onSelectTab: bila diisi → klik tab memanggil callback (mode Review, tanpa navigasi)
 * - mode: "review" | "page" | "both"
 * - currentPath: (opsional) path halaman sekarang, untuk menandai scanner asal
 */
export default function ScannerSwitcher({
  symbol,
  active = "screener",
  onSelectTab = null,
  mode = "both",
  currentPath,
  className = "",
}) {
  const sym = cleanSymbol(symbol);
  const location = useLocation();
  const navigate = useNavigate();
  const here = currentPath || location.pathname;
  const current = activeScannerFromPath(here);
  const activeDef = scannerById(active);

  return (
    <div className={`rounded-2xl border border-line bg-card px-3 py-2.5 shadow-card ${className}`}>
      <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2 min-w-0">
          <span className="micro-label shrink-0">Cek di</span>
          <div
            role={onSelectTab ? "tablist" : "navigation"}
            aria-label="Pindah scanner untuk koin ini"
            className="flex items-center gap-1.5 overflow-x-auto -mx-1 px-1"
          >
            {SCANNERS.map((s) => {
              const Icon = s.icon;
              const isActive = s.id === active;
              const isHere = s.id === current && here !== "/";
              const content = (
                <>
                  <Icon size={13} strokeWidth={2} />
                  <span>{s.short}</span>
                  {isHere && here !== "/" ? (
                    <span
                      className={`h-1 w-1 rounded-full ${
                        isActive ? "bg-gold-300" : "bg-pine-600"
                      }`}
                      title="Halaman ini"
                    />
                  ) : null}
                </>
              );
              const base =
                "focus-ring inline-flex shrink-0 items-center gap-1.5 rounded-full border px-3 py-1.5 text-[12px] font-medium transition-colors";
              const tone = isActive
                ? "border-pine-800 bg-pine-800 text-paper"
                : "border-line bg-paper text-muted hover:border-pine-300 hover:text-ink";

              if (onSelectTab) {
                return (
                  <button
                    key={s.id}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    onClick={() => onSelectTab(s.id)}
                    className={`${base} ${tone}`}
                  >
                    {content}
                  </button>
                );
              }
              return (
                <Link key={s.id} to={s.path(sym)} className={`${base} ${tone}`} title={s.blurb}>
                  {content}
                </Link>
              );
            })}
          </div>
        </div>

        {mode === "both" && onSelectTab ? (
          <button
            type="button"
            onClick={() => navigate(activeDef.path(sym))}
            className="btn-ghost shrink-0 !px-3 !py-1.5 text-[11.5px]"
            title={`Buka halaman penuh ${activeDef.label}`}
          >
            Buka {activeDef.short} penuh
            <ArrowUpRight size={13} />
          </button>
        ) : null}
      </div>
      {activeDef.blurb ? (
        <p className="mt-2 text-[11px] leading-4 text-faint">{activeDef.blurb}</p>
      ) : null}
    </div>
  );
}
