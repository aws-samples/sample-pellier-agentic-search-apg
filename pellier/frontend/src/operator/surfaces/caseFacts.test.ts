/**
 * What the review page may say about where a review came from, the returns and the
 * reconciled total. Each claim comes from a field the API supplied; where a
 * field is missing or ambiguous the page says less, never more.
 */
import { describe, expect, it } from 'vitest'
import type { OperatorClientRecord, OperatorOrder, OperatorTicket } from '../../services/operator'
import { ANSWERED_REQUEST, DETAIL_ORDERS, PENDING_REVIEW, RECORD } from '../fixtures'
import { caseOrigin, formatCents, reconcile, returnSummary } from './caseFacts'

const TICKET = RECORD.tickets[0]
const withTickets = (tickets: OperatorTicket[], requests = RECORD.requests): OperatorClientRecord => ({ ...RECORD, tickets, requests })
const order = (orderId: number, returnStatus: OperatorOrder['returnStatus'], cents = 1000): OperatorOrder => ({
  ...DETAIL_ORDERS[0], orderId, returnStatus, amountPaidCents: cents, amountPaid: (cents / 100).toFixed(2),
})

describe('formatCents', () => {
  it.each([[0, '$0.00'], [6400, '$64.00'], [5, '$0.05'], [123456, '$1,234.56']])('%i -> %s', (cents, text) => {
    expect(formatCents(cents)).toBe(text)
  })
})

describe('where a review came from', () => {
  const chat = { ...ANSWERED_REQUEST, answeredByReviewId: null, sourceTurnId: 'turn-chat-1', issue: 'I sent two things back.' }

  it('is the shopper request this review answered', () => {
    const request = { ...chat, answeredByReviewId: PENDING_REVIEW.reviewId }
    expect(caseOrigin(PENDING_REVIEW, withTickets([], [request])).request).toBe(request)
  })

  it('is the request that shares the review source turn', () => {
    const review = { ...PENDING_REVIEW, sourceTurnId: 'turn-chat-1' }
    expect(caseOrigin(review, withTickets([], [chat])).request).toBe(chat)
  })

  it('is no request when none is linked, or the linked one has no text', () => {
    expect(caseOrigin(PENDING_REVIEW, withTickets([], [chat])).request).toBeNull()
    const empty = { ...chat, answeredByReviewId: PENDING_REVIEW.reviewId, issue: '  ' }
    expect(caseOrigin(PENDING_REVIEW, withTickets([], [empty])).request).toBeNull()
  })

  it('never picks a ticket: it counts them and lists the open ones', () => {
    const other: OperatorTicket = { ...TICKET, ticketId: 'TKT-2026-9999' }
    const closed: OperatorTicket = { ...TICKET, ticketId: 'TKT-2026-1', status: 'closed' }
    const origin = caseOrigin(PENDING_REVIEW, withTickets([TICKET, other, closed]))
    expect(origin.tickets).toEqual({ total: 3, open: [TICKET, other] })
    expect(origin).not.toHaveProperty('ticket')
  })

  it('keeps the Advisor words as the Advisor words, and reads nothing from a missing record', () => {
    const origin = caseOrigin(PENDING_REVIEW, null)
    expect(origin.request).toBeNull()
    expect(origin.tickets).toEqual({ total: 0, open: [] })
    expect(origin.advisor).toBe(PENDING_REVIEW.recommendation.rationale || PENDING_REVIEW.issue)
  })
})

describe('the returns summary', () => {
  it('counts the words: both, all three, one', () => {
    expect(returnSummary([order(1, 'received'), order(2, 'received')])).toBe('Both received')
    expect(returnSummary([order(1, 'received'), order(2, 'received'), order(3, 'received')])).toBe('All 3 received')
    expect(returnSummary([order(1, 'received')])).toBe('Received')
  })

  it('says what a mixed set is, and claims nothing when a status is not known', () => {
    expect(returnSummary([order(1, 'received'), order(2, 'requested')])).toBe('1 received, 1 requested')
    expect(returnSummary([order(1, 'received'), order(2, null)])).toBeNull()
    expect(returnSummary([order(1, undefined), order(2, undefined)])).toBeNull()
    expect(returnSummary([])).toBeNull()
  })

  it('names a refund as a refund', () => {
    expect(returnSummary([order(1, 'refunded'), order(2, 'refunded')])).toBe('Both refunded')
  })
})

describe('the reconciled total', () => {
  it('matches the proposed credit when the paid amounts add up to it, in integer cents', () => {
    expect(reconcile([order(1, 'received', 6400), order(2, 'received', 3600)], 10000))
      .toEqual({ totalCents: 10000, creditCents: 10000, state: 'matches', differenceCents: 0 })
  })

  it('says by how much the credit differs, either way', () => {
    expect(reconcile([order(1, 'received', 6400)], 10000)).toMatchObject({ state: 'differs', differenceCents: 3600 })
    expect(reconcile([order(1, 'received', 6400)], 5000)).toMatchObject({ state: 'differs', differenceCents: -1400 })
  })

  it('has no total to compare when there are no items or no amount', () => {
    expect(reconcile([], 10000).state).toBe('unknown')
    expect(reconcile([order(1, 'received', 100)], null).state).toBe('unknown')
  })

  it('adds cents exactly, with no float drift', () => {
    expect(reconcile([order(1, null, 10), order(2, null, 20)], 30).totalCents).toBe(30)
  })
})
