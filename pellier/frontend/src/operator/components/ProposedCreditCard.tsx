/**
 * The proposed store credit, its three checks, and the decisions a person takes.
 *
 * The three checks answer three separate questions, and none of them answers
 * another:
 *
 *   Approval   did a person agree to exactly this credit?
 *   Policy     did AgentCore Policy permit the action?
 *   Recorded   what do the two tables hold for this write key?
 *
 * Every value comes from the API: the decision from the review row, the
 * policy verdict from the execute response or, after a reload, the answer the
 * Gateway gave the desk as stored on the review, and the counts from
 * `store_credits` and `tool_audit`, read from the tables.
 * A person saying yes is not an authorization, and an authorization is not a
 * row.
 */
import { CheckCircle2, CircleX, LoaderCircle } from 'lucide-react'
import React from 'react'
import { StatusTag, type TagTone } from '../../components/turn'
import { useOptionalAuth } from '../../contexts/AuthContext'
import type {
  ActionAssurance, ExecutionRecord, OperatorExecutionResult, OperatorExecutionState, OperatorReview,
} from '../../services/operator'
import type { ReviewController } from '../hooks/useReview'
import { WAITING_TAG } from '../vocabulary'
import ClientAvatar from './ClientAvatar'
import CopyValue from './CopyValue'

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
const STAFF_PORTRAIT = 'nadia'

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

interface Check {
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

function approvalCheck(review: OperatorReview, decider: string, approver: string | null): Check {
  if (review.policyCheckProbe) {
    return {
      key: 'approval', label: 'Approval', tone: 'pending', tag: 'No person approved it',
      detail: splitDetail(`${POLICY_CHECK_PROBE_LINE}. It exists to send one over-limit credit to Cedar.`),
    }
  }
  if (review.humanState === 'confirmed') {
    return {
      key: 'approval', label: 'Approval', tone: 'good', tag: `Approved by ${decider}`,
      detail: splitDetail('A person agreed to exactly this customer, amount and reason. Changed terms would need a new approval.'),
    }
  }
  if (review.humanState === 'declined') {
    return {
      key: 'approval', label: 'Approval', tone: 'blocked', tag: `Declined by ${decider}`,
      detail: splitDetail('A person refused. Nothing was submitted anywhere.'),
    }
  }
  return {
    key: 'approval', label: 'Approval', tone: 'pending', tag: approver ? `Waiting for ${approver}` : WAITING_TAG, pulse: true,
    detail: splitDetail('The Advisor proposed this credit and stopped. Nothing changes until a person approves it.'),
  }
}

function policyCheck(review: OperatorReview, attempted: boolean): Check {
  const { policy } = review.assurance
  if (attempted && policy === 'PENDING' && review.execution?.lastAttempt?.outcome === 'started') {
    return { key: 'policy', label: 'Policy', tone: 'pending', tag: 'No answer yet',
             detail: gatewayDetail(review.execution.notes.policy ?? 'The call was sent and no answer is stored yet.') }
  }
  if (!attempted || policy === 'PENDING') {
    return { key: 'policy', label: 'Policy', tone: 'pending', tag: 'Not evaluated yet',
             detail: splitDetail('Cedar is asked only when the approved credit is executed through the Gateway.') }
  }
  if (policy === 'ALLOW') {
    return { key: 'policy', label: 'Policy', tone: 'good', tag: 'ALLOW',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'AgentCore Policy evaluated the action and permitted it.') }
  }
  if (policy === 'DENY') {
    return { key: 'policy', label: 'Policy', tone: 'blocked', tag: 'DENY',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'AgentCore Policy refused the action. The tool was never entered.') }
  }
  if (policy === 'NOT_RECORDED') {
    return { key: 'policy', label: 'Policy', tone: 'pending', tag: 'Not stored',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'No answer from the Gateway is stored for this attempt.') }
  }
  if (policy === 'NOT_EVALUATED') {
    return { key: 'policy', label: 'Policy', tone: 'pending', tag: 'Not evaluated',
             detail: gatewayDetail(review.execution?.notes.policy ?? 'This execution ran in process, so no policy engine was asked.') }
  }
  return { key: 'policy', label: 'Policy', tone: 'blocked', tag: 'Not readable',
           detail: gatewayDetail(review.execution?.notes.policy ?? 'The engine was asked and its decision could not be read. This is not an ALLOW.') }
}

/** The call failed in transit and the tables show nothing: the Gateway call may have committed. */
const OUTCOME_UNVERIFIED: Check = {
  key: 'recorded', label: 'Recorded', tone: 'pending', tag: 'Outcome unverified',
  detail: { verdict: 'No store_credits row and no tool_audit row for this key.' },
}

function recordedCheck(
  record: ExecutionRecord | null, attempted: boolean, axes: ActionAssurance,
): Check {
  const { policy, aurora } = axes
  if (!attempted || !record) {
    const unverified = attempted && aurora === 'OUTCOME_UNKNOWN'
    return { key: 'recorded', label: 'Recorded', tone: 'pending',
             tag: unverified ? OUTCOME_UNVERIFIED.tag : 'Nothing written',
             detail: splitDetail('An executed credit leaves exactly one store_credits row and one tool_audit row for its key.') }
  }
  if (!record.readable) {
    return { key: 'recorded', label: 'Recorded', tone: 'pending', tag: 'Not readable',
             detail: splitDetail('The tables could not be read, so no count is claimed.') }
  }
  const credits = record.creditRows
  const audits = record.auditRows
  const applied = record.appliedAuditRows
  // A call that failed or was refused before the credit leaves its own audit row.
  const attempts = audits - applied
  if (credits === 1 && applied === 1) {
    return {
      key: 'recorded', label: 'Recorded', tone: 'good', tag: 'Recorded once',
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
      key: 'recorded', label: 'Recorded', tone: 'pending', tag: 'Receipt missing',
      detail: {
        verdict: `Credit #${record.creditIds[0]} is in Aurora. We couldn't find a matching execution receipt for this key.`,
      },
    }
  }
  if (credits === 0 && audits === 0) {
    if (aurora === 'OUTCOME_UNKNOWN') return OUTCOME_UNVERIFIED
    return {
      key: 'recorded', label: 'Recorded', tone: 'blocked', tag: 'Not written',
      detail: policy === 'DENY'
        ? { verdict: 'No store_credits row and no tool_audit row for this key.', note: 'The tool was never entered.' }
        : { verdict: 'No store_credits row and no tool_audit row for this key.' },
    }
  }
  return {
    key: 'recorded', label: 'Recorded', tone: credits === 1 ? 'good' : 'blocked',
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
function replayCountLine(record: ExecutionRecord): string {
  const credits = rows(record.creditRows, 'store_credits')
  if (record.auditRows === record.appliedAuditRows) {
    return `Still ${credits} and ${rows(record.auditRows, 'tool_audit')} for this key.`
  }
  const applied = `${record.appliedAuditRows} applied tool_audit row${record.appliedAuditRows === 1 ? '' : 's'}`
  return `Still ${credits} and ${applied} for this key, with ${rows(record.auditRows, 'tool_audit')} in all, counting earlier attempts.`
}

interface DenialFacts {
  review: OperatorReview
  record: ExecutionRecord | null
  /** The signed-in reader is the person who approved. */
  readerApproved: boolean
  decider: string
  /** Execute again is on offer: approved, and no credit on record. */
  retryOffered: boolean
}

/** What a Cedar DENY left: the approval, the refusal, the tables, and when to retry. */
function denialLine({ review, record, readerApproved, decider, retryOffered }: DenialFacts): string {
  const lines: string[] = []
  if (review.humanState === 'confirmed' && !review.policyCheckProbe) {
    if (readerApproved) lines.push('Your approval is saved.')
    else lines.push(review.decidedByName ? `${decider}'s approval is saved.` : 'The approval is saved.')
  }
  lines.push('AgentCore Policy blocked this attempt before the tool ran.')
  if (!record?.readable) lines.push('The database record could not be verified.')
  else if (record.creditRows === 0) lines.push('No credit was written.')
  else lines.push('The recorded rows for this key are shown above.')
  if (retryOffered) lines.push(`Review the policy before you select ${EXECUTE_AGAIN_LABEL}.`)
  return lines.join(' ')
}

interface Props {
  controller: ReviewController
  /** The items the credit covers, when the record has them to show. */
  items?: string[]
  /** `compact` for the investigation column; the review record shows every line. */
  compact?: boolean
}

const ProposedCreditCard: React.FC<Props> = ({ controller, items, compact = false }) => {
  const { detail, busy, execution, attempts, decisionError, decisionErrorMissing, approve, decline, execute } = controller
  const auth = useOptionalAuth()
  const signedIn = auth?.isAuthenticated ? auth.user : null
  const approver = signedIn ? presentIdentity(signedIn.username || signedIn.givenName || signedIn.email) : null
  const cardRef = React.useRef<HTMLElement>(null)
  const actionsRef = React.useRef<HTMLDivElement>(null)
  const decided = React.useRef(false)
  // A decision removes or replaces the button that held focus. Once the record
  // settles, keyboard focus goes to the next action, or to the card.
  React.useEffect(() => {
    if (busy) {
      decided.current = true
      return
    }
    if (!decided.current) return
    const focused = document.activeElement
    if (focused && focused !== document.body) return
    const next = actionsRef.current?.querySelector<HTMLButtonElement>('button:not([disabled])')
    ;(next ?? cardRef.current)?.focus()
    decided.current = false
  }, [busy, detail])
  if (!detail) return null
  const { review, record: storedRecord } = detail
  const record = execution?.record ?? storedRecord
  const attempted = Boolean(execution || review.execution)
  const axes = execution ? execution.assurance : review.assurance
  // The decider the review recorded, the same for every staff member reading it.
  const decider = presentIdentity(review.decidedByName)
  const checks: Check[] = [
    approvalCheck(review, decider, approver),
    policyCheck({ ...review, assurance: axes }, attempted),
    recordedCheck(record, attempted, axes),
  ]
  const pending = review.humanState === 'confirmation_required'
  // The Lab 4 check's probe is probe data: the desk never executes it.
  const approved = review.humanState === 'confirmed' && !review.policyCheckProbe
  const executed = Boolean(record && record.readable && record.creditRows === 1)
  const replayed = Boolean(attempted && record?.readable && executed && execution?.result?.idempotent_replay)
  const writeKey = execution?.idempotencyKey ?? review.execution?.idempotencyKey
    ?? `operator-review:${review.reviewId}:${review.actionHash.slice(0, 32)}`
  const named = items ?? review.recommendation.items ?? []
  const deciderPortrait = !review.policyCheckProbe && (review.decidedByName || '').toLowerCase() === STAFF_PORTRAIT
    ? STAFF_PORTRAIT : null
  // The verified subjects, not display names, say whether this reader approved.
  const readerApproved = Boolean(signedIn?.sub && review.decidedBy && signedIn.sub === review.decidedBy)
  const denied = attempted && axes.policy === 'DENY'

  return (
    <section ref={cardRef} tabIndex={-1} className="op-credit" data-state={review.humanState} data-testid="operator-proposed-credit">
      <header className="op-credit-head">
        <p className="op-eyebrow">Proposed store credit</p>
        <p className="op-credit-amount" data-testid="operator-credit-amount">${review.amount}</p>
        <p className="op-credit-reason">{review.reason}</p>
        {named.length > 0 ? (
          <p className="op-credit-items">For {named.join(' and ')}, for {review.customerName}.</p>
        ) : null}
      </header>

      <ol className="op-checks" data-testid="operator-credit-checks">
        {checks.map(check => (
          <li key={check.key} className="op-check" data-check={check.key} data-tone={check.tone}>
            <span className="op-check-label">{check.label}</span>
            <span className="op-check-tag">
              {check.key === 'approval' && deciderPortrait && review.humanState !== 'confirmation_required' ? (
                <ClientAvatar personaId={deciderPortrait} name={decider} />
              ) : null}
              <StatusTag tone={check.tone} pulse={check.pulse}>{check.tag}</StatusTag>
            </span>
            {!compact || check.tone !== 'pending' ? (
              <span className="op-check-detail">
                <span className="op-check-verdict">{check.detail.verdict}</span>
                {check.detail.caveat ? <span className="op-check-caveat" data-testid="operator-check-caveat">{check.detail.caveat}</span> : null}
                {check.detail.note ? <span className="op-check-note">{check.detail.note}</span> : null}
              </span>
            ) : null}
          </li>
        ))}
      </ol>

      <div role="status" aria-live="polite" data-testid="operator-credit-announce">
        {replayed ? (
          <p className="op-note op-note-good op-note-replay" data-testid="operator-credit-replayed">
            <CheckCircle2 size={16} aria-hidden />
            <StatusTag tone="good">{REPLAYED_TAG}</StatusTag>
            <span>
              This run found credit #{record?.creditIds[0]} already recorded for this key and wrote nothing.{' '}
              {record ? replayCountLine(record) : null}
            </span>
          </p>
        ) : null}
        {denied ? (
          // One line per attempt: a second denial is a new node, so the region announces it.
          <p key={attempts} className="op-note op-note-blocked" data-testid="operator-credit-denied">
            <CircleX size={14} aria-hidden />
            {denialLine({ review, record, readerApproved, decider, retryOffered: approved && !executed })}
          </p>
        ) : null}

        {busy ? (
          <p className="op-live" data-testid="operator-credit-live">
            <LoaderCircle className="op-live-icon" aria-hidden />
            {busy === 'approving' ? 'Recording the approval' : busy === 'declining' ? 'Recording the decision' : 'Executing the approved credit'}
          </p>
        ) : null}
        {attempted && record?.readable && executed && !replayed ? (
          <p className="op-note op-note-good" data-testid="operator-credit-recorded">
            <CheckCircle2 size={14} aria-hidden />
            Credit #{record.creditIds[0]} recorded for {review.customerName}.
          </p>
        ) : null}
      </div>

      <div ref={actionsRef} className="op-credit-actions" data-tour={pending ? 'credit-decision' : undefined}>
        {pending ? (
          <>
            <button type="button" className="op-button" onClick={() => void approve()} disabled={Boolean(busy)} data-testid="operator-review-confirm">
              Approve
            </button>
            <button type="button" className="op-button op-button-quiet" onClick={() => void decline()} disabled={Boolean(busy)} data-testid="operator-review-decline">
              Decline
            </button>
          </>
        ) : null}
        {approved && !executed ? (
          <button type="button" className="op-button" onClick={() => void execute()} disabled={Boolean(busy)} data-testid="operator-review-execute">
            {attempted ? EXECUTE_AGAIN_LABEL : EXECUTE_LABEL}
          </button>
        ) : null}
        {approved && executed ? (
          <button type="button" className="op-button op-button-quiet" onClick={() => void execute()} disabled={Boolean(busy)} data-testid="operator-review-retry">
            {REPLAY_LABEL}
          </button>
        ) : null}
      </div>

      {approved && !attempted ? (
        <p className="op-note">A person approved these terms. Executing asks whether the system may carry them out.</p>
      ) : null}
      {!compact ? (
        <dl className="op-key">
          <div>
            <dt>Write key</dt>
            <dd><CopyValue value={writeKey} noun="write key" /></dd>
          </div>
          <div data-testid="operator-credit-request-path">
            <dt>Request path</dt>
            <dd>{requestPath(execution, review.execution)}</dd>
          </div>
        </dl>
      ) : null}
      {decisionError ? (
        <p className="op-error" role="alert" data-testid="operator-review-decision-error">
          {describeDecisionError(decisionError, decisionErrorMissing)}
        </p>
      ) : null}
    </section>
  )
}

export default ProposedCreditCard
