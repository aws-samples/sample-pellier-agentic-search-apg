/**
 * The sequence behind the decision record: who approved, then each terminal
 * attempt in the order it happened. A first Execute that Cedar denied stays
 * on the page after the Execute that was allowed, and a Replay says it applied
 * nothing. This is the desk's record of the Gateway's answers, kept on the
 * review (`approvals.attempts`). It is not proof: tool_audit and store_credits
 * stay the evidence of what ran and what was paid.
 */
import React from 'react'
import { useBuilderView } from '../../components/turn'
import type { AttemptEntry, OperatorReview } from '../../services/operator'

const UTC_MINUTE: Intl.DateTimeFormatOptions = {
  dateStyle: 'medium',
  timeStyle: 'short',
  timeZone: 'UTC',
}

/** UTC to the minute, labelled, as the policy time is. Null for a time that does not parse. */
export function attemptTime(iso: string | null | undefined): string | null {
  if (!iso) return null
  const parsed = new Date(iso)
  return Number.isNaN(parsed.getTime())
    ? null
    : `${parsed.toLocaleString('en-US', UTC_MINUTE)} UTC`
}

/** What an attempt did, in words that do not lean on color. */
export function attemptResult(entry: AttemptEntry): string {
  if (entry.outcome === 'refused') return 'refused by the desk, nothing sent'
  if (entry.outcome === 'failed') return 'no answer came back'
  if (entry.outcome === 'denied') return 'Cedar DENY, nothing written'
  if (entry.outcome === 'allowed') {
    if (entry.replay) return 'same key, nothing applied'
    if (entry.rail === 'in-process') return 'ran in process'
    return entry.creditId ? `ALLOW, credit #${entry.creditId}` : 'ALLOW, the tool ran'
  }
  return 'no answer stored'
}

/** Execute for the first run, Execute again for a later one, Replay for a same-key replay. */
export function attemptVerbs(attempts: ReadonlyArray<AttemptEntry>): string[] {
  let ran = false
  return attempts.map(entry => {
    if (entry.replay) return 'Replay'
    const verb = ran ? 'Execute again' : 'Execute'
    ran = true
    return verb
  })
}

interface Props {
  review: OperatorReview
  attempts: ReadonlyArray<AttemptEntry>
  /** The approver as the desk names them, already presented. */
  decider: string
}

const AttemptHistory: React.FC<Props> = ({ review, attempts, decider }) => {
  const [builder] = useBuilderView()
  if (attempts.length === 0) return null
  const verbs = attemptVerbs(attempts)
  const approvedAt = attemptTime(review.decidedAt)
  const turn = review.execution?.executionTurnId
  return (
    <section className="op-history" aria-labelledby="op-history-title" data-testid="operator-attempt-history">
      <h3 id="op-history-title" className="op-history-title">What the desk recorded</h3>
      <p className="op-history-note">
        The desk&apos;s record of the Gateway&apos;s answers, in order. tool_audit and store_credits stay the proof.
      </p>
      <ol className="op-history-list">
        {review.humanState === 'confirmed' ? (
          <li className="op-history-item" data-kind="approved">
            <span className="op-history-what"><strong>Approved</strong> by {decider || 'staff'}</span>
            {approvedAt ? <time className="op-history-time" dateTime={review.decidedAt ?? undefined}>{approvedAt}</time> : null}
          </li>
        ) : null}
        {attempts.map((entry, index) => {
          const at = attemptTime(entry.at)
          return (
            <li key={`${entry.at}-${index}`} className="op-history-item" data-kind={entry.outcome} data-replay={entry.replay ? 'true' : undefined}>
              <span className="op-history-what"><strong>{verbs[index]}</strong> {attemptResult(entry)}</span>
              {at ? <time className="op-history-time" dateTime={entry.at}>{at}</time> : null}
              {builder && entry.policyDigest ? (
                <code className="op-history-builder" data-testid="operator-attempt-builder">
                  {entry.engineMode ? `${entry.engineMode} ` : ''}{entry.policyDigest.slice(0, 19)}
                </code>
              ) : null}
            </li>
          )
        })}
      </ol>
      {builder && turn ? <p className="op-history-turn" data-testid="operator-attempt-turn">Execution turn <code>{turn}</code></p> : null}
    </section>
  )
}

export default AttemptHistory
