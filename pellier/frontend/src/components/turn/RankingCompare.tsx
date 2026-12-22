/**
 * "How it ranked", compared: one search's ranking drawn as a slope chart.
 *
 * Each product is a line from where the fused order (RRF over the full-text
 * and vector lists) put it, on the left, to where the final order put it, on
 * the right. The right-hand rows are the final order, with the score the
 * order was settled on (Rerank when every row has one, else RRF). Selecting a
 * row, by click or by arrow keys in the list, raises its line in the accent
 * and fills the card above with that product's evidence: its full-text and
 * vector ranks, its RRF score and its rerank score. "See the math" shows the
 * method's own sum, 1 / (k + rank) for each arm that ranked the product, with
 * the payload's k, beside the recorded score, which stays the authority.
 *
 * Everything shown is the turn's evidence. A rank the receipt did not record
 * reads as "no rank recorded", never as a cutoff. Rows with no fused rank
 * share a last slot; when no row has one the chart is not drawn and the
 * numbers stand alone. Declared merchandising moves are named as theirs, not
 * attributed to rerank. The full numeric table is one disclosure away.
 *
 * The chart is native SVG over a fixed row pitch (`--rk-row`): the curves are
 * decorative, the list beside them is the keyboard and screen-reader
 * interface, and the selected product's card is a polite live region.
 */
import { Fragment, useEffect, useId, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from 'react'
import { ArrowLeft, ChevronDown, Info, SlidersHorizontal } from 'lucide-react'
import ResponsiveImage from '../ResponsiveImage'
import RankingFunnel from './RankingFunnel'
import RankingPanel, { merchandisingNote, removalLabels } from './RankingPanel'
import {
  absenceNote,
  armSentence,
  chartModel,
  defaultSelection,
  formatScore,
  mathParts,
  movementSentence,
  scoreColumn,
  subtitle,
} from './rankingModel'
import type { StageColumn } from './rankingModel'
import type { RankingPayload, RankingRow } from './turnTypes'
import { formatCount } from '../../utils/count'
import '../../styles/ranking-compare.css'

export interface RankingThumb {
  name: string
  imageUrl: string
}

export interface RankingCompareProps {
  ranking: RankingPayload
  /** Thumbnails for the products the page loaded, by product id. */
  thumbs: ReadonlyMap<string, RankingThumb>
  onBack: () => void
  backLabel: string
  /** What the page's result cannot say, shown at the foot and nowhere else. */
  resultsNote?: string | null
  /** The page panel's id, which the dock's summary scrolls to. */
  id?: string
}

function Thumb({ row, thumb }: { row: RankingRow; thumb?: RankingThumb }) {
  if (!thumb?.imageUrl) return <span className="rk-thumb rk-thumb-empty" aria-hidden="true" />
  return (
    <span className="rk-thumb" aria-hidden="true">
      <ResponsiveImage
        src={thumb.imageUrl}
        alt=""
        widths={[480]}
        sizes="96px"
        loading="lazy"
        decoding="async"
        data-product={row.product_id}
      />
    </span>
  )
}

function curve(from: number, to: number): string {
  return `M0,${from + 0.5} C50,${from + 0.5} 50,${to + 0.5} 100,${to + 0.5}`
}

export default function RankingCompare({
  ranking,
  thumbs,
  onBack,
  backLabel,
  resultsNote,
  id,
}: RankingCompareProps) {
  const rows = ranking.rows ?? []
  const k = typeof ranking.rrf_k === 'number' ? ranking.rrf_k : null
  const model = useMemo(() => chartModel(rows), [rows])
  const score = useMemo(() => scoreColumn(rows), [rows])
  const [selected, setSelected] = useState<string | null>(() => defaultSelection(rows))
  const [mathOpen, setMathOpen] = useState(false)
  const [fitOpen, setFitOpen] = useState(false)
  const [numbersOpen, setNumbersOpen] = useState(false)
  const titleRef = useRef<HTMLHeadingElement | null>(null)
  const optionRefs = useRef(new Map<string, HTMLDivElement>())
  const mathId = useId()
  const fitId = useId()
  const numbersId = useId()

  // The compare view takes focus at its heading, so a keyboard user starts at the top.
  useEffect(() => {
    titleRef.current?.focus({ preventScroll: true })
  }, [])

  const current = rows.find(row => row.product_id === selected) ?? null
  const filters = ranking.filters
  const removed = filters ? removalLabels(filters) : []

  const select = (productId: string, focus = false) => {
    setSelected(productId)
    if (focus) optionRefs.current.get(productId)?.focus()
  }

  const onListKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const order = model.rows.map(entry => entry.row.product_id)
    const at = selected ? order.indexOf(selected) : -1
    let next = at
    if (event.key === 'ArrowDown') next = Math.min(order.length - 1, at + 1)
    else if (event.key === 'ArrowUp') next = Math.max(0, at - 1)
    else if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = order.length - 1
    else return
    event.preventDefault()
    if (order[next]) select(order[next], true)
  }

  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.key !== 'Escape') return
    // Handled here: Ask Pellier, docked beside it, closes on an Escape that reaches the page.
    event.preventDefault()
    event.stopPropagation()
    if (mathOpen || fitOpen || numbersOpen) {
      setMathOpen(false)
      setFitOpen(false)
      setNumbersOpen(false)
      return
    }
    onBack()
  }

  const math = current && k !== null ? mathParts(current, k) : null
  const chartStyle = { '--rk-rows': model.height } as CSSProperties
  const stages = model.columns
  const colsStyle = { '--rk-n': stages.length } as CSSProperties
  const selectedEntry = model.rows.find(entry => entry.row.product_id === selected) ?? null
  // A dash in a column is a product that stage did not rank; the payload's own row counts say how far the stage looked.
  const lanes = stages.flatMap(column => {
    if (column.stage === 'fused' || column.slots[column.slots.length - 1]?.key !== null) return []
    const arm = column.stage === 'fts' ? 'full-text' : 'vector'
    const note = absenceNote(arm, ranking.arms, ranking.method)
    return [`A dash in the ${column.title.toLowerCase()} column means no ${arm} rank${note ? `: ${note}` : ' was recorded'}.`]
  })

  return (
    <section
      id={id}
      className="rk"
      data-testid="ranking-compare"
      aria-labelledby={`${fitId}-title`}
      onKeyDown={onKeyDown}
    >
      <button type="button" className="rk-back" data-testid="ranking-back" onClick={onBack}>
        <ArrowLeft size={16} aria-hidden="true" />
        {backLabel}
      </button>

      <div className="rk-head">
        <h2 id={`${fitId}-title`} ref={titleRef} tabIndex={-1} className="pellier-statement rk-title" data-testid="ranking-compare-title">
          How it ranked
        </h2>
        {filters ? (
          <button
            type="button"
            className="rk-fit"
            aria-expanded={fitOpen}
            aria-controls={fitId}
            onClick={() => setFitOpen(open => !open)}
            data-testid="ranking-fit"
          >
            <SlidersHorizontal size={16} aria-hidden="true" />
            {formatCount(filters.kept)} of {formatCount(filters.of)} kept
          </button>
        ) : null}
      </div>
      <p className="rk-subtitle">{subtitle(ranking)}</p>

      {filters ? <RankingFunnel filters={filters} rerankPool={ranking.rerank_pool} /> : null}

      {filters && fitOpen ? (
        <div id={fitId} className="rk-fit-panel" data-testid="ranking-fit-panel">
          <p>
            The limits kept {formatCount(filters.kept)} of {formatCount(filters.of)} pieces.
            {removed.length > 0 ? ` Left out: ${removed.join(', ')}.` : ''}
          </p>
          {ranking.arms ? (
            <p>
              {ranking.method === 'vector'
                ? `Vector search alone filled the pool, with ${formatCount(ranking.arms.vector)} rows.`
                : `The pool held ${formatCount(ranking.arms.full_text)} rows ranked by full text and ${formatCount(ranking.arms.vector)} ranked by vector search.`}
            </p>
          ) : null}
        </div>
      ) : null}

      {rows.length === 0 ? (
        <RankingPanel ranking={ranking} />
      ) : (
        <>
          {current ? (
            <div className="rk-card" aria-live="polite" data-testid="ranking-selected">
              <Thumb row={current} thumb={thumbs.get(current.product_id)} />
              <div className="rk-card-main">
                <span className="rk-eyebrow">Selected item</span>
                <b className="rk-card-name">{current.name ?? `Product ${current.product_id}`}</b>
                <span className="rk-move" data-testid="ranking-movement">
                  {movementSentence(current)}
                  {typeof current.before === 'number' ? (
                    <span className="rk-move-ranks">
                      <span>#{current.before}</span>
                      <span aria-hidden="true">→</span>
                      <span className="gov-visually-hidden"> to </span>
                      <span>#{current.after}</span>
                    </span>
                  ) : null}
                </span>
              </div>
              <dl className="rk-stats">
                <div>
                  <dt>Full text</dt>
                  <dd>
                    {current.fts_rank ? `#${current.fts_rank}` : 'No rank'}
                    {!current.fts_rank && absenceNote('full-text', ranking.arms, ranking.method) ? (
                      <small>{absenceNote('full-text', ranking.arms, ranking.method)}</small>
                    ) : null}
                  </dd>
                </div>
                <div>
                  <dt>Vector</dt>
                  <dd>
                    {current.vec_rank ? `#${current.vec_rank}` : 'No rank'}
                    {!current.vec_rank && absenceNote('vector', ranking.arms, ranking.method) ? (
                      <small>{absenceNote('vector', ranking.arms, ranking.method)}</small>
                    ) : null}
                    {current.vec_rank && current.similarity != null ? (
                      <small>{formatScore(current.similarity, 2)}</small>
                    ) : null}
                  </dd>
                </div>
                <div>
                  <dt>RRF</dt>
                  <dd>{formatScore(current.rrf_score, 4)}</dd>
                </div>
                <div>
                  <dt>Rerank</dt>
                  <dd>{formatScore(current.rerank_score, 2)}</dd>
                </div>
              </dl>
            </div>
          ) : null}

          {model.hasChart ? (
            <div className="rk-chart" style={chartStyle} data-testid="ranking-chart" data-stages={stages.length}>
              <div className="rk-cols rk-cols-head" style={colsStyle} aria-hidden="true">
                {stages.map(column => (
                  <Fragment key={column.stage}>
                    <span className="rk-stage-head">{column.title}</span>
                    <span />
                  </Fragment>
                ))}
                <span className="rk-final-head">
                  <span>Final</span>
                  <span>Product</span>
                  <span className="rk-score-head">{score.label}</span>
                </span>
              </div>
              <div className="rk-cols rk-body" style={colsStyle}>
                {stages.map((column, stageIndex) => (
                  <Fragment key={column.stage}>
                    <ol className="rk-left" aria-hidden="true" data-stage={column.stage}>
                      {column.slots.map((slot, index) => {
                        const onSelected =
                          selectedEntry !== null && selectedEntry.at[column.stage] === index
                        return (
                          <li
                            key={slot.label}
                            data-selected={onSelected ? 'true' : undefined}
                            data-none={slot.key === null ? 'true' : undefined}
                            data-gap={slot.gapBefore ? 'true' : undefined}
                          >
                            <span>{slot.key === null ? '–' : slot.label}</span>
                          </li>
                        )
                      })}
                    </ol>
                    <svg
                      className="rk-svg rk-seg"
                      style={{ '--rk-stage': stageIndex } as CSSProperties}
                      viewBox={`0 0 100 ${model.height}`}
                      preserveAspectRatio="none"
                      aria-hidden="true"
                      focusable="false"
                      data-testid="ranking-segment"
                    >
                      {model.rows.map((entry, rightIndex) => {
                        const from = entry.at[column.stage] ?? 0
                        const next = stages[stageIndex + 1]
                        const to = next ? entry.at[next.stage] ?? 0 : rightIndex
                        const lane = (slots: StageColumn['slots'], at: number) => slots[at]?.key === null
                        const dashed = lane(column.slots, from) || (next ? lane(next.slots, to) : false)
                        const picked = entry.row.product_id === selected
                        return (
                          <g key={entry.row.product_id}>
                            <path d={curve(from, to)} className="rk-hit" onClick={() => select(entry.row.product_id)} />
                            {picked ? null : (
                              <path d={curve(from, to)} className="rk-line" data-dashed={dashed ? 'true' : undefined} />
                            )}
                          </g>
                        )
                      })}
                      {selectedEntry ? (
                        <path
                          d={curve(
                            selectedEntry.at[column.stage] ?? 0,
                            stages[stageIndex + 1]
                              ? selectedEntry.at[stages[stageIndex + 1].stage] ?? 0
                              : model.rows.indexOf(selectedEntry),
                          )}
                          className="rk-line rk-line-on"
                          data-testid="ranking-path"
                          data-dashed={
                            column.slots[selectedEntry.at[column.stage] ?? 0]?.key === null ||
                            (stages[stageIndex + 1] !== undefined &&
                              stages[stageIndex + 1].slots[selectedEntry.at[stages[stageIndex + 1].stage] ?? 0]?.key === null)
                              ? 'true'
                              : undefined
                          }
                        />
                      ) : null}
                    </svg>
                  </Fragment>
                ))}
                <div
                  className="rk-list"
                  role="listbox"
                  aria-label="Products by final rank"
                  onKeyDown={onListKey}
                  data-testid="ranking-list"
                >
                  {model.rows.map(({ row }) => {
                    const on = row.product_id === selected
                    return (
                      <div
                        key={row.product_id}
                        role="option"
                        aria-selected={on}
                        tabIndex={on ? 0 : -1}
                        className="rk-option"
                        data-testid="ranking-option"
                        ref={node => {
                          if (node) optionRefs.current.set(row.product_id, node)
                          else optionRefs.current.delete(row.product_id)
                        }}
                        onClick={() => select(row.product_id)}
                        aria-label={`${row.name ?? `Product ${row.product_id}`}, final rank ${row.after}, ${movementSentence(row).toLowerCase()}`}
                      >
                        <span className="rk-final" aria-hidden="true">{row.after}</span>
                        <Thumb row={row} thumb={thumbs.get(row.product_id)} />
                        <span className="rk-name" aria-hidden="true">
                          {row.name ?? `Product ${row.product_id}`}
                          {row.rule ? <span className="rk-rule" title={row.rule}>*</span> : null}
                        </span>
                        <span className="rk-score" aria-hidden="true">{formatScore(score.read(row), score.digits)}</span>
                      </div>
                    )
                  })}
                </div>
              </div>
              {model.hasGap ? (
                <p className="rk-gap-note" data-testid="ranking-gap-note">
                  A break in a rank column means the ranks between are not in this list.
                </p>
              ) : null}
              {lanes.map(note => (
                <p key={note} className="rk-gap-note" data-testid="ranking-lane-note">{note}</p>
              ))}
            </div>
          ) : (
            <p className="rk-nofused" data-testid="ranking-nofused">
              No fused rank was recorded for these rows, so there is no movement to draw. The recorded numbers follow.
            </p>
          )}

          {current ? (
            <p className="rk-sentence">
              <Info size={16} aria-hidden="true" />
              <span>
                {armSentence(current, ranking.arms, ranking.method)}{' '}
                {k !== null ? (
                  <button
                    type="button"
                    className="rk-link"
                    aria-expanded={mathOpen}
                    aria-controls={mathId}
                    onClick={() => setMathOpen(open => !open)}
                    data-testid="ranking-math-toggle"
                  >
                    See the math
                  </button>
                ) : null}
              </span>
            </p>
          ) : null}

          {math && mathOpen && current ? (
            <div id={mathId} className="rk-math" data-testid="ranking-math">
              <p>
                RRF adds 1 / (k + rank) for each list that ranked the product, with k = {k}.
              </p>
              <dl>
                {math.terms.map(term => (
                  <div key={term.arm}>
                    <dt>{term.arm} #{term.rank}</dt>
                    <dd>1 / ({k} + {term.rank}) = {term.value.toFixed(4)}</dd>
                  </div>
                ))}
                {!current.vec_rank ? (
                  <div>
                    <dt>Vector</dt>
                    <dd>no rank recorded, adds nothing</dd>
                  </div>
                ) : null}
                {!current.fts_rank ? (
                  <div>
                    <dt>Full text</dt>
                    <dd>no rank recorded, adds nothing</dd>
                  </div>
                ) : null}
                <div className="rk-math-sum">
                  <dt>Sum</dt>
                  <dd>{math.sum.toFixed(4)}</dd>
                </div>
                <div>
                  <dt>Recorded RRF score</dt>
                  <dd>{formatScore(math.recorded, 4)}</dd>
                </div>
              </dl>
              {math.differs ? (
                <p className="rk-math-note">
                  The recorded score differs from this sum, so the recorded score is the one the order used.
                </p>
              ) : null}
            </div>
          ) : null}

          <div className="rk-foot">
            {k !== null ? <p>RRF uses k = {k}.</p> : <p>The receipt did not record k, so the sum is not shown.</p>}
            {(ranking.merchandising ?? []).map(move => (
              <p key={`${move.rule_id}:${move.product}`} data-testid="ranking-merchandising">
                {merchandisingNote(move)}
              </p>
            ))}
            {ranking.note ? <p>{ranking.note}</p> : null}
            {resultsNote ? <p data-testid="ranking-results-note">{resultsNote}</p> : null}
            {model.hasChart ? (
              <button
                type="button"
                className="rk-link"
                aria-expanded={numbersOpen}
                aria-controls={numbersId}
                onClick={() => setNumbersOpen(open => !open)}
                data-testid="ranking-numbers-toggle"
              >
                {numbersOpen ? 'Hide the numbers' : 'Show the numbers'}
                <ChevronDown size={14} aria-hidden="true" className="rk-chev" data-open={numbersOpen ? 'true' : undefined} />
              </button>
            ) : null}
          </div>
          {numbersOpen || !model.hasChart ? (
            <div id={numbersId}>
              <RankingPanel ranking={ranking} />
            </div>
          ) : null}
        </>
      )}
    </section>
  )
}
