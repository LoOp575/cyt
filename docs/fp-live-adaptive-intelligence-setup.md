# FP Live Adaptive Intelligence: Supabase setup

Run the SQL migrations in order:

1. `supabase/migrations/20261208_fp_live_prediction_memory.sql`
2. `supabase/migrations/20261208_fp_live_replay_engine.sql`
3. `supabase/migrations/20261208_fp_live_calibration_approval.sql`
4. `supabase/migrations/20261209_fp_live_orderbook_memory.sql`

The backend needs these Vercel environment variables:

- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `FP_LIVE_MEMORY_CRON_SECRET` (a long random secret for collection only)
- `FP_LIVE_CALIBRATION_SECRET` (a separate long random secret for replay jobs)
- `FP_LIVE_CALIBRATION_ADMIN_SECRET` (a third, separate long random secret for manual approval)


Do not expose any of these secrets to browser code. Keep the service-role key, memory cron secret, replay secret, and admin approval secret only in trusted server-side configuration.

## Enable five-minute memory collection

In Supabase SQL Editor, enable the `pg_cron`, `pg_net`, and `vault` extensions if they are not already enabled. Then store the deployed API base URL and the same cron secret configured in Vercel:

```sql
select vault.create_secret('https://cyt-theta.vercel.app', 'fp_live_api_base_url');
select vault.create_secret('REPLACE_WITH_THE_SAME_FP_LIVE_MEMORY_CRON_SECRET', 'fp_live_memory_cron_secret');
```

Schedule the authenticated collection endpoint every five minutes:

```sql
select cron.schedule(
  'fp-live-memory-every-five-minutes',
  '*/5 * * * *',
  $job$
  select net.http_get(
    url := (select decrypted_secret from vault.decrypted_secrets where name = 'fp_live_api_base_url' limit 1)
           || '/api/fp-live/memory/cron',
    headers := jsonb_build_object(
      'Authorization',
      'Bearer ' || (select decrypted_secret from vault.decrypted_secrets where name = 'fp_live_memory_cron_secret' limit 1)
    ),
    timeout_milliseconds := 55000
  );
  $job$
);
```

Verify the job with:

```sql
select jobid, jobname, schedule, active from cron.job
where jobname = 'fp-live-memory-every-five-minutes';
```

Inspect executions with:

```sql
select jobid, status, return_message, start_time, end_time
from cron.job_run_details
where jobid = (
  select jobid from cron.job where jobname = 'fp-live-memory-every-five-minutes'
)
order by start_time desc
limit 20;
```

## Run calibration replay

Call the replay endpoint manually after enough history has accumulated, using the dedicated `FP_LIVE_CALIBRATION_SECRET` header value:

```bash
curl -X POST -H "Authorization: Bearer $FP_LIVE_CALIBRATION_SECRET" \
  "https://cyt-theta.vercel.app/api/fp-live/memory/calibrate?horizonMin=30"
```

Run once per horizon (5, 15, 30, 60). Replay requires at least 100 valid, non-overlapping historical windows by default. It writes only a candidate. A candidate remains inactive until a human reviews and approves it in the registry.

The replay endpoint can be computationally expensive. Run it manually at first, not on the five-minute collector schedule.

Replay uses persisted closed 1m/5m candles plus timestamped live orderbook snapshots. The collector stores only snapshots returned by the real exchange feed (`live=true`); seed/fallback books are never persisted. Replay selects the newest snapshot captured at or before each forecast origin and rejects snapshots older than 10 minutes. It enables `orderbook_weight` search only when at least 80% of the replay origins have a fresh, causal real snapshot. Otherwise the parameter stays at baseline and the report shows the measured coverage.


## Human approval of a candidate

Review the candidate row in `fp_live_calibration_registry` first. Check its symbol, horizon, parameter values, checksum, train/holdout Brier scores, sample counts, and whether the improvement is economically meaningful. The replay endpoint does not activate it.

Only after review, call the admin-only approval endpoint with the separate Vercel secret:

```bash
curl -X POST \
  -H "Authorization: Bearer $FP_LIVE_CALIBRATION_ADMIN_SECRET" \
  "https://cyt-theta.vercel.app/api/fp-live/memory/approve/CANDIDATE_ID"
```

Approval uses a database transaction: it deactivates the previous active calibration for that symbol/horizon and activates the selected candidate atomically. FP Live reads only approved active rows. Never use the memory cron secret as the admin approval secret.
