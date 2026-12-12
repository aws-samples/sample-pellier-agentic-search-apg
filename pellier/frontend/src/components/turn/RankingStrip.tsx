/**
 * "How it ranked", the strip: the Builder view's one-line summary on the
 * results page.
 *
 * It sits under the leading pieces and names, for the first three of them
 * that the ranking recorded, where the fused order put each (`#9`) and where
 * the final order did (`#1`), with an arrow that points up, level or down.
 * "Compare all N" opens the full comparison (RankingCompare); N is the number
 * of rows the ranking recorded. A ranking the rail could not give, or one with
 * no rows, falls back to the plain panel, which says so.
 *
 * The section carries the page panel's id, so the dock's one-line summary
 * scrolls here.
 */
import { forwardRef } from 'react'
import { ArrowDownRight, ArrowRight, ArrowUpRight, ChartNoAxesColumn } from 'lucide-react'
import RankingPanel from './RankingPanel'
import { subtitle } from './rankingModel'
import type { RankingPayload, RankingRow } from './turnTypes'
import '../../styles/ranking-compare.css'

export interface RankingStripProps {
  ranking: RankingPayload
  /** The page's pieces, in the order they show, as product ids. */
  shownIds: readonly string[]
  id?: string
  className?: string
  resultsNote?: string | null
  onCompare: () => void
}

/** The first three shown pieces the ranking has a row for, in the order the page shows them. */
export function stripRows(rows: readonly RankingRow[], shownIds: readonly string[]): RankingRow[] {
  const byId = new Map(rows.map(row => [row.product_id, row]))
  const picked: RankingRow[] = []
  for (const id of shownIds) {
    const row = byId.get(id)
    if (row) picked.push(row)
    if (picked.length === 3) break
  }
  return picked
}

function Move({ row }: { row: RankingRow }) {
  if (typeof row.before !== 'number') {
    return (
      <span className="rk-ranks">
        <span className="gov-visually-hidden">No fused rank recorded, final </span>
        <b>#{row.after}</b>
      </span>
    )
  }
  const moved = row.moved ?? 0
  const Arrow = moved > 0 ? ArrowUpRight : moved < 0 ? ArrowDownRight : ArrowRight
  const words = moved > 0 ? 'up' : moved < 0 ? 'down' : 'level'
  return (
    <span className="rk-ranks">
      <span>#{row.before}</span>{' '}
      <Arrow size={15} className="rk-arrow" aria-hidden="true" />
      <span className="gov-visually-hidden"> {words}, </span>{' '}
      <b>#{row.after}</b>
    </span>
  )
}

const RankingStrip = forwardRef<HTMLButtonElement, RankingStripProps>(function RankingStrip(
  { ranking, shownIds, id, className, resultsNote, onCompare },
  compareRef,
) {
  const rows = ranking.rows ?? []
  if (!ranking.available || rows.length === 0) {
    return <RankingPanel ranking={ranking} id={id} className={className} resultsNote={resultsNote} />
  }
  const lead = stripRows(rows, shownIds)
  return (
    <section
      id={id}
      className={['rk-strip', className ?? ''].filter(Boolean).join(' ')}
      data-testid="ranking-panel"
      aria-label="How it ranked"
    >
      <div className="rk-strip-head">
        <h3 className="rk-strip-title">
          <ChartNoAxesColumn size={20} aria-hidden="true" />
          How it ranked
        </h3>
        <button
          type="button"
          ref={compareRef}
          className="rk-compare"
          data-testid="ranking-compare-open"
          onClick={onCompare}
        >
          Compare all {rows.length}
          <ArrowUpRight size={15} aria-hidden="true" />
        </button>
      </div>
      {lead.length > 0 ? (
        <ul className="rk-strip-items" data-testid="ranking-strip-items">
          {lead.map(row => (
            <li key={row.product_id} className="rk-strip-item" data-testid="ranking-strip-item">
              <Move row={row} />
              <span className="rk-strip-name">{row.name ?? `Product ${row.product_id}`}</span>
            </li>
          ))}
        </ul>
      ) : null}
      <p className="rk-strip-method">{subtitle(ranking)}</p>
      {resultsNote ? <p className="rk-strip-method" data-testid="ranking-results-note">{resultsNote}</p> : null}
    </section>
  )
})

export default RankingStrip
