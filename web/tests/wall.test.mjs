import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { hitTest, moveCursor, wallData, wallLayout } from '../src/wallLayout.ts'
import { thresholdSeconds } from '../src/dashboardModel.ts'

const dashboard = ['sales_kpi', 'expense_kpi', 'margin_kpi', 'receivable_kpi', 'revenue', 'spend', 'variance', 'aging']
const run = (concurrency, events = []) => ({ config: { concurrency, key: 100 }, events })

test('compact events use sequence, not the repeating key, and respect the inclusive deadline', () => {
  const events = ['a', 'b'].flatMap(target => dashboard.map((_, slot) => ({
    target, seq: 4000 - slot, key: 99, finish_ms: thresholdSeconds * 1000 - slot + Number(target === 'b'), error: null,
    get preview() { throw Error('compact wall must not read previews') },
  })))
  const { a, b } = wallData(run(500, events), dashboard)
  assert.equal(a[99].customer, a[499].customer)
  assert.equal(a[99].timing.outcome, 'incomplete')
  assert.equal(a[499].timing.outcome, 'met')
  assert.equal(b[499].timing.outcome, 'missed')
  assert.equal(wallData(run(500, events.slice(1)), dashboard).a[499].timing.all, undefined)
  assert.deepEqual(a[499].metrics, [])
})

test('cards preserve zero, decimals, missing points and failed lanes without inventing previews', () => {
  const events = [{ value: 0 }, null, { value: '-3.25' }, null, { revenue: '12' }, { total_spend: 4 },
    { variance: -2 }, { outstanding: 0 }].map((row, slot) => ({ target: 'a', seq: slot + 1,
      preview: row ? [row, {}, row] : null, error: slot === 1 ? 'timeout' : null }))
  const { a, b } = wallData(run(20, events), dashboard)
  assert.equal(a[0].timing.outcome, 'failed')
  assert.deepEqual(a[0].metrics.slice(0, 4).map(item => item.value), ['$0.00', 'Failed', '-3.25%', '—'])
  assert.deepEqual(a[0].metrics.slice(4).map(item => item.points), [[12,null,12],[4,null,4],[-2,null,-2],[0,null,0]])
  assert.equal(b[0].metrics[0].value, 'Pending')
  assert.equal(a[1].customer, 1)
})

test('bounded backing stores, exact pointer selection, gaps and keyboard edges', () => {
  for (const count of [5, 20, 21, 499, 500]) for (const width of [300, 550, 3000]) {
    const grid = wallLayout(count, width, 4)
    const { stride, pitch, scale, height, columns } = grid
    if (width === 550 && count === 20) assert.equal(columns, 4)
    assert.ok(Math.max(width, height) * scale <= 2048)
    for (let index = 0; index < count; index++) {
      assert.equal(hitTest(grid, (index % columns + .5) * stride, (Math.floor(index / columns) + .5) * pitch), index)
    }
    assert.equal(hitTest(grid, stride - 1, 1), null)
    assert.equal(hitTest(grid, 1, height), null)
    assert.equal(hitTest(grid, count % columns * stride + 1, Math.floor(count / columns) * pitch + 1), null)
    assert.equal(moveCursor('End', 0, columns, count), count - 1)
    assert.equal(moveCursor('ArrowDown', 0, columns, count), columns)
    assert.equal(moveCursor('ArrowRight', count - 1, columns, count), count - 1)
    assert.equal(moveCursor('ArrowUp', columns, columns, count), 0)
  }
})

test('wall lint: two keyboard surfaces and constant markup, no per-user DOM or animation loop', async context => {
  const source = readFileSync(new URL('../src/CanvasWall.tsx', import.meta.url), 'utf8')
  assert.doesNotMatch(source, /createElement\(|requestAnimationFrame\(|setInterval\(|\.cells\.map\(/)
  assert.match(source, /onKeyDown=/)
  assert.match(source, /onSelect\(cursor\)/)
  const server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)),
    server: { middlewareMode: true, ws: false, hmr: false, watch: null }, optimizeDeps: { noDiscovery: true } })
  context.after(() => server.close())
  const { CanvasWall, drawWall } = await server.ssrLoadModule('/src/CanvasWall.tsx')
  await context.test('completion outline follows the eighth fetch, replay, failures and cursor', () => {
    const style = { color: 'ink', getPropertyValue: name => name }
    const strokes = []
    const pen = new Proxy({ stroke() { strokes.push([this.strokeStyle, this.lineWidth]) } }, {
      get: (target, key) => target[key] ?? (() => {}),
    })
    const canvas = { width: 550, height: 760, getContext: () => pen }
    const events = dashboard.map((_, slot) => ({target: 'a', seq: slot + 1, finish_ms: slot + 1}))
    function firstCard(attempts, count = 20) {
      strokes.length = 0
      drawWall(canvas, wallData(run(count, attempts), dashboard).a, wallLayout(count, 550, 1), 0, style)
      return strokes.slice(0, 2)
    }
    assert.deepEqual(firstCard(events), [['--wall-tone', 3], ['ink', 1]])
    assert.deepEqual(firstCard(events.slice(0, 7))[0], ['--line', 1])
    events[7].finish_ms = thresholdSeconds * 1000 + 1
    assert.deepEqual(firstCard(events)[0], ['--wall-late', 3])
    assert.deepEqual(firstCard(events, 21), [['ink', 2]])
    events[7].error = 'timeout'
    assert.deepEqual(firstCard(events)[0], ['--line', 1])
  })
  for (const count of [5, 20, 21, 500]) {
    const html = renderToStaticMarkup(createElement(CanvasWall, { run: run(count), info: { dashboard, targets: ['A','B'] } }))
    assert.equal(html.match(/<canvas /g)?.length, 2)
    assert.equal(html.match(/tabindex="0"/gi)?.length, 2)
    assert.ok(html.match(/<\w/g).length <= 12)
    assert.match(html, new RegExp(`aria-valuemax="${count}"`))
  }
})
