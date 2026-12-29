import { useEffect, useRef } from 'react'
import { getInstanceByDom, init, use } from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
import { ms, sides, type Pair } from './model.ts'

use([BarChart, GridComponent, SVGRenderer])

export function Waterfall({ pairs, select }: { pairs: Pair[]; select: (seq: number) => void }) {
  const host = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const element = host.current!
    const chart = init(element, undefined, { renderer: 'svg' })
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(element)
    return () => { observer.disconnect(); chart.dispose() }
  }, [])

  useEffect(() => {
    const element = host.current!
    const chart = getInstanceByDom(element)!
    chart.resize()
    const rows = pairs.flatMap(pair => sides.map(side => ({
      label: `#${pair.seq}  ${side.toUpperCase()}`, seq: pair.seq, side, event: pair[side],
    })))
    chart.setOption({
      animation: false,
      grid: { left: 80, top: 33, right: 108, bottom: 8 },
      xAxis: { type: 'value', min: 0, position: 'top', splitNumber: element.clientWidth < 520 ? 2 : 4,
        axisLabel: { color: '#627384', hideOverlap: true, formatter: '{value} ms' },
        splitLine: { lineStyle: { color: '#e4eaee', type: 'dashed' } } },
      yAxis: { type: 'category', inverse: true, data: rows.map(row => row.label),
        axisLine: { show: false }, axisTick: { show: false },
        axisLabel: { interval: 0, color: '#405468', margin: 14 },
        splitArea: { show: true, areaStyle: { color: ['#f7f9fb', '#f7f9fb', '#fff', '#fff'] } } },
      series: [
        { type: 'bar', stack: 'time', silent: true, itemStyle: { color: 'transparent' },
          data: rows.map(({ event }) => event?.start_ms ?? 0) },
        { type: 'bar', stack: 'time', barWidth: 12,
          data: rows.map(({ event, side }) => ({
            value: event?.start_ms == null ? 0 : event.duration_ms ?? 0,
            itemStyle: { borderRadius: 3, color: event?.error ? '#b44132' : side === 'a' ? '#2664b4' : '#008375' },
            label: { show: true, position: 'right', distance: 8, color: '#273d53',
              formatter: event?.error ? 'Failed' : ms(event?.duration_ms) },
          })) },
      ],
    })
    chart.on('click', params => {
      const row = rows[params.dataIndex]
      if (row) select(row.seq)
    })
    return () => { chart.off('click') }
  }, [pairs, select])
  return <div className="scroll timeline"><div ref={host} style={{ height: pairs.length * 58 + 41, minWidth: 390, background: 'white' }} /></div>
}
