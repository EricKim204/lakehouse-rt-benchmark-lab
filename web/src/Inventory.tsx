import { comparison, type Pair } from './model.ts'

export function Inventory({pair}: {pair: Pair}) {
  const rows = pair.a?.preview ?? []
  const first = rows[0]
  if (!first || rows.length !== 9 || comparison(pair) !== 'Results match') return <p>Inventory needs a complete, matching snapshot on both targets.</p>
  const facts = rows.filter(row=>row.layer==='source'||row.layer==='journal').reduce((total,row)=>total+Number(row.row_count),0)
  const gold = rows.filter(row=>row.layer==='gold')
  const bytes = gold.length===5 && gold.every(row=>typeof row.active_bytes === 'number') ? gold.reduce((total,row)=>total+Number(row.active_bytes),0) : null
  return <div className="scroll">
    <h3>{facts.toLocaleString()} fact rows · {bytes===null?'Gold size not measured':`${(bytes/1e9).toLocaleString(undefined,{maximumSignificantDigits:4})} GB of Gold`}</h3>
    <p>Scale {String(first.scale)} · Seed {String(first.seed)} · Includes journal lines. Excludes summaries and Gold from fact counts.</p>
    <table><thead><tr>{['Table','Grain','Rows','Active bytes','Files'].map(col=><th key={col}>{col}</th>)}</tr></thead>
    <tbody>{rows.map(row=><tr key={String(row.table_name)}><td>{String(row.table_name)}</td><td>{String(row.grain)}</td>
      {['row_count','active_bytes','num_files'].map(field=><td key={field}>{row[field] == null?'—':Number(row[field]).toLocaleString()}</td>)}
    </tr>)}</tbody></table>
  </div>
}
