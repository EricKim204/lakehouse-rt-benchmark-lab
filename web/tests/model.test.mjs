import test from 'node:test'
import assert from 'node:assert/strict'
import { comparison, config, createRun, finalStats, mergePage, progressUrl, p95, pairEvents, request } from '../src/model.ts'

test('dashboard deltas track arrival, reject missing pages and isolate the SQL cap',()=>{
  const first = {id:'run',config:{mode:'dashboard'},next_cursor:1,events:[{seq:40}]}
  const next = {...first,next_cursor:2,events:[{seq:3}]}
  assert.equal(progressUrl(first.id,first.config.mode,1),'/api/runs/run?after=1')
  assert.deepEqual(mergePage(first,next).events,[{seq:40},{seq:3}])
  assert.throws(()=>mergePage(first,{...next,next_cursor:4}))
  assert.equal(config('invoice',1,'dashboard',500,0,4).sql_concurrency,4)
  assert.equal(config('invoice',1,'batch',4,0,10).sql_concurrency,undefined)
})

test('stage-local sequence and bind resets never replace global pairing', () => {
  const base = { stage_seq: 1, key: 9, target: 'a' }
  const pairs = pairEvents([{ ...base, stage: 1, seq: 1 }, { ...base, stage: 5, seq: 87 }])
  assert.deepEqual(pairs.map(pair => pair.seq), [1, 87])
})

test('lost create recovers through GET only; keys are unique and exclusive to create', async context => {
  const current = { id: 'live', status: 'running' }
  const calls = []
  context.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([options.method ?? 'GET', url, options.headers?.['Idempotency-Key']])
    if (calls.length === 1) throw new TypeError('lost')
    return Response.json(options.method ? current : url === '/api/runs' ? [{ status: 'completed' }, current] : current)
  })
  const body = config('invoice', 1, 'single', 1, 0)
  assert.deepEqual(await createRun(body), { run: current, recovered: true })
  await request('/api/runs/live/stop', null)
  await createRun(body)
  const first = calls[0][2], second = calls[4][2]
  for (const key of [first, second]) assert.match(key, /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/)
  assert.notEqual(first, second)
  assert.deepEqual(calls, [['POST', '/api/runs', first], ['GET', '/api/runs', undefined],
    ['GET', '/api/runs/live', undefined], ['POST', '/api/runs/live/stop', undefined], ['POST', '/api/runs', second]])
})

test('ambiguous start without an active run directs manual review, never replays', async context => {
  const fetch = context.mock.method(globalThis, 'fetch', async (_, options) =>
    options.method ? new Response('broken') : Response.json([{ status: 'completed' }]))
  await assert.rejects(createRun(config('invoice', 1, 'single', 1, 0)), /Check History/)
  assert.equal(fetch.mock.callCount(), 2)
})

test('never compare different queries, keys or load stages', () => {
  const a = { query:'invoice', stage:5, key:3, digest:'x', rows:1 }
  for (const change of [{query:'variance'}, {stage:1}, {key:4}]) {
    assert.equal(comparison({a, b:{...a,...change}}), 'Not comparable')
  }
  assert.deepEqual(config('invoice', 4, 'dashboard', 5, 30), {query:'dashboard',mode:'dashboard',key:4,concurrency:5,seconds:0})
  assert.equal(config('invoice', 2, 'staircase', 25, 10).seconds, 10)
})

test('p95 depends on successes, not attempts or the event window', () => {
  assert.equal(p95({ attempted: 30, success: 19, p95_ms: 5 }), '—')
  assert.equal(p95({ success: 20, p95_ms: 5 }), '5 ms')
})

test('hidden controls cannot leak into a subsequent mode', () => {
  assert.equal(config('inventory', 92, 'single', 100, 10).key, 1)
  for (const [mode, concurrency, seconds] of [['single', 1, 0], ['batch', 5, 0], ['sustained', 5, 30]]) {
    assert.deepEqual(config('aging', 8, mode, 5, 30), { query: 'aging', key: 8, mode, concurrency, seconds })
  }
})

test('bounded out-of-order history never pairs by array position or matches missing evidence', () => {
  const event = { target: 'a', seq: 2, rows: 0, digest: 'one' }
  const pairs = pairEvents([event, { ...event, seq: 1, target: 'b' }, { ...event, target: 'b' }])
  assert.equal(comparison(pairs[0]), 'Not comparable')
  assert.equal(comparison(pairs[1]), 'Results match')
  for (const [change, expected] of [[{ digest: null }, 'Not comparable'], [{ rows: 1 }, 'Results differ'], [{ digest: 'two' }, 'Results differ'], [{ error: 'timeout' }, 'Request failed']]) {
    assert.equal(comparison({ a: event, b: { ...event, ...change } }), expected)
  }
})

test('summaries are terminal and never computed from the rolling window', () => {
  const summary = { a: { attempted: 501 } }
  for (const status of ['queued', 'running']) assert.equal(finalStats({ status, summary }), null)
  for (const status of ['completed', 'failed', 'cancelled']) assert.equal(finalStats({ status, summary }), summary)
})

test('start posts JSON once, polling uses GET, server detail survives errors', async context => {
  const body = config('invoice', 1, 'single', 5, 10)
  const fetch = context.mock.method(globalThis, 'fetch', async () => Response.json({ detail: 'busy' }, { status: 409 }))
  await assert.rejects(request('/api/runs', body), /busy/)
  assert.equal(fetch.mock.callCount(), 1)
  const options = fetch.mock.calls[0].arguments[1]
  assert.equal(options.method, 'POST')
  assert.equal(options.headers['Content-Type'], 'application/json')
  assert.deepEqual(JSON.parse(options.body), body)
  await assert.rejects(request('/api/runs/id'), /busy/)
  assert.equal(fetch.mock.calls[1].arguments[1].method ?? 'GET', 'GET')
})
