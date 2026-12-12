/**
 * The proposed store credit: the amount, where it stands, the one next
 * action, and beside it the decision record.
 *
 * The panel states one thing at a time and the decision record keeps three
 * questions apart: did a person agree, did AgentCore Policy permit the call,
 * and what do the two tables hold for the write key. Every value comes from
 * the API: the decision from the review row, the policy verdict from the
 * execute response or, after a reload, the answer the Gateway gave the desk
 * as stored on the review, and the counts from `store_credits` and
 * `tool_audit`, read from the tables. The panel's headline is resolved by
 * `creditStatus` from those rows, never from a click.
 */
import {
  ArrowRight, Ban, CheckCircle2, CircleAlert, CircleX, Clock, LoaderCircle, ReceiptText, RotateCcw, Wallet,
} from 'lucide-react'
import React from 'react'
import { StatusTag } from '../../components/turn'
import { useOptionalAuth } from '../../contexts/AuthContext'
import type { ReviewController } from '../hooks/useReview'
import {
  approvalCheck, denialLine, describeDecisionError, EXECUTE_AGAIN_LABEL, EXECUTE_LABEL, policyCheck,
  presentIdentity, recordedCheck, replayCountLine, REPLAY_LABEL, REPLAYED_TAG, STAFF_PORTRAIT,
} from './creditChecks'
import { creditStatus, type CreditStatus, type StatusKind } from './creditStatus'
import DecisionRecord from './DecisionRecord'

export {
  awaitsDecision, describeDecisionError, EXECUTE_AGAIN_LABEL, EXECUTE_LABEL, gatewayDetail,
  POLICY_CHECK_PROBE_LINE, presentIdentity, requestPath, REPLAY_LABEL, REPLAYED_TAG, rowCountLine, splitDetail,
} from './creditChecks'
export type { CheckDetail } from './creditChecks'

const TITLE_ICONS: Record<StatusKind, typeof Clock> = {
  waiting: Clock, approved: Clock, 'in-flight': Clock,
  recorded: CheckCircle2, replayed: CheckCircle2,
  denied: Ban, declined: CircleX, 'not-paid': CircleX, duplicate: CircleX,
  'receipt-missing': CircleAlert, unverified: CircleAlert, unreadable: CircleAlert, refused: CircleAlert, probe: CircleAlert,
}

/** The amount as dollars and cents, the cents quieter: `100.00` -> `$100` + `.00`. */
const Amount: React.FC<{ value: string | null }> = ({ value }) => {
  if (!value) return <p className="op-credit-amount" data-testid="operator-credit-amount">No amount</p>
  const point = value.lastIndexOf('.')
  const whole = point === -1 ? value : value.slice(0, point)
  const cents = point === -1 ? '' : value.slice(point)
  return (
    <p className="op-credit-amount" data-testid="operator-credit-amount">
      <span>${whole}</span>
      <span className="op-credit-cents">{cents}</span>
    </p>
  )
}

interface StatusProps {
  status: CreditStatus
  controller: ReviewController
  denied: boolean
  replayed: boolean
  denialText: string
}

/** The announced region: the state's title, what it means, and the attempt in progress. */
const StatusBlock: React.FC<StatusProps> = ({ status, controller, denied, replayed, denialText }) => {
  const { busy, attempts, detail, execution } = controller
  const Icon = TITLE_ICONS[status.kind]
  const record = execution?.record ?? detail?.record ?? null
  const showBody = status.kind !== 'recorded' && status.kind !== 'replayed' && status.kind !== 'denied'
  return (
    <div role="status" aria-live="polite" data-testid="operator-credit-announce" className="op-credit-status">
      <p className="op-credit-title" data-tone={status.tone} data-testid="operator-credit-title">
        <Icon size={18} strokeWidth={1.7} aria-hidden />
        <span>{status.title}</span>
      </p>
      {showBody ? <p className="op-credit-body">{status.body}</p> : null}
      {replayed ? (
        <p className="op-credit-body op-note-replay" data-testid="operator-credit-replayed">
          <StatusTag tone="good">{REPLAYED_TAG}</StatusTag>
          <span>
            This run found credit #{record?.creditIds[0]} already recorded for this key and wrote nothing.{' '}
            {record ? replayCountLine(record) : null}
          </span>
        </p>
      ) : null}
      {status.kind === 'recorded' ? (
        <p className="op-credit-body" data-testid="operator-credit-recorded">
          Credit #{record?.creditIds[0]} recorded for {detail?.review.customerName}.
        </p>
      ) : null}
      {denied ? (
        // One line per attempt: a second denial is a new node, so the region announces it.
        <p key={attempts} className="op-credit-body" data-testid="operator-credit-denied">{denialText}</p>
      ) : null}
      {busy ? (
        <p className="op-live" data-testid="operator-credit-live">
          <LoaderCircle className="op-live-icon" aria-hidden />
          {busy === 'approving' ? 'Recording the approval' : busy === 'declining' ? 'Recording the decision' : 'Executing the approved credit'}
        </p>
      ) : null}
    </div>
  )
}

const Actions = React.forwardRef<HTMLDivElement, { status: CreditStatus; controller: ReviewController; pending: boolean }>(
  ({ status, controller, pending }, ref) => {
    const { busy, approve, decline, execute } = controller
    const off = Boolean(busy)
    return (
      <div ref={ref} className="op-credit-actions" data-tour={pending ? 'credit-decision' : undefined}>
        {status.action === 'decide' ? (
          <>
            <button type="button" className="op-button op-button-quiet" onClick={() => void decline()} disabled={off} data-testid="operator-review-decline">
              Decline
            </button>
            <button type="button" className="op-button" onClick={() => void approve()} disabled={off} data-testid="operator-review-confirm">
              Approve
              <ArrowRight size={16} aria-hidden />
            </button>
          </>
        ) : null}
        {status.action === 'execute' || status.action === 'execute-again' ? (
          <button type="button" className="op-button" onClick={() => void execute()} disabled={off} data-testid="operator-review-execute">
            {status.action === 'execute-again' ? EXECUTE_AGAIN_LABEL : EXECUTE_LABEL}
          </button>
        ) : null}
        {status.action === 'replay' ? (
          <button type="button" className="op-button" onClick={() => void execute()} disabled={off} data-testid="operator-review-retry">
            {REPLAY_LABEL}
            <RotateCcw size={15} aria-hidden />
          </button>
        ) : null}
      </div>
    )
  },
)
Actions.displayName = 'Actions'

/**
 * A decision removes or replaces the button that held focus, and the page rereads
 * the review after the call ends. Focus is placed when the call ends, and again
 * when the reread changes what is on screen, so it lands on the next valid action
 * (or the card when none is left) and never falls back to the page body.
 */
function useFocusAfterDecision(
  controller: ReviewController, cardRef: React.RefObject<HTMLElement | null>, actionsRef: React.RefObject<HTMLDivElement | null>,
) {
  const { busy, detail } = controller
  const phase = React.useRef<'idle' | 'busy' | 'rereading'>('idle')
  React.useEffect(() => {
    if (busy) {
      phase.current = 'busy'
      return
    }
    if (phase.current === 'idle') return
    const focused = document.activeElement
    if (!focused || focused === document.body) {
      const next = actionsRef.current?.querySelector<HTMLButtonElement>('button:not([disabled])')
      ;(next ?? cardRef.current)?.focus()
    }
    // The first run after the call ends precedes the reread; the next one follows it.
    phase.current = phase.current === 'busy' ? 'rereading' : 'idle'
  }, [busy, detail, cardRef, actionsRef])
}

interface Props {
  controller: ReviewController
  /** The items the credit covers, when the record has them to show. */
  items?: string[]
  /** `compact` for the investigation column; the review record shows the evidence too. */
  compact?: boolean
}

const ProposedCreditCard: React.FC<Props> = ({ controller, items, compact = false }) => {
  const { detail, execution, decisionError, decisionErrorMissing } = controller
  const auth = useOptionalAuth()
  const signedIn = auth?.isAuthenticated ? auth.user : null
  const cardRef = React.useRef<HTMLElement>(null)
  const actionsRef = React.useRef<HTMLDivElement>(null)
  useFocusAfterDecision(controller, cardRef, actionsRef)
  if (!detail) return null

  const { review, record: storedRecord } = detail
  const record = execution?.record ?? storedRecord
  const attempted = Boolean(execution || review.execution)
  const axes = execution ? execution.assurance : review.assurance
  const approver = signedIn ? presentIdentity(signedIn.username || signedIn.givenName || signedIn.email) : null
  // The decider the review recorded, the same for every staff member reading it.
  const decider = presentIdentity(review.decidedByName)
  const checks = [
    approvalCheck(review, decider, approver),
    policyCheck({ ...review, assurance: axes }, attempted),
    recordedCheck(record, attempted, axes),
  ]
  const status = creditStatus({ review, record, execution })
  const replayed = status.kind === 'replayed'
  const writeKey = execution?.idempotencyKey ?? review.execution?.idempotencyKey
    ?? `operator-review:${review.reviewId}:${review.actionHash.slice(0, 32)}`
  const named = items ?? review.recommendation.items ?? []
  const decidedPortrait = !review.policyCheckProbe && (review.decidedByName || '').toLowerCase() === STAFF_PORTRAIT
    ? STAFF_PORTRAIT : null
  // The verified subjects, not display names, say whether this reader approved.
  const readerApproved = Boolean(signedIn?.sub && review.decidedBy && signedIn.sub === review.decidedBy)
  const denied = attempted && axes.policy === 'DENY'
  const approved = review.humanState === 'confirmed' && !review.policyCheckProbe
  const denialText = denied
    ? denialLine({ review, record, readerApproved, decider, retryOffered: status.action === 'execute-again' && approved })
    : ''
  const CornerIcon = status.recorded ? Wallet : ReceiptText

  return (
    <section ref={cardRef} tabIndex={-1} className="op-credit" data-state={review.humanState} data-status={status.kind} data-testid="operator-proposed-credit">
      <div className="op-credit-panel">
        <header className="op-credit-head">
          <p className="op-credit-label">{status.label}</p>
          <CornerIcon size={20} strokeWidth={1.5} aria-hidden />
        </header>
        <Amount value={review.amount} />
        {review.reason ? <p className="op-credit-reason">{review.reason}</p> : null}
        <StatusBlock status={status} controller={controller} denied={denied} replayed={replayed} denialText={denialText} />
        <Actions ref={actionsRef} status={status} controller={controller} pending={review.humanState === 'confirmation_required'} />
        {decisionError ? (
          <p className="op-credit-error" role="alert" data-testid="operator-review-decision-error">
            {describeDecisionError(decisionError, decisionErrorMissing)}
          </p>
        ) : null}
      </div>
      {compact && named.length > 0 ? (
        <p className="op-credit-items">For {named.join(' and ')}, for {review.customerName}.</p>
      ) : null}
      <DecisionRecord
        checks={checks}
        review={review}
        record={record}
        execution={execution}
        attempted={attempted}
        writeKey={writeKey}
        replayed={replayed}
        decider={decider}
        decidedPortrait={decidedPortrait}
        compact={compact}
      />
    </section>
  )
}

export default ProposedCreditCard
