import { useState } from 'react'
import { CanvasWall } from './CanvasWall'
import { active, ms, sides, type Attempt, type Info, type Run } from './model.ts'
import { breakdowns, customerId, dashboardPairs, displayValue, fetchReport, thresholdSeconds, userTiles } from './dashboardModel.ts'
import './dashboard.css'

type Props = { run: Run; info: Info; selected?: number | null; onSelect?: (index: number|null)=>void; detail?:Run|null }

function Result({ query, event, pending }: { query: string; event?: Attempt; pending: boolean }) {
  if (!event) return <span>{pending ? 'Pending' : 'Not recorded'}</span>
  if (event.error != null) return <span className="fin-error">Failed: {event.error}</span>
  const rows = event.preview
  if (!rows?.length) return <span>{event.rows === 0 ? 'No rows' : 'No preview'}</span>
  const fields = breakdowns.get(query)
  if (!fields) return <strong>{displayValue(rows[0]?.value, query === 'margin_kpi')}</strong>
  return <>
    <dl>{rows.map((row, index) => <div key={index}>
      <dt>{String(row[fields.period] ?? '—')}</dt><dd>{displayValue(row[fields.amount])}</dd>
    </div>)}</dl>
    {event.rows != null && event.rows > rows.length && <span>First {rows.length} of {event.rows} rows</span>}
  </>
}

function CustomerView({ run, info, selected, onSelect, detail }: Props) {
  const [localUser, setUser] = useState<number|null>(run.config.concurrency >= 5 ? null : 0)
  const user = selected === undefined ? localUser : selected
  const select = onSelect ?? setUser
  const [cutoff, seek] = useState<number>()
  const total = run.config.concurrency
  const end = run.events.reduce((latest,event)=>Math.max(latest,Math.ceil(event.finish_ms ?? 0)),0)
  const replayable = !active(run) && !run.has_more && end > 0 && run.context?.timing_version === 'fetch-v2'
  const replay = replayable && cutoff != null && cutoff < end
  const visible = replay ? {...run,events:run.events.filter(event=>event.finish_ms!=null && event.finish_ms<=cutoff)} : run
  const pairs = dashboardPairs(visible)
  const users = Array.from({length:total},(_,index)=>userTiles(run,info.dashboard,index,pairs))
  if (user == null) return <div className="wall">
    <div className="line"><h3>{total>20?'Completion heatmap':'Dashboard wall'}</h3>
      <span>{total} users · {total*8} queries per target · {run.context?.dashboard_pool ?? total*(run.context?.dashboard_lanes ?? 8)} SQL sessions per side</span></div>
    {replayable && <div className="scrub"><span>{replay ? 'Replay' : 'Final'} · {ms(cutoff ?? end)}</span>
      <input type="range" aria-label="Recorded fetch timeline in milliseconds" min={0} max={end} value={cutoff ?? end} onChange={event=>seek(Number(event.target.value))}/>
      {end>thresholdSeconds*1000 && <button onClick={()=>seek(thresholdSeconds*1000)}>At {thresholdSeconds} s</button>}
      <button disabled={!replay} onClick={()=>seek(undefined)}>End</button></div>}
    <div className="wall-counts">{sides.map(side=>{
      const {counts,timings,fetched} = fetchReport(users,side)
      const ready = counts.met+counts.missed
      const last = timings.reduce((max,item)=>Math.max(max,item.all??0),0)
      return <div key={side}><strong><b className={side}>{side.toUpperCase()}</b>{ready}/{total} ready</strong>
        {ready===total && <span> · Last fetch {ms(last)}</span>}
        <div>{fetched}/{total*info.dashboard.length} tiles fetched</div>
        <div>{counts.met} within {thresholdSeconds}s · {counts.missed} late · {counts.failed} failed · {counts.incomplete} incomplete</div>
        </div>
    })}</div>
    <CanvasWall run={visible} info={info} onSelect={select}/>
    <p>Times include waiting for a SQL session, not browser rendering. {total<=20 && 'Sparklines show the first five returned rows.'} {run.context?.timing_version!=='fetch-v2' && 'Legacy timing estimates.'}</p>
  </div>
  const tiles = detail ? userTiles(detail,info.dashboard,user) : users[user]!
  const customer = customerId(run.config.key,user)
  return <section className="finance-dashboard">
    <div className="fin-toolbar">
      <h2>Customer {customer} · USD</h2>
      {users.length >= 5 && <button onClick={()=>select(null)}>Back to wall</button>}
      {total>20 ? <label>User <input type="number" min={1} max={total} defaultValue={user+1} onChange={change=>{const value=change.target.valueAsNumber;if (Number.isInteger(value)&&value>=1&&value<=total)select(value-1)}}/></label> : <select aria-label="Dashboard user" value={user} onChange={change => select(Number(change.target.value))}>
        {Array.from({ length: run.config.concurrency }, (_, index) => <option key={index} value={index}>User {index + 1}</option>)}
      </select>}
    </div>
    {total >=5 && !detail && <p role="status">Loading recorded results…</p>}
    <p>{run.context?.timing_version === 'fetch-v2' ? 'Query fetch completion (fetch-v2)' :
      'Legacy timings · Completion estimates and outcomes are not comparable with fetch-v2'}
      {' '}· Successful queries from run start, not browser paint.</p>
    <p>Illustrative threshold: all {tiles.length} tiles fetched within {thresholdSeconds} s · {users.length} {users.length === 1 ? 'user' : 'users'} per target.</p>
    <div className="fin-panels">{sides.map((side, index) => {
      const name = info.local ? `Local ${side.toUpperCase()}` : info.targets[index]
      const received = tiles.filter(tile => tile.pair?.[side]).length
      const { counts, timings } = fetchReport(users, side)
      const selected = timings[user]!
      return <div className="fin-side" data-side={side} key={side}>
        <div className="fin-heading"><h3>{name}</h3><span role="status">{received}/{tiles.length} received</span></div>
        <div className="fin-latency">
          <div>Users: {counts.met} met · {counts.missed} missed · {counts.failed} failed · {counts.incomplete} incomplete</div>
          <div>User {user + 1} ({selected.outcome}) · First {ms(selected.first)} · Half {ms(selected.half)} · All {ms(selected.all)}</div>
        </div>
        {tiles.map(({ query, pair }) => {
          const event = pair?.[side]
          return <div className="fin-tile" key={query}>
            <h4>{info.queries.find(entry => entry.id === query)?.title ?? query}</h4>
            <Result query={query} event={event} pending={active(run)}/>
            {event && <div className="fin-time">Start {ms(event.start_ms)} · Duration {ms(event.duration_ms)}</div>}
          </div>
        })}
      </div>
    })}</div>
  </section>
}

export function Dashboard(props: Props) {
  return <CustomerView key={props.run.id} {...props}/>
}
