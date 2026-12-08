-- Atomic human approval for an inactive FP Live calibration candidate.
create or replace function public.approve_fp_live_calibration(p_calibration_id text)
returns setof public.fp_live_calibration_registry
language plpgsql
security invoker
set search_path = public
as $$
declare
  candidate public.fp_live_calibration_registry%rowtype;
begin
  select * into candidate
  from public.fp_live_calibration_registry
  where calibration_id = p_calibration_id
  for update;

  if not found then
    raise exception 'calibration candidate not found';
  end if;
  if candidate.status <> 'candidate' or candidate.active then
    raise exception 'only an inactive candidate can be approved';
  end if;

  update public.fp_live_calibration_registry
  set active = false
  where symbol = candidate.symbol
    and horizon_min = candidate.horizon_min
    and active = true;

  return query
  update public.fp_live_calibration_registry
  set status = 'approved', active = true, approved_at = now()
  where calibration_id = p_calibration_id
    and status = 'candidate'
  returning *;
end;
$$;

revoke all on function public.approve_fp_live_calibration(text) from public, anon, authenticated;
grant execute on function public.approve_fp_live_calibration(text) to service_role;

-- Preserve the replay evidence alongside each candidate for later review.
alter table public.fp_live_calibration_registry
  add column if not exists validation jsonb not null default '{}'::jsonb;
