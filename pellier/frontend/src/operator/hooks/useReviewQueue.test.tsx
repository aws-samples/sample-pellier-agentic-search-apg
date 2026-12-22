/** A refresh asked for while the queue is being read runs once that read ends. */
import { act, renderHook, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { useQueueResource } from './useReviewQueue'

const reads = vi.hoisted(() => [] as Array<(queue: unknown) => void>)
vi.mock('../../services/operator', () => ({
  OperatorApiError: class extends Error {},
  fetchReviewQueue: vi.fn(() => new Promise(resolve => { reads.push(resolve) })),
}))

it('reads the queue again after a decision lands during a read', async () => {
  const { result } = renderHook(() => useQueueResource())
  expect(reads).toHaveLength(1)
  act(() => { void result.current.refresh(); void result.current.refresh() })
  expect(reads, 'one read at a time').toHaveLength(1)
  await act(async () => { reads[0]({ pendingCount: 1 }) })
  await waitFor(() => expect(reads).toHaveLength(2))
  await act(async () => { reads[1]({ pendingCount: 0 }) })
  expect(result.current.queue).toEqual({ pendingCount: 0 })
  expect(reads).toHaveLength(2)
})
