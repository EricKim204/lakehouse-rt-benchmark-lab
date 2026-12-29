import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { groupStages, points } from '../src/trendSeries.ts'

const first = { target: 'a', stage: 1, second: 0, success: 3, failed: 1, p95_ms: 0 }

test('empty and one-sided runs do not manufacture a peer', () => {
  assert.deepEqual(groupStages([]), [])
  const [row] = groupStages([first])
  assert.equal(row.b, undefined)
  assert.deepEqual(points(row.a.samples, 'p95_ms'), [[0, 0]])
})

test('sustained samples preserve real zeroes and break lines across missing seconds and null latency', () => {
  const last = { ...first, second: 7, p95_ms: 15 }
  const failed = { ...first, second: 6, success: 0, p95_ms: null }
  const input = Object.freeze([last, first, failed])
  const [{ a }] = groupStages(input)
  assert.equal(a.success, 6)
  assert.equal(a.failed, 3)
  assert.deepEqual(points(a.samples, 'success'), [[0, 3], [1, null], [6, 0], [7, 3]])
  assert.deepEqual(points(a.samples, 'p95_ms'), [[0, 0], [1, null], [6, null], [7, 15]])
})

test('staircase buckets sharing a second stay separate by stage and target on refresh', () => {
  const live = [{ ...first, stage: 25 }, { ...first, stage: 5, target: 'b', success: 8 }, first]
  const rows = groupStages(live)
  assert.deepEqual(rows.map(row => row.stage), [1, 5, 25])
  assert.equal(rows[1].b.success, 8)
  assert.equal(rows[1].a, undefined)
  const finished = groupStages([...live, { ...first, stage: 25, second: 1 }])
  assert.equal(finished[2].a.success, 6)
  assert.equal(rows[2].a.success, 3)
})

test('charts never bridge gaps, retain stale series, or read the rolling event window', () => {
  const source = readFileSync(new URL('../src/Trends.tsx', import.meta.url), 'utf8')
  assert.match(source, /connectNulls:\s*false/)
  assert.match(source, /notMerge:\s*true/)
  assert.doesNotMatch(source, /\bevents\b|connectNulls:\s*true/)
})
