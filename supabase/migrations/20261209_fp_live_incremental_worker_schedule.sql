-- Activate only after the incremental worker deployment is READY and verified.
-- The job advances a bounded 20-origin batch per minute.
do $$
declare
    existing_job bigint;
begin
    select jobid into existing_job from cron.job
    where jobname in (
        'fp-live-calibration-worker-every-five-minutes',
        'fp-live-calibration-worker-every-minute'
    )
    limit 1;
    if existing_job is not null then perform cron.unschedule(existing_job); end if;
    perform cron.schedule(
        'fp-live-calibration-worker-every-minute',
        '* * * * *',
        $worker$
        select net.http_get(
            url := (select decrypted_secret from vault.decrypted_secrets
                    where name = 'fp_live_api_base_url' limit 1)
                   || '/api/fp-live/memory/worker',
            headers := jsonb_build_object(
                'Authorization', 'Bearer ' ||
                (select decrypted_secret from vault.decrypted_secrets
                 where name = 'fp_live_memory_cron_secret' limit 1)
            ),
            timeout_milliseconds := 55000
        );
        $worker$
    );
end $$;
