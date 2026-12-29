export const sides = ['a', 'b'] as const
export type Side = typeof sides[number]
export type Mode = 'single' | 'batch' | 'sustained' | 'staircase' | 'dashboard'
export type Query = { id: string; title: string; sql: string; category: string }
export type Target = {id: string|null; name: string|null; type: string; size?: string; state?: string; observed?: number; min?: number; max?: number}
export type Interval = { target: Side; stage: number; second: number; success: number; failed: number; p95_ms: number | null }
export type Info = {
  target_details: Target[]
  dashboard_limit: number
  targets: [string, string]
  local: boolean
  worker_online: boolean
  queries: Query[]
  dashboard: string[]
}
export type Config = { query: string; key: number; mode: Mode; concurrency: number; seconds: number; sql_concurrency?: number }
export type Attempt = {
  query?: string
  stage?: number
  stage_seq?: number
  target: Side
  key: number
  seq: number
  start_ms?: number | null
  finish_ms?: number | null
  duration_ms?: number | null
  error: string | null
  rows: number | null
  preview?: Record<string, unknown>[] | null
  digest?: string | null
  statement_id?: string | null
}
type Stats = { attempted: number; success: number; failed: number; p95_ms: number | null; qps: number | null }
export type Run = {
  diagnostics?: ({worker_cpu_cores:number|null} & Record<Side,{peak_fetches:number;dispatch_p95_ms:number|null}>)|null
  updated: number
  context?: {queries: Query[]; local: boolean; warehouses: string[] | null; timing_version?: string; target_details?: Target[]; dashboard_lanes?: number; dashboard_pool?: number} | null
  next_cursor?: number
  has_more?: boolean
  series: Interval[]
  id: string
  config: Config
  status: 'queued' | 'running' | 'completed' | 'cancelled' | 'failed'
  events: Attempt[]
  summary?: Partial<Record<Side, Stats>> | null
  error: string | null
}

export function config(query: string, key: number, mode: Mode, concurrency: number, seconds: number, cap?: number): Config {
  if (mode==='dashboard' && cap != null) return {query:'dashboard', key, mode, concurrency, seconds:0, sql_concurrency:cap}
  if (query==='inventory' && mode==='single') return {query,key:1,mode,concurrency:1,seconds:0}
  return { query: mode === 'dashboard' ? 'dashboard' : query, key, mode, concurrency: mode === 'single' ? 1 : concurrency, seconds: mode === 'sustained' || mode === 'staircase' ? seconds : 0 }
}

export function active(run: Run | null) {
  return run?.status === 'queued' || run?.status === 'running'
}

export function progressUrl(id:string, mode?:Mode, after=0) {
  return `/api/runs/${id}` + (mode==='dashboard' ? `?after=${after}` : '')
}

export function mergePage(previous: Run, next: Run): Run {
  if (previous.id !== next.id) throw new Error('Unexpected run ID')
  if (next.config.mode !== 'dashboard' || next.next_cursor == null) return next
  const count = previous.next_cursor ?? 0
  if (next.next_cursor !== count+next.events.length) throw new Error('Unexpected event cursor')
  return {...next, events:count ? previous.events.concat(next.events) : next.events}
}

export function finalStats(run: Run | null) {
  return active(run) ? null : run?.summary
}

export function p95(row?: Stats) {
  return row && row.success >= 20 ? ms(row.p95_ms) : '—'
}

export type Pair = { seq: number; a?: Attempt; b?: Attempt }

export function pairEvents(events: Attempt[]) {
  const pairs = new Map<number, Pair>()
  for (const event of events) {
    const pair: Pair = pairs.get(event.seq) ?? { seq: event.seq }
    pair[event.target] = event
    pairs.set(event.seq, pair)
  }
  return [...pairs.values()].sort((left, right) => left.seq - right.seq)
}

export function comparison({ a, b }: Pair) {
  if (a?.error || b?.error) return 'Request failed'
  if (a?.key !== b?.key || a?.query !== b?.query || a?.stage !== b?.stage) return 'Not comparable'
  if (!a?.digest || !b?.digest || a.rows == null || b.rows == null) return 'Not comparable'
  return a.digest === b.digest && a.rows === b.rows ? 'Results match' : 'Results differ'
}

export function ms(value: number | null | undefined) {
  if (value == null) return '—'
  if (value > 0 && value < 0.01) return '<0.01 ms'
  return `${value.toLocaleString('en-US', { maximumFractionDigits: 2 })} ms`
}

export async function request<Type>(url: string, body?: Config | null): Promise<Type> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (url === '/api/runs' && body != null) headers['Idempotency-Key'] = crypto.randomUUID()
  const response = await fetch(url, {
    cache: 'no-store', signal: AbortSignal.timeout(15000),
    ...(body === undefined ? {} : {
      method: 'POST', redirect: 'error', headers, body: JSON.stringify(body ?? {}),
    }),
  })
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    const message = data?.detail || `Invalid response from ${url} (${response.status})`
    if (response.status >= 400 && response.status < 500) throw new RejectedRequest(message)
    throw new Error(message)
  }
  return data
}

class RejectedRequest extends Error {}

export async function createRun(body: Config) {
  try {
    const run = await request<Run>('/api/runs', body)
    if (!run.id) throw new Error('Missing run ID')
    return { run, recovered: false }
  } catch (reason) {
    if (reason instanceof RejectedRequest) throw reason
    const history = await request<Run[]>('/api/runs').catch(() => [])
    const current = history.find(active)
    const run = current && await request<Run>(progressUrl(current.id,current.config?.mode)).catch(() => null)
    if (run) return { run, recovered: true }
    throw new Error(`${reason} · Start unconfirmed. Check History before starting another run.`)
  }
}
