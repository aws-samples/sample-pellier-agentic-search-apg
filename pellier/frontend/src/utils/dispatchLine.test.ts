import { describe, expect, it } from 'vitest'
import type { ProductAvailability } from '../services/types'
import { dispatchLine } from './dispatchLine'

function stock(...rows: Array<[string, number, number | null, number | null]>): ProductAvailability {
  return {
    onHand: rows.reduce((sum, [, quantity]) => sum + quantity, 0),
    warehouses: rows.map(([city, quantity, shipWindowMin, shipWindowMax]) => (
      { warehouseId: city, name: city, city, quantity, shipWindowMin, shipWindowMax })),
  } as ProductAvailability
}

describe('dispatchLine', () => {
  it('names the soonest warehouse that holds the piece, not the soonest overall', () => {
    expect(dispatchLine(stock(['Portland, OR', 3, 3, 5], ['Brooklyn, NY', 0, 1, 2], ['Austin, TX', 6, 2, 4])))
      .toBe('In stock. Ships from Austin in 2 to 4 days.')
    expect(dispatchLine(stock(['Brooklyn, NY', 1, 1, 1]))).toBe('In stock. Ships from Brooklyn in 1 day.')
  })

  it('says sold out only when the rows were read and hold nothing', () => {
    expect(dispatchLine(stock(['Brooklyn, NY', 0, 1, 2]))).toBe('Sold out at every warehouse.')
    expect(dispatchLine(null)).toBeNull()
    expect(dispatchLine(stock())).toBeNull()
  })

  it('leaves the window out when the warehouse has none', () => {
    expect(dispatchLine(stock(['Brooklyn, NY', 2, null, null]))).toBe('In stock.')
  })
})
