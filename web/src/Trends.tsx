import { Fragment, useEffect, useMemo, useRef } from 'react'
import { init, use } from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
import { groupStages, points, type Sample } from './trendSeries.ts'
import './trends.css'

use([LineChart, GridComponent, TooltipComponent, SVGRenderer])

type Props = { series: readonly Sample[]; targets: [string, string] }
const sides = ['a', 'b'] as const

function Plot({ stages, targets, metric, title, end }: Omit<Props, 'series'> & {
  stages: ReturnType<typeof groupStages>; metric: 'success' | 'p95_ms'; title: string; end: number
}) {
  const host = useRef<HTMLDivElement>(null)
  const chart = useRef<ReturnType<typeof init> | null>(null)
  useEffect(() => {
    const element = host.current!
    const instance = init(element, undefined, { renderer: 'svg' })
    chart.current = instance
    const resize = new ResizeObserver(() => instance.resize())
    resize.observe(element)
    return () => { resize.disconnect(); instance.dispose(); chart.current = null }
  }, [])

  useEffect(() => {
    const element = host.current!
    function draw() {
      const style = getComputedStyle(element)
      const axisLabel = { color: style.color, hideOverlap: true }
      chart.current?.setOption({
        animation: false,
        grid: { top: 14, left: 8, right: 20, bottom: 6, containLabel: true },
        tooltip: { trigger: 'axis', renderMode: 'richText', confine: true },
        xAxis: { type: 'value', min: 0, max: end, minInterval: 1,
          axisLabel: { ...axisLabel, formatter: '{value} s' }, splitLine: { show: false } },
        yAxis: { type: 'value', min: 0, minInterval: metric === 'success' ? 1 : 0, axisLabel,
          splitLine: { lineStyle: { color: style.getPropertyValue('--trend-grid').trim() } } },
        series: stages.flatMap(row => sides.flatMap((side, index) => {
          const bucket = row[side]
          if (!bucket) return []
          return [{
            type: 'line', name: `${targets[index]} · ${row.stage} concurrent`,
            itemStyle: { color: style.getPropertyValue(`--trend-${side}`).trim() },
            symbol: index ? 'diamond' : 'circle', symbolSize: index ? 6 : 4,
            lineStyle: { type: index ? 'dashed' : 'solid' }, connectNulls: false,
            data: points(bucket.samples, metric),
          }]
        })),
      }, { notMerge: true })
    }
    draw()
    const theme = new MutationObserver(draw)
    for (let node: HTMLElement | null = element; node; node = node.parentElement) {
      theme.observe(node, { attributeFilter: ['data-theme'] })
    }
    return () => theme.disconnect()
  }, [stages, targets, metric, end])

  return <div><h3>{title}</h3><div className="trend-plot" ref={host} role="img" aria-label={`${title} by elapsed second`} /></div>
}

export function Trends({ series, targets }: Props) {
  const stages = useMemo(() => groupStages(series), [series])
  if (!stages.length) return <div className="trends">No completions recorded.</div>
  const end = series.reduce((max, sample) => Math.max(max, sample.second), 1)
  return <div className="trends">
    <div className="trend-key">{targets.map((name, index) => <span key={index}>{name}</span>)}</div>
    <p>One-second completion counts. Step boundaries and the current second may cover only part of a second. P95 requires 20 successes in that interval.</p>
    <div className="trend-charts">
      <Plot stages={stages} targets={targets} end={end} metric="success" title="Successes per second" />
      {series.some(sample => sample.p95_ms != null)
        ? <Plot stages={stages} targets={targets} end={end} metric="p95_ms" title="P95 latency (ms)" />
        : <div><h3>P95 latency (ms)</h3>No latency samples.</div>}
    </div>
    <div className="trend-table"><table>
      <thead><tr><th rowSpan={2}>Concurrency</th>{targets.map((name, index) => <th key={index} colSpan={3}>{name}</th>)}</tr>
        <tr>{sides.map(side => <Fragment key={side}><th>Total</th><th>Success</th><th>Failed</th></Fragment>)}</tr></thead>
      <tbody>{stages.map(row => <tr key={row.stage}><th scope="row">{row.stage}</th>
        {sides.map(side => {
          const bucket = row[side]
          return <Fragment key={side}>
            <td>{bucket ? bucket.success + bucket.failed : '—'}</td>
            <td>{bucket?.success ?? '—'}</td><td>{bucket?.failed ?? '—'}</td>
          </Fragment>
        })}
      </tr>)}</tbody>
    </table></div>
  </div>
}
