import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import { active, comparison, finalStats, ms, p95, pairEvents, request, sides, type Attempt, type Info, type Run } from './model.ts'
import { Dashboard } from './Dashboard'
import { Inventory } from './Inventory'

function chartUnavailable() {
  return { default: () => <div role="alert" className="error">Chart unavailable. Reload to reconnect to an active run, or open History for finished runs. <button onClick={() => window.location.reload()}>Reload</button></div> }
}

const Trends = lazy(() => import('./Trends').then(module => ({ default: module.Trends })).catch(chartUnavailable))

const Waterfall = lazy(() => import('./Waterfall').then(module => ({ default: module.Waterfall })).catch(chartUnavailable))

function DisplayStats({run}:{run:Run}) {
  const [fps, setFps] = useState<number>()
  const [start, setStart] = useState(false)
  const stats=run.diagnostics
  useEffect(()=>{
    if(!start) return
    let frame:number, previous:number|undefined, count=0
    function tick(timestamp:number) {
      if (previous==null) previous=timestamp
      else count++
      if (timestamp-previous>=1000) {
        setFps(Math.round(count*1000/(timestamp-previous)))
        previous=timestamp
        count=0
      }
      frame=requestAnimationFrame(tick)
    }
    frame=requestAnimationFrame(tick)
    return ()=>cancelAnimationFrame(frame)
  },[start])
  return <details onToggle={event=>setStart(event.currentTarget.open)}>
    <summary>Display and worker diagnostics</summary>
    <p>Browser now: {fps ?? '—'} frames/s · {run.events.length.toLocaleString()} of {(run.config.concurrency*16).toLocaleString()} expected tile events received</p>
    {stats && <><p>Worker process CPU: {stats.worker_cpu_cores?.toFixed(2) ?? '—'} cores on average, including session setup and drain.</p>
      {sides.map(side=><p key={side}>{side.toUpperCase()} · Peak overlapping fetches: {stats[side].peak_fetches} · Dispatch to SQL start p95: {ms(stats[side].dispatch_p95_ms)}</p>)}
      <p>Successful client requests only. Fetch overlap does not measure warehouse execution slots.</p></>}
  </details>
}

function Preview({ event }: { event?: Attempt }) {
  if (!event) return <p>No event in this window.</p>
  const rows = event.preview ?? []
  const columns = [...new Set(rows.flatMap(row => Object.keys(row)))]
  return <>
    {event.stage_seq != null && <p>Stage {event.stage} · Request #{event.stage_seq} within stage</p>}
    <p><strong>Bind {event.key ?? '—'}</strong> · Start {ms(event.start_ms)} · Duration {ms(event.duration_ms)}</p>
    {event.error ? <p className="error">{event.error}</p> : <>
      <strong>{event.rows?.toLocaleString() ?? '—'} rows</strong> · Preview
      {rows.length ? <div className="scroll preview"><table>
        <thead><tr>{columns.map(name => <th key={name}>{name}</th>)}</tr></thead>
        <tbody>{rows.map((row, index) => <tr key={index}>{columns.map(name => {
          const value = row[name]
          return <td key={name}>{value === null ? <em>NULL</em> : typeof value === 'string' ? value : JSON.stringify(value)}</td>
        })}</tr>)}</tbody>
      </table></div> : <p>No preview rows.</p>}
    </>}
    <small>Digest</small><code>{event.digest || 'Unavailable'}</code>
    <small>Statement ID</small><code>{event.statement_id || 'Unavailable'}</code>
  </>
}

export function Results({ run, info, sql }: { run: Run | null; info: Info; sql: string }) {
  const large = run?.config.mode === 'dashboard' && run.config.concurrency >= 5
  const [user, setUser] = useState<number|null>(large ? null : 0)
  const [waterfall, setWaterfall] = useState(!run?.config.seconds && run?.config.mode !== 'dashboard')
  const [detail,setDetail] = useState<Run|null>(null)
  const [detailError,setDetailError] = useState('')
  const detailUrl = large && user!=null ? `/api/runs/${run.id}?user=${user}` : null
  const progress = detailUrl && user!=null ? run?.events.filter(event=>Math.floor((event.seq-1)/8)===user).length : 0
  useEffect(()=>{
    if (!detailUrl) return
    let disposed=false
    request<Run>(detailUrl).then(result=>{
      if (!disposed) {setDetail(result);setDetailError('')}
    }).catch(reason=>{if (!disposed) setDetailError(String(reason))})
    return ()=>{disposed=true}
  },[detailUrl,progress,run?.status])
  const evidence = large ? detail : run
  const pairs = useMemo(() => pairEvents(evidence?.events ?? []), [evidence?.events])
  const [seq, select] = useState<number>()
  const current = pairs.find(pair => pair.seq === seq) ?? pairs[0]
  const stats = finalStats(run)
  const names: [string,string] = info.local ? ['Local A', 'Local B'] : run ? [0,1].map(index => {
    const target = run.context?.target_details?.[index]
    return target ? [target.name ?? target.id,target.type,target.size].filter(Boolean).join(' · ') : run.context?.warehouses?.[index] ?? `Target ${index?'B':'A'}`
  }) as [string,string] : info.targets
  const config = run?.config
  const dashboard = config?.mode === 'dashboard'
  const timed = config?.mode === 'sustained' || config?.mode === 'staircase'
  const title = dashboard ? 'Financial performance' : (run?.context?.queries ?? info.queries).find(query => query.id === config?.query)?.title
  const failures = evidence?.events.filter(event => event.error) ?? []
  const mismatch = pairs.find(pair => comparison(pair) === 'Results differ')
  return <article>
    <section>
      <div className="line"><h2>{config ? title ?? config.query : 'Client timings'}</h2>
        <span role="status" className={`pill ${run?.status}`}>{run?.status ?? 'Not started'}</span></div>
      {config && <p>{config.query === 'inventory' ? 'Latest snapshot' : `Starting ${config.query === 'invoice' ? 'invoice' : 'customer'} ID ${config.key} · ${config.mode} · ${config.concurrency} per target`} {config.seconds > 0 && `· ${config.seconds} s`}<br/>Run {run?.id}</p>}
      {run && !dashboard && <p>{run.context?.timing_version === 'fetch-v2'
        ? 'Query fetch timings (fetch-v2)'
        : 'Legacy timings · Not directly comparable with corrected fetch-v2 timings.'}</p>}
      {config?.mode === 'staircase' && <p>Request numbers span the run. {run?.context?.timing_version === 'fetch-v2'
        ? 'IDs restart at the starting ID for each stage.'
        : 'Legacy runs may continue IDs across stages. Check the recorded binds.'}</p>}
      {run && <details><summary>Run SQL</summary><pre>{sql || 'No SQL snapshot recorded'}</pre></details>}
      {run && !active(run) && <a className="download" download={`${run.id}.json`} href={`/api/runs/${run.id}`}>Download run JSON ↓</a>}
      {run?.error && <p role="alert" className="error">{run.error}</p>}
      {!dashboard && !timed && <div className="legend">{sides.map((side, index) => <strong key={side}><b className={side}>{side.toUpperCase()}</b>{names[index]}</strong>)}</div>}
      {config?.query==='inventory' && current && <Inventory pair={current}/>}
      {run?.has_more && <p role="status">Loading recorded results · {run.events.length.toLocaleString()} fetched</p>}
      {detailError && <p role="alert" className="error">{detailError}</p>}
      {run && dashboard && <Dashboard run={run} info={{...info,targets:names}} selected={user} detail={detail} onSelect={next=>{
        setDetail(null);setDetailError('');setUser(next);setWaterfall(false);select(undefined)
      }}/>}
      {run && dashboard && <DisplayStats run={run}/>}
      {run && timed && <Suspense fallback={<p>Loading charts…</p>}><Trends series={run.series} targets={names}/></Suspense>}
      {(!large || user!=null) && <details open={waterfall} onToggle={event=>setWaterfall(event.currentTarget.open)}><summary>Request waterfall</summary>
      <p>Client start and duration in milliseconds{timed && ' · Latest 200 events'}</p>
      {waterfall && (current ? <Suspense fallback={<p>Loading chart…</p>}><Waterfall pairs={pairs} select={select}/></Suspense> :
        <div className="empty">{active(run) ? 'Waiting for client timings…' : run ? 'No attempts recorded.' : 'Run a query to compare client timings.'}</div>)}
      </details>}
      {failures.length > 0 && <details className="error"><summary>{failures.length} failed in this window</summary>
        {failures.map(event => <p key={event.target + event.seq}>#{event.seq} {event.target.toUpperCase()} · {event.error}</p>)}</details>}
      {mismatch && <button className="warning" onClick={() => select(mismatch.seq)}>Results differ · Inspect #{mismatch.seq}</button>}
    </section>
    {stats && <section><h2>Run summary</h2><div className="scroll"><table>
      <thead><tr>{['Target', 'Attempted', 'Succeeded', 'Failed', 'Client p95', 'QPS'].map(label => <th key={label}>{label}</th>)}</tr></thead>
      <tbody>{sides.map((side, index) => {
        const row = stats[side]
        return <tr key={side}><th>{names[index]}</th><td>{row?.attempted ?? '—'}</td><td>{row?.success ?? '—'}</td>
          <td className={row?.failed ? 'failed' : ''}>{row?.failed ?? '—'}</td><td>{p95(row)}</td><td>{row?.qps?.toLocaleString('en-US', { maximumFractionDigits: 3 }) ?? '—'}</td></tr>
      })}</tbody>
    </table></div><p>Client p95 uses the latest 4,096 successful attempts and requires at least 20. {timed ? 'Timed QPS uses a shared window through the last fetch and is hidden if a lane fails.' : 'QPS counts successes through each target’s last fetch.'}</p></section>}
    {(!large || user!=null) && <section>
      <div className="line"><h2>Result evidence</h2>
        {current && <select aria-label="Request sequence" value={current.seq} onChange={event => select(Number(event.target.value))}>
          {pairs.map(pair => <option key={pair.seq} value={pair.seq}>#{pair.seq} · {comparison(pair)}</option>)}
        </select>}
      </div>
      {current ? <><p>{current.a?.query ?? current.b?.query} · Comparison uses row counts and result digests for this sequence.</p>
        <div className="split">{sides.map((side, index) => <div key={side}><strong><b className={side}>{side.toUpperCase()}</b>{names[index]}</strong>
          <Preview event={current[side]}/></div>)}</div></> : <p>Row previews, digests and statement IDs appear as requests finish.</p>}
    </section>}
  </article>
}
