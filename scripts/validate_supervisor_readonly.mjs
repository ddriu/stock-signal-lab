// Isolated PostgreSQL only. No provider, mail transport or Arena Worker.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const root = process.argv[2] || process.cwd();
const { PGlite } = process.env.PGLITE_MODULE
  ? await import(pathToFileURL(process.env.PGLITE_MODULE).href)
  : await import('@electric-sql/pglite');
const db = new PGlite();
const migration = await readFile(path.join(root,
  'supabase/migrations/20261230222933_supervisor_arena_readonly.sql'), 'utf8');
const session = '2024-12-31', close = '2024-12-30', open = '2024-12-31T14:30:00Z';
const rpc = 'select public.supervisor_arena_status($1::date,$2::date,$3::timestamptz) as result';
const args = [session, close, open];
const ids = ['one', 'two', 'three', 'four'];
const source = {execution_day: session, signal_day: close, open_at: open,
  source_report_id: 'a'.repeat(64), quality_manifest_id: 'b'.repeat(64), quality_status: 'verified'};
const plans = Object.fromEntries(ids.map(id => [id, {
  decided_at: '2024-12-31T09:00:00Z', orders: [], reason: 'PRIVATE-HOLD', actual_model: id}]));
const report = {report_id: source.source_report_id, as_of: close, arena_quality: {
  authorized: true, manifest_id: source.quality_manifest_id, status: 'verified'}};
const normal = {status: 'accepted', id: 'PRIVATE-ID', created_at: '2024-12-31T09:31:00Z'};
const summaryKey = 'summary:' + close;
const state = {
  competitors: ids.map(id => ({id, cash: 123})), pending: {source, plans}, rounds: [],
  daily_mail: {[session]: normal, [close]: normal, 'summary:2024-12-27': normal},
};
const snapshot = async () => (await db.query('select * from arena_private.league')).rows;
async function observe(overrides = {}) {
  await db.query('update arena_private.league set state=$1::jsonb', [{...state, ...overrides}]);
  const before = await snapshot();
  await db.exec('begin read only; set local role service_role');
  const {rows} = await db.query(rpc, args);
  await db.exec('commit');
  assert.deepEqual(await snapshot(), before);
  assert.equal(rows.length, 1);
  const {result} = rows[0];
  assert.deepEqual(Object.keys(result).sort(), ['decisions','normal','paused','rounds','summary','verified']);
  assert.doesNotMatch(JSON.stringify(result), /PRIVATE|@/);
  return result;
}

await db.exec(`
  create role anon; create role authenticated; create role service_role; create role outsider;
  create schema arena_private;
  grant usage on schema arena_private to service_role;
  create table arena_private.league (id boolean primary key, state jsonb, lease uuid, token_hash bytea);
  alter table arena_private.league enable row level security;
  create table public.daily_score_reports (owner text, market_date date, report_id text, report_json jsonb);
  insert into arena_private.league values(true,'{}',gen_random_uuid(),'PRIVATE');
`);
await db.query('update arena_private.league set state=$1', [state]);
await db.query(`insert into public.daily_score_reports values
  ('ddriu',$1,$2,$3),('synthetic-other',$1,$2,$3)`, [close, source.source_report_id, report]);
const original = await snapshot();
await db.exec(migration);
assert.deepEqual(await snapshot(), original);
for (const role of ['anon', 'authenticated', 'outsider']) {
  const {rows} = await db.query(`select has_function_privilege($1,
    'arena_private.supervisor_arena_status(date,date,timestamptz)', 'execute') allowed`, [role]);
  assert.equal(rows[0].allowed, false);
  await db.exec('set role ' + role);
  await assert.rejects(db.query(rpc, args), /permission denied/);
  await db.exec('reset role');
}
await db.exec('set role service_role');
await assert.rejects(db.query('select state from arena_private.league'), /permission denied/);
await db.exec('reset role');
const ok = {rounds: 1, decisions: 4, verified: true, paused: false, normal: 'accepted', summary: null};
assert.deepEqual(await observe(), ok);
assert.equal((await observe({data_quality_pause: {paused: true}})).paused, true);
assert.equal((await observe({daily_mail: {[session]: {...normal, status: 'reserved'}}})).normal, 'reserved');
const summary = {...normal, id: 'PRIVATE-SUMMARY', kind: 'summary', report_day: close};
assert.deepEqual(await observe({daily_mail: {[summaryKey]: summary}}),
  {...ok, normal: null, summary: 'accepted'});
assert.deepEqual(await observe({daily_mail: {[session]: normal, [summaryKey]: summary}}),
  {...ok, summary: 'accepted'});
const settled = {...source, models: plans};
assert.deepEqual(await observe({pending: null, rounds: [settled]}), ok);
assert.equal((await observe({rounds: [settled]})).rounds, 2);
assert.equal((await observe({pending: null, rounds: [settled, settled]})).rounds, 2);
assert.equal((await observe({pending: null})).rounds, 0);
const {four, ...three} = plans;
for (const incomplete of [three, {...three, unknown: four}, {...plans, extra: four},
  {...three, four: {...four, decided_at: open}}]) {
  const result = await observe({pending: {source, plans: incomplete}});
  assert.ok(result.decisions < 4 || !result.verified);
}
assert.equal((await observe({competitors: [...state.competitors.slice(0, 3), {id: 'one'}]})).verified, false);
for (const change of [{quality_manifest_id: 'c'.repeat(64)}, {signal_day: session},
  {quality_status: 'blocked'}, {open_at: '2024-12-31T14:31:00Z'}]) {
  assert.equal((await observe({pending: {source: {...source, ...change}, plans}})).verified, false);
}
await db.exec(`update public.daily_score_reports
  set report_json = jsonb_set(report_json, '{arena_quality,authorized}', 'false') where owner='ddriu'`);
assert.equal((await observe()).verified, false);
await db.exec("delete from public.daily_score_reports where owner='ddriu'");
assert.equal((await observe()).verified, false, 'A report from another owner cannot authorize the plan');
await db.close();
console.log('Arena supervisor: restricted read-only RPC, private state, distinct plans and mail claims PASS');
