-- Extend FP Live observations for exact dual-resolution causal replay.
alter table public.fp_live_market_observations
  drop constraint if exists fp_live_market_observations_interval_check;

alter table public.fp_live_market_observations
  add constraint fp_live_market_observations_interval_check
  check (interval in ('1m', '5m'));

alter table public.fp_live_market_observations
  add column if not exists quote_volume double precision not null default 0,
  add column if not exists trades double precision not null default 0,
  add column if not exists taker_buy_quote double precision not null default 0;

create index if not exists fp_live_market_observations_replay
  on public.fp_live_market_observations (symbol, interval, candle_open_at asc);
