export type Sample = {
  target: 'a' | 'b'
  stage: number
  second: number
  success: number
  failed: number
  p95_ms: number | null
}

type Bucket = { success: number; failed: number; samples: Sample[] }
type Stage = { stage: number; a?: Bucket; b?: Bucket }

export function groupStages(series: readonly Sample[]) {
  const stages = new Map<number, Stage>()
  for (const sample of series) {
    const row: Stage = stages.get(sample.stage) ?? { stage: sample.stage }
    const bucket: Bucket = row[sample.target] ??= { success: 0, failed: 0, samples: [] }
    bucket.success += sample.success
    bucket.failed += sample.failed
    bucket.samples.push(sample)
    stages.set(sample.stage, row)
  }
  for (const row of stages.values()) {
    for (const bucket of [row.a, row.b]) {
      bucket?.samples.sort((left, right) => left.second - right.second)
    }
  }
  return [...stages.values()].sort((left, right) => left.stage - right.stage)
}

export function points(samples: Sample[], metric: 'success' | 'p95_ms') {
  const data: [number, number | null][] = []
  for (const sample of samples) {
    const previous = data.at(-1)
    if (previous && sample.second > previous[0] + 1) data.push([previous[0] + 1, null])
    data.push([sample.second, sample[metric]])
  }
  return data
}
