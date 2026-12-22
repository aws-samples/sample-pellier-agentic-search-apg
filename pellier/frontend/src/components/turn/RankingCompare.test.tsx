import { readFileSync } from 'node:fs'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import RankingCompare from './RankingCompare'
import RankingStrip, { stripRows } from './RankingStrip'
import type { RankingPayload, RankingRow } from './turnTypes'

function row(partial: Partial<RankingRow> & { product_id: string; after: number }): RankingRow {
  return {
    name: `Piece ${partial.product_id}`, fts_rank: null, vec_rank: null, similarity: null,
    rrf_score: null, rerank_score: null, before: null, moved: null, ...partial,
  }
}

const RANKING: RankingPayload = {
  available: true,
  method: 'hybrid+rerank',
  rrf_k: 60,
  rerank_pool: 15,
  filters: { kept: 64, of: 100, removed: { budget: 31, stock: 1 } },
  arms: { full_text: 20, vector: 20, fused: 38 },
  note: 'A note from the receipt.',
  rows: [
    row({ product_id: '31', after: 1, before: 9, moved: 8, vec_rank: 1, similarity: 0.768, rrf_score: 0.0164, rerank_score: 0.91 }),
    row({ product_id: '36', after: 2, before: 2, moved: 0, vec_rank: 2, fts_rank: 17, rrf_score: 0.0291, rerank_score: 0.84 }),
    row({ product_id: '22', after: 3, before: 6, moved: 3, vec_rank: 18, fts_rank: 12, rrf_score: 0.028, rerank_score: 0.72 }),
  ],
}

function open(ranking = RANKING, onBack = vi.fn()) {
  render(<RankingCompare ranking={ranking} thumbs={new Map()} onBack={onBack} backLabel="Back to the pieces" />)
  return onBack
}

describe('RankingCompare', () => {
  it('opens on the row that moved furthest, with its evidence and no invented cutoff', () => {
    open()
    expect(screen.getByTestId('ranking-selected')).toHaveTextContent('Piece 31')
    expect(screen.getByTestId('ranking-movement')).toHaveTextContent('Moved up 8 places')
    expect(screen.getByTestId('ranking-selected')).toHaveTextContent('No rank')
    expect(document.body.textContent).not.toMatch(/outside/i)
    expect(screen.getByTestId('ranking-fit')).toHaveTextContent('64 of 100 kept')
  })

  it('counts each arm\'s rows in the pool, in the fit panel', () => {
    open()
    fireEvent.click(screen.getByTestId('ranking-fit'))
    expect(screen.getByTestId('ranking-fit-panel'))
      .toHaveTextContent('The pool held 20 rows ranked by full text and 20 ranked by vector search.')
  })

  it('is a listbox: one tab stop, arrows move the selection, Home and End jump', () => {
    open()
    const options = screen.getAllByRole('option')
    expect(options.map(o => o.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false'])
    expect(options.map(o => o.getAttribute('tabindex'))).toEqual(['0', '-1', '-1'])
    const list = screen.getByRole('listbox', { name: 'Products by final rank' })
    fireEvent.keyDown(list, { key: 'ArrowDown' })
    expect(screen.getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true')
    expect(screen.getAllByRole('option')[1]).toHaveFocus()
    expect(screen.getByTestId('ranking-movement')).toHaveTextContent('Held its place')
    fireEvent.keyDown(list, { key: 'End' })
    expect(screen.getAllByRole('option')[2]).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(list, { key: 'ArrowDown' })
    expect(screen.getAllByRole('option')[2]).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(list, { key: 'Home' })
    expect(screen.getAllByRole('option')[0]).toHaveAttribute('aria-selected', 'true')
  })

  it('marks the break where fused ranks are missing, and does not draw it as continuous', () => {
    open()
    const slots = document.querySelectorAll('.rk-left[data-stage="fused"] li')
    // Fused 2, 6 and 9 are shown: #2 follows a missing #1, #6 and #9 follow missing ranks.
    expect(Array.from(slots).map(li => li.getAttribute('data-gap'))).toEqual(['true', 'true', 'true'])
    expect(screen.getByTestId('ranking-gap-note')).toHaveTextContent('not in this list')
  })

  it('draws no break when the fused ranks are consecutive', () => {
    open({ ...RANKING, rows: [
      row({ product_id: '1', after: 1, before: 1, moved: 0 }),
      row({ product_id: '2', after: 2, before: 3, moved: 1 }),
      row({ product_id: '3', after: 3, before: 2, moved: -1 }),
    ] })
    expect(document.querySelectorAll('.rk-left[data-stage="fused"] li[data-gap]')).toHaveLength(0)
    expect(screen.queryByTestId('ranking-gap-note')).toBeNull()
  })

  it('selects by click', () => {
    open()
    fireEvent.click(screen.getAllByRole('option')[2])
    expect(screen.getByTestId('ranking-selected')).toHaveTextContent('Piece 22')
  })

  it('shows the math from the payload k, with the recorded score as authority', () => {
    open()
    expect(screen.queryByTestId('ranking-math')).toBeNull()
    const toggle = screen.getByTestId('ranking-math-toggle')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    const math = screen.getByTestId('ranking-math')
    expect(math).toHaveTextContent('k = 60')
    expect(math).toHaveTextContent('1 / (60 + 1) = 0.0164')
    expect(math).toHaveTextContent('Full textno rank recorded, adds nothing')
    expect(math).toHaveTextContent('Recorded RRF score0.0164')
  })

  it('hides the math, and says why, when the receipt has no k', () => {
    open({ ...RANKING, rrf_k: undefined })
    expect(screen.queryByTestId('ranking-math-toggle')).toBeNull()
    expect(screen.getByText(/did not record k/)).toBeInTheDocument()
  })

  it('keeps the numbers behind one disclosure', () => {
    open()
    expect(screen.queryByTestId('ranking-row')).toBeNull()
    fireEvent.click(screen.getByTestId('ranking-numbers-toggle'))
    expect(screen.getAllByTestId('ranking-row')).toHaveLength(3)
  })

  it('draws no chart and shows the numbers when no row has a fused rank', () => {
    open({ ...RANKING, method: 'vector', rows: RANKING.rows!.map(r => ({ ...r, before: null, moved: null, fts_rank: null, vec_rank: null })) })
    expect(screen.queryByTestId('ranking-chart')).toBeNull()
    expect(screen.getByTestId('ranking-nofused')).toBeInTheDocument()
    expect(screen.getAllByTestId('ranking-row')).toHaveLength(3)
  })

  describe('every stage', () => {
    const heads = () => Array.from(document.querySelectorAll('.rk-stage-head')).map(n => n.textContent)

    it('draws full text, vector and fused columns, then the final order', () => {
      open()
      expect(heads()).toEqual(['Full text', 'Vector', 'Fused'])
      expect(screen.getAllByTestId('ranking-segment')).toHaveLength(3)
      expect(screen.getAllByTestId('ranking-path')).toHaveLength(3)
    })

    it('puts a product the full-text arm did not rank in that column\'s unranked lane, dashed', () => {
      open()
      const fts = document.querySelector('.rk-left[data-stage="fts"]')!
      expect(Array.from(fts.querySelectorAll('li')).map(li => li.textContent)).toEqual(['12', '17', '–'])
      expect(fts.querySelector('li[data-none="true"]')).not.toBeNull()
      expect(document.querySelector('.rk-seg .rk-line-on[data-dashed="true"]')).not.toBeNull()
      // The selected product (31) has no full-text rank and its path lands in that lane.
      expect(fts.querySelector('li[data-selected="true"]')!.textContent).toBe('–')
    })

    it('counts an arm\'s rows in the fused pool, never as all the arm returned', () => {
      open()
      expect(screen.getByTestId('ranking-selected')).toHaveTextContent('not among the 20 in the pool')
      expect(screen.getByTestId('ranking-lane-note')).toHaveTextContent('not among the 20 in the pool')
      expect(document.body.textContent).not.toMatch(/outside|top 20|beyond|returned/i)
    })

    it('says a vector-only search ran no full-text search, rather than that it found nothing', () => {
      open({ ...RANKING, method: 'vector', arms: { full_text: 0, vector: 20, fused: 20 },
        rows: RANKING.rows!.map(r => ({ ...r, fts_rank: null, rrf_score: null })) })
      expect(screen.getByTestId('ranking-selected')).toHaveTextContent('vector search only')
      expect(document.body.textContent).not.toMatch(/returned no rows|no full-text rows/i)
    })

    it('says only "no full-text rank recorded" when arms is absent', () => {
      const { arms: _arms, ...bare } = RANKING
      open(bare)
      expect(screen.getByTestId('ranking-selected')).not.toHaveTextContent('returned')
      expect(screen.getByTestId('ranking-lane-note')).toHaveTextContent('no full-text rank was recorded')
      expect(document.body.textContent).not.toMatch(/not in the \d+/i)
    })

    it('marks a gap in a stage that is not drawn to scale', () => {
      open()
      const vec = document.querySelectorAll('.rk-left[data-stage="vec"] li')
      // Vector ranks 1, 2 and 18: 18 follows a break.
      expect(Array.from(vec).map(li => li.getAttribute('data-gap'))).toEqual([null, null, 'true'])
    })

    it('skips a stage no row was ranked by', () => {
      open({ ...RANKING, rows: RANKING.rows!.map(r => ({ ...r, fts_rank: null })) })
      expect(heads()).toEqual(['Vector', 'Fused'])
    })

    it('animates the segments in stage order, and not under reduced motion', () => {
      const css = readFileSync('src/styles/ranking-compare.css', 'utf8')
      expect(css).toMatch(/\.rk-seg \{[^}]*animation: rk-draw[^}]*animation-delay: calc\(var\(--rk-stage/)
      expect(css).toMatch(/prefers-reduced-motion: reduce\) \{[\s\S]*\.rk-seg \{ animation: none; \}/)
    })
  })

  it('shows a rule as the move, not rerank', () => {
    open({ ...RANKING, rows: [{ ...RANKING.rows![0], rule: 'pin-new' }, ...RANKING.rows!.slice(1)],
      merchandising: [{ rule_id: 'pin-new', product: 'Piece 31', from: 3, to: 1 }] })
    expect(screen.getByTestId('ranking-movement')).toHaveTextContent('by the declared rule pin-new')
    expect(screen.getByTestId('ranking-merchandising')).toHaveTextContent('declared merchandising rule pin-new')
  })

  it('goes back from the button and from Escape, closing a disclosure first', () => {
    const back = open()
    fireEvent.click(screen.getByTestId('ranking-math-toggle'))
    fireEvent.keyDown(screen.getByTestId('ranking-compare'), { key: 'Escape' })
    expect(screen.queryByTestId('ranking-math')).toBeNull()
    expect(back).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByTestId('ranking-compare'), { key: 'Escape' })
    expect(back).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByTestId('ranking-back'))
    expect(back).toHaveBeenCalledTimes(2)
  })

  it('keeps its Escape from reaching the page, where it would close Ask Pellier', () => {
    const page = vi.fn()
    window.addEventListener('keydown', page)
    try {
      open()
      fireEvent.click(screen.getByTestId('ranking-math-toggle'))
      fireEvent.keyDown(screen.getByTestId('ranking-compare'), { key: 'Escape' })
      fireEvent.keyDown(screen.getByTestId('ranking-compare'), { key: 'Escape' })
      expect(page).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', page)
    }
  })

  it('takes focus at its heading', () => {
    open()
    expect(screen.getByTestId('ranking-compare-title')).toHaveFocus()
  })
})

describe('RankingStrip', () => {
  it('names the first three shown pieces with their fused and final ranks, and counts every row', () => {
    const onCompare = vi.fn()
    render(<RankingStrip ranking={RANKING} shownIds={['22', '31', '36', '99']} onCompare={onCompare} />)
    const items = screen.getAllByTestId('ranking-strip-item')
    expect(items).toHaveLength(3)
    expect(items[0]).toHaveTextContent('#6')
    expect(items[0]).toHaveTextContent('Piece 22')
    fireEvent.click(screen.getByRole('button', { name: /Compare all 3/ }))
    expect(onCompare).toHaveBeenCalled()
  })

  it('falls back to the plain panel when the ranking is unavailable or has no rows', () => {
    const { rerender } = render(<RankingStrip ranking={{ available: false, reason: 'No receipt' }} shownIds={[]} onCompare={vi.fn()} />)
    expect(screen.getByTestId('ranking-panel')).toHaveTextContent('No receipt')
    rerender(<RankingStrip ranking={{ ...RANKING, rows: [] }} shownIds={[]} onCompare={vi.fn()} />)
    expect(within(screen.getByTestId('ranking-panel')).getByTestId('ranking-empty')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Compare/ })).toBeNull()
  })

  it('skips pieces the ranking has no row for', () => {
    expect(stripRows(RANKING.rows!, ['1', '2', '36', '31']).map(r => r.product_id)).toEqual(['36', '31'])
  })
})
