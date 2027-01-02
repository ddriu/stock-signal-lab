create table supervisor_private.notices (
    market_day date not null,
    slot text not null check (slot in ('10:45','14:30')),
    attempted_at timestamptz not null,
    status text not null check (status in ('reserved','unconfigured','accepted','failed','uncertain')),
    http_status integer,
    primary key (market_day, slot)
);
alter table supervisor_private.notices enable row level security;
revoke all on supervisor_private.notices from public, anon, authenticated, service_role;

-- Three minutes after each slot: detect even a missing check. Never rescan
-- old dates, retry an ambiguous response, or contact the reporting services.
create function supervisor_private.notify_incident() returns void
language plpgsql volatile security invoker set search_path = '' as $$
declare
    observed timestamptz := statement_timestamp();
    local_time timestamp := observed at time zone 'Europe/Madrid';
    d date := local_time::date;
    turn text := case to_char(local_time,'HH24:MI')
        when '10:48' then '10:45' when '14:33' then '14:30' end;
    fault jsonb;
    key_value text;
    sender text;
    recipient text;
    detail text;
    answer extensions.http_response;
    delivery_state text := 'unconfigured';
    response_status integer;
begin
    if turn is null or extract(isodow from d)>5 then return; end if;
    fault := supervisor_private.incident(turn);
    if fault is null then return; end if;
    insert into supervisor_private.notices(market_day,slot,attempted_at,status)
        values(d,turn,observed,'reserved') on conflict do nothing;
    if not found then return; end if;

    begin
        select btrim(email) into recipient from public.email_alert_preferences
            where owner='ddriu' and enabled;
        select btrim(decrypted_secret) into key_value from vault.decrypted_secrets
            where name='stock_supervisor_resend_key';
        select btrim(decrypted_secret) into sender from vault.decrypted_secrets
            where name='stock_supervisor_from';
        if key_value ~ '^re_[A-Za-z0-9_-]+$'
           and sender ~ '^[^[:space:]<>,;@]+@[^[:space:]<>,;@]+[.][^[:space:]<>,;@]+$'
           and recipient ~ '^[^[:space:]<>,;@]+@[^[:space:]<>,;@]+[.][^[:space:]<>,;@]+$' then
            select string_agg(case code
                when 'NO_CHECK' then 'No consta el control programado en Supabase.'
                when 'CALENDAR' then 'Falta cobertura del calendario de mercado.'
                when 'UNVERIFIED' then 'No se ha podido comprobar el estado de las aplicaciones.'
                when 'RADAR' then format('Favoritas verificadas: %s de %s.',fault->>'checked',fault->>'total')
                when 'STOCK' then 'No se acredita un envío único y válido de Stock.'
                when 'ARENA' then format('Revisar Arena: %s ronda(s), %s de 4 decisiones.',
                    fault->>'rounds',fault->>'decisions')
                when 'MAIL_ARENA' then 'No se acredita un único correo normal aceptado de Arena.'
                when 'DUPLICATE' then 'Hay indicios de duplicidad en los registros.'
                else 'Revisar el resultado del supervisor.' end, chr(10))
            into detail from jsonb_array_elements_text(fault->'issues') t(code);

            delivery_state := 'uncertain';
            answer := extensions.http(row(
                'POST', 'https://api.resend.com/emails',
                array[
                    row('Authorization','Bearer ' || key_value)::extensions.http_header,
                    row('Idempotency-Key','stock-arena/' || to_char(d,'YYYY-MM-DD') || '/' ||
                        replace(turn,':',''))::extensions.http_header,
                    row('User-Agent','Stock-Arena-Supervisor/1.0')::extensions.http_header
                ], 'application/json',
                jsonb_build_object(
                    'from',sender,'to',array[recipient],
                    'subject',format('Incidencia Stock y Arena · %s · %s Madrid',to_char(d,'DD/MM/YYYY'),turn),
                    'text',detail || chr(10) || 'El supervisor solo comprueba. No repite rondas ni reenvía informes.'
                )::text
            )::extensions.http_request);
            response_status := answer.status;
            if response_status between 200 and 299 and
               nullif(answer.content::jsonb->>'id','') is not null then
                delivery_state := 'accepted';
            elsif response_status between 400 and 499 then
                delivery_state := 'failed';
            end if;
        end if;
    exception when others then
        -- A network error is ambiguous. Never log the exception or retry.
        delivery_state := 'uncertain';
    end;
    update supervisor_private.notices set status=delivery_state,http_status=response_status
        where market_day=d and slot=turn;
end
$$;
revoke all on function supervisor_private.notify_incident() from public, anon, authenticated, service_role;
select cron.schedule('stock-arena-resend-1045','48 8,9 * * 1-5',
    'select supervisor_private.notify_incident()');
select cron.schedule('stock-arena-resend-1430','33 12,13 * * 1-5',
    'select supervisor_private.notify_incident()');
