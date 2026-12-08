-- CYT Adaptive Intelligence: append-only FP Live prediction memory
-- Run in the Supabase SQL Editor for the CYT project.
create table if not exists public.fp_live_prediction_memory (
  id text primary key,
  symbol text not null,
  horizon_min integer not null check (horizon_min in (5, 15, 30, 60)),
  candle_open_at timestamptz not null,
  predicted_at timestamptz not null,
  target_at timestamptz not null,
  reference_price double precision not null check (reference_price > 0),
  probability_up double precision not null check (probability_up >= 0 and probability_up <= 1),
  direction text not null check (direction in ('UP', 'DOWN', 'FLAT')),
  call text not null,
  forecast_stats jsonb not null default '{}'::jsonb,
  trigger_snapshot jsonb not null default '{}'::jsonb,
  formula_version text not null,
  calibration_version text not null default 'baseline',
  status text not null default 'pending' check (status in ('pending', 'labeled')),
  actual_price double precision,
  actual_return double precision,
  actual_direction text,
  is_correct boolean,
  brier_score double precision,
  labeled_at timestamptz,
  source text not null,
  created_at timestamptz not null default now(),
  constraint fp_live_memory_label_consistency check (
    (status = 'pending' and actual_price is null and labeled_at is null)
    or (status = 'labeled' and actual_price is not null and labeled_at is not null)
  )
);

create index if not exists fp_live_memory_symbol_horizon_time
  on public.fp_live_prediction_memory (symbol, horizon_min, predicted_at desc);
create index if not exists fp_live_memory_pending_target
  on public.fp_live_prediction_memory (symbol, status, target_at);

alter table public.fp_live_prediction_memory enable row level security;
-- No client policies: service-role access only from trusted backend code.

-- Raw closed 5m candles are stored once for causal historical replay.
create table if not exists public.fp_live_market_observations (
  symbol text not null,
  interval text not null check (interval = '5m'),
  candle_open_at timestamptz not null,
  open double precision not null,
  high double precision not null,
  low double precision not null,
  close double precision not null,
  volume double precision not null,
  taker_buy_base double precision not null default 0,
  source text not null,
  created_at timestamptz not null default now(),
  primary key (symbol, interval, candle_open_at)
);
create index if not exists fp_live_market_observations_time
  on public.fp_live_market_observations (symbol, interval, candle_open_at desc);
alter table public.fp_live_market_observations enable row level security;

-- Approved calibration registry. Candidates remain inactive until explicitly approved.
create table if not exists public.fp_live_calibration_registry (
  calibration_id text primary key,
  contract_version integer not null check (contract_version = 1),
  version text not null,
  symbol text not null,
  horizon_min integer not null check (horizon_min in (0, 5, 15, 30, 60)),
  regime text not null default 'any',
  parameters jsonb not null,
  checksum text not null,
  status text not null check (status in ('candidate', 'approved', 'rejected')),
  active boolean not null default false,
  approved_at timestamptz,
  created_at timestamptz not null default now(),
  check (not active or (status = 'approved' and approved_at is not null))
);
create unique index if not exists fp_live_one_active_calibration_context
  on public.fp_live_calibration_registry (symbol, horizon_min)
  where active = true;
create index if not exists fp_live_calibration_lookup
  on public.fp_live_calibration_registry (symbol, horizon_min, status, active);
alter table public.fp_live_calibration_registry enable row level security;
