/**
 * A review from a server that does not send the attempt history still reads
 * as a decision record: no history section and no error.
 */
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { EXECUTED_REVIEW } from '../fixtures'
import type { OperatorReview } from '../../services/operator'
import DecisionRecord from './DecisionRecord'

afterEach(cleanup)

function renderRecord(review: OperatorReview) {
  return render(
    <DecisionRecord
      checks={[]}
      review={review}
      record={null}
      execution={null}
      attempted
      writeKey="key-1"
      replayed={false}
      decider="Nadia"
      decidedPortrait={null}
      compact={false}
    />,
  )
}

describe('a review whose execution has no attempts', () => {
  const { attempts: _attempts, ...bare } = EXECUTED_REVIEW.execution!
  const review: OperatorReview = { ...EXECUTED_REVIEW, execution: bare }

  it('renders the record with no history and no error', () => {
    renderRecord(review)
    expect(screen.getByTestId('operator-decision-record')).toBeInTheDocument()
    expect(screen.queryByTestId('operator-attempt-history')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })
})
