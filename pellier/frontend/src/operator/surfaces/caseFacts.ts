/**
 * What the review page may say about the case around a credit: where it came
 * from, the state of the returns and the reconciled total.
 *
 * Each statement rests on a field the API supplied. A review carries no ticket
 * and its orders carry no return state, so those come from the client's record;
 * when that record is missing, the page says less instead of guessing.
 */
import type {
  OperatorClientRecord, OperatorCreditRequest, OperatorOrder, OperatorReview, OperatorTicket,
} from '../../services/operator'

/** Integer cents as dollars: `6400` -> `$64.00`. */
export function formatCents(cents: number): string {
  const sign = cents < 0 ? '-' : ''
  const whole = Math.trunc(Math.abs(cents) / 100)
  const rest = String(Math.abs(cents) % 100).padStart(2, '0')
  return `${sign}$${whole.toLocaleString('en-US')}.${rest}`
}

const isOpen = (ticket: OperatorTicket) => ticket.status === 'open' || ticket.status === 'pending'

export interface TicketsOnFile {
  total: number
  /** Tickets still open or pending, in the record's order. Never one chosen as "the" ticket. */
  open: OperatorTicket[]
}

export interface CaseOrigin {
  /** The shopper's request that led to this review, when the data links them. */
  request: OperatorCreditRequest | null
  /** Tickets on the client's file. Nothing links a ticket to a review, so none is picked. */
  tickets: TicketsOnFile
  /** The Advisor's rationale, kept apart because it is the Advisor's words, not the customer's. */
  advisor: string
}

/**
 * Where a review came from, as far as the data says. The links it holds are
 * the request the investigation answered (`answeredByReviewId`) and a request
 * whose source turn is this review's source turn. A request with no text is no
 * origin. Tickets are reported as the client's file, never as this review's cause.
 */
export function caseOrigin(review: OperatorReview, record: OperatorClientRecord | null): CaseOrigin {
  const requests = record?.requests ?? []
  const request = requests.find(item => (
    item.issue.trim() !== '' && (
      item.answeredByReviewId === review.reviewId
      || (!!review.sourceTurnId && item.sourceTurnId === review.sourceTurnId)
    )
  )) ?? null
  const tickets = record?.tickets ?? []
  return {
    request,
    tickets: { total: tickets.length, open: tickets.filter(isOpen) },
    advisor: review.recommendation.rationale || review.issue,
  }
}

type ReturnStatus = NonNullable<OperatorOrder['returnStatus']>

const STATUS_WORD: Record<ReturnStatus, { one: string; each: string }> = {
  received: { one: 'Received', each: 'received' },
  refunded: { one: 'Refunded', each: 'refunded' },
  requested: { one: 'Return requested', each: 'requested' },
}

/** `Both received`, `All 3 received`, or the mix. Null unless every order's status is known. */
export function returnSummary(orders: ReadonlyArray<Pick<OperatorOrder, 'returnStatus'>>): string | null {
  const statuses = orders.map(order => order.returnStatus)
  if (statuses.length === 0 || statuses.some(status => !status || !(status in STATUS_WORD))) return null
  const known = statuses as ReturnStatus[]
  const kinds = [...new Set(known)]
  if (kinds.length === 1) {
    const word = STATUS_WORD[kinds[0]]
    if (known.length === 1) return word.one
    return `${known.length === 2 ? 'Both' : `All ${known.length}`} ${word.each}`
  }
  return kinds.map(kind => `${known.filter(status => status === kind).length} ${STATUS_WORD[kind].each}`).join(', ')
}

export interface Reconciliation {
  totalCents: number
  creditCents: number | null
  state: 'matches' | 'differs' | 'unknown'
  /** Credit minus total paid. */
  differenceCents: number
}

/** The paid amounts against the proposed credit, in integer cents. */
export function reconcile(orders: ReadonlyArray<Pick<OperatorOrder, 'amountPaidCents'>>, creditCents: number | null): Reconciliation {
  const totalCents = orders.reduce((sum, order) => sum + order.amountPaidCents, 0)
  if (orders.length === 0 || creditCents === null) {
    return { totalCents, creditCents, state: 'unknown', differenceCents: 0 }
  }
  const differenceCents = creditCents - totalCents
  return { totalCents, creditCents, state: differenceCents === 0 ? 'matches' : 'differs', differenceCents }
}
