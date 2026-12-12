/**
 * The arithmetic and wording behind "How it ranked", kept out of the
 * components so each claim can be tested against the evidence it reads.
 *
 * Everything here comes from the turn's ranking payload. A missing rank
 * means only that no rank was recorded: the payload cannot say the product
 * fell outside a cutoff, so no sentence here says so. The recorded RRF score
 * is authoritative; the sum of 1 / (k + rank) is shown beside it as the
 * method's explanation, never as a replacement.
 */
import type { RankingFilters, RankingPayload, RankingRow } from './turnTypes'

const RERANKED = 'hybrid+rerank'
const RERANK_FALLBACK = 'hybrid (rerank fallback to RRF order)'

/** A sum and a recorded score closer than this are the same number at four decimals. */
const SAME_SCORE = 0.00005

export interface ChartSlot {
  /** The fused rank this slot stands for; null for the slot of rows with no fused rank. */
  key: number | null
  label: string
  /** Fused ranks before this one are missing from the list, so the axis is not continuous here. */
  gapBefore: boolean
}

export type StageKey = 'fts' | 'vec' | 'fused'

/** One stage's axis: the distinct true ranks it gave the rows, then a lane for the rows it did not rank. */
export interface StageColumn {
  stage: StageKey
  title: string
  slots: ChartSlot[]
}

export interface ChartEntry {
  row: RankingRow
  /** The fused column's slot the row started in, counted from the top. */
  leftIndex: number
  /** The row's slot in each drawn stage column, by stage. */
  at: Partial<Record<StageKey, number>>
}

export interface ChartModel {
  /** The stages that ranked at least one row, in order: full text, vector, fused. */
  columns: StageColumn[]
  /** The fused column's slots (empty when no row has a fused rank). */
  slots: ChartSlot[]
  /** Rows in their final order, top first. */
  rows: ChartEntry[]
  /** Some row has a fused rank. */
  hasFused: boolean
  /** Some stage ranked some row, so there is a path to draw. */
  hasChart: boolean
  /** Some stage's ranks skip a rank, so its axis is not evenly spaced in rank. */
  hasGap: boolean
  /** The chart's height in row units: the tallest column or the row count. */
  height: number
}

const STAGES: ReadonlyArray<{ stage: StageKey; title: string; read: (row: RankingRow) => number | null }> = [
  { stage: 'fts', title: 'Full text', read: row => (row.fts_rank ? row.fts_rank : null) },
  { stage: 'vec', title: 'Vector', read: row => (row.vec_rank ? row.vec_rank : null) },
  { stage: 'fused', title: 'Fused', read: row => (typeof row.before === 'number' ? row.before : null) },
]

/**
 * Each stage's axis uses one rule: its distinct true ranks, evenly spaced and
 * labelled with the real rank, then one "unranked" lane for the rows that
 * stage did not rank. A gap between #2 and #6 is not drawn to scale, so the
 * slot after it is flagged `gapBefore` and the chart marks the break; the
 * payload does not say where the missing ranks ended up. A stage that ranked
 * no row has no column.
 */
export function chartModel(rows: readonly RankingRow[]): ChartModel {
  const ordered = [...rows].sort((a, b) => a.after - b.after)
  const columns: StageColumn[] = []
  for (const { stage, title, read } of STAGES) {
    const keys = Array.from(
      new Set(ordered.map(read).filter((rank): rank is number => rank !== null)),
    ).sort((a, b) => a - b)
    if (keys.length === 0) continue
    const slots: ChartSlot[] = keys.map((key, index) => ({
      key,
      label: String(key),
      gapBefore: key > (index === 0 ? 1 : keys[index - 1] + 1),
    }))
    if (ordered.some(row => read(row) === null)) slots.push({ key: null, label: 'none', gapBefore: false })
    columns.push({ stage, title, slots })
  }
  const entries: ChartEntry[] = ordered.map(row => {
    const at: Partial<Record<StageKey, number>> = {}
    for (const column of columns) {
      const read = STAGES.find(item => item.stage === column.stage)!.read
      const rank = read(row)
      at[column.stage] = rank === null ? column.slots.length - 1 : column.slots.findIndex(slot => slot.key === rank)
    }
    return { row, leftIndex: at.fused ?? 0, at }
  })
  const fused = columns.find(column => column.stage === 'fused')
  return {
    columns,
    slots: fused?.slots ?? [],
    rows: entries,
    hasFused: fused !== undefined,
    hasChart: columns.length > 0,
    hasGap: columns.some(column => column.slots.some(slot => slot.gapBefore)),
    height: Math.max(...columns.map(column => column.slots.length), ordered.length),
  }
}

/** The product id of the row that moved furthest in either direction; ties go to the better final rank. */
export function defaultSelection(rows: readonly RankingRow[]): string | null {
  if (rows.length === 0) return null
  const ordered = [...rows].sort((a, b) => a.after - b.after)
  let best = ordered[0]
  let bestMove = Math.abs(best.moved ?? 0)
  for (const row of ordered.slice(1)) {
    const move = Math.abs(row.moved ?? 0)
    if (move > bestMove) {
      best = row
      bestMove = move
    }
  }
  return best.product_id
}

function places(count: number): string {
  return `${count} ${count === 1 ? 'place' : 'places'}`
}

export function movementSentence(row: RankingRow): string {
  if (row.moved === null || row.before === null) return 'No fused rank recorded'
  if (row.moved === 0) return 'Held its place'
  const direction = row.moved > 0 ? 'up' : 'down'
  const base = `Moved ${direction} ${places(Math.abs(row.moved))}`
  return row.rule ? `${base} by the declared rule ${row.rule}` : base
}

type Arms = RankingPayload['arms']
type Arm = 'full-text' | 'vector'

/** The search ran no full-text arm at all: a vector-only plan. */
function vectorOnly(arm: Arm, method: string | null | undefined): boolean {
  return arm === 'full-text' && method === 'vector'
}

/** How many rows of the fused pool the arm ranked; the pool is cut after the merge, so the arm may have returned more. */
function pooledBy(arm: Arm, arms: Arms | undefined): number | null {
  const pooled = arm === 'full-text' ? arms?.full_text : arms?.vector
  return typeof pooled === 'number' ? pooled : null
}

/**
 * What an arm said about a product it did not rank, as a verb phrase. Only
 * the payload's own count of the arm's rows in the pool can say the product
 * was not among them; without it the words stay at "no rank recorded".
 */
export function absencePhrase(arm: Arm, arms: Arms | undefined, method?: string | null): string {
  if (vectorOnly(arm, method)) return 'had no full-text rank, since this was vector search only'
  const pooled = pooledBy(arm, arms)
  if (pooled === null) return `had no ${arm} rank recorded`
  if (pooled === 0) return `was not ranked, since no ${arm} rows reached the pool`
  return `was not among the ${pooled} ${arm} rows in the pool`
}

/** The short form for a chart lane or a stat: what the arm recorded, or why not. */
export function absenceNote(arm: Arm, arms: Arms | undefined, method?: string | null): string | null {
  if (vectorOnly(arm, method)) return 'vector search only'
  const pooled = pooledBy(arm, arms)
  if (pooled === null) return null
  return pooled === 0 ? `no ${arm} rows in the pool` : `not among the ${pooled} in the pool`
}

/** What each arm recorded for the product, in a sentence that never claims a cutoff the payload does not show. */
export function armSentence(row: RankingRow, arms?: Arms, method?: string | null): string {
  const name = row.name ?? `Product ${row.product_id}`
  const vector = row.vec_rank ? `#${row.vec_rank} in vector search` : null
  const fullText = row.fts_rank ? `#${row.fts_rank} in full-text search` : null
  if (vector && fullText) return `${name} was ${vector} and ${fullText}.`
  if (vector) return `${name} was ${vector} and ${absencePhrase('full-text', arms, method)}.`
  if (fullText) return `${name} was ${fullText} and ${absencePhrase('vector', arms, method)}.`
  if (pooledBy('full-text', arms) === null || pooledBy('vector', arms) === null) {
    return `${name} had no full-text or vector rank recorded.`
  }
  return `${name} ${absencePhrase('full-text', arms, method)}, and ${absencePhrase('vector', arms, method)}.`
}

export interface MathTerm {
  arm: 'Vector' | 'Full text'
  rank: number
  value: number
}

export interface MathParts {
  terms: MathTerm[]
  sum: number
  recorded: number | null
  /** The recorded score and the sum disagree beyond rounding. */
  differs: boolean
}

export function mathParts(row: RankingRow, k: number): MathParts {
  const terms: MathTerm[] = []
  if (row.vec_rank) terms.push({ arm: 'Vector', rank: row.vec_rank, value: 1 / (k + row.vec_rank) })
  if (row.fts_rank) terms.push({ arm: 'Full text', rank: row.fts_rank, value: 1 / (k + row.fts_rank) })
  const sum = terms.reduce((total, term) => total + term.value, 0)
  const recorded = typeof row.rrf_score === 'number' ? row.rrf_score : null
  return { terms, sum, recorded, differs: recorded !== null && Math.abs(recorded - sum) > SAME_SCORE }
}

export interface ScoreColumn {
  label: 'Rerank' | 'RRF' | 'Score'
  digits: number
  read: (row: RankingRow) => number | null
}

/** The right-hand score: rerank when every row has one, else the fused RRF score, else nothing. */
export function scoreColumn(rows: readonly RankingRow[]): ScoreColumn {
  const has = (read: (row: RankingRow) => number | null | undefined) =>
    rows.length > 0 && rows.every(row => typeof read(row) === 'number')
  if (has(row => row.rerank_score)) return { label: 'Rerank', digits: 2, read: row => row.rerank_score }
  if (has(row => row.rrf_score)) return { label: 'RRF', digits: 4, read: row => row.rrf_score }
  return { label: 'Score', digits: 2, read: () => null }
}

/** One plain sentence on how the order came about, from the recorded method only. */
export function subtitle(ranking: RankingPayload): string {
  const fused = 'RRF combines full-text and vector results.'
  switch (ranking.method) {
    case 'vector':
      return 'Ordered by vector similarity.'
    case 'hybrid':
      return fused
    case RERANK_FALLBACK:
      return `${fused} Rerank was unavailable, so this is the RRF order.`
    case RERANKED:
      return ranking.rerank_pool
        ? `${fused} Cohere Rerank 3.5 then reordered the top ${ranking.rerank_pool}.`
        : `${fused} Cohere Rerank 3.5 then reordered them.`
    default:
      return 'The ranking method was not recorded.'
  }
}

export function formatScore(value: number | null | undefined, digits: number): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '–'
}

/** One requirement and the products it removed. */
export interface FunnelStep {
  key: string
  count: number
  /** What the count was, in words that follow the number ("over budget", "candles"). */
  label: string
}

export interface FunnelModel {
  total: number
  kept: number
  steps: FunnelStep[]
  /**
   * The kept count and every removal add up to the total, so the bar may be
   * drawn in proportion. The backend counts each limit among the products the
   * earlier limits kept (`ranking_evidence.filter_count_sql`), so a product is
   * counted once, at the first limit it failed, and this holds for a payload
   * it produced. A payload that does not add up is shown as separate counts
   * and no bar.
   */
  sums: boolean
}

const REMOVED_WORDS: Record<string, string> = {
  budget: 'over budget',
  stock: 'sold out',
  department: 'in other departments',
}

/** The "filter, then rank" funnel's numbers, straight from the payload's filter counts. */
export function funnelModel(filters: RankingFilters): FunnelModel {
  const steps: FunnelStep[] = []
  for (const [reason, count] of Object.entries(filters.removed)) {
    if (!(count > 0)) continue
    if (reason === 'exclusions' && filters.excluded?.length) {
      for (const value of filters.excluded) {
        if (value.count > 0) steps.push({ key: `exclusions:${value.value}`, count: value.count, label: value.noun })
      }
      continue
    }
    steps.push({ key: reason, count, label: REMOVED_WORDS[reason] ?? 'excluded' })
  }
  const removedTotal = steps.reduce((sum, step) => sum + step.count, 0)
  return {
    total: filters.of,
    kept: filters.kept,
    steps,
    sums: filters.of > 0 && filters.kept + removedTotal === filters.of,
  }
}
