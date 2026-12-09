-- Resumable Neuron calibration jobs. One candidate is evaluated per worker invocation.
create table if not exists public.fp_live_calibration_jobs (
    id text primary key,
    symbol text not null,
    horizon_min integer not null check (horizon_min in (5, 15, 30, 60)),
    status text not null check (status in ('running', 'completed', 'failed')),
    dataset_cutoff timestamptz not null,
    samples integer not null default 0,
    stored_5m integer not null default 0,
    stored_1m integer not null default 0,
    orderbook_coverage double precision not null default 0,
    baseline_rows jsonb not null,
    train_indices jsonb not null,
    holdout_indices jsonb not null,
    baseline_train_brier double precision not null,
    baseline_holdout_brier double precision not null,
    candidate_specs jsonb not null default '[]'::jsonb,
    candidate_results jsonb not null default '[]'::jsonb,
    next_candidate_index integer not null default 0,
    summary jsonb,
    stored_candidate_id text,
    last_error text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    completed_at timestamptz,
    constraint fp_live_calibration_jobs_progress_nonnegative
        check (next_candidate_index >= 0 and samples >= 0),
    constraint fp_live_calibration_jobs_json_arrays
        check (
            jsonb_typeof(baseline_rows) = 'array'
            and jsonb_typeof(train_indices) = 'array'
            and jsonb_typeof(holdout_indices) = 'array'
            and jsonb_typeof(candidate_specs) = 'array'
            and jsonb_typeof(candidate_results) = 'array'
        )
);

create index if not exists fp_live_calibration_jobs_recent
    on public.fp_live_calibration_jobs (created_at desc);
create index if not exists fp_live_calibration_jobs_active
    on public.fp_live_calibration_jobs (status, created_at)
    where status = 'running';
-- A single active calibration protects against duplicate concurrent cron invocations.
create unique index if not exists fp_live_calibration_jobs_one_running
    on public.fp_live_calibration_jobs (status)
    where status = 'running';

alter table public.fp_live_calibration_jobs enable row level security;
grant select, insert, update on public.fp_live_calibration_jobs to service_role;
