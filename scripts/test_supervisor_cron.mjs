// Run with Node and @electric-sql/pglite. All clocks, tables and Cron jobs are local fixtures.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { PGlite } from '@electric-sql/pglite';

const migration = await readFile(new URL(
  '../supabase/migrations/20261231150234_market_supervisor_cron.sql', import.meta.url), 'utf8');
const db = new PGlite();
const query = async (sql, args = []) => (await db.query(sql, args)).rows;
const am = '2027-01-05T09:45:01Z', pm = '2027-01-05T13:30:02Z';
const healthy = { rounds: 1, decisions: 4, verified: true, paused: false, normal: 'accepted', summary: null };
const arena = changes => query('update arena_private.fixture set result=$1::jsonb', [{...healthy, ...changes}]);
const observe = async when =>
  (await query('select supervisor_private.evaluate($1::timestamptz) as result', [when]))[0].result;
async function expect(when, issues = [], waiting = []) {
  const result = await observe(when);
  assert.deepEqual(result.issues.toSorted(), issues.toSorted(), JSON.stringify(result));
  assert.deepEqual(result.waiting.toSorted(), waiting.toSorted(), JSON.stringify(result));
  return result;
}

try {
  await db.exec(`
    create role anon; create role authenticated; create role service_role bypassrls;
    create schema cron;
    create table cron.job(jobid bigint generated always as identity, jobname text, schedule text, command text);
    create function cron.schedule(text,text,text) returns bigint language sql as $$
      insert into cron.job(jobname,schedule,command) values ($1,$2,$3) returning jobid
    $$;
    create schema arena_private;
    create table arena_private.fixture(result jsonb);
    insert into arena_private.fixture values (null);
    create function arena_private.supervisor_arena_status(date,date,timestamptz)
    returns jsonb language sql stable strict as $$
      select result from arena_private.fixture
      where $1 <> date '2027-01-05' or ($2 = date '2027-01-04' and $3 = '2027-01-05 14:30Z')
    $$;
    create table public.favorites(owner text, ticker text);
    create table public.radar_review_checkpoints(owner text, checkpoint jsonb);
    create table public.email_alert_preferences(owner text, email text, enabled boolean);
    create table public.daily_digest_deliveries(owner text, market_date date, delivery_key text,
      stock_report_id text, status text, finished_at timestamptz);
    create table public.stock_close_reports(owner text, market_date date, report_id text, report_json jsonb);
    insert into public.email_alert_preferences values ('ddriu',' Test@Example.Invalid ',true);
    insert into public.stock_close_reports values ('ddriu','2027-01-04','report',
        '{"as_of":"2027-01-04","review_mode":"stock_close_digest"}');
    insert into public.favorites select 'ddriu','ZZ'||i from generate_series(1,19) as i;
    insert into public.favorites values ('ddriu','1801'), ('ddriu','1801.HK'),
      ('ddriu','BTC-USD'), ('another','Z');
  `);
  const key = createHash('sha256').update(JSON.stringify([
    'ddriu','test@example.invalid','2027-01-04','daily_v1',
  ])).digest('hex');
  await query(`insert into public.daily_digest_deliveries values
    ('ddriu','2027-01-04',$1,'report','sent','2027-01-05 08:00Z'),
    ('another','2027-01-04','other','report','sent',now())`, [key]);
  const checkpoint = {version: 1, mode: 'analysis', sessions: {}, outcomes: {}};
  for (let i=0; i<=18; i++) {
    // By the morning Madrid check, Hong Kong has closed today; New York has not.
    const ticker = i ? 'ZZ'+i : '1801.HK';
    const day = i ? '2027-01-04' : '2027-01-05';
    checkpoint.sessions[ticker] = day;
    checkpoint.outcomes[ticker] = {price_date: day, status: i ? 'complete' : 'partial',
      price_verified: true, snapshot_id: 'a'.repeat(64)};
  }
  await query("insert into public.radar_review_checkpoints values ('ddriu',$1::jsonb)", [checkpoint]);
  await arena({});
  // PGlite has no cron worker. Replace only platform wiring and the wall clock.
  await db.exec(migration.replace(/create extension (?:if not exists )?pg_cron[^;]*;/ig,'')
    .replaceAll('statement_timestamp()', "current_setting('fake.clock')::timestamptz"));

  for (const role of ['anon', 'authenticated', 'service_role']) {
    const [access] = await query(`select
      has_schema_privilege($1,'supervisor_private','USAGE') as usage,
      has_table_privilege($1,'supervisor_private.checks','SELECT') as read,
      has_function_privilege($1,'supervisor_private.tick()','EXECUTE') as run,
      has_function_privilege($1,'supervisor_private.evaluate(timestamptz)','EXECUTE') as audit`, [role]);
    assert.deepEqual(access, {usage: false, read: false, run: false, audit: false}, role);
  }
  assert.equal((await query(`select relrowsecurity from pg_class
    where oid='supervisor_private.checks'::regclass`))[0].relrowsecurity, true);
  const jobs = await query('select schedule,command from cron.job');
  assert.deepEqual(jobs.filter(j => j.command.includes('supervisor_private.tick('))
    .map(j => j.schedule).sort(), ['30 12,13 * * 1-5', '45 8,9 * * 1-5']);
  assert.doesNotMatch(JSON.stringify(jobs), /https?:|@|bearer|password|daily_mail|daily_digest/i);

  for (const when of ['2027-01-01T09:45Z', '2027-01-02T13:30Z', '2027-01-05T08:45Z',
      '2027-07-06T09:45Z', '2027-07-06T13:30Z']) {
    assert.equal(await observe(when), null, when);
  }
  for (const when of ['2027-07-06T08:45Z', '2027-07-06T12:30Z']) {
    assert.ok(await observe(when), when);
  }
  assert.ok((await observe('2027-01-04T09:45Z')).issues.includes('STOCK'),
    'The Thursday digest was due over the New Year break');
  const ok = await expect(am);
  assert.equal(ok.stock, 'sent');
  assert.equal(ok.checked, 19);
  assert.equal(ok.total, 20);
  await expect(pm);

  await db.exec("update public.radar_review_checkpoints set checkpoint=jsonb_set(checkpoint, " +
    "'{outcomes,ZZ2,price_verified}','false')");
  assert.equal((await expect(am, [], ['RADAR'])).checked, 18);
  await expect(pm, ['RADAR']);
  await db.exec("update public.radar_review_checkpoints set checkpoint='{}'");
  await expect(am, ['RADAR']);
  await query('update public.radar_review_checkpoints set checkpoint=$1::jsonb', [checkpoint]);

  await db.exec(`insert into public.daily_digest_deliveries values
    ('ddriu','2027-01-04','other','report','sent',now())`);
  await expect(am, ['DUPLICATE','STOCK']);
  await db.exec("delete from public.daily_digest_deliveries where delivery_key='other'");
  for (const status of ['failed','uncertain']) {
    await query('update public.daily_digest_deliveries set status=$1',[status]);
    await expect(am,['STOCK']);
  }
  await db.exec("update public.daily_digest_deliveries set status='reserved'");
  await arena({rounds: 0, decisions: 0, verified: false, normal: null});
  const pending = ['STOCK','ARENA','MAIL_ARENA'];
  await expect(am, [], pending);
  await expect(pm, pending);
  await arena({});
  await db.exec("update public.daily_digest_deliveries set status='sent', delivery_key='wrong'");
  await expect(am,['STOCK']);
  await query('update public.daily_digest_deliveries set delivery_key=$1', [key]);
  await db.exec("update public.stock_close_reports set report_id='wrong'");
  await expect(am,['STOCK']);
  await db.exec("update public.stock_close_reports set report_id='report'");
  for (const changes of [{decisions:3}, {verified:false}, {paused:true}]) {
    await arena(changes);
    await expect(am, ['ARENA']);
  }
  await arena({rounds:2, verified:false});
  await expect(am, ['DUPLICATE','ARENA']);
  await arena({summary:'accepted'});
  await expect(am, ['DUPLICATE','MAIL_ARENA']);

  const tick = async when => {
    await query("select set_config('fake.clock',$1,false)", [when]);
    await db.exec("select supervisor_private.tick()");
  };
  const checks = () => query('select slot,result from supervisor_private.checks order by market_day,slot');
  const incident = async (when, slot='10:45') => {
    await query("select set_config('fake.clock',$1,false)", [when]);
    return (await query('select supervisor_private.incident($1) as alert',[slot]))[0].alert;
  };
  assert.equal(await incident('2027-01-01T10:00Z'), null);
  assert.equal(await incident('2027-01-05T09:46Z'), null);
  assert.deepEqual((await incident('2027-01-05T09:48Z')).issues, ['NO_CHECK']);
  assert.deepEqual(await checks(), [], 'No backfill or persisted observations on preview');
  await tick('2027-01-01T09:45Z');
  await tick('2027-01-05T08:45Z');
  assert.deepEqual(await checks(), []);
  await arena({});
  await tick(am);
  await arena({normal:null});
  await tick(am);
  await tick(pm);
  await tick(pm);
  const rows = await checks();
  assert.deepEqual(rows.map(row => row.slot), ['10:45','14:30']);
  assert.deepEqual(rows[0].result.issues, []);
  assert.deepEqual(rows[1].result.issues, ['MAIL_ARENA']);
  assert.equal(await incident('2027-01-05T09:48Z'), null);
  assert.deepEqual((await incident('2027-01-05T13:33Z','14:30')).issues, ['MAIL_ARENA']);
  await query("update public.radar_review_checkpoints set checkpoint=$1::jsonb",
    [JSON.stringify(checkpoint).replaceAll('2027-01-04','2027-01-06').replaceAll('2027-01-05','2027-01-07')]);
  await tick('2027-01-07T09:45Z');
  assert.equal(await incident('2027-01-07T09:48Z'), null, 'Normal early wait must be silent');
  assert.doesNotMatch(JSON.stringify(rows), /@|snapshot_id|delivery_key|stock_report_id/);
  assert.deepEqual((await query('select result from arena_private.fixture'))[0].result,
    {...healthy, normal:null}, 'A missing Arena mail must stay missing');
  assert.deepEqual(await query('select status from public.daily_digest_deliveries'), [{status:'sent'}]);
  // A SQL error becomes an incident, not a lost slot or a raw exception with private data.
  await db.exec(`create or replace function arena_private.supervisor_arena_status(date,date,timestamptz)
    returns jsonb language plpgsql stable strict as $$
    begin raise exception 'PRIVATE-SYNTHETIC'; end $$`);
  await tick('2027-01-06T09:45Z');
  const [fault] = await query("select * from supervisor_private.checks where market_day='2027-01-06'");
  assert.deepEqual(fault.result.issues, ['UNVERIFIED']);
  assert.doesNotMatch(JSON.stringify(fault), /PRIVATE-SYNTHETIC/);
  console.log('PASS isolated Cron slots, calendar, permissions, Radar, Stock, Arena and idempotence');

  // Nothing can leave this in-memory database: Vault and pgsql-http are fixtures.
  const sourceChecks = await checks();
  const resend = await readFile(new URL(
    '../supabase/migrations/20261231151657_market_supervisor_notifier.sql', import.meta.url), 'utf8');
  await db.exec(`
    create schema vault;
    create schema extensions;
    create table vault.decrypted_secrets(name text primary key, decrypted_secret text);
    create type extensions.http_header as (field varchar, value varchar);
    create type extensions.http_request as
      (method varchar, uri varchar, headers extensions.http_header[], content_type varchar, content varchar);
    create type extensions.http_response as
      (status integer, content_type varchar, headers extensions.http_header[], content varchar);
    create sequence supervisor_private.attempts;
    create table supervisor_private.calls(request extensions.http_request);
    create function extensions.http(req extensions.http_request) returns extensions.http_response
    language plpgsql as $$
    begin
      perform nextval('supervisor_private.attempts');
      insert into supervisor_private.calls values(req);
      case current_setting('fake.http',true)
        when 'timeout' then raise exception 'PRIVATE-FAILURE';
        when 'invalid' then return (200,'application/json',null,'{"error":"PRIVATE-BODY"}')::extensions.http_response;
        when 'rejected' then return (401,'application/json',null,'{"error":"PRIVATE-BODY"}')::extensions.http_response;
        else return (200,'application/json',null,'{"id":"fake"}')::extensions.http_response;
      end case;
    end $$;
  `);
  await db.exec(resend
    .replaceAll('statement_timestamp()', "current_setting('fake.clock')::timestamptz"));
  const alertJobs = await query("select schedule,command from cron.job where command like '%notify_incident(%'");
  assert.deepEqual(alertJobs.map(j => j.schedule).sort(), ['33 12,13 * * 1-5', '48 8,9 * * 1-5']);
  assert.doesNotMatch(JSON.stringify(alertJobs), /https?:|@|bearer|password|daily_mail|daily_digest/i);
  const notify = async (when, response='ok') => {
    await query("select set_config('fake.clock',$1,false),set_config('fake.http',$2,false)", [when,response]);
    await db.exec('select supervisor_private.notify_incident()');
  };
  const notices = () => query('select * from supervisor_private.notices order by market_day,slot');
  assert.deepEqual(await notices(), [], 'Installing the notifier does not replay checks');
  await notify('2027-01-06T09:48Z');
  assert.deepEqual((await notices()).map(row=>row.status), ['unconfigured']);
  await db.exec(`
    insert into vault.decrypted_secrets values
      ('stock_supervisor_resend_key','re_synthetic_123456789012345678901234567890'),
      ('stock_supervisor_from','incident@example.invalid');
  `);
  for (const when of ['2027-01-01T09:48Z','2027-01-05T09:48Z','2027-01-07T09:48Z',
      '2027-01-05T13:32Z','2027-01-05T13:34Z','2027-07-06T09:48Z']) {
    await notify(when);
  }
  assert.equal((await notices()).length, 1, 'No notices outside the slot or for holidays, success or waits');
  assert.deepEqual(await query('select * from supervisor_private.calls'), []);

  for (const [when, response] of [
    ['2027-01-05T13:33Z','ok'],       // Arena mail missing
    ['2027-01-08T09:48Z','rejected'], // no check, HTTP failure
    ['2027-01-11T13:33Z','timeout'],  // ambiguous delivery
    ['2027-01-12T13:33Z','invalid'],  // HTTP 200 without provider id
    ['2027-07-06T08:48Z','ok'],       // summer, no check
  ]) {
    await notify(when, response);
    await notify(when);  // Repeated cron invocation must not retry or overwrite a failure.
  }
  const audit = await notices();
  assert.deepEqual(audit.map(row=>[row.slot,row.status]), [
    ['14:30','accepted'], ['10:45','unconfigured'], ['10:45','failed'],
    ['14:30','uncertain'], ['14:30','uncertain'], ['10:45','accepted'],
  ]);
  assert.doesNotMatch(JSON.stringify(audit), /PRIVATE|@|re_synthetic|authorization|Bearer/i);
  assert.equal(Number((await query('select last_value from supervisor_private.attempts'))[0].last_value), 5);
  const calls = await query('select to_jsonb(request) as req from supervisor_private.calls');
  const keys = new Set();
  for (const {req} of calls) {
    assert.equal(req.method, 'POST');
    assert.equal(req.uri, 'https://api.resend.com/emails');
    const headers = Object.fromEntries(req.headers.map(h=>[h.field.toLowerCase(), h.value]));
    assert.match(headers.authorization, /^Bearer re_synthetic_/);
    assert.match(headers['idempotency-key'], /^stock-arena\/2027-\d\d-\d\d\/(1045|1430)$/);
    keys.add(headers['idempotency-key']);
    const body = JSON.parse(req.content);
    assert.deepEqual([body.to].flat().map(x=>x.toLowerCase()), ['test@example.invalid']);
    assert.doesNotMatch(req.content, /PRIVATE|re_synthetic|snapshot_id|delivery_key|stock_report_id/);
  }
  assert.equal(keys.size, calls.length, 'Different incidents must not claim the same provider key');
  for (const role of ['anon', 'authenticated', 'service_role']) {
    const [access] = await query(`select
      has_table_privilege($1,'supervisor_private.notices','SELECT') as read,
      has_function_privilege($1,'supervisor_private.notify_incident()','EXECUTE') as run`, [role]);
    assert.deepEqual(access, {read: false, run: false}, role);
  }
  assert.deepEqual(await checks(), sourceChecks, 'Alerts must not modify source observations');
  console.log('PASS synthetic Resend, no backfills, sanitized failures, exactly one attempt per failing slot');
} finally {
  await db.close();
}
