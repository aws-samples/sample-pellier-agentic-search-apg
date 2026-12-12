/**
 * The decision record: Human review, Cedar policy and Aurora, side by side
 * and independent, then the evidence behind them.
 *
 * Three rows because there are three separate questions. A person agreeing is
 * not an authorization, and an authorization is not a row. Each value comes
 * from its own source: the review's decision, the Gateway's stored answer or
 * this session's execute response, and the rows counted from the tables.
 * Everything else a builder needs to check by hand (write key, execution turn,
 * request path, row counts, applied-versus-total audit rows) sits behind
 * "Inspect the evidence".
 */
import { closeOnEscape } from './closeOnEscape'
import { ChevronRight, Database, Fingerprint, ShieldCheck, User } from 'lucide-react'
import React from 'react'
import type { ExecutionRecord, OperatorExecutionResult, OperatorReview } from '../../services/operator'
import { shortDate } from '../surfaces/ClientBook'
import AttemptHistory from './AttemptHistory'
import ClientAvatar from './ClientAvatar'
import { requestPath, rowCountLine, type Check } from './creditChecks'
import CopyValue from './CopyValue'

const ROW_ICONS = { approval: User, policy: ShieldCheck, recorded: Database } as const

interface RowProps {
  check: Check
  portrait: string | null
  decider: string
  showDetail: boolean
}

const CheckRow: React.FC<RowProps> = ({ check, portrait, decider, showDetail }) => {
  const Icon = ROW_ICONS[check.key]
  return (
    <li className="op-check" data-check={check.key} data-tone={check.tone}>
      <Icon className="op-check-icon" size={16} strokeWidth={1.6} aria-hidden />
      <span className="op-check-label">{check.label}</span>
      <span className="op-check-value">
        {portrait ? <ClientAvatar personaId={portrait} name={decider} /> : null}
        {check.pulse ? <span className="tn-dot tn-dot-sm" aria-hidden="true" /> : null}
        <span className="op-check-tag">{check.tag}</span>
      </span>
      {showDetail ? (
        <span className="op-check-detail">
          <span className="op-check-verdict">{check.detail.verdict}</span>
          {check.detail.caveat ? <span className="op-check-caveat" data-testid="operator-check-caveat">{check.detail.caveat}</span> : null}
          {check.detail.note ? <span className="op-check-note">{check.detail.note}</span> : null}
        </span>
      ) : null}
    </li>
  )
}

interface EvidenceProps {
  review: OperatorReview
  record: ExecutionRecord | null
  execution: OperatorExecutionResult | null
  writeKey: string
  replayed: boolean
}

/** The ids the two tables hold for the key, when they were read. */
function rowIds(record: ExecutionRecord | null): string | null {
  if (!record?.readable) return null
  const parts = [
    record.creditIds.length > 0 ? `store_credits ${record.creditIds.map(id => `#${id}`).join(', ')}` : null,
    record.appliedAuditIds.length > 0 ? `tool_audit ${record.appliedAuditIds.map(id => `#${id}`).join(', ')} applied` : null,
  ].filter(Boolean)
  return parts.length > 0 ? parts.join('; ') : null
}

const Evidence: React.FC<EvidenceProps> = ({ review, record, execution, writeKey, replayed }) => {
  const stored = review.execution
  const attempt = stored?.lastAttempt
  const turn = execution?.executionTurnId ?? stored?.executionTurnId
  const ids = rowIds(record)
  return (
    <section className="op-evidence" data-testid="operator-review-receipt" data-replayed={replayed ? 'true' : undefined}>
      <details className="op-evidence-details" data-testid="operator-review-receipt-details" onKeyDown={closeOnEscape}>
        <summary className="op-evidence-summary">
          <Fingerprint size={16} strokeWidth={1.6} aria-hidden />
          <span>{replayed ? 'Same key, no new rows' : 'Inspect the evidence'}</span>
          <ChevronRight size={14} strokeWidth={2} className="op-evidence-chev" aria-hidden />
        </summary>
        <dl className="op-key">
          <div data-testid="operator-review-request-path">
            <dt>Request path</dt>
            <dd className="op-key-prose">{requestPath(execution, stored)}</dd>
          </div>
          {attempt ? (
            <div data-testid="operator-review-last-attempt">
              <dt>Last attempt</dt>
              <dd className="op-key-prose">{attempt.label}, {shortDate(attempt.at)} (stored)</dd>
            </div>
          ) : null}
          <div><dt>Write key</dt><dd><CopyValue value={writeKey} noun="write key" /></dd></div>
          {turn ? <div><dt>Execution turn</dt><dd>{turn}</dd></div> : null}
          <div data-testid="operator-review-rows">
            <dt>Database rows</dt>
            <dd className="op-key-prose">{rowCountLine(record)}</dd>
          </div>
          {ids ? <div data-testid="operator-review-row-ids"><dt>Row IDs</dt><dd>{ids}</dd></div> : null}
          {attempt?.policyDigest ? <div><dt>Policy set</dt><dd>{attempt.policyDigest.slice(0, 19)}</dd></div> : null}
        </dl>
      </details>
    </section>
  )
}

interface Props {
  checks: Check[]
  review: OperatorReview
  record: ExecutionRecord | null
  execution: OperatorExecutionResult | null
  attempted: boolean
  writeKey: string
  replayed: boolean
  decider: string
  decidedPortrait: string | null
  compact: boolean
}

const DecisionRecord: React.FC<Props> = props => {
  const { checks, review, record, execution, attempted, writeKey, replayed, decider, decidedPortrait, compact } = props
  const creditId = record?.readable && record.creditRows > 0 ? record.creditIds[0] : null
  const Heading = compact ? 'h3' : 'h2'
  return (
    <div className="op-ledger" data-testid="operator-decision-record">
      <div className="op-ledger-head">
        <Heading className="op-ledger-title">Decision record</Heading>
        {creditId ? <span className="op-ledger-credit" data-testid="operator-credit-id">Credit #{creditId}</span> : null}
      </div>
      <ol className="op-checks" data-testid="operator-credit-checks">
        {checks.map(check => (
          <CheckRow
            key={check.key}
            check={check}
            portrait={check.key === 'approval' && review.humanState !== 'confirmation_required' ? decidedPortrait : null}
            decider={decider}
            showDetail={check.tone !== 'pending' || attempted}
          />
        ))}
      </ol>
      {!compact && attempted ? <AttemptHistory review={review} attempts={review.execution?.attempts ?? []} decider={decider} /> : null}
      {!compact && attempted ? (
        <Evidence review={review} record={record} execution={execution} writeKey={writeKey} replayed={replayed} />
      ) : null}
    </div>
  )
}

export default DecisionRecord
