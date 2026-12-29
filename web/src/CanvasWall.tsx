import { useEffectEvent, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { ms, sides, type Info, type Run } from './model.ts'
import { thresholdSeconds } from './dashboardModel.ts'
import { hitTest, moveCursor, wallData, wallLayout, type Cell, type Layout } from './wallLayout.ts'
import './canvasWall.css'

type Props = { run: Run; info: Info; onSelect: (userIndex: number) => void }
type Pen = CanvasRenderingContext2D
const labels: Record<string, string> = {
  sales_kpi: 'Sales', expense_kpi: 'Cost', margin_kpi: 'Margin', receivable_kpi: 'A/R',
  revenue: 'Revenue', spend: 'Spend', variance: 'Variance', aging: 'Aging',
}

function status(cell: Cell) {
  if (cell.timing.outcome === 'failed') return 'Failed'
  if (cell.timing.all == null) return `${cell.received === cell.total ? 'Incomplete' : 'Pending'} ${cell.received}/${cell.total}`
  return `${cell.timing.outcome === 'missed' ? 'Late' : 'All'} ${ms(cell.timing.all)}`
}

function spark(pen: Pen, points: (number | null)[], left: number, top: number, width: number) {
  const values = points.filter(value => value != null)
  const low = Math.min(...values)
  const range = Math.max(...values) - low
  pen.beginPath()
  points.forEach((value, index) => {
    if (value == null) return
    const x = left + (points.length === 1 ? width / 2 : width * index / (points.length - 1))
    const y = top + (range ? 9 * (1 - (value - low) / range) : 4.5)
    if (points[index - 1] == null) pen.moveTo(x, y)
    else pen.lineTo(x, y)
    pen.fillRect(x - 1, y - 1, 2, 2)
  })
  pen.stroke()
}

function card(pen: Pen, cell: Cell, index: number, width: number, ink: string, muted: string, tone: string, color: string) {
  pen.fillStyle = tone
  pen.font = '600 11px system-ui'
  pen.fillText(`U${index + 1}  ·  #${cell.customer}`, 7, 15, width - 14)
  cell.metrics.forEach(({ query, value, points, missing }, slot) => {
    const label = labels[query] ?? query
    pen.fillStyle = muted
    pen.font = '10px system-ui'
    if (slot < 4) {
      const baseline = 31 + slot * 14
      pen.fillText(label, 7, baseline, 34)
      pen.textAlign = 'right'
      pen.fillStyle = ink
      pen.font = '500 11px system-ui'
      pen.fillText(value, width - 7, baseline, width - 49)
      pen.textAlign = 'left'
    } else {
      const left = 7 + slot % 2 * width / 2
      const top = slot < 6 ? 86 : 110
      const span = width / 2 - 14
      pen.fillText(label, left, top, span)
      pen.fillStyle = pen.strokeStyle = tone
      if (points.some(point => point != null)) spark(pen, points, left, top + 4, span)
      else pen.fillText(missing, left, top + 13, span)
    }
  })
  pen.fillStyle = color
  pen.font = '600 12px system-ui'
  pen.fillText(status(cell), 7, 140, width - 14)
}

export function drawWall(canvas: HTMLCanvasElement, cells: Cell[], layout: Layout, cursor: number, style = getComputedStyle(canvas)) {
  const pen = canvas.getContext('2d')
  if (!pen) return
  const tone = style.getPropertyValue('--wall-tone')
  const muted = style.getPropertyValue('--muted') || '#53687a'
  const line = style.getPropertyValue('--line') || '#dce4ea'
  const { columns, stride, pitch, gap, cards, width, height } = layout
  pen.setTransform(canvas.width / width, 0, 0, canvas.height / height, 0, 0)
  pen.clearRect(0, 0, width, height)
  cells.forEach((cell, index) => {
    pen.save()
    pen.translate(index % columns * stride, Math.floor(index / columns) * pitch)
    const outcome = cell.timing.outcome
    const complete = cards && (outcome === 'met' || outcome === 'missed')
    const inset = complete ? 1.5 : 1
    const color = outcome === 'failed' ? style.getPropertyValue('--wall-fail') :
      outcome === 'missed' ? style.getPropertyValue('--wall-late') : outcome === 'met' ? tone : muted
    pen.beginPath()
    pen.roundRect(inset, inset, stride - gap - 2 * inset, pitch - gap - 2 * inset, cards ? 7 : 3)
    pen.fillStyle = color
    pen.globalAlpha = cards ? 0.05 : outcome === 'incomplete' ? 0.12 + 0.55 * cell.received / cell.total : 0.92
    pen.fill()
    pen.globalAlpha = 1
    if (cards) {
      pen.strokeStyle = complete ? color : line
      pen.lineWidth = complete ? 3 : 1
      pen.stroke()
    }
    if (cursor === index) {
      if (complete) {
        pen.beginPath()
        pen.roundRect(4, 4, stride - gap - 8, pitch - gap - 8, 4)
      }
      pen.strokeStyle = style.color
      pen.lineWidth = complete ? 1 : 2
      pen.stroke()
    }
    pen.lineWidth = 1.25
    if (cards) card(pen, cell, index, stride - gap, style.color, muted, tone, color)
    else if (outcome === 'failed' || outcome === 'missed') {
      pen.fillStyle = style.getPropertyValue('--wall-mark')
      pen.textAlign = 'center'
      pen.textBaseline = 'middle'
      pen.font = 'bold 12px system-ui'
      pen.fillText(outcome === 'failed' ? '×' : '!', (stride - gap) / 2, (pitch - gap) / 2)
    }
    pen.restore()
  })
}

function Panel({ cells, name, onSelect }: { cells: Cell[]; name: string; onSelect: Props['onSelect'] }) {
  const ref = useRef<HTMLCanvasElement>(null)
  const layout = useRef<Layout | null>(null)
  const [position, setPosition] = useState(0)
  const cursor = Math.min(position, cells.length - 1)
  const cell = cells[cursor]!
  const description = `User ${cursor + 1} · Customer ${cell.customer} · ${status(cell)}`

  const paint = useEffectEvent(() => {
    const canvas = ref.current!
    const width = canvas.clientWidth
    if (!width) return
    const grid = wallLayout(cells.length, width, window.devicePixelRatio)
    layout.current = grid
    const pixels = Math.round(width * grid.scale)
    const lines = Math.round(grid.height * grid.scale)
    if (canvas.width !== pixels) canvas.width = pixels
    if (canvas.height !== lines) canvas.height = lines
    canvas.style.height = `${grid.height}px`
    drawWall(canvas, cells, grid, cursor)
  })

  useLayoutEffect(() => { paint() }, [cells, cursor])
  useLayoutEffect(() => {
    const resize = new ResizeObserver(paint)
    resize.observe(ref.current!)
    const theme = new MutationObserver(paint)
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    window.addEventListener('resize', paint)
    return () => {
      resize.disconnect()
      theme.disconnect()
      window.removeEventListener('resize', paint)
    }
  }, [])

  function locate(event: MouseEvent<HTMLCanvasElement>) {
    const grid = layout.current
    if (!grid) return null
    const rect = event.currentTarget.getBoundingClientRect()
    return hitTest(grid, (event.clientX - rect.left) * grid.width / rect.width,
      (event.clientY - rect.top) * grid.height / rect.height)
  }

  return <div className="canvas-panel">
    <h3>{name}</h3>
    <div>{description}</div>
    <canvas ref={ref} tabIndex={0} role="slider" aria-label={`${name} dashboard user. Arrow keys to move, Enter to open.`}
      aria-valuemin={1} aria-valuemax={cells.length} aria-valuenow={cursor + 1} aria-valuetext={description}
      onMouseMove={event => {
        const index = locate(event)
        if (index != null) setPosition(index)
      }}
      onClick={event => {
        const index = locate(event)
        if (index != null) onSelect(index)
      }}
      onKeyDown={event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          onSelect(cursor)
          return
        }
        const next = moveCursor(event.key, cursor, layout.current?.columns ?? 1, cells.length)
        if (next != null) {
          event.preventDefault()
          setPosition(next)
        }
      }} />
  </div>
}

export function CanvasWall({ run, info, onSelect }: Props) {
  const data = useMemo(() => wallData(run, info.dashboard), [run, info.dashboard])
  return <div className="canvas-wall">
    <div className="canvas-pair">{sides.map((side, index) => <Panel key={`${run.id}-${side}`}
      cells={data[side]} name={info.targets[index] ?? `Local ${side.toUpperCase()}`} onSelect={onSelect} />)}</div>
    {run.config.concurrency > 20 && <div>Gray darkens as results arrive · Blue/teal: within {thresholdSeconds}s · ! Late · × Failed</div>}
    <div>Select a user for details · Arrow keys to move · Enter to open</div>
  </div>
}
