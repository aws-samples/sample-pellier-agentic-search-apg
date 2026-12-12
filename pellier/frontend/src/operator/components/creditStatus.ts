/**
 * The credit panel's headline, its label and the next valid action.
 *
 * One pure function over what the API returned: the review, the keyed rows
 * and this session's execute response. Each outcome the backend can report
 * is its own state with its own words. The headline never comes from a
 * Cedar ALLOW, a click or a timeout: a credit is "issued" only when the keyed
 * rows were read and hold one credit.
 */
import type { ExecutionRecord, OperatorExecutionResult, OperatorReview } from '../../services/operator'
import { WAITING_TAG } from '../vocabulary'
import { policyCheck, recordedCheck } from './creditChecks'

export type PanelTone = 'waiting' | 'good' | 'blocked' | 'caution'

export type StatusKind =
  | 'waiting' | 'declined' | 'approved' | 'recorded' | 'replayed' | 'receipt-missing' | 'duplicate'
  | 'denied' | 'refused' | 'in-flight' | 'unverified' | 'unreadable' | 'not-paid' | 'probe'

export type NextAction = 'decide' | 'execute' | 'execute-again' | 'replay' | 'none'

export interface CreditStatus {
  kind: StatusKind
  /** The one-line state shown under the amount. */
  title: string
  tone: PanelTone
  /** "Store credit" only once the keyed rows show a credit; until then it is still a proposal. */
  label: 'Proposed store credit' | 'Store credit'
  /** One plain sentence for the states the card does not write itself. */
  body: string
  action: NextAction
  /** The keyed rows were read and hold a credit. */
  recorded: boolean
}

interface Facts {
  review: OperatorReview
  /** This session's execute response record, else the one read with the review. */
  record: ExecutionRecord | null
  execution: OperatorExecutionResult | null
}

const PROPOSED = 'Proposed store credit'

function state(
  kind: StatusKind, title: string, tone: PanelTone, body: string, action: NextAction, recorded = false,
): CreditStatus {
  return { kind, title, tone, body, action, recorded, label: recorded ? 'Store credit' : PROPOSED }
}

function recordedState(facts: Facts, record: ExecutionRecord, replayed: boolean): CreditStatus {
  if (record.creditRows > 1) {
    return state('duplicate', 'More than one credit row', 'blocked',
      `Aurora holds ${record.creditRows} credit rows for this key. Read them before doing anything else.`, 'none', true)
  }
  if (record.appliedAuditRows === 0) {
    return state('receipt-missing', 'Credit issued, receipt missing', 'caution',
      'The credit is in Aurora, and no matching tool_audit row was found for this key.', 'replay', true)
  }
  const kind = replayed ? 'replayed' : 'recorded'
  return state(kind, replayed ? 'Paid once' : 'Credit issued', 'good',
    `Credit #${record.creditIds[0]} is recorded for ${facts.review.customerName}.`, 'replay', true)
}

function unpaidState(facts: Facts, record: ExecutionRecord | null): CreditStatus {
  const { review, execution } = facts
  const axes = execution ? execution.assurance : review.assurance
  const again: NextAction = review.humanState === 'confirmed' && !review.policyCheckProbe ? 'execute-again' : 'none'
  if (axes.policy === 'DENY') {
    return state('denied', 'Credit denied', 'blocked', 'AgentCore Policy blocked this attempt before the tool ran.', again)
  }
  if (!record || !record.readable) {
    return state('unreadable', 'Outcome not verified', 'caution', 'The tables could not be read, so no count is claimed.', again)
  }
  const stored = review.execution?.lastAttempt
  if (axes.policy === 'PENDING' && stored?.outcome === 'started') {
    return state('in-flight', 'Waiting for the Gateway', 'waiting', 'The call was sent and no answer is stored yet.', again)
  }
  if (execution?.rail === 'refused' || stored?.outcome === 'refused') {
    const verdict = policyCheck({ ...review, assurance: axes }, true).detail.verdict
    return state('refused', 'Not sent', 'caution', verdict, again)
  }
  if (axes.aurora === 'OUTCOME_UNKNOWN') {
    return state('unverified', 'Outcome unverified', 'caution',
      'The call may have committed, so the desk does not call it unpaid. Read the record again.', again)
  }
  const verdict = recordedCheck(record, true, axes).detail.verdict
  return state('not-paid', 'No credit recorded', 'blocked', verdict, again)
}

/** Where the credit stands, and what a person may do next. */
export function creditStatus(facts: Facts): CreditStatus {
  const { review, record, execution } = facts
  const attempted = Boolean(execution || review.execution)
  if (review.humanState === 'declined') {
    return state('declined', 'Declined', 'blocked', 'A person declined this proposal. Nothing was submitted anywhere.', 'none')
  }
  if (review.humanState === 'confirmation_required') {
    return state('waiting', WAITING_TAG, 'waiting',
      'A person can approve or decline this proposal. Approving records the decision and writes nothing.', 'decide')
  }
  if (review.policyCheckProbe && !attempted) {
    return state('probe', 'Policy check probe', 'caution', 'Probe data from the Lab 4 policy check. Nobody on this desk decides it.', 'none')
  }
  if (!attempted) {
    return state('approved', 'Approved, not executed', 'waiting',
      'A person approved these terms. Executing asks whether the system may carry them out.', 'execute')
  }
  if (record?.readable && record.creditRows >= 1) {
    return recordedState(facts, record, Boolean(execution?.result?.idempotent_replay && record.creditRows === 1))
  }
  return unpaidState(facts, record)
}
