/**
 * The investigation column: the graph's steps as they stream, the brief, and
 * the proposed credit with its three checks.
 *
 * Built from the same status, step and tag components as Ask Pellier, so the
 * Investigator and the Advisor read exactly as the shopper's agents do. The
 * findings are computed by the backend from the real tool results; the brief
 * is the Investigator's own words, labelled as such.
 */
import React from 'react'
import { StatusLine, StepList, useBuilderView } from '../../components/turn'
import type { ReviewController } from '../hooks/useReview'
import type { InvestigationState, InvestigationPhase } from '../hooks/useInvestigation'
import type { TurnStatus } from '../../components/turn/turnTypes'
import { useTourChapter } from '../../components/tourChapters'
import ProposedCreditCard, { awaitsDecision } from '../components/ProposedCreditCard'

interface Props {
  investigation: InvestigationState & { status: TurnStatus | null }
  /** The review the Advisor opened, once it exists. */
  review: ReviewController | null
  onStart: () => void
  /** True while the record already shows a credit review, so Investigate is a second run. */
  hasOpenReview: boolean
}

/**
 * The status line once a person has decided. The investigation's own status is
 * fixed when the Advisor finishes ("Waiting for approval"); after Nadia approves
 * or declines, the live review is the truth, so say what she decided.
 */
export function decidedStatus(
  status: TurnStatus | null,
  review: ReviewController | null,
  proposalWasPending: boolean,
): TurnStatus | null {
  const decision = review?.detail?.review.humanState
  if (!status || status.state !== 'done' || !proposalWasPending) return status
  if (!decision || decision === 'confirmation_required') return status
  return { label: decision === 'declined' ? 'Declined' : 'Approved', state: 'done' }
}

function phaseLabel(phase: InvestigationPhase, hasOpenReview: boolean): string {
  if (phase === 'running') return 'Investigating'
  if (hasOpenReview) return 'Investigate again'
  return 'Investigate'
}

const InvestigationSteps: React.FC<Props> = ({ investigation, review, onStart, hasOpenReview }) => {
  const [builderView] = useBuilderView()
  const { phase, steps, answer, status, error } = investigation
  const live = phase === 'running'
  // The tour's proposal chapter describes the brief and the decision together,
  // so it waits for an investigation to finish here with a credit still to
  // decide, and stands down the moment the visitor presses Approve or Decline.
  useTourChapter('proposal', phase === 'done' && !review?.busy && awaitsDecision(review?.detail?.review))
  const shown = decidedStatus(status, review, answer?.proposal?.status === 'pending')

  return (
    <section className="op-investigation" aria-labelledby="op-investigation-title" data-phase={phase} data-testid="operator-investigation">
      <div className="op-investigation-head">
        <div>
          <p className="op-eyebrow">Investigation</p>
          <h2 id="op-investigation-title" className="op-h2">Investigator, then Advisor</h2>
        </div>
        <button
          type="button"
          className="op-button"
          onClick={onStart}
          disabled={live}
          data-testid="operator-investigate"
        >
          {phaseLabel(phase, hasOpenReview)}
        </button>
      </div>

      {phase === 'idle' ? (
        <p className="op-note">
          The Investigator reads the orders, the tickets, the store credits and the return policy.
          The Advisor proposes one store credit for the returns no review covers yet, and opens one
          review. Then it stops.
        </p>
      ) : null}

      {shown ? <StatusLine label={shown.label} state={shown.state} className="op-status" /> : null}
      <StepList steps={steps} live={live} builderView={builderView} folded={phase === 'done'} summary={`How the desk investigated, ${steps.length} ${steps.length === 1 ? 'step' : 'steps'}`} />

      {answer && (answer.investigation.facts.length > 0 || answer.investigation.missing.length > 0) ? (
        <div className="op-brief" data-testid="operator-brief">
          <p className="op-eyebrow">What the records show</p>
          <ul>
            {answer.investigation.facts.map(fact => <li key={fact}>{fact}</li>)}
          </ul>
          {answer.investigation.missing.length > 0 ? (
            <>
              <p className="op-eyebrow">What is missing</p>
              <ul>
                {answer.investigation.missing.map(gap => <li key={gap}>{gap}</li>)}
              </ul>
            </>
          ) : null}
        </div>
      ) : null}

      {phase === 'stopped' ? (
        <p className="op-note" role="status" data-testid="operator-investigation-stopped">
          The investigation was stopped. Nothing was proposed.
        </p>
      ) : null}

      {phase === 'failed' ? (
        <p className="op-error" role="status" data-testid="operator-investigation-error">
          {error === 'investigation_timeout'
            ? 'The investigation ran out of time (investigation_timeout). Nothing was proposed; try again.'
            : `The investigation did not complete${error ? ` (${error})` : ''}. Nothing was proposed; try again.`}
        </p>
      ) : null}

      {review?.error ? (
        <p className="op-error" role="alert" data-testid="operator-investigation-review-error">
          {review.detail
            ? 'The review could not be read again, so this credit may be out of date.'
            : 'The review for this client could not be read.'}{' '}
          <button type="button" className="op-button op-button-quiet" onClick={() => void review.reload()}>Try again</button>
        </p>
      ) : null}
      {review?.detail ? <ProposedCreditCard controller={review} compact /> : null}
    </section>
  )
}

export default InvestigationSteps
