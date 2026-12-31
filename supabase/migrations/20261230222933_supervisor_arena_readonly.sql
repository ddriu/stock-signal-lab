-- Fixed deployment, no tokens, recipients, orders, financial data or write operations.
-- The exposed wrapper is invoker-only. Only the private aggregate needs table access.
create function arena_private.supervisor_arena_status(p_session date, p_close date, p_open timestamptz)
returns jsonb language sql stable strict security definer set search_path = '' as $$
  with league as (
    select state s from arena_private.league where id is true
  ), candidates as (
    select s->'pending'->'source' source, s->'pending'->'plans' plans from league
      where s#>>'{pending,source,execution_day}' = to_char(p_session, 'YYYY-MM-DD')
    union all
    select r, r->'models' from league, jsonb_array_elements(s->'rounds') r
      where r->>'execution_day' = to_char(p_session, 'YYYY-MM-DD')
  ), players as (
    select distinct nullif(m->>'id','') id from league, jsonb_array_elements(s->'competitors') m
  ), checks as (
    select c.source, c.plans,
      (select count(*) from players p
         where c.plans ? p.id
           and (c.plans->p.id->>'decided_at')::timestamptz < p_open
           and (c.plans->p.id->>'decided_at')::timestamptz <= now()) n,
      exists (
        select 1 from public.daily_score_reports d
        where d.owner = 'ddriu' and d.market_date = p_close
          and d.report_id = c.source->>'source_report_id'
          and d.report_json#>'{arena_quality,authorized}' = 'true'::jsonb
          and d.report_json#>>'{arena_quality,manifest_id}' = c.source->>'quality_manifest_id'
      ) authorized
    from candidates c
  )
  select jsonb_build_object(
    'rounds', (select count(*) from candidates),
    'decisions', coalesce((select max(n) from checks),0),
    'verified', (select count(*) from checks) = 1
        and jsonb_array_length(s->'competitors') = 4
        and (select count(id) from players) = 4
        and exists (select 1 from checks where authorized
          and source->>'signal_day' = to_char(p_close, 'YYYY-MM-DD')
          and (source->>'open_at')::timestamptz = p_open
          and source->>'quality_status' = 'verified'
          and jsonb_typeof(plans) = 'object'
          and not exists (select 1 from jsonb_object_keys(plans) k where k not in (select id from players))),
    'paused', s ? 'data_quality_pause' and s#>'{data_quality_pause,paused}' is distinct from 'false'::jsonb,
    'normal', (s->'daily_mail'->to_char(p_session, 'YYYY-MM-DD'))->>'status',
    'summary', (s->'daily_mail'->('summary:' || to_char(p_close, 'YYYY-MM-DD')))->>'status'
  ) from league;
$$;
revoke all on function arena_private.supervisor_arena_status(date,date,timestamptz) from public, anon, authenticated;
grant execute on function arena_private.supervisor_arena_status(date,date,timestamptz) to service_role;

create function public.supervisor_arena_status(p_session date, p_close date, p_open timestamptz)
returns jsonb language sql stable strict security invoker set search_path = '' as $$
  select arena_private.supervisor_arena_status(p_session, p_close, p_open);
$$;
revoke all on function public.supervisor_arena_status(date,date,timestamptz) from public, anon, authenticated;
grant execute on function public.supervisor_arena_status(date,date,timestamptz) to service_role;
