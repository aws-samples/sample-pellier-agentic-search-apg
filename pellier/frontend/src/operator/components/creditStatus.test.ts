/**
 * The credit panel's one headline, label and next action, resolved from the
 * review and the keyed rows. Every outcome the backend can report stays its own
 * state: the headline never comes from a Cedar ALLOW or from a click.
 */
import { describe, expect, it } from 'vitest'
import type { ExecutionRecord, OperatorExecutionResult, OperatorReview } from '../../services/operator'
import {
  APPROVED_REVIEW, DENIED_ON_RELOAD, EXECUTED_REVIEW, IN_FLIGHT_REVIEW, NO_ANSWER_STORED_REVIEW,
  NOTHING_WRITTEN, PENDING_REVIEW, PROBE_REVIEW, RECEIPT_MISSING_RECORD, RECORDED_AFTER_A_FAILED_ATTEMPT,
  RECORDED_ONCE, UNWRITTEN_REVIEW, WRITE_KEY,
} from '../fixtures'
import { creditStatus, type CreditStatus } from './creditStatus'

const DECLINED: OperatorReview = {
  ...PENDING_REVIEW, status: 'rejected', humanState: 'declined', decidedBy: 'sub-nadia', decidedByName: 'nadia',
  assurance: { human: 'DECLINED', policy: 'NOT_EVALUATED', aurora: 'NOT_REACHED', evidence: 'NO_EXECUTION' },
}

const TRANSPORT_LOST: OperatorReview = {
  ...NO_ANSWER_STORED_REVIEW,
  assurance: { human: 'CONFIRMED', policy: 'EVALUATION_INCOMPLETE', aurora: 'OUTCOME_UNKNOWN', evidence: 'PENDING' },
}

const UNREADABLE: ExecutionRecord = { ...NOTHING_WRITTEN, readable: false }

const TWO_CREDITS: ExecutionRecord = { ...RECORDED_ONCE, creditRows: 2, creditIds: [12, 13] }

/** A tool call that entered and was refused: an audit row, no credit. */
const REFUSED_IN_TOOL: ExecutionRecord = { ...NOTHING_WRITTEN, auditRows: 1, auditIds: [4050] }

function execution(
  assurance: OperatorExecutionResult['assurance'], record: ExecutionRecord, replay = false,
  rail: OperatorExecutionResult['rail'] = 'gateway-mcp',
): OperatorExecutionResult {
  return {
    reviewId: 41, rail, executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, actorPrincipal: 'sub-nadia',
    assurance, notes: {}, tool: 'give_store_credit',
    result: replay ? { status: 'success', credit_id: 12, idempotent_replay: true } : { status: 'success' },
    record,
  }
}

type Row = [string, OperatorReview, ExecutionRecord | null, OperatorExecutionResult | null, Partial<CreditStatus>]

const ROWS: Row[] = [
  ['waiting for a person', PENDING_REVIEW, null, null,
    { kind: 'waiting', title: 'Waiting for approval', label: 'Proposed store credit', action: 'decide', tone: 'waiting', recorded: false }],
  ['declined', DECLINED, null, null,
    { kind: 'declined', title: 'Declined', action: 'none', tone: 'blocked', recorded: false }],
  ['approved and not executed', APPROVED_REVIEW, null, null,
    { kind: 'approved', title: 'Approved, not executed', action: 'execute', tone: 'waiting', recorded: false }],
  ['the first run, recorded once', EXECUTED_REVIEW, RECORDED_ONCE, null,
    { kind: 'recorded', title: 'Credit issued', label: 'Store credit', action: 'replay', tone: 'good', recorded: true }],
  ['a replay in this session', EXECUTED_REVIEW, RECORDED_ONCE,
    execution(EXECUTED_REVIEW.assurance, RECORDED_ONCE, true),
    { kind: 'replayed', title: 'Paid once', label: 'Store credit', action: 'replay', tone: 'good', recorded: true }],
  ['a credit beside an earlier failed attempt', EXECUTED_REVIEW, RECORDED_AFTER_A_FAILED_ATTEMPT, null,
    { kind: 'recorded', title: 'Credit issued', recorded: true }],
  ['a credit with no receipt', EXECUTED_REVIEW, RECEIPT_MISSING_RECORD, null,
    { kind: 'receipt-missing', title: 'Credit issued, receipt missing', tone: 'caution', action: 'replay', recorded: true }],
  ['a denial with nothing written', DENIED_ON_RELOAD, NOTHING_WRITTEN, null,
    { kind: 'denied', title: 'Credit denied', label: 'Proposed store credit', action: 'execute-again', tone: 'blocked', recorded: false }],
  ['a denial from this session', APPROVED_REVIEW, NOTHING_WRITTEN,
    execution({ human: 'CONFIRMED', policy: 'DENY', aurora: 'NOT_REACHED', evidence: 'POLICY_PROOF' }, NOTHING_WRITTEN),
    { kind: 'denied', title: 'Credit denied', action: 'execute-again' }],
  ['a denial beside tables that could not be read', DENIED_ON_RELOAD, UNREADABLE, null,
    { kind: 'denied', title: 'Credit denied', action: 'execute-again', recorded: false }],
  ['a denial with the record not read at all', DENIED_ON_RELOAD, null, null,
    { kind: 'denied', title: 'Credit denied', action: 'execute-again', recorded: false }],
  ['a denial beside a credit that is on record', DENIED_ON_RELOAD, RECORDED_ONCE, null,
    { kind: 'recorded', title: 'Credit issued', action: 'replay', recorded: true }],
  ['an ALLOW whose tables could not be read', EXECUTED_REVIEW, UNREADABLE, null,
    { kind: 'unreadable', title: 'Outcome not verified', tone: 'caution', action: 'execute-again', recorded: false }],
  ['an ALLOW with no rows and an unknown outcome', TRANSPORT_LOST, NOTHING_WRITTEN, null,
    { kind: 'unverified', title: 'Outcome unverified', tone: 'caution', action: 'execute-again', recorded: false }],
  ['no stored answer and empty tables', NO_ANSWER_STORED_REVIEW, NOTHING_WRITTEN, null,
    { kind: 'unverified', title: 'Outcome unverified', action: 'execute-again' }],
  ['an execute still out', IN_FLIGHT_REVIEW, NOTHING_WRITTEN, null,
    { kind: 'in-flight', title: 'Waiting for the Gateway', tone: 'waiting', action: 'execute-again', recorded: false }],
  ['a desk refusal', UNWRITTEN_REVIEW, NOTHING_WRITTEN, null,
    { kind: 'refused', title: 'Not sent', tone: 'caution', action: 'execute-again', recorded: false }],
  ['a desk refusal from this session', APPROVED_REVIEW, NOTHING_WRITTEN,
    execution({ human: 'CONFIRMED', policy: 'NOT_EVALUATED', aurora: 'NOT_REACHED', evidence: 'NO_EXECUTION' }, NOTHING_WRITTEN, false, 'refused'),
    { kind: 'refused', title: 'Not sent' }],
  ['a tool that was entered and refused', EXECUTED_REVIEW, REFUSED_IN_TOOL, null,
    { kind: 'not-paid', title: 'No credit recorded', tone: 'blocked', action: 'execute-again', recorded: false }],
  ['more than one credit row for a key', EXECUTED_REVIEW, TWO_CREDITS, null,
    { kind: 'duplicate', title: 'More than one credit row', tone: 'blocked', action: 'none', recorded: true }],
  ['the Lab 4 probe before any answer', { ...PROBE_REVIEW, execution: null, assurance: { human: 'CONFIRMED', policy: 'PENDING', aurora: 'NOT_EVALUATED', evidence: 'PENDING' } }, null, null,
    { kind: 'probe', title: 'Policy check probe', action: 'none', recorded: false }],
  ['the Lab 4 probe, denied', PROBE_REVIEW, NOTHING_WRITTEN, null,
    { kind: 'denied', title: 'Credit denied', action: 'none', recorded: false }],
]

describe('the credit panel status', () => {
  it.each(ROWS)('%s', (_name, review, record, run, expected) => {
    const status = creditStatus({ review, record: run?.record ?? record, execution: run })
    expect(status).toMatchObject(expected)
  })

  it('never says a credit was issued from an ALLOW alone', () => {
    for (const record of [null, NOTHING_WRITTEN, UNREADABLE, REFUSED_IN_TOOL]) {
      const status = creditStatus({ review: EXECUTED_REVIEW, record, execution: null })
      expect(status.recorded).toBe(false)
      expect(status.label).toBe('Proposed store credit')
      expect(status.title).not.toMatch(/issued|paid/i)
    }
  })

  it('offers Replay only where one credit row is read for the key', () => {
    for (const [, review, record, run, expected] of ROWS) {
      const status = creditStatus({ review, record: run?.record ?? record, execution: run })
      if (status.action === 'replay') {
        expect(expected.recorded).toBe(true)
        expect(record?.readable ?? run?.record.readable).toBe(true)
      }
    }
  })

  it('names the Lab 4 probe as nobody\'s approval', () => {
    const status = creditStatus({ review: PROBE_REVIEW, record: NOTHING_WRITTEN, execution: null })
    expect(status.body).not.toMatch(/approval is saved|approved/i)
  })
})
