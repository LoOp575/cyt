-- Convert calibration replay into resumable bounded batches.
alter table public.fp_live_calibration_jobs
    add column if not exists phase text not null default 'baseline',
    add column if not exists window_count integer not null default 100,
    add column if not exists baseline_cursor integer not null default 0,
    add column if not exists candidate_cursor integer not null default 0,
    add column if not exists candidate_partial_rows jsonb not null default '[]'::jsonb;

alter table public.fp_live_calibration_jobs
    alter column baseline_rows set default '[]'::jsonb,
    alter column baseline_train_brier drop not null,
    alter column baseline_holdout_brier drop not null;

update public.fp_live_calibration_jobs
set phase = case
    when status = 'completed' then 'completed'
    when status = 'failed' then 'failed'
    else 'baseline'
end
where phase is null;

alter table public.fp_live_calibration_jobs
    add constraint fp_live_calibration_jobs_batch_progress_nonnegative
    check (window_count >= 0 and baseline_cursor >= 0 and candidate_cursor >= 0);
