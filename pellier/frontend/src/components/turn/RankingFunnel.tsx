/**
 * "Filter, then rank": the requirements come first, ranking second.
 *
 * One horizontal bar reads left to right: the candidates, what each
 * requirement removed, what was kept, then the ranking that ordered the kept
 * pieces. The numbers are the payload's filter counts and nothing is
 * inferred. The bar is drawn in proportion only when the kept count and the
 * removals add up to the candidates, which the backend's one-pass counting
 * guarantees; otherwise the same numbers stand as separate counts with no
 * bar. The legend under the bar is the accessible form: the bar itself is a
 * picture, and status never rests on colour, since every segment is named
 * and counted in text.
 */
import { formatCount } from '../../utils/count'
import { funnelModel } from './rankingModel'
import type { RankingFilters } from './turnTypes'
import '../../styles/ranking-compare.css'

export interface RankingFunnelProps {
  filters: RankingFilters
  /** How many of the kept pieces the reranker looked at, when the receipt says. */
  rerankPool?: number | null
}

export default function RankingFunnel({ filters, rerankPool }: RankingFunnelProps) {
  const model = funnelModel(filters)
  const sentence =
    `${formatCount(model.total)} candidates` +
    model.steps.map(step => `, ${formatCount(step.count)} ${step.label}`).join('') +
    `, ${formatCount(model.kept)} kept, then ranked.`
  return (
    <figure className="rk-funnel" data-testid="ranking-funnel" data-sums={model.sums ? 'true' : 'false'}>
      <figcaption className="rk-funnel-title">Filter, then rank</figcaption>
      {model.sums ? (
        <div className="rk-funnel-bar" role="img" aria-label={sentence}>
          {model.steps.map(step => (
            <span
              key={step.key}
              className="rk-funnel-seg rk-funnel-removed"
              style={{ flexGrow: step.count }}
              data-testid="ranking-funnel-removed"
            />
          ))}
          <span className="rk-funnel-seg rk-funnel-kept" style={{ flexGrow: model.kept }} data-testid="ranking-funnel-kept" />
        </div>
      ) : null}
      <ol className="rk-funnel-legend">
        <li>
          <b className="rk-num">{formatCount(model.total)}</b> candidates
        </li>
        {model.steps.map(step => (
          <li key={step.key} data-testid="ranking-funnel-step">
            <span className="rk-funnel-minus" aria-hidden="true">
              −
            </span>
            <b className="rk-num">{formatCount(step.count)}</b> {step.label}
          </li>
        ))}
        <li className="rk-funnel-keptnote">
          <b className="rk-num">{formatCount(model.kept)}</b> kept
        </li>
        <li>
          ranked{rerankPool ? `, reranked on the top ${formatCount(rerankPool)}` : ''}
        </li>
      </ol>
    </figure>
  )
}
