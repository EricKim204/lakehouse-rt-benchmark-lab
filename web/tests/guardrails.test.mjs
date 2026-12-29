import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'

test('dashboard overview does not mount hidden waterfalls or per-user browser frames', () => {
  const results=readFileSync(new URL('../src/Results.tsx',import.meta.url),'utf8')
  assert.match(results,/waterfall && \(current \? <Suspense/)
  assert.match(results,/const evidence = large \? detail : run/)
  const dashboard=readFileSync(new URL('../src/Dashboard.tsx',import.meta.url),'utf8')
  assert.doesNotMatch(dashboard,/<iframe|className="mini-tiles"/)
})

test('missing chart chunks leave run controls available after a deploy', () => {
  const source = readFileSync(new URL('../src/Results.tsx', import.meta.url), 'utf8')
  for (const line of source.split('\n').filter(line => line.includes('lazy(() => import('))) {
    assert.match(line, /\.catch\(chartUnavailable\)/)
  }
})

test('history exposes a labelled open action before horizontally scrolling columns', () => {
  const source = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8')
  assert.match(source, /<tr key=\{item.id\}>\s*<td><button[^>]*aria-label=\{`Open run/)
})

test('dashboard timings remain readable', () => {
  const css = readFileSync(new URL('../src/dashboard.css', import.meta.url), 'utf8')
  assert.doesNotMatch(css, /\.fin-time\s*\{[^}]*font-size:\s*1[012]px/)
})

test('only explicit run action submits a create, never a refresh effect', () => {
  const code = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8')
  assert.equal(code.match(/createRun\(/g)?.length, 1)
  assert.match(code, /kind === 'run'\) \{[^;]*?await createRun\(body\)/)
  assert.doesNotMatch(code, /request<Run>\('\/api\/runs',/)
})

test('status read failures retry only the same GET, never the run submission', () => {
  const code = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8')
  const poll = code.slice(code.indexOf('async function poll()'), code.indexOf('let timer = window.setTimeout(poll'))
  assert.match(poll, /await request<Run>\(url\)/)
  assert.match(poll, /catch[\s\S]*setTimeout\(poll, \d+\)/)
  assert.doesNotMatch(poll, /action\(|POST|request<Run>\(url,/)
})

test('extensionless imports resolve identically on case-insensitive filesystems', () => {
  const stems = readdirSync(new URL('../src/', import.meta.url)).filter(name => /\.tsx?$/.test(name))
    .map(file => file.replace(/\.tsx?$/, '').toLowerCase())
  assert.equal(new Set(stems).size, stems.length)
})

test('UI renders SQL and results as text and never synthesizes benchmark metrics', () => {
  const source = new URL('../src/', import.meta.url)
  for (const file of readdirSync(source).filter(name => /\.tsx?$/.test(name))) {
    const code = readFileSync(new URL(file, source), 'utf8')
    assert.doesNotMatch(code, /dangerouslySetInnerHTML|\.innerHTML\s*=|insertAdjacentHTML/, file)
    assert.doesNotMatch(code, /Math\.random\s*\(|performance\.now\s*\(/, file)
    if (file.endsWith('.tsx')) assert.doesNotMatch(code, /\.summary\b/, `${file}: use finalStats for terminal summaries`)
  }
})
