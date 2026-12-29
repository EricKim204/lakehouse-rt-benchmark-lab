import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'

test('offline example preserves the recorded deadline and never queries a live service', () => {
  const html = readFileSync(new URL('../../docs/recorded-comparison.html', import.meta.url),'utf8')
  assert.doesNotMatch(html, /fetch\(|XMLHttpRequest|<script[^>]+src=|https?:\/\//)
  const records = JSON.parse(html.match(/id="records">(.*?)<\/script>/s)[1])
  for (const count of [20,50]) for (const side of ['a','b']) {
    const users = records[count][side]
    assert.equal(users.length, count)
    assert.ok(users.every(times=>times.length === 8 && times.every(value=>Number.isFinite(value) && value>0)))
    const partial = count === 50 && side === 'a'
    assert.equal(users.flat().filter(value => value <= 10000).length,partial ? 304 : count*8)
    assert.equal(users.filter(times=>Math.max(...times)<=10000).length,partial ? 0 : count)
  }
})
