# FP Live Neuron Calibration Worker

## What runs

- The existing five-minute memory job continues collecting closed BTCUSDT 1m/5m candles, FP Live predictions, outcomes, and real orderbook snapshots.
- The calibration worker runs independently every minute after its scheduler is activated.
- A worker invocation creates or resumes one calibration job. It never computes the full replay in one HTTP request.
- The job freezes a causal dataset cutoff, then processes at most 20 replay origins per request for the baseline and each parameter candidate.
- Baseline and candidate evaluations use the same frozen origins and realized labels. Candidate work is resumable through persisted cursors and partial rows.
- The worker uses BTCUSDT / 5m first, requires at least 100 valid replay samples, uses a chronological 70/30 split with overlap purging, and requires at least a 0.5% Brier improvement on both train and holdout.
- A passing result is written as an inactive candidate. FP Live does not use it until an administrator explicitly approves it.
- A completed job has a six-hour cooldown. Failed jobs can be retried; stale running jobs are marked failed after 30 minutes.

## Database

Apply these migrations in order:

1. `20261209_fp_live_resumable_calibration_jobs.sql`
2. `20261209_fp_live_incremental_calibration_batches.sql`

Both schema changes are applied to the CYT Neuron Supabase project. The second migration adds phase/cursor state and nullable baseline metrics for incremental replay.

## Vercel

The backend needs the existing server-side variables:

- SUPABASE_URL
- SUPABASE_SERVICE_ROLE_KEY
- FP_LIVE_MEMORY_CRON_SECRET (or existing CRON_SECRET)

Routes:

- GET /api/fp-live/memory/worker (authenticated; one bounded batch per call)
- GET /api/fp-live/memory/calibration/status (read-only dashboard status)

The Neuron page displays baseline replay progress, candidate progress, baseline train/holdout Brier, and any stored inactive candidate.

## Scheduler activation

The worker scheduler is intentionally paused until the incremental worker is deployed and verified. After deployment, apply `20261209_fp_live_incremental_worker_schedule.sql`. It runs once per minute using the existing Vault entries `fp_live_api_base_url` and `fp_live_memory_cron_secret`.

Do not enable it against the old production deployment. The existing five-minute memory collector remains active and is independent of the calibration worker.

## Verify

```sql
select jobname, schedule, active
from cron.job
where jobname like 'fp-live-%';

select status, phase, count(*)
from public.fp_live_calibration_jobs
group by status, phase;

select id, status, phase, samples, baseline_cursor, window_count,
       next_candidate_index, candidate_cursor,
       jsonb_array_length(candidate_specs) as candidate_total,
       stored_candidate_id, created_at, updated_at
from public.fp_live_calibration_jobs
order by created_at desc limit 5;

select symbol, horizon_min, status, active, validation
from public.fp_live_calibration_registry
order by created_at desc limit 10;
```

A candidate is not proof of predictive edge by itself. Compare its holdout Brier with the frozen baseline and continue out-of-sample monitoring before approval.
