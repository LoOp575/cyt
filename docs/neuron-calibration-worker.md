# FP Live Neuron Calibration Worker

## What runs

- The existing five-minute memory job continues collecting closed BTCUSDT 1m/5m candles, FP Live predictions, outcomes, and real orderbook snapshots.
- The calibration worker is a separate five-minute job.
- The first worker invocation freezes a causal dataset cutoff and computes the baseline replay.
- Each later invocation evaluates exactly one bounded parameter candidate against the same origins and labels.
- The worker uses BTCUSDT / 5m first, requires at least 100 valid replay samples, uses a chronological 70/30 split with overlap purging, and requires at least a 0.5% Brier improvement on both train and holdout.
- A passing result is written as an inactive candidate. FP Live does not use it until an administrator explicitly approves it.
- A completed job has a six-hour cooldown. Failed jobs can be retried; stale running jobs are marked failed after 30 minutes.

## Database

Apply 20261209_fp_live_resumable_calibration_jobs.sql.

This creates fp_live_calibration_jobs, which stores the frozen baseline rows, split indices, candidate list, progress, and results. The migration has already been applied to the CYT Neuron Supabase project.

## Vercel

The backend needs the existing server-side variables:

- SUPABASE_URL
- SUPABASE_SERVICE_ROLE_KEY
- FP_LIVE_MEMORY_CRON_SECRET (or existing CRON_SECRET)

Routes:

- GET /api/fp-live/memory/worker (authenticated; called by Supabase pg_cron)
- GET /api/fp-live/memory/calibration/status (read-only dashboard status)

The Neuron page displays replay sample count, candidate progress, baseline train/holdout Brier, and any stored inactive candidate.

## Scheduler activation

Only after the Vercel deployment contains the worker routes, apply 20261209_fp_live_calibration_worker_schedule.sql.

It schedules the worker every five minutes using the existing Vault entries fp_live_api_base_url and fp_live_memory_cron_secret. Do not apply this scheduler migration against an older production deployment: the old backend does not expose the worker route.

## Verify

```sql
select jobname, schedule, active
from cron.job
where jobname in ('fp-live-memory-every-five-minutes', 'fp-live-calibration-worker-every-five-minutes');

select status, count(*) from public.fp_live_calibration_jobs group by status;

select id, status, samples, next_candidate_index,
       jsonb_array_length(candidate_specs) as candidate_total,
       stored_candidate_id, created_at, updated_at
from public.fp_live_calibration_jobs order by created_at desc limit 5;

select symbol, horizon_min, status, active, validation
from public.fp_live_calibration_registry order by created_at desc limit 10;
```

A candidate is not proof of predictive edge by itself. Compare its holdout Brier with the frozen baseline and continue out-of-sample monitoring before approval.