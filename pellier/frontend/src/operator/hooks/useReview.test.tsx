import { act, render, renderHook, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { OperatorExecutionResult, OperatorReviewDetail } from '../../services/operator'
import ProposedCreditCard from '../components/ProposedCreditCard'
import {
  APPROVED_REVIEW, DENIED_ON_RELOAD, EXECUTED_REVIEW, NOTHING_WRITTEN, PENDING_REVIEW, RECORDED_ONCE,
  WRITE_KEY, detail,
} from '../fixtures'

const api = vi.hoisted(() => ({
  fetchReview: vi.fn(),
  confirmReview: vi.fn(),
  declineReview: vi.fn(),
  executeReview: vi.fn(),
}))

vi.mock('../../services/operator', async () => {
  const actual = await vi.importActual<typeof import('../../services/operator')>('../../services/operator')
  return { ...actual, ...api }
})

import { useReview } from './useReview'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

const reviewDetail = (reviewId: number) => detail({ ...PENDING_REVIEW, reviewId })

describe('useReview', () => {
  it('drops a late response for the review the reader already left', async () => {
    const first = deferred<OperatorReviewDetail>()
    api.fetchReview.mockImplementation((id: number) =>
      id === 41 ? first.promise : Promise.resolve(reviewDetail(id)))

    const { result, rerender } = renderHook(({ id }) => useReview(id), { initialProps: { id: 41 } })
    rerender({ id: 42 })
    await waitFor(() => expect(result.current.detail?.review.reviewId).toBe(42))

    await act(async () => { first.resolve(reviewDetail(41)) })

    expect(result.current.detail?.review.reviewId).toBe(42)
    expect(result.current.error).toBeNull()
  })

  it('drops a late failure for the review the reader already left', async () => {
    const first = deferred<OperatorReviewDetail>()
    api.fetchReview.mockImplementation((id: number) =>
      id === 41 ? first.promise.then(() => { throw new Error('late') }) : Promise.resolve(reviewDetail(id)))

    const { result, rerender } = renderHook(({ id }) => useReview(id), { initialProps: { id: 41 } })
    rerender({ id: 42 })
    await waitFor(() => expect(result.current.detail?.review.reviewId).toBe(42))
    await act(async () => { first.resolve(reviewDetail(41)) })

    expect(result.current.error).toBeNull()
    expect(result.current.detail?.review.reviewId).toBe(42)
  })

  describe('an execute attempt that follows an earlier one', () => {
    const denied: OperatorExecutionResult = {
      reviewId: 41, rail: 'gateway-mcp', executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY,
      actorPrincipal: 'sub-nadia',
      assurance: { human: 'CONFIRMED', policy: 'DENY', aurora: 'NOT_REACHED', evidence: 'POLICY_PROOF' },
      notes: {}, tool: 'give_store_credit', result: { status: 'policy_denied' }, record: NOTHING_WRITTEN,
    }

    beforeEach(() => {
      vi.clearAllMocks()
      api.fetchReview.mockReset()
      api.executeReview.mockReset()
    })

    it('shows the credit the reread finds, not the earlier denial', async () => {
      api.fetchReview
        .mockResolvedValueOnce(detail(APPROVED_REVIEW))
        .mockResolvedValueOnce(detail(DENIED_ON_RELOAD, NOTHING_WRITTEN))
        .mockResolvedValue(detail(EXECUTED_REVIEW, RECORDED_ONCE))
      api.executeReview
        .mockResolvedValueOnce(denied)
        .mockRejectedValueOnce(new Error('the reply was lost'))
      const Harness = () => <ProposedCreditCard controller={useReview(41)} />
      render(<Harness />)

      await waitFor(() => expect(screen.getByTestId('operator-review-execute')).toBeEnabled())
      await act(async () => { screen.getByTestId('operator-review-execute').click() })
      await screen.findByTestId('operator-credit-denied')

      await act(async () => { screen.getByTestId('operator-review-execute').click() })

      await waitFor(() => expect(screen.queryByTestId('operator-credit-denied')).toBeNull())
      expect(screen.getByTestId('operator-credit-checks')).toHaveTextContent('Recorded once')
      expect(screen.getByTestId('operator-credit-checks')).not.toHaveTextContent('Not written')
    })

    it('clears the earlier outcome as soon as the next attempt starts', async () => {
      const second = deferred<OperatorExecutionResult>()
      api.fetchReview.mockResolvedValue(detail(APPROVED_REVIEW))
      api.executeReview.mockResolvedValueOnce(denied).mockReturnValueOnce(second.promise)
      const { result } = renderHook(() => useReview(41))
      await waitFor(() => expect(result.current.detail).not.toBeNull())
      await act(async () => { await result.current.execute() })
      expect(result.current.execution).toEqual(denied)

      let pending!: Promise<void>
      act(() => { pending = result.current.execute() })

      expect(result.current.execution).toBeNull()
      await act(async () => { second.resolve(denied); await pending })
    })

    it('ignores an outcome that arrives after the reader moved to another review', async () => {
      const inFlight = deferred<OperatorExecutionResult>()
      api.fetchReview.mockImplementation((id: number) =>
        Promise.resolve(detail({ ...APPROVED_REVIEW, reviewId: id })))
      api.executeReview.mockReturnValueOnce(inFlight.promise)
      const { result, rerender } = renderHook(({ id }) => useReview(id), { initialProps: { id: 41 } })
      await waitFor(() => expect(result.current.detail?.review.reviewId).toBe(41))
      let pending!: Promise<void>
      act(() => { pending = result.current.execute() })
      rerender({ id: 42 })
      await waitFor(() => expect(result.current.detail?.review.reviewId).toBe(42))

      await act(async () => { inFlight.resolve(denied); await pending })

      expect(result.current.execution).toBeNull()
      expect(result.current.attempts).toBe(0)
    })
  })
})
