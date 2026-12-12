/**
 * PellierHero: the top of the storefront page.
 *
 * On the store it is the editorial feature (EditorialFeature): one photograph,
 * one headline and a call to action. While the page shows a question's
 * results (`compact`), it folds to the search-or-ask bar alone, keeping the
 * question the page shows (`query`), whether it was asked here or in the
 * dock. Asking again works the same way. The collection's own header holds the
 * bar on the store (HomeGrid).
 */
import { PAGE_TITLE } from '../copy'
import { useAskBar } from '../hooks/useAskBar'
import { AskForm } from './AskBar'
import EditorialFeature from './EditorialFeature'

interface PellierHeroProps {
  /** Fold to the bar while the page shows a question's results. */
  compact?: boolean
  /** The question the results are for; the folded bar shows it. */
  query?: string
}

function ResultsBar({ query }: { query?: string }) {
  const bar = useAskBar(true, query)
  return (
    <section
      data-testid="pellier-hero"
      data-compact="true"
      aria-label="Search or ask Pellier"
      className="pellier-hero"
    >
      <div className="pellier-hero-inner">
        {/* The feature's headline is the store's h1; with it folded away, the
            page keeps one for assistive tech. */}
        <h1 className="gov-visually-hidden">{PAGE_TITLE}</h1>
        <AskForm bar={bar} />
      </div>
    </section>
  )
}

export default function PellierHero({ compact = false, query }: PellierHeroProps) {
  return compact ? <ResultsBar query={query} /> : <EditorialFeature />
}
