import { breakdowns, customerId, dashboardPairs, displayValue, fetchReport, userTiles } from './dashboardModel.ts'
import type { Attempt, Run, Side } from './model.ts'

export function wallData(run: Run, order: string[]) {
  const pairs = dashboardPairs(run)
  const groups = Array.from({ length: run.config.concurrency }, (_, index) => userTiles(run, order, index, pairs))
  function sideData(side: Side) {
    const { timings } = fetchReport(groups, side)
    return groups.map((tiles, index) => {
      const events = tiles.map(tile => tile.pair?.[side])
      const customer = events.find(event => event != null)?.key ?? customerId(run.config.key, index)
      const received = events.filter(event => event && event.error == null).length
      const metrics = groups.length > 20 ? [] : tiles.map(({ query }, position) => metric(query, events[position]))
      return { customer, received, total: tiles.length, timing: timings[index]!, metrics }
    })
  }
  return { a: sideData('a'), b: sideData('b') }
}

function metric(query: string, event?: Attempt) {
  const fields = breakdowns.get(query)
  const rows = event?.error == null ? event?.preview : null
  const missing = !event ? 'Pending' : event.error != null ? 'Failed' : '—'
  const value = rows?.length ? displayValue(rows[0]?.value, query === 'margin_kpi') : missing
  const points = fields && rows ? rows.map(row => {
    const amount = row[fields.amount]
    return displayValue(amount) === '—' ? null : Number(amount)
  }) : []
  return { query, value, points, missing }
}

export type Cell = ReturnType<typeof wallData>['a'][number]

export function wallLayout(count: number, width: number, dpr: number) {
  const cards = count <= 20
  const columns = cards ? (width < 460 ? 2 : 4) : Math.min(25, Math.max(10, Math.floor(width / 21)), Math.ceil(Math.sqrt(count * 1.5)))
  const stride = width / columns
  const pitch = cards ? 152 : Math.min(36, stride)
  const height = Math.ceil(count / columns) * pitch
  const scale = Math.min(dpr, 2, 2048 / width, 2048 / height)
  return { count, cards, columns, stride, pitch, width, height, scale, gap: cards ? 6 : 3 }
}

export type Layout = ReturnType<typeof wallLayout>

export function hitTest(layout: Layout, x: number, y: number) {
  const { stride, pitch, columns, count, gap, width } = layout
  if (x < 0 || y < 0 || x >= width || x % stride >= stride - gap || y % pitch >= pitch - gap) return null
  const index = Math.floor(y / pitch) * columns + Math.floor(x / stride)
  return index < count ? index : null
}

export function moveCursor(key: string, current: number, columns: number, count: number) {
  switch (key) {
    case 'Home': return 0
    case 'End': return count - 1
    case 'ArrowLeft': return Math.max(0, current - 1)
    case 'ArrowRight': return Math.min(count - 1, current + 1)
    case 'ArrowUp': return current < columns ? current : current - columns
    case 'ArrowDown': return Math.min(count - 1, current + columns)
    default: return null
  }
}
