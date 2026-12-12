import { describe, expect, it } from 'vitest'
import {
  absenceNote,
  armSentence,
  chartModel,
  defaultSelection,
  mathParts,
  movementSentence,
  scoreColumn,
  subtitle,
} from './rankingModel'
import type { RankingPayload, RankingRow } from './turnTypes'

function row(partial: Partial<RankingRow> & { product_id: string; after: number }): RankingRow {
  return {
    name: `Product ${partial.product_id}`,
    fts_rank: null,
    vec_rank: null,
    similarity: null,
    rrf_score: null,
    rerank_score: null,
    before: null,
    moved: null,
    ...partial,
  }
}

const ROWS: RankingRow[] = [
  row({ product_id: '31', after: 1, before: 9, moved: 8, vec_rank: 1, rrf_score: 0.0164, rerank_score: 0.91, similarity: 0.768 }),
  row({ product_id: '36', after: 2, before: 2, moved: 0, vec_rank: 2, fts_rank: 17, rrf_score: 0.0291, rerank_score: 0.84 }),
  row({ product_id: '22', after: 3, before: 6, moved: 3, vec_rank: 18, fts_rank: 12, rrf_score: 0.0280, rerank_score: 0.72 }),
]

describe('chartModel', () => {
  it('spaces the distinct fused ranks evenly, labelled with the real rank, and keeps final order on the right', () => {
    const model = chartModel(ROWS)
    expect(model.slots.map(slot => slot.label)).toEqual(['2', '6', '9'])
    expect(model.rows.map(entry => entry.row.product_id)).toEqual(['31', '36', '22'])
    expect(model.rows.map(entry => entry.leftIndex)).toEqual([2, 0, 1])
    expect(model.hasFused).toBe(true)
    expect(model.height).toBe(3)
  })

  it('gives a row with no fused rank its own slot beneath the others', () => {
    const model = chartModel([...ROWS, row({ product_id: '9', after: 4, before: null })])
    expect(model.slots.map(slot => slot.label)).toEqual(['2', '6', '9', 'none'])
    expect(model.slots[3].key).toBeNull()
    expect(model.rows[3].leftIndex).toBe(3)
  })

  it('reports no fused ranks at all when no row has one', () => {
    const model = chartModel([row({ product_id: '1', after: 1 }), row({ product_id: '2', after: 2 })])
    expect(model.hasFused).toBe(false)
  })

  it('lets two rows that share a fused rank share a slot', () => {
    const model = chartModel([
      row({ product_id: '1', after: 1, before: 4 }),
      row({ product_id: '2', after: 2, before: 4 }),
    ])
    expect(model.slots).toHaveLength(1)
    expect(model.rows.map(entry => entry.leftIndex)).toEqual([0, 0])
  })

  it('makes a taller chart when there are more slots than rows', () => {
    expect(chartModel([row({ product_id: '1', after: 1, before: 9 }), row({ product_id: '2', after: 2, before: 1 })]).height).toBe(2)
    expect(chartModel(ROWS.slice(0, 1)).height).toBe(1)
  })
})

describe('defaultSelection', () => {
  it('picks the largest move in either direction, ties to the better final rank', () => {
    expect(defaultSelection(ROWS)).toBe('31')
    const tie = [
      row({ product_id: 'a', after: 2, before: 4, moved: 2 }),
      row({ product_id: 'b', after: 1, before: 3, moved: -2 }),
    ]
    expect(defaultSelection(tie)).toBe('b')
  })

  it('falls back to the first row when nothing has a recorded move', () => {
    expect(defaultSelection([row({ product_id: 'x', after: 1 }), row({ product_id: 'y', after: 2 })])).toBe('x')
  })
})

describe('movementSentence', () => {
  it('says up, down, held and not recorded', () => {
    expect(movementSentence(ROWS[0])).toBe('Moved up 8 places')
    expect(movementSentence(row({ product_id: 'q', after: 4, before: 2, moved: -2 }))).toBe('Moved down 2 places')
    expect(movementSentence(row({ product_id: 'q', after: 1, before: 1, moved: 1 - 1 }))).toBe('Held its place')
    expect(movementSentence(row({ product_id: 'q', after: 1 }))).toBe('No fused rank recorded')
    expect(movementSentence(row({ product_id: 'q', after: 1, before: 3, moved: 2 }))).toBe('Moved up 2 places')
    expect(movementSentence(row({ product_id: 'q', after: 2, before: 3, moved: 1 }))).toBe('Moved up 1 place')
  })

  it('credits a declared rule rather than rerank', () => {
    expect(movementSentence({ ...ROWS[1], moved: 1, rule: 'pin-new' })).toBe('Moved up 1 place by the declared rule pin-new')
  })
})

describe('armSentence', () => {
  it('names each arm that ranked the product and each that did not', () => {
    expect(armSentence(ROWS[0])).toBe('Product 31 was #1 in vector search and had no full-text rank recorded.')
    expect(armSentence(ROWS[1])).toBe('Product 36 was #2 in vector search and #17 in full-text search.')
    expect(armSentence(row({ product_id: 'z', after: 1, name: 'Linen Shirt' }))).toBe(
      'Linen Shirt had no full-text or vector rank recorded.',
    )
    expect(armSentence(row({ product_id: 'z', after: 1, name: 'Linen Shirt', fts_rank: 3 }))).toBe(
      'Linen Shirt was #3 in full-text search and had no vector rank recorded.',
    )
  })

  it('says vector search only for a vector plan, and counts pool rows for every other method', () => {
    const arms = { full_text: 12, vector: 20, fused: 30 }
    expect(armSentence(ROWS[0], arms, 'vector')).toBe(
      'Product 31 was #1 in vector search and had no full-text rank, since this was vector search only.',
    )
    expect(absenceNote('full-text', arms, 'vector')).toBe('vector search only')
    for (const method of ['hybrid', 'hybrid+rerank', 'hybrid (rerank fallback to RRF order)', null, undefined]) {
      expect(armSentence(ROWS[0], arms, method)).toBe(
        'Product 31 was #1 in vector search and was not among the 12 full-text rows in the pool.',
      )
      expect(absenceNote('full-text', arms, method)).toBe('not among the 12 in the pool')
      expect(absenceNote('vector', { ...arms, vector: 0 }, method)).toBe('no vector rows in the pool')
    }
  })

  it('never says outside, or infers a cutoff, for a missing rank', () => {
    for (const entry of [ROWS[0], row({ product_id: 'z', after: 1 })]) {
      expect(armSentence(entry)).not.toMatch(/outside|top \d|cutoff|beyond/i)
    }
  })
})

describe('mathParts', () => {
  it('sums 1 / (k + rank) for each arm that ranked the product, with the payload k', () => {
    const math = mathParts(ROWS[1], 60)
    expect(math.terms).toEqual([
      { arm: 'Vector', rank: 2, value: 1 / 62 },
      { arm: 'Full text', rank: 17, value: 1 / 77 },
    ])
    expect(math.sum).toBeCloseTo(1 / 62 + 1 / 77, 10)
    expect(math.recorded).toBe(0.0291)
    expect(math.differs).toBe(false)
  })

  it('treats the recorded score as authoritative when the sum disagrees', () => {
    const math = mathParts({ ...ROWS[1], rrf_score: 0.05 }, 60)
    expect(math.differs).toBe(true)
    expect(math.recorded).toBe(0.05)
  })

  it('has no terms for a product no arm ranked', () => {
    const math = mathParts(row({ product_id: 'z', after: 1 }), 60)
    expect(math.terms).toEqual([])
    expect(math.sum).toBe(0)
  })
})

describe('scoreColumn', () => {
  it('shows rerank when every row has it, else RRF, else nothing', () => {
    expect(scoreColumn(ROWS)).toMatchObject({ label: 'Rerank', digits: 2 })
    expect(scoreColumn(ROWS.map(entry => ({ ...entry, rerank_score: null })))).toMatchObject({ label: 'RRF', digits: 4 })
    expect(scoreColumn(ROWS.map(entry => ({ ...entry, rerank_score: null, rrf_score: null })))).toMatchObject({ label: 'Score' })
  })

  it('reads each row with the column it chose', () => {
    expect(scoreColumn(ROWS).read(ROWS[0])).toBe(0.91)
  })
})

describe('subtitle', () => {
  const base: RankingPayload = { available: true, rrf_k: 60, rows: ROWS }
  it('describes the method without inventing a pool', () => {
    expect(subtitle({ ...base, method: 'hybrid+rerank', rerank_pool: 15 })).toBe(
      'RRF combines full-text and vector results. Cohere Rerank 3.5 then reordered the top 15.',
    )
    expect(subtitle({ ...base, method: 'hybrid+rerank', rerank_pool: null })).toBe(
      'RRF combines full-text and vector results. Cohere Rerank 3.5 then reordered them.',
    )
    expect(subtitle({ ...base, method: 'hybrid' })).toBe('RRF combines full-text and vector results.')
    expect(subtitle({ ...base, method: 'vector' })).toBe('Ordered by vector similarity.')
    expect(subtitle({ ...base, method: 'hybrid (rerank fallback to RRF order)' })).toBe(
      'RRF combines full-text and vector results. Rerank was unavailable, so this is the RRF order.',
    )
    expect(subtitle({ ...base, method: null })).toBe('The ranking method was not recorded.')
  })
})

describe('chartModel gaps', () => {
  const r = (id: string, after: number, before: number | null) =>
    ({ product_id: id, name: id, fts_rank: null, vec_rank: null, similarity: null, rrf_score: null, rerank_score: null, before, after, moved: null }) as never

  it('flags a slot whose fused rank skips ranks, and only that slot', () => {
    const model = chartModel([r('a', 1, 1), r('b', 2, 2), r('c', 3, 3), r('d', 4, 5), r('e', 5, 9)])
    expect(model.slots.map(slot => slot.gapBefore)).toEqual([false, false, false, true, true])
    expect(model.hasGap).toBe(true)
  })

  it('flags nothing for consecutive ranks starting at 1', () => {
    expect(chartModel([r('a', 1, 2), r('b', 2, 1)]).hasGap).toBe(false)
  })
})
