import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { active, config, createRun, finalStats, mergePage, progressUrl, request, type Info, type Mode, type Run } from './model.ts'
import { Results } from './Results'
import './style.css'

const pages = ['Dataset', 'Query inspector', 'Finance dashboard', 'Load testing', 'History'] as const
type Page = typeof pages[number]
function pageFor(mode: Mode, query: string): Page {
  if (query === 'inventory') return 'Dataset'
  if (mode === 'dashboard') return 'Finance dashboard'
  return mode === 'sustained' || mode === 'staircase' ? 'Load testing' : 'Query inspector'
}

function App() {
  const [info, setInfo] = useState<Info>()
  const [run, setRun] = useState<Run | null>(null)
  const [recent, setRecent] = useState<Run[]>([])
  const [page, setPage] = useState<Page>('Query inspector')
  const [queryId, setQuery] = useState('invoice')
  const [mode, setMode] = useState<Mode>('single')
  const [key, setKey] = useState('1')
  const [width, setWidth] = useState('5')
  const [cap, setCap] = useState('40')
  const [refreshMs, setRefreshMs] = useState(250)
  const [seconds, setSeconds] = useState('10')
  const [pending, setPending] = useState(true)
  const [stopping, setStopping] = useState(false)
  const [error, setError] = useState('')
  const [offline, setOffline] = useState('')
  const [pollError, setPollError] = useState('')
  const [dark, setDark] = useState(localStorage.getItem('theme') === 'dark')
  const busy = active(run)
  const dashboard = mode === 'dashboard'
  const staged = mode === 'staircase'
  const timed = staged || mode === 'sustained'
  const query = info?.queries.find(item => item.id === queryId)
  const inventory = page === 'Dataset'
  const selected = run && pageFor(run.config.mode, run.config.query) === page ? run : null
  const sql = selected?.context?.queries.map(item => item.sql).join('\n\n') ?? ''

  function load(item: Run) {
    setRun(item)
    setPage(pageFor(item.config.mode, item.config.query))
    setMode(item.config.mode)
    if (item.config.query !== 'dashboard') setQuery(item.config.query)
    setKey(String(item.config.key))
    setWidth(item.config.mode === 'single' ? '5' : String(item.config.concurrency))
    setCap(String(item.config.sql_concurrency ?? 40))
    setSeconds(String(item.config.seconds || 10))
    setStopping(false)
    setError('')
  }

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    localStorage.setItem('theme', dark ? 'dark' : 'light')
  }, [dark])

  useEffect(() => {
    let timer: number
    let initial = true
    async function refresh() {
      try {
        const [metadata, list] = await Promise.all([request<Info>('/api/info'),request<Run[]>('/api/runs')])
        if (initial && list[0] && active(list[0])) load(await request<Run>(progressUrl(list[0].id,list[0].config.mode)))
        setInfo(metadata)
        setRecent(list)
        setOffline('')
        if (initial) { setPending(false); initial = false }
      } catch (reason) { setOffline(`${reason} · Retrying…`) }
      timer = window.setTimeout(refresh, 5000)
    }
    refresh()
    return () => clearTimeout(timer)
  }, [])

  useEffect(() => {
    if (!run || (!active(run) && !run.has_more) || pending) return
    let stale = false
    const previous = run
    const url = progressUrl(run.id,run.config.mode,run.next_cursor)
    async function poll() {
      try {
        const next = await request<Run>(url)
        if (!stale) { setPollError(''); setRun(mergePage(previous,next)) }
      } catch (reason) {
        if (!stale) { setPollError(`${reason} · Retrying status…`); timer = window.setTimeout(poll, 2000) }
      }
    }
    let timer = window.setTimeout(poll, run.has_more ? 16 : run.config.mode === 'dashboard' ? refreshMs : 600)
    return () => { stale = true; clearTimeout(timer) }
  }, [run, pending,refreshMs])

  async function action(kind: 'run'|'stop'|'open'|'history', id?: string) {
    setPending(true)
    setError('')
    try {
      if (kind === 'history') {
        setRecent(await request<Run[]>('/api/runs'))
        setPage('History')
      } else if (kind === 'open' && id) load(await request<Run>(progressUrl(id,recent.find(entry=>entry.id===id)?.config.mode)))
      else if (kind === 'run') {
        const body = config(queryId, Number(key), mode, Number(width), Number(seconds),Number(cap))
        const { run, recovered } = await createRun(body)
        load(run)
        if (recovered) setError('Start unconfirmed. Showing the active run from History. No retry was sent.')
      } else if (run && busy) {
        const stopped = await request<Run>(`/api/runs/${run.id}/stop`, null)
        if (run.config.mode !== 'dashboard') setRun(stopped)
        setStopping(true)
      }
      setPollError('')
    } catch (reason) { setError(String(reason)) }
    finally { setPending(false) }
  }

  function navigate(destination: Page) {
    if (destination === 'History') { action('history'); return }
    if (destination === page) return
    setPage(destination)
    if (destination === 'Dataset') setQuery('inventory')
    else if (queryId === 'inventory') setQuery('invoice')
    setError('')
    setMode(destination === 'Finance dashboard' ? 'dashboard' : destination === 'Load testing' ? 'sustained' : 'single')
    setWidth(destination === 'Finance dashboard' ? '1' : '5')
    setSeconds('10')
  }

  return <>
    <header><div className="wrap line"><div className="brand"><span aria-hidden="true"/>Benchmark Lab</div>
      <nav>{pages.map(name => <button key={name} disabled={busy || pending} aria-current={page === name ? 'page' : undefined} onClick={() => navigate(name)}>{name}</button>)}</nav>
      <div className="line">{info && <><span>{info.local ? 'Local · DuckDB' : 'SQL warehouses'}</span>
        <span className={`pill ${info.worker_online && !offline ? 'completed' : 'failed'}`}>Worker {offline ? 'unknown' : info.worker_online ? 'online' : 'offline'}</span></>}
        <button onClick={() => setDark(!dark)}>{dark ? 'Light' : 'Dark'}</button></div>
    </div></header>
    <main className="wrap">
      <div className="line"><h1>{page}</h1>{info && <small>{info.queries.length} finance queries · {info.targets.join(' / ')}</small>}</div>
      {[offline, error, pollError].map((message, index) => message && <p key={index} className="error" role="alert">{message}</p>)}
      {!info ? !offline && <p>Connecting…</p> : page === 'History' ? <section>
        <h2>Recent runs</h2><p>Latest 30 runs · Timed exports retain 200 events.</p>
        {!recent.length ? <div className="empty">No runs recorded.</div> : <div className="scroll"><table><thead><tr>
          {['Open run','Workload','Status','Updated','Mode','Per side','Success A / B'].map(value => <th key={value}>{value}</th>)}
        </tr></thead><tbody>{recent.map(item => {
          const stats = finalStats(item)
          const workload = item.config.mode === 'dashboard' ? 'Finance dashboard' : info.queries.find(entry => entry.id === item.config.query)?.title ?? item.config.query
          return <tr key={item.id}>
            <td><button disabled={pending} aria-label={`Open run ${item.id.slice(0,8)}: ${workload}`} onClick={() => action('open',item.id)}>{item.id.slice(0,8)} ↗</button></td>
            <td>{workload}</td>
            <td><span className={`pill ${item.status}`}>{item.status}</span></td>
            <td>{new Date(item.updated*1000).toLocaleString()}</td>
            <td>{item.config.mode}</td><td>{item.config.concurrency}</td><td>{stats?.a?.success ?? '—'} / {stats?.b?.success ?? '—'}</td></tr>
        })}</tbody></table></div>}
      </section> : <div className="layout">
        <aside><section className="targets"><h2>{info.local ? 'Local targets' : 'Configured warehouses'}</h2>
          {info.target_details.map((target,index)=><div key={index}>
            <strong><b className={index?'b':'a'}>{index?'B':'A'}</b>{target.name ?? 'Metadata unavailable'}</strong>
            <div>{[target.type,target.size,target.state].filter(Boolean).join(' · ')}</div>
            {target.id && <code>{target.id}</code>}
            {target.observed && <small>Checked {new Date(target.observed*1000).toLocaleTimeString()}</small>}
          </div>)}
        </section><section><h2>{inventory ? 'Table inventory' : 'Run settings'}</h2>
          <form onSubmit={event => { event.preventDefault(); if (!busy && !pending) action('run') }}>
            {inventory ? <p>Read the latest setup measurements from both targets. This submits one SQL query per warehouse.</p> : <fieldset disabled={busy || pending}>
              {!dashboard && <label>Finance query<select value={queryId} onChange={event => setQuery(event.target.value)}>
                {[...new Set(info.queries.filter(item=>item.id!=='inventory').map(item => item.category))].map(group => <optgroup label={group} key={group}>
                  {info.queries.filter(item => item.category === group).map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
                </optgroup>)}
              </select></label>}
              <label>Starting {queryId === 'invoice' && !dashboard ? 'invoice' : 'customer'} ID <small>1–100</small>
                <input type="number" name="key" required min={1} max={100} value={key} onChange={event => setKey(event.target.value)}/></label>
              {!dashboard && <><strong>Run mode</strong><div className="modes">{(timed ? ['sustained','staircase'] as const : ['single','batch'] as const).map(value =>
                <button key={value} type="button" aria-pressed={mode === value} onClick={() => {setMode(value); if(value==='staircase'){setWidth(String(Math.max(2,Number(width))));setSeconds(String(Math.min(30,Number(seconds))))}}}>{value}</button>)}</div></>}
              {dashboard && <div className="modes">{[1,5,20,100,500].map(n=><button key={n} type="button" aria-label={`${n} dashboards per target`} aria-pressed={Number(width)===n} onClick={()=>setWidth(String(n))}>{n}</button>)}</div>}
              <p>{dashboard ? Number(width)>0 && Number(width)<=500 ? `${Number(width)*info.dashboard.length} queries per side · up to ${Math.min(Number(width)*info.dashboard.length,Number(cap))} in flight.` : 'Choose 1–500 users.' : mode==='single' ? 'One request per target.' : 'IDs advance per request and wrap from 100 to 1.'}</p>
              {mode !== 'single' && <label>{dashboard ? 'Users per target' : staged ? 'Peak concurrency' : 'Concurrency per target'} <small>{staged?2:1}–{dashboard?500:100}</small>
                <input type="number" name="concurrency" required min={staged?2:1} max={dashboard?500:100} value={width} onChange={event => setWidth(event.target.value)}/></label>}
              {dashboard && <label>SQL sessions per target <small>1–{info.dashboard_limit}</small>
                <input type="number" name="sql_concurrency" required min={1} max={info.dashboard_limit} value={cap} onChange={event=>setCap(event.target.value)}/></label>}
              {dashboard && Number(width)>100 && <p>Customer IDs repeat after 100. Each dashboard issues a new set of queries.</p>}
              {timed && <label>{staged?'Seconds per step':'Duration (seconds)'} <small>1–{staged?30:120}</small>
                <input type="number" name="seconds" required min={1} max={staged?30:120} value={seconds} onChange={event => setSeconds(event.target.value)}/></label>}
              {staged && <p>Steps: {[1,5,25,50].filter(step=>step<Number(width)).concat(Number(width)).join(' → ')} · IDs restart each step.</p>}
            </fieldset>}
            {busy ? <button type="button" className="primary stop" disabled={pending || stopping} onClick={() => action('stop')}>{pending || stopping ? 'Stopping…' : 'Stop run'}</button> :
              <button className="primary" disabled={pending || !info.worker_online || !!offline || !query}>{pending ? 'Starting…' : inventory ? 'Read inventory' : 'Run comparison'}</button>}
          </form>
          {dashboard && <label className="refresh-rate">Display updates<select value={refreshMs} onChange={event=>setRefreshMs(Number(event.target.value))}>
            {[100,250,500,1000].map(rate=><option key={rate} value={rate}>{1000/rate} Hz</option>)}</select></label>}
        </section>
        <section>{dashboard ? <><h2>Dashboard queries</h2>{info.dashboard.map(id => {
          const tile = info.queries.find(item=>item.id===id)
          return <details key={id}><summary>{tile?.title}</summary><pre>{tile?.sql}</pre></details>
        })}</> : <details open><summary>Query SQL</summary><pre>{query?.sql}</pre></details>}</section></aside>
        <Results key={selected?.id ?? page} run={selected} info={info} sql={sql}/>
      </div>}
    </main>
  </>
}

createRoot(document.getElementById('root')!).render(<App/>)
