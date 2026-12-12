/**
 * One review as a decision: the customer, where the review came from and the
 * items on the left; the proposed credit and its decision record on the right.
 *
 * Reading order is the person's reasoning order: who asked and what for, what
 * the credit covers and whether it adds up, then the card with Approve and
 * Decline, then Execute once approved. Everything factual is hydrated by the
 * API from the table that owns it. The request, the tickets on file and the return
 * states come from the client's record, and are left out when it cannot be read.
 */
import { closeOnEscape } from '../components/closeOnEscape'
import { ChevronRight } from 'lucide-react'
import React from 'react'
import { Link, useParams } from 'react-router-dom'
import ClientAvatar from '../components/ClientAvatar'
import CopyValue from '../components/CopyValue'
import OperatorSignInAction from '../components/OperatorSignInAction'
import OperatorState, { describeOperatorError } from '../components/OperatorState'
import ProposedCreditCard, { POLICY_CHECK_PROBE_LINE } from '../components/ProposedCreditCard'
import { useBuilderView } from '../../components/turn'
import type { OperatorReview, OperatorTicket } from '../../services/operator'
import { useCaseRecord } from '../hooks/useCaseRecord'
import { useNarrowDesk } from '../hooks/useNarrowDesk'
import { useReview } from '../hooks/useReview'
import { shortDate } from './ClientBook'
import { caseOrigin, type CaseOrigin, type TicketsOnFile as TicketsOnFileFacts } from './caseFacts'
import ReturnedItems from './ReturnedItems'

/** Who asked for the credit, from the review row. The Lab 4 check's probe is its own. */
function requesterLine(review: OperatorReview): string {
  if (review.policyCheckProbe) return POLICY_CHECK_PROBE_LINE
  if (review.requesterKind === 'operator') return 'the Advisor, on the desk'
  return review.requesterKind === 'shopper' ? 'the signed-in shopper' : 'an unverified request'
}

const Breadcrumb: React.FC<{ reviewId: number }> = ({ reviewId }) => (
  <nav className="op-crumbs" aria-label="Breadcrumb">
    <ol>
      <li><Link to="/operator">Operator</Link></li>
      <li><ChevronRight size={14} aria-hidden /><Link to="/operator/reviews">Reviews</Link></li>
      <li><ChevronRight size={14} aria-hidden /><span aria-current="page" className="op-crumbs-here">#{reviewId}</span></li>
    </ol>
  </nav>
)

const TICKET_STATE: Record<OperatorTicket['status'], string> = {
  open: 'Open', pending: 'Pending', resolved: 'Resolved', closed: 'Closed',
}

/** The tickets on the client's file. Nothing links one to this review, so none is called its cause. */
const TicketsOnFile: React.FC<{ tickets: TicketsOnFileFacts }> = ({ tickets }) => {
  const { total, open } = tickets
  const headline = total === 1
    ? (open.length === 1 ? 'One ticket on file, open' : 'One ticket on file, not open')
    : `${total} tickets on file, ${open.length === 0 ? 'none open' : `${open.length} open`}`
  return (
    <div className="op-case-tickets" data-testid="operator-review-tickets">
      <h3 className="op-case-label">{headline}</h3>
      {open.length > 0 ? <ul className="op-case-ticketlist">
        {open.map(ticket => (
          <li key={ticket.ticketId}>
            <p className="op-case-meta">
              <span>{ticket.ticketId}</span>
              <span>{TICKET_STATE[ticket.status]}</span>
            </p>
            {/* The ticket's own words from its day, quoted, so they are not read as the desk's claim now. */}
            <p className="op-case-ticket-subject" data-testid="operator-review-ticket-words">
              {shortDate(ticket.openedAt) ? `Opened ${shortDate(ticket.openedAt)?.replace(/, \d{4}$/, '')}: ` : ''}
              &ldquo;{ticket.subject}&rdquo;
            </p>
          </li>
        ))}
      </ul> : null}
    </div>
  )
}

/** Where the review came from, in the words of whoever said them. */
const CaseBrief: React.FC<{ origin: CaseOrigin }> = ({ origin }) => {
  const [builder] = useBuilderView()
  const { request, tickets, advisor } = origin
  const showAdvisor = !request && tickets.total === 0
  return (
    <>
      {request ? (
        <div className="op-case-origin" data-testid="operator-review-origin">
          <p className="op-case-meta">
            <span>Shopper request in Ask Pellier</span>
            {shortDate(request.requestedAt) ? <span>{shortDate(request.requestedAt)}</span> : null}
          </p>
          <h2 id="op-origin-title" className="op-case-subject">{request.issue}</h2>
          {builder && request.sourceTurnId ? (
            <p className="op-case-turn" data-testid="operator-review-origin-turn">
              <span>Turn</span> <code>{request.sourceTurnId}</code>
            </p>
          ) : null}
        </div>
      ) : null}
      {tickets.total > 0 ? <TicketsOnFile tickets={tickets} /> : null}
      {showAdvisor ? (
        <div className="op-case-origin" data-testid="operator-review-advisor">
          <p className="op-case-meta"><span>The Advisor&apos;s rationale</span></p>
          <h2 id="op-origin-title" className="op-case-subject">{advisor || 'No rationale was stored'}</h2>
        </div>
      ) : null}
    </>
  )
}

const Provenance: React.FC<{ review: OperatorReview }> = ({ review }) => {
  const investigation = review.recommendation.investigationTurnId
  return (
    <details className="op-proposal" data-testid="operator-review-proposal" open={review.policyCheckProbe || undefined} onKeyDown={closeOnEscape}>
      <summary className="op-proposal-summary">
        <span>How the proposal was made</span>
        <ChevronRight size={16} className="op-proposal-chev" aria-hidden />
      </summary>
      <dl className="op-key">
        <div data-testid="operator-review-requester"><dt>Asked for by</dt><dd>{requesterLine(review)}</dd></div>
        {review.requestedAt ? <div><dt>Proposed</dt><dd>{shortDate(review.requestedAt)}</dd></div> : null}
        {review.decidedAt ? <div><dt>Decided</dt><dd>{shortDate(review.decidedAt)}</dd></div> : null}
        <div><dt>Credit reason</dt><dd className="op-key-prose">{review.reason}</dd></div>
        {review.recommendation.rationale ? <div><dt>Advisor said</dt><dd className="op-key-prose">{review.recommendation.rationale}</dd></div> : null}
        {review.sourceTurnId ? <div><dt>Source turn</dt><dd><CopyValue value={review.sourceTurnId} noun="source turn" /></dd></div> : null}
        {investigation && investigation !== review.sourceTurnId ? <div><dt>Investigation turn</dt><dd>{investigation}</dd></div> : null}
      </dl>
    </details>
  )
}

const ReviewRecordPage: React.FC = () => {
  const { reviewId } = useParams<{ reviewId: string }>()
  const numericId = Number(reviewId)
  const controller = useReview(Number.isFinite(numericId) ? numericId : null)
  const { detail, error, reload } = controller
  const caseRecord = useCaseRecord(detail?.client.customerId ?? null)
  const narrow = useNarrowDesk()

  if ((error && !detail) || (reviewId && !Number.isFinite(numericId))) {
    const code = error ?? 'review_not_found'
    const described = describeOperatorError(code, 'open this review')
    return (
      <OperatorState
        level={1}
        data-testid="operator-review-error"
        eyebrow="Review"
        headline={code === 'review_not_found' ? 'No such review' : described.headline}
        body={code === 'review_not_found' ? 'The reviews list is the current one.' : described.body}
        reason={code}
        action={described.signIn ? <OperatorSignInAction unlocks="open this review" /> : undefined}
      />
    )
  }
  if (!detail) {
    return <OperatorState level={1} data-testid="operator-review-loading" eyebrow="Review" headline="Reading the review" busy />
  }

  const { review, client, orders } = detail
  const items = orders.length > 0 ? orders.map(o => o.productName) : review.recommendation.items ?? []
  const statuses = new Map(caseRecord?.orders.map(order => [order.orderId, order.returnStatus] as const))

  return (
    <>
      <Breadcrumb reviewId={review.reviewId} />
      <article className="op-record op-case" data-testid="operator-review-record" aria-labelledby="op-review-title">
        {error ? (
          <p className="op-error" role="alert" data-testid="operator-review-stale">
            The record could not be read again, so this page may be out of date.{' '}
            <button type="button" className="op-button op-button-quiet" onClick={() => void reload()}>Try again</button>
          </p>
        ) : null}
        <header className="op-case-head">
          <ClientAvatar customerId={client.customerId} name={client.name} personaId={client.personaId} size="lg" />
          <div>
            <p className="op-eyebrow-mono">Customer</p>
            <h1 id="op-review-title" className="op-case-name">{client.name}</h1>
            <Link to={`/operator/clients/${encodeURIComponent(client.customerId)}`} className="op-link" data-testid="operator-review-client-link">
              Open the record
            </Link>
          </div>
        </header>
        <section className="op-case-brief" aria-label="Where this review came from" data-testid="operator-review-case">
          <CaseBrief origin={caseOrigin(review, caseRecord)} />
        </section>
        <ReturnedItems review={review} orders={orders} statuses={statuses} />
        {narrow ? null : <Provenance review={review} />}
      </article>

      <aside className="op-aside" id="op-aside" tabIndex={-1} aria-label="Decision">
        <ProposedCreditCard controller={controller} items={items} />
        {/* On a phone the decision comes before the history of how it was proposed. */}
        {narrow ? <Provenance review={review} /> : null}
      </aside>
    </>
  )
}

const ReviewRecord: React.FC = () => {
  const { reviewId } = useParams()
  return <ReviewRecordPage key={reviewId} />
}

export default ReviewRecord
