/**
 * The attempt history is the desk's record of the Gateway's answers, in order.
 * It tells a denial, an allowed credit and a replay apart in words, shows times
 * in the reader's locale, keeps the policy set and turn to Builder view, and
 * never claims to be the proof.
 */
import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { AttemptEntry } from '../../services/operator'
import { APPROVED_REVIEW, EXECUTED_REVIEW, PAID_AFTER_DENIAL_REVIEW } from '../fixtures'
import AttemptHistory, { attemptResult, attemptTime, attemptVerbs } from './AttemptHistory'

const history = PAID_AFTER_DENIAL_REVIEW.execution!.attempts!

beforeEach(() => localStorage.setItem('pellier-builder-view', 'on'))
afterEach(() => { cleanup(); localStorage.removeItem('pellier-builder-view') })

describe('the words for one attempt', () => {
  const entry = (over: Partial<AttemptEntry>): AttemptEntry => ({ ...history[1], ...over })

  it.each([
    [{ outcome: 'denied', creditId: null } as Partial<AttemptEntry>, 'Cedar DENY, nothing written'],
    [{ creditId: 12 }, 'ALLOW, credit #12'],
    [{ replay: true }, 'same key, nothing applied'],
    [{ creditId: null }, 'ALLOW, the tool ran'],
    [{ rail: 'in-process' as const }, 'ran in process'],
    [{ outcome: 'refused', replay: null, creditId: null } as Partial<AttemptEntry>, 'refused by the desk, nothing sent'],
    [{ outcome: 'failed', replay: null, creditId: null } as Partial<AttemptEntry>, 'no answer came back'],
  ])('%j reads %s', (over, words) => {
    expect(attemptResult(entry(over))).toBe(words)
  })

  it('names Execute, Execute again and Replay by their order, not by outcome', () => {
    expect(attemptVerbs(history)).toEqual(['Execute', 'Execute again', 'Replay'])
    expect(attemptVerbs([history[1]])).toEqual(['Execute'])
  })

  it('formats a time in the reader locale and says nothing for one that does not parse', () => {
    expect(attemptTime('2026-10-04T15:04:00+00:00')).toMatch(/2026/)
    expect(attemptTime('not a time')).toBeNull()
    expect(attemptTime(null)).toBeNull()
  })

  it('writes the time in UTC and says so, as the policy time beside it is written', () => {
    // 2026-12-15 01:58 UTC is still Dec 14 in the Americas, and the review's Cedar line
    // beside it says 2026-12-15 01:58 UTC.
    const zone = process.env.TZ
    process.env.TZ = 'America/Los_Angeles'
    try {
      const text = attemptTime('2026-12-15T01:58:43Z') ?? ''
      expect(text).toContain('Dec 15, 2026')
      expect(text).toContain('UTC')
      expect(text).not.toContain('Dec 14')
    } finally {
      if (zone === undefined) delete process.env.TZ
      else process.env.TZ = zone
    }
  })
})

describe('the sequence', () => {
  it('runs from the approval through each attempt, oldest first', () => {
    render(<AttemptHistory review={PAID_AFTER_DENIAL_REVIEW} attempts={history} decider="Nadia" />)
    const items = within(screen.getByTestId('operator-attempt-history')).getAllByRole('listitem')
    const words = items.map(item => item.querySelector('.op-history-what')?.textContent)
    expect(words).toEqual([
      'Approved by Nadia',
      'Execute Cedar DENY, nothing written',
      'Execute again ALLOW, credit #12',
      'Replay same key, nothing applied',
    ])
    expect(items.every(item => item.querySelector('time'))).toBe(true)
  })

  it('says it is the desk record and leaves the proof to the tables', () => {
    render(<AttemptHistory review={PAID_AFTER_DENIAL_REVIEW} attempts={history} decider="Nadia" />)
    const section = screen.getByTestId('operator-attempt-history')
    expect(within(section).getByRole('heading', { level: 3 })).toHaveTextContent('What the desk recorded')
    expect(section).toHaveTextContent("The desk's record of the Gateway's answers")
    expect(section).toHaveTextContent('tool_audit and store_credits stay the proof')
  })

  it('shows the policy set and the turn only under Builder view', () => {
    const { unmount } = render(<AttemptHistory review={PAID_AFTER_DENIAL_REVIEW} attempts={history} decider="Nadia" />)
    expect(screen.getAllByTestId('operator-attempt-builder')[0]).toHaveTextContent('ENFORCE sha256:')
    expect(screen.getByTestId('operator-attempt-turn')).toHaveTextContent('turn-execution-1')
    unmount()
    localStorage.setItem('pellier-builder-view', 'off')
    render(<AttemptHistory review={PAID_AFTER_DENIAL_REVIEW} attempts={history} decider="Nadia" />)
    expect(screen.queryByTestId('operator-attempt-builder')).not.toBeInTheDocument()
    expect(screen.queryByTestId('operator-attempt-turn')).not.toBeInTheDocument()
  })

  it('renders nothing for a review recorded before the history existed', () => {
    const { container } = render(<AttemptHistory review={EXECUTED_REVIEW} attempts={[]} decider="Nadia" />)
    expect(container).toBeEmptyDOMElement()
  })

  it('leaves out the approval line while the review is still waiting', () => {
    render(<AttemptHistory review={{ ...APPROVED_REVIEW, humanState: 'confirmation_required' }} attempts={[history[0]]} decider="" />)
    expect(screen.queryByText(/Approved/)).not.toBeInTheDocument()
  })
})
