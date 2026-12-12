/**
 * What the proposed credit's three checks say, and how each sentence is built.
 *
 * Pure functions over what the API returned: nothing here reads the browser,
 * a click or a timer. The three checks answer three separate questions, and
 * none of them answers another:
 *
 *   Human review   did a person agree to exactly this credit?
 *   Cedar policy   did AgentCore Policy permit the action?
 *   Aurora         what do the two tables hold for this write key?
 *
 * A person saying yes is not an authorization, and an authorization is not a
 * row.
 */
import type { TagTone } from '../../components/turn'
import type {
  ActionAssurance, ExecutionRecord, OperatorExecutionResult, OperatorExecutionState, OperatorReview,
} from '../../services/operator'
import { WAITING_TAG } from '../vocabulary'

/** Plain-language decision failure; the raw code stays visible for the receipt. */
const DECISION_ERROR_COPY: Record<string, string> = {
  parameters_changed: 'The proposed values changed since this page loaded. Reload and read the new terms before approving.',
  operator_sign_in_required: 'A staff sign-in is required to decide this credit.',
  authentication_required: 'Your staff sign-in has expired. Sign in again to decide this credit.',
  operator_group_required: 'This signed-in account is not in the operator group, so it cannot decide this credit.',
  review_not_found: 'This proposal no longer exists. Return to the reviews for the current list.',
  review_already_decided: 'This credit already has a decision. The record below is the current one.',
  operator_unavailable: 'The service response was unavailable. The record was re-read; check it before continuing.',
  governed_rail_unavailable: 'The governed rail is not available, so nothing was submitted and nothing ran. Restore the managed deployment before trying again.',
  investigation_failed: 'The investigation did not complete.',
}

export function describeDecisionError(code: string, missing: readonly string[] = []): string {
  const base = DECISION_ERROR_COPY[code] ?? `The outcome could not be verified (${code}). The record was re-read.`
  return missing.length ? `${base} Missing: ${missing.join(', ')}.` : base
}

/** The staff member whose portrait the desk has. */
export const STAFF_PORTRAIT = 'nadia'

/** Present a bare Cognito username with a capital: `nadia` -> `Nadia`. */
export function presentIdentity(value: string | undefined | null): string {
  const text = String(value || '').trim()
  if (!text) return 'staff'
  if (!/^[a-z][a-z0-9._-]*$/.test(text)) return text
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** The Lab 4 policy check's over-limit probe, as the desk names it. */
export const POLICY_CHECK_PROBE_LINE = 'Opened and confirmed by the Lab 4 policy check (probe data, covers no order)'

/**
 * A check's explanation: one verdict line, a caveat the reader must not miss
 * (text the desk does not recognise, such as "that is not a decision"), then a
 * muted line for the facts.
 */
export interface CheckDetail {
  verdict: string
  caveat?: string
  note?: string
}

export interface Check {
  key: 'approval' | 'policy' | 'recorded'
  label: string
  tone: TagTone
  tag: string
  pulse?: boolean
  detail: CheckDetail
}

/** A sentence ends at punctuation before a capital letter: prose written for people. */
const PROSE_BREAK = '[.!?]\\s+(?=[A-Z])'
/** The backend's stored note also starts a sentence with an identifier such as tool_audit. */
const NOTE_BREAK = '[.!?]\\s+(?=\\S)'

function splitSentences(text: string, breakPattern: string = PROSE_BREAK): string[] {
  const sentences: string[] = []
  const boundary = new RegExp(breakPattern, 'g')
  let start = 0
  for (let match = boundary.exec(text); match; match = boundary.exec(text)) {
    sentences.push(text.slice(start, match.index + 1))
    start = match.index + match[0].length
  }
  sentences.push(text.slice(start))
  return sentences.filter(sentence => sentence.length > 0)
}

/** The first sentence as the verdict, whatever follows as the muted line. */
export function splitDetail(text: string): CheckDetail {
  const [verdict = '', ...rest] = splitSentences(text.trim())
  return rest.length > 0 ? { verdict, note: rest.join(' ') } : { verdict }
}

const GATEWAY_ANSWER = /^The Gateway answered: (allowed|denied)(?:, (\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC|an earlier attempt))?\./
const ENFORCED_SENTENCE = /^The call went through and the tool ran, and the engine read just before the call was under ([A-Z_]+), so AgentCore Policy permitted it\.$/
const DENIED_SENTENCE = /^AgentCore Policy denied it before the tool ran(?: \(forbid policies naming this action just before the call: ([^)]+)\))?\.$/
const EVIDENCE_SENTENCE = /^tool_audit and store_credits show what ran and what was paid\.$/
const STAMP = /^\d{4}-/

/**
 * The Gateway's stored note as a verdict and a facts line: the answer, then
 * the mode, the time and where the evidence is. A sentence in a shape the desk
 * does not recognise is never dropped: it is shown as the caveat, so an
 * "allowed" that the backend qualifies is never shown bare. Text that is not a
 * Gateway answer is split on its first sentence instead.
 */
export function gatewayDetail(text: string): CheckDetail {
  const answer = GATEWAY_ANSWER.exec(text)
  if (!answer) return splitDetail(text)
  const [prefix, outcome, when] = answer
  let mode: string | undefined
  let forbids: string | undefined
  let denied = false
  let evidence = false
  const unrecognised: string[] = []
  for (const sentence of splitSentences(text.slice(prefix.length).trim(), NOTE_BREAK)) {
    const enforced = ENFORCED_SENTENCE.exec(sentence)
    const refused = DENIED_SENTENCE.exec(sentence)
    if (enforced) mode = enforced[1]
    else if (refused) { denied = true; forbids = refused[1] }
    else if (EVIDENCE_SENTENCE.test(sentence)) evidence = true
    else unrecognised.push(sentence)
  }
  const facts = [
    forbids ? `Forbid: ${forbids}` : null,
    [mode ? `Engine in ${mode}` : null, when && STAMP.test(when) ? when : null].filter(Boolean).join(', ') || null,
    evidence ? 'Evidence: tool_audit and store_credits' : null,
  ].filter(Boolean)
  const neverRan = outcome === 'denied' && denied
  return {
    verdict: `The Gateway answered: ${outcome}.${neverRan ? ' The tool never ran.' : ''}`,
    caveat: unrecognised.length > 0 ? unrecognised.join(' ') : undefined,
    note: facts.length > 0 ? `${facts.join('. ')}.` : undefined,
  }
}

export function approvalCheck(review: OperatorReview, decider: string, approver: string | null): Check {
  if (review.policyCheckProbe) {
    return {
      key: 'approval', label: 'Human review', tone: 'pending', tag: 'No person approved it',
      detail: splitDetail(`${POLICY_CHECK_PROBE_LINE}. It exists to send one over-limit credit to Cedar.`),
    }
  }
  if (review.humanState === 'confirmed') {
    return {
      key: 'approval', label: 'Human review', tone: 'good', tag: `Approved by ${decider}`,
      detail: splitDetail('A person agreed to exactly this customer, amount and reason. Changed terms would need a new approval.'),
    }
  }
  if (review.humanState === 'declined') {
    return {
      key: 'approval', label: 'Human review', tone: 'blocked', tag: `Declined by ${decider}`,
      detail: splitDetail('A person refused. Nothing was submitted anywhere.'),
    }
  }
  return {
    key: 'approval', label: 'Human review', tone: 'pending', tag: approver ? `Waiting for ${approver}` : WAITING_TAG, pulse: true,
    detail: splitDetail('The Advisor proposed this credit and stopped. Nothing changes until a person approves it.'),
  }
}

export function policyCheck(review: OperatorReview, attempted: boolean): Check {
  const { policy } = review.assurance
  if (attempted && policy === 'PENDING' && review.execution?.lastAttempt?.outcome === 'started') {
    return { key: 'policy', label: 'Cedar policy', tone: 'pending', tag: 'No answer yet',
             detail: gatewayDetail(review.execution.notes.policy ?? 'The call was sent and no answer is stored yet.') }
  }
  if (!attempted || policy === 'PENDING') {
    return { key: 'policy', label: 'Cedar policy', tone: 'pending', tag: 'Not evaluated yet',
             detail: splitDetail('Cedar is asked only when the approved credit is executed through the Gateway.') }
  }
  if (policy === 'ALLOW') {
    return { key: 'policy', label: 'Cedar policy', tone: 'good', tag: 'ALLOW',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'AgentCore Policy evaluated the action and permitted it.') }
  }
  if (policy === 'DENY') {
    return { key: 'policy', label: 'Cedar policy', tone: 'blocked', tag: 'DENY',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'AgentCore Policy refused the action. The tool was never entered.') }
  }
  if (policy === 'NOT_RECORDED') {
    return { key: 'policy', label: 'Cedar policy', tone: 'pending', tag: 'Not stored',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'No answer from the Gateway is stored for this attempt.') }
  }
  if (policy === 'NOT_EVALUATED') {
    return { key: 'policy', label: 'Cedar policy', tone: 'pending', tag: 'Not evaluated',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'This execution ran in process, so no policy engine was asked.') }
  }
  return { key: 'policy', label: 'Cedar policy', tone: 'blocked', tag: 'Not readable',
           detail: gatewayDetail(review.execution?.notes.policy ?? 'The engine was asked and its decision could not be read. This is not an ALLOW.') }
}

/** The call failed in transit and the tables show nothing: the Gateway call may have committed. */
const OUTCOME_UNVERIFIED: Check = {
  key: 'recorded', label: 'Aurora', tone: 'pending', tag: 'Outcome unverified',
  detail: { verdict: 'No store_credits row and no tool_audit row for this key.' },
}

export function recordedCheck(
  record: ExecutionRecord | null, attempted: boolean, axes: ActionAssurance,
): Check {
  const { policy, aurora } = axes
  if (!attempted || !record) {
    const unverified = attempted && aurora === 'OUTCOME_UNKNOWN'
    return { key: 'recorded', label: 'Aurora', tone: 'pending',
             tag: unverified ? OUTCOME_UNVERIFIED.tag : 'Nothing written',
             detail: splitDetail('An executed credit leaves exactly one store_credits row and one tool_audit row for its key.') }
  }
  if (!record.readable) {
    return { key: 'recorded', label: 'Aurora', tone: 'pending', tag: 'Not readable',
             detail: splitDetail('The tables could not be read, so no count is claimed.') }
  }
  const credits = record.creditRows
  const audits = record.auditRows
  const applied = record.appliedAuditRows
  // A call that failed or was refused before the credit leaves its own audit row.
  const attempts = audits - applied
  if (credits === 1 && applied === 1) {
    return {
      key: 'recorded', label: 'Aurora', tone: 'good', tag: 'Recorded once',
      detail: {
        verdict: `Credit #${record.creditIds[0]} and tool_audit row #${record.appliedAuditIds[0]}, once each.`,
        note: attempts > 0
          ? `${attempts} other attempt${attempts === 1 ? '' : 's'} for this key did not apply; tool_audit keeps ${attempts === 1 ? 'it' : 'them'}.`
          : 'A retry keeps both at one.',
      },
    }
  }
  if (credits === 1 && applied === 0) {
    return {
      key: 'recorded', label: 'Aurora', tone: 'pending', tag: 'Receipt missing',
      detail: {
        verdict: `Credit #${record.creditIds[0]} is in Aurora. We couldn't find a matching execution receipt for this key.`,
      },
    }
  }
  if (credits === 0 && audits === 0) {
    if (aurora === 'OUTCOME_UNKNOWN') return OUTCOME_UNVERIFIED
    return {
      key: 'recorded', label: 'Aurora', tone: 'blocked', tag: 'Not written',
      detail: policy === 'DENY'
        ? { verdict: 'No store_credits row and no tool_audit row for this key.', note: 'The tool was never entered.' }
        : { verdict: 'No store_credits row and no tool_audit row for this key.' },
    }
  }
  return {
    key: 'recorded', label: 'Aurora', tone: credits === 1 ? 'good' : 'blocked',
    tag: `${credits} credit row${credits === 1 ? '' : 's'}, ${audits} audit row${audits === 1 ? '' : 's'}`,
    detail: credits === 0
      ? { verdict: 'The tool was entered and refused.', note: 'The attempt is on the ledger and no credit was written.' }
      : { verdict: 'The counts for this key, read from the tables.' },
  }
}

/**
 * A credit a person has still to decide. The tour's proposal chapter describes
 * that decision (investigation/InvestigationSteps.tsx), so it stays away from
 * a decided credit and from the Lab 4 check's probe, which nobody on the desk
 * decides.
 */
export function awaitsDecision(review: OperatorReview | null | undefined): boolean {
  return review?.humanState === 'confirmation_required' && !review.policyCheckProbe
}

/** The three words of the execution action, quoted by the lab guide and the deck. */
export const EXECUTE_LABEL = 'Execute'
export const EXECUTE_AGAIN_LABEL = 'Execute again'
export const REPLAY_LABEL = 'Replay with the same key'
export const REPLAYED_TAG = 'Replayed, no new row'

const REQUEST_PATHS: Record<OperatorExecutionResult['rail'], string> = {
  'gateway-mcp': 'AgentCore Gateway',
  'in-process': 'In process, without the Gateway',
  refused: 'Not sent: the desk refused it',
}

/**
 * The path the last request took: this session's execute response, else the
 * attempt stored on the review. Never the audit row's caller, which is absent
 * whenever Cedar denied, because a denied call writes no row.
 */
export function requestPath(
  execution: OperatorExecutionResult | null,
  stored: OperatorExecutionState | null,
): string {
  const rail = execution?.rail ?? stored?.lastAttempt?.rail
  if (rail) return REQUEST_PATHS[rail] ?? rail
  return stored ? 'Not recorded' : 'Not run yet'
}

const rows = (count: number, table: string) => `${count} ${table} row${count === 1 ? '' : 's'}`

/** What the two tables hold for the write key, as counted. Unread is never zero. */
export function rowCountLine(record: ExecutionRecord | null): string {
  if (!record) return 'The tables were not read, so no count is claimed.'
  if (!record.readable) return 'The tables could not be read, so no count is claimed.'
  const counted = `${rows(record.creditRows, 'store_credits')} and ${rows(record.auditRows, 'tool_audit')} for this key`
  return record.auditRows > record.appliedAuditRows
    ? `${counted}, ${record.appliedAuditRows} of them applied`
    : counted
}

/** A replay's counts, from the response: earlier failed attempts keep audit rows of their own. */
export function replayCountLine(record: ExecutionRecord): string {
  const credits = rows(record.creditRows, 'store_credits')
  if (record.auditRows === record.appliedAuditRows) {
    return `Still ${credits} and ${rows(record.auditRows, 'tool_audit')} for this key.`
  }
  const applied = `${record.appliedAuditRows} applied tool_audit row${record.appliedAuditRows === 1 ? '' : 's'}`
  return `Still ${credits} and ${applied} for this key, with ${rows(record.auditRows, 'tool_audit')} in all, counting earlier attempts.`
}

export interface DenialFacts {
  review: OperatorReview
  record: ExecutionRecord | null
  /** The signed-in reader is the person who approved. */
  readerApproved: boolean
  decider: string
  /** Execute again is on offer: approved, and no credit on record. */
  retryOffered: boolean
}

/** What a Cedar DENY left: the approval, the refusal, the tables, and when to retry. */
export function denialLine({ review, record, readerApproved, decider, retryOffered }: DenialFacts): string {
  const lines: string[] = []
  if (review.humanState === 'confirmed' && !review.policyCheckProbe) {
    if (readerApproved) lines.push('Your approval is saved.')
    else lines.push(review.decidedByName ? `${decider}'s approval is saved.` : 'The approval is saved.')
  }
  lines.push('AgentCore Policy blocked this attempt before the tool ran.')
  if (!record?.readable) lines.push('The database record could not be verified.')
  else if (record.creditRows === 0) lines.push('No credit was written.')
  else lines.push('The recorded rows for this key are in the decision record.')
  if (retryOffered) lines.push(`Review the policy before you select ${EXECUTE_AGAIN_LABEL}.`)
  return lines.join(' ')
}
