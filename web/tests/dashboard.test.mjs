import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { customerId, dashboardPairs, displayValue, fetchReport, userTiles } from '../src/dashboardModel.ts'

test('replay uses only actual fetch completions on each side and retains the last customer', () => {
  const events = [{seq:160,target:'a',finish_ms:500},{seq:160,target:'b',finish_ms:25}]
  assert.equal(dashboardPairs({events}, 0).size,0)
  const half = dashboardPairs({events}, 25).get(160)
  assert.equal(half.a,undefined)
  assert.equal(half.b,events[1])
  assert.equal(dashboardPairs({events},500).get(160).a,events[0])
})

const dashboard = ['sales_kpi', 'expense_kpi', 'margin_kpi', 'receivable_kpi', 'revenue', 'spend', 'variance', 'aging']

test('ten-second replay distinguishes returned tiles from complete dashboards', () => {
  const events = Array.from({length:400}, (_,index) => ({
    target:'a', seq:index+1, finish_ms:index%8 < 6 || (index%8===6 && index<32) ? 10000 : 10001,
  }))
  const snapshot = time => {
    const pairs = dashboardPairs({events},time)
    return fetchReport(Array.from({length:50},(_,index)=>userTiles({events},dashboard,index,pairs)),'a')
  }
  const atDeadline = snapshot(10000)
  assert.equal(atDeadline.fetched,304)
  assert.equal(atDeadline.counts.incomplete,50)
  assert.equal(atDeadline.counts.met,0)
  assert.equal(snapshot(10001).counts.missed,50)
})

test('actual finishes take precedence; threshold counts exclude failures and missing timings', () => {
  const events = Array.from({ length: 32 }, (_, index) => ({ target: 'a', seq: index + 1,
    finish_ms: [10000, 6, 5, 4, 3, 2, 1, 0][index % 8], start_ms: 5, duration_ms: 50 }))
  events[8].finish_ms = 10000.01
  events[16].error = 'timeout'
  events[24].finish_ms = events[24].duration_ms = null
  const users = Array.from({ length: 5 }, (_, user) => userTiles({ events }, dashboard, user))
  const { counts, timings } = fetchReport(users, 'a')
  assert.deepEqual(counts, { met: 1, missed: 1, failed: 1, incomplete: 2 })
  assert.deepEqual(timings[0], { first: 0, half: 3, all: 10000, outcome: 'met' })
  for (const timing of timings.slice(2)) assert.equal(timing.all, undefined)
  assert.equal(fetchReport(users, 'b').counts.incomplete, 5)
})

test('sparse completions pair by sequence and target across user boundaries', () => {
  const events = [40, 17, 16, 9, 8].map(seq => ({ seq, target: 'b' }))
  events.push({ seq: 9, target: 'a' })
  const tiles = userTiles({ events }, dashboard, 1)
  assert.deepEqual(tiles.map(tile => tile.query), dashboard)
  assert.equal(tiles[0].pair.a, events[5])
  assert.equal(tiles[0].pair.b, events[3])
  assert.equal(tiles[1].pair, undefined)
  assert.equal(tiles[7].pair.a, undefined)
  assert.equal(tiles[7].pair.b, events[2])
  assert.equal(userTiles({ events }, dashboard, 4)[7].pair.b, events[0])
  assert.deepEqual([0, 1, 4].map(user => customerId(100, user)), [100, 1, 4])
})

test('USD preserves decimal cents and margin is already in percentage points', () => {
  assert.equal(displayValue(0), '$0.00')
  assert.equal(displayValue('-1234.5'), '-$1,234.50')
  assert.equal(displayValue('9007199254740993.01'), '$9,007,199,254,740,993.01')
  assert.equal(displayValue('12.34', true), '12.34%')
  for (const value of [null, undefined, false, '', ' ', '0xff', '12x', Infinity, NaN]) assert.equal(displayValue(value), '—')
})

test('renders actual preview fields, timing, escaped errors and terminal gaps without run controls', async context => {
  const server = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  context.after(() => server.close())
  const { Dashboard } = await server.ssrLoadModule('/src/Dashboard.tsx')
  const info = { dashboard, local: true, queries: [] }
  const previews = [{ value: '120.25' }, { value: 0 }, { value: '3.4' }, { value: 23 },
    { period: '2025-01-01', revenue: '75' }, { fiscal_year: 2025, total_spend: 45 },
    { period: '2025-02-01', variance: '-9.50' }, { vintage: 2024, outstanding: 101 }]
  const events = previews.map((row, index) => ({ target: 'a', seq: index + 1, preview: [row], start_ms: 0, duration_ms: 8.75, rows: 2 }))
  events.push({ target: 'b', seq: 2, error: '<timeout>', preview: [{ value: 999 }] })
  const render = (status, timing_version) => renderToStaticMarkup(createElement(Dashboard, { info,
    run: { status, context: { timing_version }, config: { key: 100, concurrency: 2 }, events } }))
  const live = render('running')
  assert.match(live, /Legacy timings/)
  assert.match(render('completed', 'fetch-v2'), /Query fetch completion \(fetch-v2\)/)
  assert.match(live, /not browser paint/)
  assert.match(live, /Illustrative threshold: all 8 tiles fetched within 10 s/)
  assert.match(live, /0 met · 0 missed · 1 failed · 1 incomplete/)
  for (const text of ['User 2', 'Local A', 'Local B', '$120.25', '$0.00', '3.4%', '$23.00', '$75.00', '$45.00', '-$9.50', '$101.00',
    'First 1 of 2 rows', 'Start 0 ms · Duration 8.75 ms', 'Failed: &lt;timeout&gt;', 'Pending']) assert.ok(live.includes(text), text)
  assert.doesNotMatch(live, /<form|<button|\$999|<timeout>/)
  assert.match(live, /All 8.75 ms/)
  assert.match(live, /All —/)
  assert.match(render('cancelled'), /Not recorded/)
  assert.doesNotMatch(render('completed'), /Pending/)
})
