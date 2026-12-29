/// <reference lib="es2023.intl" />
import { pairEvents, type Run, type Side } from './model.ts'

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })
const points = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })

function decimal(value: unknown): value is `${number}` {
  return typeof value === 'string' && /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(value)
}

export function displayValue(value: unknown, margin = false) {
  const amount = typeof value === 'string' ? value.trim() : value
  if (typeof amount !== 'number' && !decimal(amount)) return '—'
  if (!Number.isFinite(Number(amount))) return '—'
  return margin ? `${points.format(amount)}%` : usd.format(amount)
}

export function customerId(first: number, user: number) {
  return (first - 1 + user) % 100 + 1
}

export const breakdowns = new Map([
  ['revenue', { period: 'period', amount: 'revenue' }],
  ['spend', { period: 'fiscal_year', amount: 'total_spend' }],
  ['variance', { period: 'period', amount: 'variance' }],
  ['aging', { period: 'vintage', amount: 'outstanding' }],
])

export function dashboardPairs(run: Run, cutoff?: number) {
  const events = cutoff == null ? run.events : run.events.filter(event => event.finish_ms != null && event.finish_ms <= cutoff)
  return new Map(pairEvents(events).map(pair => [pair.seq, pair]))
}

export function userTiles(run: Run, order: string[], user: number, pairs = dashboardPairs(run)) {
  return order.map((query, index) => {
    const seq = user * order.length + index + 1
    return { query, pair: pairs.get(seq) }
  })
}

export const thresholdSeconds = 10

export function fetchReport(users: ReturnType<typeof userTiles>[], side: Side) {
  const counts = { met: 0, missed: 0, failed: 0, incomplete: 0 }
  let fetched = 0
  const timings = users.map(tiles => {
    const finishes: number[] = []
    let failed = false
    for (const tile of tiles) {
      const event = tile.pair?.[side]
      if (!event) continue
      if (event.error != null) {
        failed = true
        continue
      }
      const { start_ms, duration_ms, finish_ms } = event
      const finish = finish_ms ?? (start_ms != null && start_ms >= 0 && duration_ms != null && duration_ms >= 0
        ? start_ms + duration_ms : null)
      if (finish != null && Number.isFinite(finish) && finish >= 0) finishes.push(finish)
    }
    fetched += finishes.length
    finishes.sort((left, right) => left - right)
    const all = finishes[tiles.length - 1]
    const outcome = failed ? 'failed' : all == null ? 'incomplete' : all <= thresholdSeconds * 1000 ? 'met' : 'missed'
    counts[outcome]++
    return { first: finishes[0], half: finishes[Math.ceil(tiles.length / 2) - 1], all, outcome }
  })
  return { counts, timings, fetched }
}
