import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import RankingFunnel from './RankingFunnel'
import { funnelModel } from './rankingModel'
import type { RankingFilters } from './turnTypes'

const SUMMING: RankingFilters = {
  kept: 64,
  of: 100,
  removed: { budget: 31, stock: 1, exclusions: 4 },
  excluded: [{ value: 'candle', count: 4, noun: 'candles' }],
}

describe('funnelModel', () => {
  it('lists each requirement that removed something, an excluded value by its own noun', () => {
    const model = funnelModel(SUMMING)
    expect(model.steps.map(step => `${step.count} ${step.label}`)).toEqual(['31 over budget', '1 sold out', '4 candles'])
    expect(model.sums).toBe(true)
  })

  it('skips a requirement that removed nothing', () => {
    const model = funnelModel({ kept: 90, of: 100, removed: { budget: 10, stock: 0 } })
    expect(model.steps.map(step => step.key)).toEqual(['budget'])
  })

  it('does not claim the bar sums when the counts do not add up', () => {
    expect(funnelModel({ kept: 64, of: 100, removed: { budget: 31, stock: 1 } }).sums).toBe(false)
    expect(funnelModel({ kept: 0, of: 0, removed: {} }).sums).toBe(false)
  })
})

describe('RankingFunnel', () => {
  it('draws one bar in proportion when the counts add up, with every number in text', () => {
    render(<RankingFunnel filters={SUMMING} rerankPool={15} />)
    const funnel = screen.getByTestId('ranking-funnel')
    expect(funnel).toHaveAttribute('data-sums', 'true')
    expect(within(funnel).getByRole('img')).toHaveAttribute(
      'aria-label',
      '100 candidates, 31 over budget, 1 sold out, 4 candles, 64 kept, then ranked.',
    )
    expect(screen.getAllByTestId('ranking-funnel-removed')).toHaveLength(3)
    expect(screen.getByTestId('ranking-funnel-kept')).toHaveStyle({ flexGrow: '64' })
    expect(funnel).toHaveTextContent('100 candidates')
    expect(funnel).toHaveTextContent('64 kept')
    expect(funnel).toHaveTextContent('reranked on the top 15')
  })

  it('shows separate counts and no bar when the counts overlap or do not add up', () => {
    render(<RankingFunnel filters={{ kept: 64, of: 100, removed: { budget: 40, stock: 5 } }} />)
    expect(screen.getByTestId('ranking-funnel')).toHaveAttribute('data-sums', 'false')
    expect(screen.queryByRole('img')).toBeNull()
    expect(screen.getAllByTestId('ranking-funnel-step').map(li => li.textContent)).toEqual([
      '−40 over budget',
      '−5 sold out',
    ])
    expect(screen.getByTestId('ranking-funnel')).toHaveTextContent('64 kept')
  })

  it('never names a budget total or a remaining amount', () => {
    render(<RankingFunnel filters={SUMMING} />)
    expect(document.body.textContent).not.toMatch(/under budget|remaining|left to spend/i)
  })
})
