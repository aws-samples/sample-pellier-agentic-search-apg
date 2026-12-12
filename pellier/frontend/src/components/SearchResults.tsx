/**
 * SearchResults: the storefront's results view, in the page column.
 *
 * A way back to the Storefront, the heading "Pieces that fit" with the
 * question beneath it, the search-or-ask bar for the next one, and the limits
 * the search applied as ticked requirements (each marked "from earlier" when
 * the shopper stated it in an earlier message, or "added by Pellier" when the
 * shopper never stated it) with the count of pieces. Then the pieces: the
 * three leading ones large, each tagged "Pellier's pick" when the answer
 * named it, then, in Builder view, the "How it ranked" strip beneath them,
 * then "More pieces that fit". The strip's "Compare all N" replaces the view
 * with the full comparison (RankingCompare), and Back returns here with focus
 * on the button that opened it. When the turn ran more than one catalog call,
 * a row of buttons picks which call's ranking the strip and comparison show,
 * and no numbers are merged. The first fifteen pieces show, so the rows after
 * the leading three are full at two, three, four or six across; "Show all N
 * pieces" shows the rest. A skeleton shows while the turn's search runs. An
 * empty result names what the limits left out.
 *
 * Everything shown comes from the turn's evidence (`StoreResultsContext`);
 * the count is the grid's own size and the cards are read for exactly
 * those ids. While a turn runs, its status line follows the same stream
 * events as the dock. A note about what a result cannot say (a managed
 * rail's receipt) is Builder evidence: it shows only with the Builder view
 * on, in the ranking, and the shopper sees shopper copy alone.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ArrowLeft, Check } from 'lucide-react'
import { RESULTS } from '../copy'
import { PAGE_RANKING_ID, useStoreResults, type RankedCall, type ShownResult } from '../contexts/StoreResultsContext'
import ProductCard from './ProductCard'
import { RankingCompare, RankingStrip, StatusLine, useBuilderView, type RankingThumb, type ResultLimit } from './turn'
import { removalLabels } from './turn/RankingPanel'
import '../styles/search-results.css'
import { nameKey, sharedNames } from '../utils/sharedNames'

/** The leading pieces, shown large. */
const LEAD_PIECES = 3
/** The leading three, then twelve: full rows at two, three, four or six cards across. */
const FIRST_PIECES = LEAD_PIECES + 12
const SKELETON_CARDS = LEAD_PIECES + 6

// Where a limit came from, when the shopper did not state it in this message.
const ORIGIN_MARKS: Partial<Record<NonNullable<ResultLimit['origin']>, string>> = {
  carried: RESULTS.FROM_EARLIER,
  agent: RESULTS.ADDED_BY_PELLIER,
}

/** One requirement the search applied, ticked: the tick is a shape, so no state rides on colour. */
function LimitTag({ limit }: { limit: ResultLimit }) {
  const mark = limit.origin ? ORIGIN_MARKS[limit.origin] : undefined
  return (
    <span className="results-limit">
      <Check size={16} aria-hidden="true" />
      <span data-testid="results-limit" data-origin={limit.origin ?? 'unknown'}>
        {limit.label}
        {mark ? (
          <span className="results-limit-origin">
            <span className="gov-visually-hidden">, </span>
            {mark}
          </span>
        ) : null}
      </span>
    </span>
  )
}

/**
 * The count above the grid describes the grid: the result's own size, from
 * the backend, plus any pick another of the turn's results held.
 */
function gridCount(shown: ShownResult | null): number | null {
  return typeof shown?.results.count === 'number' ? shown.ids.length : null
}

/** Names an attempt from the receipt: the first attempt, a retry and what it dropped, or a later attempt. */
function attemptLabel(call: RankedCall, index: number): string {
  if (call.relaxation) return RESULTS.retry(call.relaxation.dropped)
  return index === 0 ? RESULTS.FIRST_ATTEMPT : RESULTS.laterAttempt(index + 1)
}

/** Builder view: one button per catalog call of the turn, when there is more than one. */
function RankedCalls({ calls, selected, onSelect }: {
  calls: RankedCall[]
  selected: RankedCall
  onSelect: (stepId: string) => void
}) {
  return (
    <div className="results-calls" role="group" aria-label={RESULTS.RANKED_CALLS} data-testid="results-calls">
      {calls.map((call, index) => (
        <button
          key={call.stepId}
          type="button"
          className="results-call"
          aria-pressed={call === selected}
          data-testid="results-call"
          onClick={() => onSelect(call.stepId)}
        >
          <span className="results-call-n">{index + 1}</span>
          {call.finding ? `${attemptLabel(call, index)}: ${call.finding}` : attemptLabel(call, index)}
        </button>
      ))}
    </div>
  )
}

function Skeleton() {
  return (
    <div className="pellier-product-grid results-skeleton-grid" data-testid="results-skeleton" aria-hidden="true">
      {Array.from({ length: SKELETON_CARDS }, (_, index) => (
        <div key={index} className="results-skeleton-card">
          <span className="results-skeleton-photo" />
          <span className="results-skeleton-line" />
          <span className="results-skeleton-line results-skeleton-line-short" />
        </div>
      ))}
    </div>
  )
}

function EmptyState({ shown }: { shown: ShownResult }) {
  const filters = shown.results.filters
  const leftOut = filters && filters.kept === 0 ? removalLabels(filters) : []
  return (
    <div className="results-empty" data-testid="results-empty" role="status">
      <p className="results-empty-title">{RESULTS.EMPTY_TITLE}</p>
      {leftOut.length > 0 ? (
        <>
          <p>{RESULTS.emptyLeftOut(leftOut)}</p>
          <p>{RESULTS.EMPTY_HINT}</p>
        </>
      ) : (
        <p>{RESULTS.EMPTY_NO_COUNTS}</p>
      )}
    </div>
  )
}

/** A turn that failed while the page showed the store: the store is as it was, and says so. */
export function StoreFailedNotice() {
  const results = useStoreResults()
  if (!results?.failed || results.view.kind !== 'store') return null
  return (
    <div className="pellier-edit-shell results-store-notice">
      <p className="results-notice" role="status" data-testid="results-failed-store">
        {RESULTS.FAILED_STORE}
      </p>
    </div>
  )
}

interface SearchResultsProps {
  /** The search-or-ask bar, beside the heading: the next question starts here. */
  ask?: ReactNode
}

export default function SearchResults({ ask }: SearchResultsProps = {}) {
  const results = useStoreResults()
  const [builderView] = useBuilderView()
  const view = results?.view
  const shown = view?.kind === 'results' ? view.shown : null
  const gridKey = shown ? shown.ids.join(',') : null
  const [expandedFor, setExpandedFor] = useState<string | null>(null)
  const [chosenCall, setChosenCall] = useState<string | null>(null)
  const [comparing, setComparing] = useState(false)
  const gridRef = useRef<HTMLDivElement | null>(null)
  const compareButton = useRef<HTMLButtonElement | null>(null)
  const returnFocus = useRef(false)
  const calls = shown?.rankings ?? []
  // The table follows the call the grid's order came from until the shopper picks another.
  const call = calls.find(entry => entry.stepId === chosenCall)
    ?? calls.find(entry => entry.ranking === shown?.ranking)
    ?? calls[0]
    ?? null
  const ranking = call?.ranking ?? null
  const panelShown = Boolean(builderView && ranking)
  // Builder evidence: never shown with the Builder view off.
  const note = builderView ? shown?.results.note ?? null : null
  const setPageRanking = results?.setPageRanking
  const expanded = gridKey !== null && expandedFor === gridKey

  useEffect(() => {
    setPageRanking?.(panelShown ? ranking : null)
    return () => setPageRanking?.(null)
  }, [panelShown, ranking, setPageRanking])

  // A newly shown pick or result starts on its first pieces and its own ranking, not a comparison.
  useEffect(() => {
    setChosenCall(null)
    setComparing(false)
  }, [gridKey])

  // Builder view off takes the comparison away with the rest of the evidence.
  useEffect(() => {
    if (!builderView) setComparing(false)
  }, [builderView])

  // Back from the comparison returns focus to the button that opened it.
  useEffect(() => {
    if (comparing || !returnFocus.current) return
    returnFocus.current = false
    compareButton.current?.focus()
  }, [comparing])

  // "Show all" goes once pressed; the first piece it added takes the focus.
  useEffect(() => {
    if (!expanded) return
    gridRef.current?.querySelectorAll<HTMLAnchorElement>('.pellier-card-name a')[FIRST_PIECES]?.focus()
  }, [expanded])

  const cardList = results?.cards?.status === 'ready' ? results.cards.products : null
  const thumbs = useMemo(() => {
    const map = new Map<string, RankingThumb>()
    for (const product of cardList ?? []) map.set(String(product.id), { name: product.name, imageUrl: product.imageUrl })
    return map
  }, [cardList])

  if (!results || view?.kind !== 'results') return null
  const { cards, status, failed, clear, retryCards } = results
  const ids = shown?.ids ?? []
  const ready = cards?.status === 'ready' ? cards.products : null
  const count = gridCount(shown)
  const limits = shown?.results.limits ?? []
  const picks = new Set(shown?.picks ?? [])
  const visible = ready && !expanded ? ready.slice(0, FIRST_PIECES) : ready
  const shared = sharedNames(visible ?? [])
  const hidden = ready ? ready.length - (visible?.length ?? 0) : 0

  const lead = visible ? visible.slice(0, LEAD_PIECES) : []
  const rest = visible ? visible.slice(LEAD_PIECES) : []
  const card = (product: (typeof lead)[number], index: number) => (
    <ProductCard
      key={product.id}
      product={product}
      index={index % 3}
      pick={picks.has(String(product.id))}
      showColor={shared.has(nameKey(product.name))}
    />
  )
  const compareOpen = Boolean(comparing && panelShown && ranking?.available && (ranking.rows ?? []).length > 0)
  const leaveComparison = () => {
    returnFocus.current = true
    setComparing(false)
  }

  if (compareOpen && ranking) {
    return (
      <div className="pellier-edit-shell results-shell" data-testid="results-view" data-comparing="true">
        <RankingCompare
          key={gridKey ?? 'none'}
          id={PAGE_RANKING_ID}
          ranking={ranking}
          thumbs={thumbs}
          onBack={leaveComparison}
          backLabel={RESULTS.BACK_TO_RESULTS}
          resultsNote={note}
        />
      </div>
    )
  }

  return (
    <div className="pellier-edit-shell results-shell" data-testid="results-view">
      <div className="results-head">
        <button
          type="button"
          className="results-back"
          data-testid="results-clear"
          aria-label={RESULTS.CLEAR}
          onClick={clear}
        >
          <ArrowLeft size={16} aria-hidden="true" />
          {RESULTS.BACK}
        </button>
        <div className="results-titlerow">
          <div className="results-titles">
            <h2 className="pellier-statement results-title" data-testid="results-title">{RESULTS.TITLE}</h2>
            <p className="results-query" data-testid="results-query">{RESULTS.query(view.query)}</p>
          </div>
          {ask}
        </div>
        {status ? <StatusLine label={status} state="working" className="results-status" /> : null}
        {failed ? (
          <p className="results-notice" role="status" data-testid="results-failed">{RESULTS.FAILED}</p>
        ) : null}
        <div className="results-limits" role="group" aria-label={RESULTS.LIMITS}>
          {limits.map(limit => (
            <LimitTag key={`${limit.kind}-${limit.value ?? limit.label}`} limit={limit} />
          ))}
          {count !== null ? (
            <span className="results-count" data-testid="results-count">{RESULTS.shown(count)}</span>
          ) : null}
        </div>
        {note && !panelShown ? <p className="results-note" data-testid="results-note">{note}</p> : null}
      </div>

      {panelShown && call && calls.length > 1 ? (
        <RankedCalls calls={calls} selected={call} onSelect={setChosenCall} />
      ) : null}

      <section aria-label={RESULTS.GRID} className="results-grid">
        {!shown || cards?.status === 'loading' ? <Skeleton /> : null}
        {shown && ids.length === 0 ? <EmptyState shown={shown} /> : null}
        {shown && cards?.status === 'failed' ? (
          <div className="results-empty" role="status">
            <p>{RESULTS.CARDS_FAILED}</p>
            <button type="button" className="pellier-retry" onClick={retryCards}>{RESULTS.RETRY}</button>
          </div>
        ) : null}
        {visible && visible.length > 0 ? (
          <div className="results-cards" data-testid="results-grid" ref={gridRef}>
            <div className="results-lead">{lead.map(card)}</div>
            {panelShown && ranking ? (
              <RankingStrip
                ref={compareButton}
                ranking={ranking}
                shownIds={ids}
                id={PAGE_RANKING_ID}
                className="results-ranking"
                resultsNote={note}
                onCompare={() => setComparing(true)}
              />
            ) : null}
            {rest.length > 0 ? (
              <>
                <h3 className="pellier-statement results-more">{RESULTS.MORE}</h3>
                <div className="pellier-product-grid">{rest.map((product, index) => card(product, index + LEAD_PIECES))}</div>
              </>
            ) : null}
          </div>
        ) : null}
        {ready && hidden > 0 ? (
          <button
            type="button"
            className="results-show-all"
            data-testid="results-show-all"
            onClick={() => setExpandedFor(gridKey)}
          >
            {RESULTS.showAll(count ?? ready.length)}
          </button>
        ) : null}
        {!shown || cards?.status === 'loading' ? (
          <span className="gov-visually-hidden" role="status">{RESULTS.LOADING}</span>
        ) : null}
      </section>
    </div>
  )
}
